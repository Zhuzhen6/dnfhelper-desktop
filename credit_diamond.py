"""信用分与黑钻查询：独立的 QQ 网页授权、凭据保存和查询。"""
import base64
import json
import queue
import re
import threading
import time
import tkinter as tk
from pathlib import Path
from tkinter import messagebox, ttk
from urllib.parse import parse_qs, quote, urlparse

import requests

from desktop_storage import read_json, write_json
from qq_login import hash33

UA = ("Mozilla/5.0 (Linux; Android 11; sdk_gphone_x86_64 Build/RSR1.240422.006; wv) "
      "AppleWebKit/537.36 (KHTML, like Gecko) Version/4.0 Chrome/83.0.4103.106 "
      "Mobile Safari/537.36")

CREDIT_CLIENT_ID = "102053620"
CREDIT_REDIRECT = (
    "https://gamecredit.qq.com/login-ui/index.html?cPageName=middle&type=QQ"
    "&backUrl=reload&appId=102053620"
)
CREDIT_S_URL = "https://graph.qq.com/oauth2.0/login_jump"
PAY_CLIENT_ID = "101502376"
PAY_REDIRECT = "https://pay.qq.com/ipay/connect_callback.html"
PAY_S_URL = "https://graph.qq.com/oauth2.0/login_jump"
PAY_OFFER = "1450402938"
BLACK_DIAMOND_OFFER = "1450000172"

CREDIT_COOKIE_FILE = "credit_cookie.json"
PAY_CREDENTIAL_FILE = "pay_credential.json"
CREDIT_RESULT_FILE = "credit_result.json"
DIAMOND_RESULT_FILE = "blackdiamond_result.json"


def _session():
    session = requests.Session()
    session.trust_env = False
    session.headers["User-Agent"] = UA
    return session


def _ptui_fields(text):
    match = re.fullmatch(r"\s*ptuiCB\((.*)\);?\s*", text, re.S)
    if not match:
        return []
    return re.findall(r"'([^']*)'", match.group(1))


def _start_qr(session, client_id, redirect_uri, s_url):
    s_url_q = quote(s_url, safe="")
    xlogin = (
        "https://xui.ptlogin2.qq.com/cgi-bin/xlogin?"
        "appid=716027609&daid=383&style=33&login_text=%E7%99%BB%E5%BD%95"
        "&hide_title_bar=1&hide_border=1&target=self"
        f"&s_url={s_url_q}&pt_3rd_aid={client_id}"
    )
    session.get(xlogin, timeout=20)
    qr = session.get(
        "https://xui.ptlogin2.qq.com/ssl/ptqrshow?"
        "appid=716027609&e=2&l=M&s=3&d=72&v=4&daid=383"
        f"&pt_3rd_aid={client_id}&u1={s_url_q}",
        timeout=20,
    )
    qr.raise_for_status()
    qrsig = next((cookie.value for cookie in session.cookies if cookie.name == "qrsig"), "")
    if not qrsig or not qr.content.startswith(b"\x89PNG\r\n\x1a\n"):
        raise RuntimeError("二维码获取失败，请重试")
    return qr.content, qrsig


def _poll_once(session, client_id, s_url, qrsig):
    params = {
        "u1": s_url,
        "ptqrtoken": str(hash33(qrsig)),
        "ptredirect": "0",
        "h": "1",
        "t": "1",
        "g": "1",
        "from_ui": "1",
        "ptlang": "2052",
        "action": f"0-0-{int(time.time() * 1000)}",
        "js_ver": "22080914",
        "js_type": "1",
        "login_sig": "",
        "pt_uistyle": "40",
        "aid": "716027609",
        "daid": "383",
        "pt_3rd_aid": client_id,
    }
    response = session.get("https://xui.ptlogin2.qq.com/ssl/ptqrlogin", params=params, timeout=20)
    response.raise_for_status()
    fields = _ptui_fields(response.text)
    if len(fields) < 3:
        raise RuntimeError("扫码接口格式变化，请稍后重试")
    return fields, response.text


