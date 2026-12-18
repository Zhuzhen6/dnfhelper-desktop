"""信用分与黑钻查询：按当前 QQ 读取信用授权和助手登录，后台只读查询。"""
import json
from dataclasses import dataclass, field
from pathlib import Path
import queue
import re
import secrets
import threading
import time
from urllib.parse import parse_qs, urlencode, urlparse

import requests

from desktop_storage import read_json, write_json
from qq_login import PT_3RD_AID as ASSISTANT_APP_ID

UA = ("Mozilla/5.0 (Linux; Android 11; sdk_gphone_x86_64 Build/RSR1.240422.006; wv) "
      "AppleWebKit/537.36 (KHTML, like Gecko) Version/4.0 Chrome/83.0.4103.106 "
      "Mobile Safari/537.36")

CREDIT_CLIENT_ID = "102053620"
CREDIT_REDIRECT = (
    "https://gamecredit.qq.com/login-ui/index.html?cPageName=middle&type=QQ"
    "&backUrl=reload&appId=102053620"
)
CREDIT_ORIGIN = "https://gamecredit.qq.com"
PAY_CLIENT_ID = "101502376"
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


class CreditLoginError(Exception):
    """仅包含预定义提示，不记录网址、QQ 号或凭据。"""


class GrantRequired(Exception):
    """服务明确要求重新登录。"""


def _owner(value):
    return str(value or "").lstrip("o0")


def _credit_grant(context, state, callback):
    """仅接受本次 QQ 授权回调及腾讯游戏信用自己签发的 Cookie。"""
    url = urlparse(callback)
    params = parse_qs(url.query)
    if (url.scheme != "https" or url.netloc != "gamecredit.qq.com" or url.path != "/login-ui/index.html"
            or params.get("state") != [state] or params.get("appId") != [CREDIT_CLIENT_ID]
            or params.get("type") != ["QQ"] or not params.get("code")):
        return None
    cookies = context.cookies(CREDIT_ORIGIN + "/api/qq/proxy/query_common_credit")
    owners = {_owner(c["value"]) for c in cookies if c["name"] in ("uin", "p_uin") and c["value"]}
    scoped = [c for c in cookies if c["domain"].lstrip(".") == "gamecredit.qq.com"]
    if len(owners) != 1 or not scoped:
        return None
    return {"uin": owners.pop(), "cookie": "; ".join(f"{c['name']}={c['value']}" for c in scoped)}


def credit_login(context, cancelled, *, interactive=False, page=None, on_confirm=None):
    """等待官网回调。若需要用户操作，在同一页面展示腾讯的确认界面。"""
    if cancelled.is_set():
        return None
    state = secrets.token_urlsafe(24)
    url = "https://graph.qq.com/oauth2.0/authorize?" + urlencode({
        "state": state, "client_id": CREDIT_CLIENT_ID, "response_type": "code",
        "scope": "get_user_info", "redirect_uri": CREDIT_REDIRECT,
    })
    owns_page = page is None
    if owns_page:
        page = context.new_page()
    connected = []

    def on_response(response):
        if response.url.split("?", 1)[0] == CREDIT_ORIGIN + "/connect":
            connected.append((response, response.frame.url))

    page.on("response", on_response)
    try:
        page.goto(url, wait_until="domcontentloaded", timeout=15000 if interactive else 8000)
        start = time.monotonic()
        deadline = start + (180 if interactive else 8)
        while not cancelled.is_set() and not page.is_closed():
            if connected:
                response, callback = connected[0]
                if not response.ok:
                    raise CreditLoginError("信用分授权回调失败，请稍后重试。")
                # 官方页会立即刷新，单独向官网确认登录是否完成。
                status = context.request.get(CREDIT_ORIGIN + "/api/credit/login_status",
                                             max_redirects=0, timeout=5000)
                payload = status.json() if status.ok else {}
                if payload.get("err") != 0 or str((payload.get("data") or {}).get("login_type")) != "1":
                    raise CreditLoginError("腾讯游戏信用未确认 QQ 登录，请点击信用分一栏重新授权。")
                grant = _credit_grant(context, state, callback)
                if not grant:
                    raise CreditLoginError("信用分回调或 QQ 身份校验未通过，未保存授权。")
                return None if cancelled.is_set() else grant
            now = time.monotonic()
            if on_confirm and now - start >= 1.5:
                current = urlparse(page.url)
                if current.scheme == "https" and current.hostname in ("graph.qq.com", "xui.ptlogin2.qq.com"):
                    on_confirm(page)
                    on_confirm = None
                    deadline = now + 180
            if now >= deadline:
                if any(urlparse(f.url).hostname == "xui.ptlogin2.qq.com" for f in page.frames):
                    raise CreditLoginError("腾讯游戏信用仍停留在 QQ 登录页，请点击信用分一栏确认授权。")
                raise CreditLoginError("未收到腾讯游戏信用的授权回调，请稍后重试。")
            page.wait_for_timeout(100)
    except Exception:
        if cancelled.is_set() or page.is_closed():
            return None
        raise
    finally:
        # 回调可能正在刷新页面。调用方提供的页面由其随浏览器一起关闭，
        # 避免在 Chromium 切换文档时同步等待最后一个标签页关闭。
        if owns_page and not page.is_closed():
            page.close()
    return None


