"""信用分与黑钻查询：独立的 QQ 网页授权、凭据保存和查询。"""
import json
from dataclasses import dataclass
from pathlib import Path
import queue
import re
import threading
import time
import tkinter as tk
from tkinter import ttk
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
    return fields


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


def _credit_login(session):
    qr, qrsig = _start_qr(session, CREDIT_CLIENT_ID, CREDIT_REDIRECT, CREDIT_S_URL)
    yield "qr", qr
    yield "status", "请用手机 QQ 扫码，获取信用分授权"
    deadline = time.monotonic() + 180
    while time.monotonic() < deadline:
        fields = _poll_once(session, CREDIT_CLIENT_ID, CREDIT_S_URL, qrsig)
        code = fields[0]
        if code == "0":
            success_url = fields[2] if len(fields) > 2 else ""
            if success_url:
                try:
                    session.get(success_url, timeout=20)
                except Exception:
                    pass
            cookie = _cookie_blob(session)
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


def _pay_login(session):
    qr, qrsig = _start_qr(session, PAY_CLIENT_ID, PAY_REDIRECT, PAY_S_URL)
    yield "qr", qr
    yield "status", "请用手机 QQ 扫码，获取黑钻授权"
    deadline = time.monotonic() + 180
    while time.monotonic() < deadline:
        fields = _poll_once(session, PAY_CLIENT_ID, PAY_S_URL, qrsig)
        code = fields[0]
        if code == "0":
            success_url = fields[2] if len(fields) > 2 else ""
            code_value = _extract_code(success_url)
            if success_url:
                try:
                    final_url = session.get(success_url, timeout=20).url
                    code_value = code_value or _extract_code(final_url)
                except Exception:
                    pass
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
    headers = {
        "Cookie": cookie,
        "Referer": "https://gamecredit.qq.com/",
        "Accept": "application/json, text/plain, */*",
    }
    with _session() as session:
        return _credit_score(session, headers, uin)


def _credit_score(session, headers, uin):
    for endpoint in ("query_common_credit", "credit_info"):
        try:
            payload = _query_json(
                session,
                f"https://gamecredit.qq.com/api/qq/proxy/{endpoint}",
                {"uin": uin} if uin else {},
                headers,
            )
        except requests.HTTPError as error:
            if error.response is not None and error.response.status_code in (401, 403):
                raise
            continue
        except (requests.RequestException, ValueError):
            continue
        score = _find_value(payload, ("score", "creditScore", "credit_score", "fontScore"))
        if score is not None:
            return {"score": str(score)}
    raise RuntimeError("信用分接口未返回结果")


def query_black_diamond(openid, openkey):
    with _session() as session:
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
        raise RuntimeError("黑钻查询失败")
    services = payload.get("service") or payload.get("services") or []
    first = services[0] if isinstance(services, list) and services else None
    for source in (first, payload):
        if isinstance(source, dict):
            expire = source.get("end_time") or source.get("expire") or source.get("endTime")
            if expire:
                return {"expire": str(expire)}
    return {"expire": "未开通"}


SERVICES = {
    "credit": ("信用分", CREDIT_COOKIE_FILE, CREDIT_RESULT_FILE, "score"),
    "diamond": ("黑钻", PAY_CREDENTIAL_FILE, DIAMOND_RESULT_FILE, "expire"),
}


def _read(path):
    try:
        data = read_json(path)
        return data if isinstance(data, dict) else {}
    except (OSError, ValueError):
        return {}


def _query_saved(directory, kind, uin):
    """只读取该账户对应服务独立保存的授权。未授权时不发起登录。"""
    _, auth_file, _, field = SERVICES[kind]
    auth = _read(directory / auth_file)
    if not uin or (auth.get("uin") and str(auth["uin"]).lstrip("o0") != uin):
        return None
    if kind == "credit":
        if not auth.get("cookie") or not auth.get("uin"):
            return None
        result = query_credit(auth["cookie"], uin)
    else:
        if not auth.get("openid") or not auth.get("openkey"):
            return None
        lifetime = int(auth.get("expires_in") or 0)
        if lifetime and int(auth.get("saved_at") or 0) + lifetime <= time.time():
            return None
        result = query_black_diamond(auth["openid"], auth["openkey"])
    value = result[field]
    if value is None or not str(value).strip():
        raise ValueError("无查询结果")
    return str(value)


def _display(kind, value):
    if kind == "diamond":
        date = re.match(r"\d{4}-\d{2}-\d{2}", str(value))
        if date:
            return date.group()
    return str(value)


@dataclass
class QueryCell:
    directory: Path
    kind: str
    uin: str
    text: str = "查询中"
    pending: bool = False
    due: float = 0