def _extract_code(url):
    parsed = urlparse(url)
    for text in (parsed.query, parsed.fragment):
        query = parse_qs(text)
        for key in ("code", "auth_code"):
            if query.get(key):
                return query[key][0]
    match = re.search(r"(?:[?&#])(?:code|auth_code)=([^&#]+)", url)
    return match.group(1) if match else ""


def _cookie_blob(session):
    relevant = []
    ignored = {"qrsig", "pt_login_sig", "pt_serverip", "pt_clientip", "uikey",
               "pt_guid_sig", "pt_local_token", "ptui_loginuin"}
    for cookie in session.cookies:
        domain = (cookie.domain or "").lstrip(".").lower()
        if domain.endswith("gamecredit.qq.com"):
            relevant.append(f"{cookie.name}={cookie.value}")
        elif domain.endswith("qq.com") and cookie.name not in ignored:
            relevant.append(f"{cookie.name}={cookie.value}")
    return "; ".join(dict.fromkeys(relevant))


def _cookie_list(session):
    return [
        {"name": cookie.name, "value": cookie.value,
         "domain": cookie.domain, "path": cookie.path}
        for cookie in session.cookies
    ]


def _write_trace(directory, name, value):
    if directory is None:
        return
    try:
        write_json(Path(directory) / name, value, secret=True)
    except OSError:
        pass


def _credit_login(session, directory=None):
    qr, qrsig = _start_qr(session, CREDIT_CLIENT_ID, CREDIT_REDIRECT, CREDIT_S_URL)
    yield "qr", qr
    yield "status", "请用手机 QQ 扫码，获取信用分授权"
    deadline = time.monotonic() + 180
    while time.monotonic() < deadline:
        fields, raw = _poll_once(session, CREDIT_CLIENT_ID, CREDIT_S_URL, qrsig)
        code = fields[0]
        if code == "0":
            success_url = fields[2] if len(fields) > 2 else ""
            final_url = ""
            if success_url:
                try:
                    final_url = session.get(success_url, timeout=20).url
                except Exception:
                    pass
            cookie = _cookie_blob(session)
            _write_trace(directory, "credit_login_trace.json", {
                "raw": raw, "fields": fields, "success_url": success_url,
                "final_url": final_url, "cookies": _cookie_list(session),
                "cookie_blob": cookie,
            })
            if not cookie:
                raise RuntimeError("登录成功但没有取得信用分 Cookie，请重试")
            account_uin = ""
            for item in cookie.split("; "):
                if item.startswith("uin=") or item.startswith("p_uin="):
                    account_uin = item.split("=", 1)[1].lstrip("o0")
                    break
            yield "success", {"cookie": cookie, "uin": account_uin}
            return
        if code in ("65", "1"):
            raise RuntimeError("二维码失效或授权取消，请重试")
        yield "status", "已扫码，请在手机 QQ 确认" if code == "67" else "请用手机 QQ 扫码"
        time.sleep(2)
    raise RuntimeError("扫码超时，请重试")


def _pay_login(session, directory=None):
    qr, qrsig = _start_qr(session, PAY_CLIENT_ID, PAY_REDIRECT, PAY_S_URL)
    yield "qr", qr
    yield "status", "请用手机 QQ 扫码，获取黑钻授权"
    deadline = time.monotonic() + 180
    while time.monotonic() < deadline:
        fields, raw = _poll_once(session, PAY_CLIENT_ID, PAY_S_URL, qrsig)
        code = fields[0]
        if code == "0":
            success_url = fields[2] if len(fields) > 2 else ""
            final_url = ""
            code_value = _extract_code(success_url)
            if success_url:
                try:
                    final_url = session.get(success_url, timeout=20).url
                    code_value = code_value or _extract_code(final_url)
                except Exception:
                    pass
            _write_trace(directory, "pay_login_trace.json", {
                "raw": raw, "fields": fields, "success_url": success_url,
                "final_url": final_url, "code": code_value,
                "cookies": _cookie_list(session),
            })
            if not code_value:
                raise RuntimeError("登录成功但没有取得授权 code，请重试")
            info = _exchange_pay_code(session, code_value)
            yield "success", info
            return
        if code in ("65", "1"):
            raise RuntimeError("二维码失效或授权取消，请重试")
        yield "status", "已扫码，请在手机 QQ 确认" if code == "67" else "请用手机 QQ 扫码"
        time.sleep(2)
    raise RuntimeError("扫码超时，请重试")