def saved_credit_cookie(directory, uin):
    auth = _read(directory / CREDIT_COOKIE_FILE)
    if uin and _owner(auth.get("uin")) == _owner(uin):
        return auth.get("cookie") or ""
    return ""


def save_credit_grant(directory, grant):
    owner = _owner(_read(directory / "session.json").get("uin"))
    if not owner or owner != _owner(grant.get("uin")) or not grant.get("cookie"):
        return False
    write_json(directory / CREDIT_COOKIE_FILE, {"uin": owner, "cookie": grant["cookie"]}, secret=True)
    return True


def _credit_login(cancelled):
    from playwright.sync_api import sync_playwright
    with sync_playwright() as playwright:
        try:
            browser = playwright.chromium.launch(channel="chrome", headless=False)
        except Exception:
            browser = playwright.chromium.launch(channel="msedge", headless=False)
        try:
            context = browser.new_context()
            return credit_login(context, cancelled, interactive=True, page=context.new_page())
        finally:
            browser.close()


def _query_json(session, url, params, headers):
    response = session.get(url, params=params, headers=headers, timeout=20, allow_redirects=False)
    if response.is_redirect:
        raise GrantRequired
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
        if str(payload.get("err", 0)) == "-6":
            raise GrantRequired
        if str(payload.get("err", 0)) != "0":
            raise RuntimeError("信用分查询失败")
        score = _find_value(payload, ("score", "creditScore", "credit_score", "fontScore"))
        if score is not None:
            return {"score": str(score)}
    raise RuntimeError("信用分接口未返回结果")