class AccountQueries:
    """两个服务各自串行查询。主线程更新显示和缓存，不占用领奖队列。"""

    def __init__(self):
        self.jobs = {kind: queue.Queue() for kind in SERVICES}
        self.results = queue.Queue()
        self.cells = {}
        for kind in SERVICES:
            threading.Thread(target=self._worker, args=(kind,), daemon=True).start()

    def _worker(self, kind):
        while (cell := self.jobs[kind].get()) is not None:
            if not cell.pending:
                continue
            try:
                value = _query_saved(cell.directory, kind, cell.uin)
                status = "去授权" if value is None else _display(kind, value)
            except requests.HTTPError as error:
                value = None
                status = "去授权" if getattr(error.response, "status_code", None) in (401, 403) else "重试"
            except Exception:
                # 原始异常可能含请求地址和授权信息。
                value, status = None, "重试"
            self.results.put((cell, value, status))

    def values(self, directory, uin):
        owner = str(uin or "").lstrip("o0")
        if not owner:
            self.forget(directory)
            return "—", "—"
        for kind, (_, _, file, field) in SERVICES.items():
            key = directory, kind
            cell = self.cells.get(key)
            if cell and cell.uin == owner:
                continue
            if cell:
                cell.pending = False
            cell = self.cells[key] = QueryCell(directory, kind, owner)
            cached = _read(directory / file)
            if cached.get("uin") == owner and cached.get(field) is not None:
                cell.text = _display(kind, cached[field])
            self.request(cell)
        return tuple(self.cells[directory, kind].text for kind in SERVICES)

    def request(self, cell):
        if cell.pending or self.cells.get((cell.directory, cell.kind)) is not cell:
            return
        cell.pending = True
        if cell.text in ("重试", "去授权"):
            cell.text = "查询中"
        self.jobs[cell.kind].put(cell)

    def poll(self):
        now = time.monotonic()
        changed = False
        for cell in self.cells.values():
            if not cell.pending and now >= cell.due:
                self.request(cell)
                changed = True
        while not self.results.empty():
            cell, value, status = self.results.get_nowait()
            if not cell.pending:
                continue  # 原账户已删除或已切换，不写回迟到的结果。
            cell.pending = False
            cell.text = status
            cell.due = now + (300 if status == "重试" else 1800)
            changed = True
            if value is not None and cell.directory.is_dir():
                _, _, file, field = SERVICES[cell.kind]
                try:
                    write_json(cell.directory / file, {field: value, "uin": cell.uin,
                                                       "updated_at": int(time.time())}, secret=True)
                except OSError:
                    pass  # 缓存写入失败时仍展示本次结果。
        return changed

    def forget(self, directory):
        for kind in SERVICES:
            cell = self.cells.pop((directory, kind), None)
            if cell:
                cell.pending = False

    def close(self):
        for cell in self.cells.values():
            cell.pending = False
        self.cells.clear()
        for jobs in self.jobs.values():
            jobs.put(None)


def authorize(parent, directory, kind, uin, on_saved):
    """仅用户点击需要授权的项目时显示对应二维码，成功后自动刷新该项。"""
    title, file, _, _ = SERVICES[kind]
    window = tk.Toplevel(parent)
    window.title(f"{title}授权 · QQ {uin}")
    window.transient(parent)
    window.grab_set()
    window.bind("<Escape>", lambda _: window.destroy())
    qr = ttk.Label(window)
    qr.pack(padx=20, pady=16)
    status = ttk.Label(window, text="正在获取二维码…")
    status.pack(padx=20, pady=(0, 18))
    events = queue.Queue()
    stopped = threading.Event()
    window.bind("<Destroy>", lambda event: stopped.set() if event.widget == window else None)

    def work():
        try:
            login = _credit_login if kind == "credit" else _pay_login
            with _session() as session:
                for event in login(session):
                    if stopped.is_set():
                        return
                    events.put(event)
        except Exception:
            events.put(("error", "授权未完成，请关闭后重试"))

    def poll():
        while not events.empty():
            event, value = events.get_nowait()
            if event == "qr":
                qr.image = tk.PhotoImage(master=window, data=value)
                qr.configure(image=qr.image)
            elif event == "status":
                status.configure(text=value)
            elif event == "error":
                status.configure(text=value)
                qr.configure(image="")
                return
            elif event == "success":
                if (kind == "credit" or value.get("uin")) and str(value.get("uin", "")).lstrip("o0") != uin:
                    status.configure(text="QQ 与当前账户不一致，请关闭后重试")
                    qr.configure(image="")
                    return
                try:
                    owner = _read(directory / "session.json").get("uin")
                    if str(owner or "").lstrip("o0") != uin:
                        window.destroy()
                        return
                    write_json(directory / file, {**value, "uin": uin}, secret=True)
                except OSError:
                    status.configure(text="保存失败，请检查目录权限")
                    return
                window.destroy()
                on_saved()
                return
        window.after(100, poll)

    threading.Thread(target=work, daemon=True).start()
    window.after(100, poll)