def _exchange_pay_code(session, code_value):
    response = session.get(
        f"https://api.unipay.qq.com/v1/r/{PAY_OFFER}/get_qq_userinfo",
        params={
            "offer_id": PAY_OFFER,
            "action": "authorization_code",
            "redirect_uri": PAY_REDIRECT,
            "code": code_value,
        },
        timeout=20,
    )
    response.raise_for_status()
    payload = response.json()
    info = payload.get("info") if isinstance(payload, dict) else None
    if not isinstance(info, dict) or not info.get("access_token") or not info.get("openid"):
        raise RuntimeError("pay 授权换取凭证失败，请重试")
    return {
        "openid": str(info["openid"]),
        "openkey": str(info["access_token"]),
        "expires_in": int(info.get("expires_in") or 0),
        "saved_at": int(time.time()),
    }


def _query_json(session, url, params, headers):
    response = session.get(url, params=params, headers=headers, timeout=20)
    response.raise_for_status()
    try:
        return response.json()
    except ValueError:
        match = re.search(r"_myservice\((.*)\)", response.text, re.S)
        if match:
            return json.loads(match.group(1))
        raise


def _find_value(payload, keys):
    if isinstance(payload, dict):
        for key in keys:
            value = payload.get(key)
            if value not in (None, "", [], {}):
                return value
        for value in payload.values():
            found = _find_value(value, keys)
            if found is not None:
                return found
    elif isinstance(payload, list):
        for value in payload:
            found = _find_value(value, keys)
            if found is not None:
                return found
    return None


def query_credit(cookie, uin=""):
    session = _session()
    headers = {
        "Cookie": cookie,
        "Referer": "https://gamecredit.qq.com/",
        "Accept": "application/json, text/plain, */*",
    }
    last_error = "信用分接口未返回结果"
    for endpoint in ("query_common_credit", "credit_info"):
        try:
            payload = _query_json(
                session,
                f"https://gamecredit.qq.com/api/qq/proxy/{endpoint}",
                {"uin": uin} if uin else {},
                headers,
            )
        except Exception as error:
            last_error = str(error)
            continue
        score = _find_value(payload, ("score", "creditScore", "credit_score", "fontScore"))
        if score is not None:
            return {"score": str(score), "raw": payload}
        last_error = str(payload)[:200]
    raise RuntimeError(f"信用分查询失败：{last_error}")


def query_black_diamond(openid, openkey):
    session = _session()
    payload = _query_json(
        session,
        f"https://api.unipay.qq.com/v1/r/{BLACK_DIAMOND_OFFER}/wechat_query",
        {
            "cmd": "7", "pf": "vip_m-50000-html5", "pfkey": "pfkey",
            "expire_month": "0", "openid": openid, "openkey": openkey,
            "session_id": "openid", "session_type": "kp_accesstoken",
            "qq_appid": PAY_CLIENT_ID, "format": "jsonp__myservice",
        },
        {"Referer": "https://pay.qq.com/", "User-Agent": UA},
    )
    if str(payload.get("ret")) != "0":
        raise RuntimeError(f"黑钻查询失败：{payload.get('msg') or payload.get('ret')}")
    services = payload.get("service") or payload.get("services") or []
    if isinstance(services, list) and services:
        first = services[0] if isinstance(services[0], dict) else {}
        expire = first.get("end_time") or first.get("expire") or first.get("endTime")
        start = first.get("start_time") or first.get("startTime") or ""
        service = first.get("service_name") or first.get("serviceName") or "黑钻"
        if expire:
            return {"expire": str(expire), "start": str(start), "service": str(service), "raw": payload}
    expire = payload.get("end_time") or payload.get("expire") or payload.get("endTime")
    start = payload.get("start_time") or payload.get("startTime") or ""
    service = payload.get("service_name") or payload.get("serviceName") or "黑钻"
    return {"expire": str(expire or "未开通"), "start": str(start), "service": str(service), "raw": payload}