def query_black_diamond(openid, openkey, appid=PAY_CLIENT_ID):
    with _session() as session:
        payload = _query_json(
            session,
            f"https://api.unipay.qq.com/v1/r/{BLACK_DIAMOND_OFFER}/wechat_query",
            {
                "cmd": "7", "pf": "vip_m-50000-html5", "pfkey": "pfkey",
                "expire_month": "0", "openid": openid, "openkey": openkey,
                "session_id": "openid", "session_type": "kp_accesstoken",
                "qq_appid": appid, "format": "jsonp__myservice",
            },
            {"Referer": "https://pay.qq.com/", "User-Agent": UA},
        )
    if str(payload.get("ret")) in ("401", "403"):
        raise GrantRequired
    if str(payload.get("ret")) != "0":
        raise RuntimeError("黑钻查询失败")
    services = payload.get("service", payload.get("services"))
    first = services[0] if isinstance(services, list) and services else None
    for source in (first, payload):
        if isinstance(source, dict):
            expire = source.get("end_time") or source.get("expire") or source.get("endTime")
            if expire:
                return {"expire": str(expire)}
    if services == []:
        return {"expire": "未开通"}
    raise ValueError("黑钻接口未返回到期信息")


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
    """优先使用同一 QQ 的助手互联登录查黑钻，兼容旧版单独授权。"""
    _, auth_file, _, field = SERVICES[kind]
    account = _read(directory / "session.json")
    if not uin or (account and _owner(account.get("uin")) != uin):
        return None
    if kind == "credit":
        cookie = saved_credit_cookie(directory, uin)
        if not cookie:
            return None
        result = query_credit(cookie, uin)
    elif account.get("appOpenid") and account.get("accessToken"):
        # 必须使用签发这对凭据的助手 appid，不能套用充值中心的 appid。
        result = query_black_diamond(account["appOpenid"], account["accessToken"], ASSISTANT_APP_ID)
    else:
        auth = _read(directory / auth_file)
        if auth.get("uin") and _owner(auth["uin"]) != uin:
            return None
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
    cancelled: threading.Event = field(default_factory=threading.Event, repr=False)

    def cancel(self):
        self.pending = False
        self.cancelled.set()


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
            login_action = "去授权" if kind == "credit" else "重新登录"
            try:
                value = _query_saved(cell.directory, kind, cell.uin)
                status = login_action if value is None else _display(kind, value)
            except GrantRequired:
                value, status = None, login_action
            except requests.HTTPError as error:
                value = None
                status = login_action if getattr(error.response, "status_code", None) in (401, 403) else "重试"
            except Exception:
                # 原始异常可能含请求地址和授权信息。
                value, status = None, "重试"
            self.results.put((cell, value, status))

    def values(self, directory, uin):
        owner = _owner(uin)
        if not owner:
            self.forget(directory)
            return "—", "—"
        for kind, (_, _, file, field) in SERVICES.items():
            key = directory, kind
            cell = self.cells.get(key)
            if cell and cell.uin == owner:
                continue
            if cell:
                cell.cancel()
            cell = self.cells[key] = QueryCell(directory, kind, owner)
            cached = _read(directory / file)
            if cached.get("uin") == owner and cached.get(field) is not None:
                cell.text = _display(kind, cached[field])
            self.request(cell, keep_cached=True)
        return tuple(self.cells[directory, kind].text for kind in SERVICES)

    def request(self, cell, *, keep_cached=False):
        if cell.pending or self.cells.get((cell.directory, cell.kind)) is not cell:
            return
        cell.pending = True
        if not keep_cached:
            cell.text = "查询中"
        self.jobs[cell.kind].put(cell)

    def poll(self):
        """只接收后台结果，不根据时间发起查询。"""
        changed = False
        while not self.results.empty():
            cell, value, status = self.results.get_nowait()
            if not cell.pending:
                continue  # 原账户已删除或已切换，不写回迟到的结果。
            cell.pending = False
            cell.text = status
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
                cell.cancel()

    def close(self):
        for cell in self.cells.values():
            cell.cancel()
        self.cells.clear()
        for jobs in self.jobs.values():
            jobs.put(None)


def authorize_credit(parent, cell, on_done):
    """只在用户点信用分授权时打开腾讯确认页，窗口关闭后允许重试。"""
    result = queue.Queue()

    def work():
        try:
            grant = _credit_login(cell.cancelled)
            result.put((grant, "" if grant else "信用分授权未完成，可点击该列重试。"))
        except CreditLoginError as error:
            result.put((None, str(error)))
        except Exception:
            result.put((None, "信用分授权中断，请检查网络和 Chrome 或 Edge 后重试。"))

    def poll():
        if cell.cancelled.is_set():
            return
        if result.empty():
            parent.after(150, poll)
            return
        grant, message = result.get_nowait()
        if grant:
            try:
                if _owner(grant.get("uin")) != cell.uin or not save_credit_grant(cell.directory, grant):
                    message = "信用分授权的 QQ 与当前账户不一致，请用同一 QQ 重试。"
            except OSError:
                message = "信用分授权保存失败，请检查目录权限。"
        on_done(message)

    threading.Thread(target=work, daemon=True).start()
    parent.after(150, poll)
