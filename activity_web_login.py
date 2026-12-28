"""通过腾讯官方二维码获取当前账户的网页登录授权。"""
import queue
import re
import threading
import time
import tkinter as tk
from tkinter import ttk
from urllib.parse import urlparse, urlunparse

import requests

from activity_http import ActivityError
from qq_login import hash33


def secure_login_url(url):
    """腾讯登录偶尔返回 HTTP 地址，先校验域名再改用 HTTPS。"""
    parsed = urlparse(url)
    hosts = {"ptlogin2.qq.com", "ssl.ptlogin2.qq.com", "xui.ptlogin2.qq.com",
             "ptlogin2.game.qq.com", "ptlogin4.game.qq.com", "ssl.ptlogin4.game.qq.com", "dnf.qq.com"}
    try:
        valid_port = parsed.port in (None, 80 if parsed.scheme == "http" else 443)
    except ValueError:
        valid_port = False
    if (parsed.scheme not in {"http", "https"} or parsed.hostname not in hosts
            or not valid_port or parsed.username or parsed.password):
        raise ActivityError(f"登录跳转地址不受支持（{parsed.hostname or '无域名'}），请重试")
    return urlunparse(parsed._replace(scheme="https", netloc=parsed.hostname))


def website_grant(session):
    """仅接受本次用户确认登录后由 QQ 签发、适用于官网的有效授权。"""
    values = {}
    for entry in session.cookies:
        if (entry.name not in {"uin", "skey"} or not entry.domain_specified
                or entry.domain.lstrip(".") != "qq.com" or entry.path != "/" or entry.is_expired()):
            continue
        if entry.name in values and values[entry.name] != entry.value:
            raise ActivityError("网页登录身份不一致，请重新授权")
        values[entry.name] = entry.value
    if not values.get("skey") or not re.fullmatch(r"o?0*\d{5,20}", values.get("uin", "")):
        return ""
    return "; ".join(f"{key}={value}" for key, value in values.items())


def collect_web_cookie(events, cancelled):
    """仅访问固定登录域名，校验身份后才把授权交给界面。"""
    with requests.Session() as session:
        session.headers["User-Agent"] = "Mozilla/5.0"
        response = session.get("https://xui.ptlogin2.qq.com/cgi-bin/xlogin", params={
            "appid": "21000127", "daid": "8", "s_url": "https://dnf.qq.com/", "style": "40"},
            timeout=20, allow_redirects=False)
        response.raise_for_status()
        response = session.get("https://ssl.ptlogin2.qq.com/ptqrshow", params={
            "appid": "21000127", "e": "2", "l": "M", "s": "3", "d": "72", "v": "4", "daid": "8"},
            timeout=20, allow_redirects=False)
        response.raise_for_status()
        signature = next((cookie.value for cookie in session.cookies if cookie.name == "qrsig"), "")
        if not signature or not response.content.startswith(b"\x89PNG\r\n\x1a\n"):
            raise ActivityError("二维码获取失败，请重试")
        events.put(("qr", response.content))
        deadline = time.monotonic() + 180
        while not cancelled.is_set() and time.monotonic() < deadline:
            response = session.get("https://ssl.ptlogin2.qq.com/ptqrlogin", params={
                "u1": "https://dnf.qq.com/", "ptqrtoken": str(hash33(signature)),
                "ptredirect": "0", "h": "1", "t": "1", "g": "1", "from_ui": "1",
                "ptlang": "2052", "action": f"0-0-{int(time.time() * 1000)}", "js_ver": "22080914",
                "js_type": "1", "login_sig": "", "pt_uistyle": "40", "aid": "21000127", "daid": "8"},
                timeout=20, allow_redirects=False)
            response.raise_for_status()
            match = re.fullmatch(r"\s*ptuiCB\((.*)\);?\s*", response.text, re.S)
            fields = re.findall(r"'([^']*)'", match.group(1)) if match else []
            if len(fields) < 3:
                raise ActivityError("扫码接口格式变化，请稍后重试")
            code = fields[0]
            if code == "0":
                url = fields[2]
                # 登录跳转可能携带临时票据，禁止向其他域名跟随跳转。
                for _ in range(5):
                    if cancelled.is_set():
                        return
                    url = secure_login_url(url)
                    response = session.get(url, timeout=20, allow_redirects=False)
                    response.raise_for_status()
                    cookie = website_grant(session)
                    if cookie:
                        events.put(("success", cookie))
                        return
                    if not response.is_redirect:
                        break
                    url = requests.compat.urljoin(url, response.headers.get("Location", ""))
                raise ActivityError("登录成功但未取得网页授权，请重新扫码")
            if code not in ("66", "67"):
                raise ActivityError("二维码失效或授权取消，请关闭后重试")
            events.put(("status", "已扫码，请在手机 QQ 确认" if code == "67" else "请用手机 QQ 扫码，将自动匹配已添加账户"))
            cancelled.wait(2)
        if not cancelled.is_set():
            raise ActivityError("扫码超时，请关闭后重试")


def show_web_login(parent, on_success, account_name=None):
    window = tk.Toplevel(parent)
    window.title("道聚城授权" if account_name else "扫码获取网页登录授权")
    window.geometry("420x400")
    window.transient(parent)
    prompt = (f"请使用「{account_name}」的 QQ 扫码。道聚城授权单独保存，不影响官网授权。"
              if account_name else "请用手机 QQ 扫码，将自动匹配已添加账户")
    status = tk.StringVar(value="正在获取二维码…")
    ttk.Label(window, textvariable=status, wraplength=380).pack(padx=20, pady=20)
    preview = ttk.Label(window)
    preview.pack(expand=True)
    events = queue.Queue()
    cancelled = threading.Event()

    def close():
        cancelled.set()
        window.grab_release()
        window.destroy()
        if parent.winfo_exists():
            parent.grab_set()

    def work():
        try:
            collect_web_cookie(events, cancelled)
        except Exception as error:
            events.put(("error", str(error) if isinstance(error, ActivityError) else "获取失败，请检查网络后重试"))

    def poll():
        if not window.winfo_exists():
            cancelled.set()
            return
        while not events.empty():
            kind, value = events.get_nowait()
            if kind == "success":
                try:
                    on_success(value)
                except (ActivityError, ValueError, OSError):
                    status.set("授权未更新，请确认 QQ 与当前账户一致后关闭重试")
                    preview.configure(image="")
                    return
                close()
                return
            if kind == "qr":
                try:
                    preview.image = tk.PhotoImage(master=window, data=value)
                    preview.configure(image=preview.image)
                    status.set(prompt)
                except tk.TclError:
                    status.set("二维码显示失败，请关闭后重试")
                    cancelled.set()
            else:
                status.set(prompt if kind == "status" and value.startswith("请用") else value)
        window.after(100, poll)

    def skip():
        window.skipped = True
        close()

    buttons = ttk.Frame(window)
    buttons.pack(pady=16)
    ttk.Button(buttons, text="取消", command=close).pack(side="left")
    if account_name:
        ttk.Button(buttons, text="跳过本项", command=skip).pack(side="left", padx=8)
    window.protocol("WM_DELETE_WINDOW", close)
    window.bind("<Escape>", lambda event: close())
    window.grab_set()
    threading.Thread(target=work, daemon=True).start()
    window.after(100, poll)
    return window