def _cookie_path(directory):
    return Path(directory) / CREDIT_COOKIE_FILE


def _pay_path(directory):
    return Path(directory) / PAY_CREDENTIAL_FILE


def _credit_result_path(directory):
    return Path(directory) / CREDIT_RESULT_FILE


def _diamond_result_path(directory):
    return Path(directory) / DIAMOND_RESULT_FILE


def load_credit_result(directory):
    try:
        value = read_json(_credit_result_path(directory))
        return value if isinstance(value, dict) else {}
    except (OSError, ValueError, TypeError):
        return {}


def load_diamond_result(directory):
    try:
        value = read_json(_diamond_result_path(directory))
        return value if isinstance(value, dict) else {}
    except (OSError, ValueError, TypeError):
        return {}


def load_credit_cookie(directory):
    try:
        value = read_json(_cookie_path(directory))
        return value if isinstance(value, dict) else {}
    except (OSError, ValueError, TypeError):
        return {}


def load_pay_credential(directory):
    try:
        value = read_json(_pay_path(directory))
        return value if isinstance(value, dict) else {}
    except (OSError, ValueError, TypeError):
        return {}


def _save_credit(directory, data):
    write_json(_cookie_path(directory), data, secret=True)


def _save_pay(directory, data):
    write_json(_pay_path(directory), data, secret=True)


class QueryDialog:
    """单个账户的信用分/黑钻查询窗口。"""

    def __init__(self, parent, account, directory, on_update=None):
        self.parent = parent
        self.account = account
        self.directory = Path(directory)
        self.on_update = on_update
        self.window = tk.Toplevel(parent)
        self.window.title("信用分 / 黑钻查询")
        self.window.geometry("520x330")
        self.window.transient(parent)
        self.window.grab_set()
        self.qr_window = None
        panel = ttk.Frame(self.window, padding=18)
        panel.pack(fill="both", expand=True)
        ttk.Label(panel, text=f"账户：{account['name']}", style="Title.TLabel").pack(anchor="w")
        self.credit_var = tk.StringVar(value="信用分：未查询")
        self.diamond_var = tk.StringVar(value="黑钻到期：未查询")
        ttk.Label(panel, textvariable=self.credit_var, style="Section.TLabel").pack(anchor="w", pady=(14, 4))
        ttk.Label(panel, textvariable=self.diamond_var, style="Section.TLabel").pack(anchor="w", pady=(0, 12))
        buttons = ttk.Frame(panel)
        buttons.pack(fill="x", pady=4)
        self.credit_button = ttk.Button(buttons, text="信用分扫码授权", command=self.login_credit)
        self.credit_button.pack(side="left", padx=(0, 8))
        self.pay_button = ttk.Button(buttons, text="黑钻扫码授权", command=self.login_pay)
        self.pay_button.pack(side="left", padx=(0, 8))
        ttk.Button(buttons, text="刷新查询", command=self.refresh_queries).pack(side="left")
        ttk.Button(panel, text="关闭", command=self.window.destroy).pack(anchor="e", pady=(18, 0))
        self.refresh_labels()
        credit_saved = load_credit_cookie(self.directory)
        pay_saved = load_pay_credential(self.directory)
        if credit_saved.get("cookie"):
            self.credit_button.configure(text="信用分已保存", state="disabled")
        if pay_saved.get("openkey"):
            self.pay_button.configure(text="黑钻已保存", state="disabled")
        self.window.protocol("WM_DELETE_WINDOW", self.window.destroy)

    def refresh_labels(self):
        credit = load_credit_result(self.directory)
        diamond = load_diamond_result(self.directory)
        self.credit_var.set("信用分：" + (str(credit.get("score")) if credit.get("score") is not None else "未查询"))
        expire = diamond.get("expire")
        self.diamond_var.set("黑钻到期：" + (str(expire) if expire else "未查询"))

    def _run_worker(self, generator, on_success):
        events = queue.Queue()

        def work():
            try:
                for kind, value in generator:
                    events.put((kind, value))
            except Exception as error:
                events.put(("error", str(error)))

        def poll():
            if not self.window.winfo_exists():
                return
            while not events.empty():
                kind, value = events.get_nowait()
                if kind == "qr":
                    self._show_qr(value)
                elif kind == "success":
                    self._close_qr()
                    try:
                        on_success(value)
                    except Exception as error:
                        messagebox.showerror("查询失败", str(error), parent=self.window)
                elif kind == "error":
                    self._close_qr()
                    messagebox.showerror("授权失败", str(value), parent=self.window)
            self.window.after(100, poll)

        threading.Thread(target=work, daemon=True).start()
        self.window.after(100, poll)

    def _close_qr(self):
        if self.qr_window is not None and self.qr_window.winfo_exists():
            self.qr_window.destroy()
        self.qr_window = None

    def _show_qr(self, content):
        self._close_qr()
        qr_window = tk.Toplevel(self.window)
        self.qr_window = qr_window
        qr_window.title("手机 QQ 扫码")
        qr_window.transient(self.window)
        image = tk.PhotoImage(master=qr_window, data=content)
        label = ttk.Label(qr_window, image=image)
        label.image = image
        label.pack(padx=18, pady=18)
        ttk.Label(qr_window, text="扫码后请在手机 QQ 确认").pack(pady=(0, 12))

    def login_credit(self):
        session = _session()

        def done(data):
            _save_credit(self.directory, data)
            self._query_credit(data)
            self.refresh_labels()
            if self.on_update:
                self.on_update()

        self._run_worker(_credit_login(session, self.directory), done)

    def login_pay(self):
        session = _session()

        def done(data):
            _save_pay(self.directory, data)
            self._query_diamond(data)
            self.refresh_labels()
            if self.on_update:
                self.on_update()

        self._run_worker(_pay_login(session, self.directory), done)

    def _query_credit(self, data):
        result = query_credit(data.get("cookie", ""), data.get("uin", ""))
        result["updated_at"] = int(time.time())
        write_json(_credit_result_path(self.directory), result)
        self.credit_var.set(f"信用分：{result['score']}")
        return result

    def _query_diamond(self, data):
        result = query_black_diamond(data.get("openid", ""), data.get("openkey", ""))
        result["updated_at"] = int(time.time())
        write_json(_diamond_result_path(self.directory), result)
        self.diamond_var.set(f"黑钻到期：{result['expire']}")
        return result

    def refresh_queries(self):
        credit = load_credit_cookie(self.directory)
        pay = load_pay_credential(self.directory)
        errors = []
        if credit.get("cookie"):
            try:
                self._query_credit(credit)
            except Exception as error:
                errors.append(str(error))
        if pay.get("openid") and pay.get("openkey"):
            try:
                self._query_diamond(pay)
            except Exception as error:
                errors.append(str(error))
        self.refresh_labels()
        if self.on_update:
            self.on_update()
        if errors:
            messagebox.showwarning("部分查询失败", "\n".join(errors), parent=self.window)
        if not credit.get("cookie") and not pay.get("openkey"):
            messagebox.showinfo("提示", "请先扫码授权信用分或黑钻", parent=self.window)


def show_query_dialog(parent, account, directory, on_update=None):
    return QueryDialog(parent, account, directory, on_update)
