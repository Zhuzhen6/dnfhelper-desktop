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
# 查询信用分不需要的临时/敏感凭证，保存时剔除。
COOKIE_IGNORED = {"qrsig", "pt_login_sig", "pt_serverip", "pt_clientip", "uikey",
                  "pt_guid_sig", "pt_local_token", "ptui_loginuin",
                  "skey", "p_skey", "supertoken", "superkey", "pt4_token"}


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


def _qlogin_uin(cookies):
    """真实扫码后 gamecredit 不一定写 uin/p_uin，常见只有 qlogin_uid。

    qlogin_uid 在部分账号上是加密串，不能靠提取数字猜测 QQ 号；只有
    "o0+数字" 或纯数字形态才当作 QQ 号，否则返回空交给调用方兜底。
    """
    for cookie in cookies:
        if cookie.get("name") not in ("qlogin_uid", "ptui_loginuin"):
            continue
        raw = str(cookie.get("value") or "").strip()
        match = re.fullmatch(r"[oO]?(\d{5,12})", raw)
        if not match:
            continue
        digits = match.group(1).lstrip("0")
        if digits:
            return digits
    return ""


def _nickname_forms(value):
    """昵称可能被 URL 编码或 \\uXXXX 转义，统一解码后再比较。"""
    from urllib.parse import unquote
    raw = str(value or "").strip()
    forms = {raw}
    for encoding in ("utf-8", "gbk"):
        try:
            forms.add(unquote(raw, encoding=encoding))
        except Exception:
            pass
    if "\\u" in raw:
        try:
            forms.add(json.loads(f'"{raw}"'))
        except ValueError:
            pass
    normalized = {re.sub(r"\s+", "", form).casefold() for form in forms}
    return {form for form in normalized if form}


def _same_nickname(first, second):
    return bool(_nickname_forms(first) & _nickname_forms(second))


def _head_uin(head_url):
    """登录状态里的 avatar 地址通常带 dst_uin，可作为 QQ 身份的权威来源。"""
    values = parse_qs(urlparse(str(head_url or "")).query)
    for key in ("dst_uin", "uin"):
        for value in values.get(key, []):
            digits = _owner(value)
            if digits.isdigit():
                return digits
    return ""


def _credit_cookie_blob(cookies):
    """collect gamecredit 自家 Cookie 与 .qq.com 的通用 Cookie，剔除临时/敏感项。"""
    items = []
    for cookie in cookies:
        domain = (cookie.get("domain") or "").lstrip(".").lower()
        name = cookie.get("name") or ""
        value = cookie.get("value")
        if not name or not value:
            continue
        if domain.endswith("gamecredit.qq.com"):
            items.append(f"{name}={value}")
        elif domain.endswith("qq.com") and name not in COOKIE_IGNORED:
            items.append(f"{name}={value}")
    return "; ".join(dict.fromkeys(items))


def _credit_grant(context, state, callback, expected_uin=""):
    """仅接受本次 QQ 授权回调及腾讯游戏信用自己签发的 Cookie。"""
    url = urlparse(callback)
    params = parse_qs(url.query)
    if url.fragment:
        for key, value in parse_qs(url.fragment).items():
            params.setdefault(key, value)
    if (url.scheme != "https" or url.netloc != "gamecredit.qq.com" or url.path != "/login-ui/index.html"
            or params.get("state") != [state] or params.get("appId") != [CREDIT_CLIENT_ID]
            or params.get("type") != ["QQ"] or not params.get("code")):
        return None
    cookies = context.cookies(CREDIT_ORIGIN + "/api/qq/proxy/query_common_credit")
    if not any((c.get("domain") or "").lstrip(".") == "gamecredit.qq.com" for c in cookies):
        return None
    owners = {_owner(c["value"]) for c in cookies
              if c.get("name") in ("uin", "p_uin") and c.get("value")}
    if len(owners) > 1:
        return None
    expected = _owner(expected_uin)
    if owners:
        uin = owners.pop()
        if expected and expected != uin:
            return None
    else:
        # 没有 uin/p_uin 时，用 qlogin_uid 或调用方期望的账户兜底。
        uin = _qlogin_uin(cookies) or expected
        if not uin or (expected and expected != uin):
            return None
    blob = _credit_cookie_blob(cookies)
    if not blob:
        return None
    return {"uin": uin, "cookie": blob}


def credit_login(context, cancelled, *, interactive=False, page=None, on_confirm=None, on_qr=None,
                 expected_uin="", expected_nickname=""):
    """等待官网回调。若需要用户操作，可把二维码交给上层显示在登录窗口里。"""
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
    qr_seen = ""
    qr_pushed = []
    last_qr_check = 0.0
    nav_urls = []

    def on_response(response):
        if response.url.split("?", 1)[0] == CREDIT_ORIGIN + "/connect":
            connected.append((response, response.frame.url))

    def on_navigated(frame):
        # 回调页可能在 /connect 响应到达前就刷新，提前记下带 code/state 的地址。
        current = getattr(frame, "url", "") or ""
        if "gamecredit.qq.com" in current and "code=" in current:
            nav_urls.append(current)

    page.on("response", on_response)
    page.on("framenavigated", on_navigated)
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
                data = payload.get("data") if isinstance(payload.get("data"), dict) else {}
                # 头像地址里的 dst_uin 是 QQ 身份的权威来源；头像/昵称都可能被编码或改名，
                # 昵称只作为提示，不再据此拒绝同一账户的扫码。
                head_uin = _head_uin(data.get("head_url"))
                if expected_uin and head_uin and _owner(expected_uin) != head_uin:
                    print("信用分授权：头像 uin 与当前账户不一致", flush=True)
                    raise CreditLoginError("扫码登录的 QQ 与当前账户不一致，请用当前账户的 QQ 扫码。")
                actual_nickname = str(data.get("nickname") or "").strip()
                if (expected_nickname and actual_nickname
                        and not _same_nickname(actual_nickname, expected_nickname)):
                    print(
                        "信用分授权：昵称与账户名不同，继续按 QQ 号校验"
                        f"（头像 uin {'已确认' if head_uin else '缺失'}）",
                        flush=True)
                candidates = []
                for candidate in list(reversed(nav_urls)) + [callback]:
                    if candidate and candidate not in candidates:
                        candidates.append(candidate)
                grant = None
                for candidate in candidates:
                    grant = _credit_grant(context, state, candidate, expected_uin=expected_uin)
                    if grant:
                        break
                if not grant:
                    # 脱敏诊断：只打印结构和名字，不打印任何票据值。
                    cookies = context.cookies(CREDIT_ORIGIN + "/api/qq/proxy/query_common_credit")
                    data_keys = sorted(payload.get("data").keys()) if isinstance(payload.get("data"), dict) else []
                    print(
                        "信用分授权校验失败："
                        f"候选回调 {len(candidates)} 个，"
                        f"参数键 {[sorted(parse_qs(urlparse(u).query).keys()) for u in candidates]}，"
                        f"cookie {sorted((c['name'], c['domain']) for c in cookies)}，"
                        f"qlogin_uid 形态 {[(len(str(c.get('value') or '')), str(c.get('value') or '').isdigit()) for c in cookies if c.get('name') == 'qlogin_uid']}，"
                        f"登录状态键 {data_keys}",
                        flush=True)
                    raise CreditLoginError("信用分回调或 QQ 身份校验未通过，未保存授权。")
                return None if cancelled.is_set() else grant
            now = time.monotonic()
            # 把 ptlogin iframe 的二维码交给上层显示在登录窗口里，避免用户
            # 切到另一个浏览器窗口扫码。二维码会定时刷新，这里跟随刷新。
            # 探测超时都压到很短：扫码确认后要立刻跳出循环，不能让拉二维码阻塞。
            if on_qr and now - last_qr_check >= 0.8:
                last_qr_check = now
                try:
                    for frame in page.frames:
                        if "ptlogin2.qq.com" not in (frame.url or ""):
                            continue
                        src = None
                        for selector in ("img[src*=ptqrshow]", "img#qrlogin_img"):
                            try:
                                src = frame.locator(selector).first.get_attribute("src", timeout=250)
                            except Exception:
                                continue
                            if src:
                                break
                        if not src or src == qr_seen:
                            continue
                        qr_seen = src
                        full = src if str(src).startswith("http") else "https:" + str(src)
                        body = context.request.get(full, timeout=1500).body()
                        if body.startswith(b"\x89PNG"):
                            on_qr(body)
                            if not qr_pushed:
                                qr_pushed.append(True)
                except Exception:
                    pass  # 二维码拉取失败不影响回调监听，下一轮继续尝试。
            if on_confirm and now - start >= 1.5:
                current = urlparse(page.url)
                if current.scheme == "https" and current.hostname in ("graph.qq.com", "xui.ptlogin2.qq.com"):
                    # 二维码已推到本窗口时不再用纯文本刷新覆盖它。
                    if not qr_pushed:
                        on_confirm(page)
                    on_confirm = None
                    deadline = now + 180
            if now >= deadline:
                if any(urlparse(f.url).hostname == "xui.ptlogin2.qq.com" for f in page.frames):
                    raise CreditLoginError("腾讯游戏信用仍停留在 QQ 登录页，可点击信用分一栏重试或跳过。")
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


def _credit_login(cancelled, on_qr=None, expected_uin="", expected_nickname=""):
    from playwright.sync_api import sync_playwright
    with sync_playwright() as playwright:
        try:
            browser = playwright.chromium.launch(channel="chrome", headless=True)
        except Exception:
            browser = playwright.chromium.launch(channel="msedge", headless=True)
        try:
            context = browser.new_context()
            return credit_login(context, cancelled, interactive=True, page=context.new_page(),
                                on_qr=on_qr, expected_uin=expected_uin, expected_nickname=expected_nickname)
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
    """点信用分授权时，把二维码显示在本程序窗口里，不切到浏览器扫码。"""
    import base64
    import tkinter as tk

    result = queue.Queue()
    qr_images = queue.Queue()
    cancelled = threading.Event()
    state = {"win": None, "label": None, "photo": None}

    def close_qr():
        win = state.get("win")
        state["win"] = None
        if win is not None:
            try:
                win.destroy()
            except Exception:
                pass

    def show_qr(png):
        win = state.get("win")
        if win is None or not win.winfo_exists():
            win = state["win"] = tk.Toplevel(parent)
            win.title("信用分授权")
            win.resizable(False, False)
            tk.Label(win, text="请用手机 QQ 扫码，完成腾讯游戏信用授权").pack(padx=18, pady=(16, 8))
            state["label"] = tk.Label(win)
            state["label"].pack(padx=18, pady=8)
            tk.Button(win, text="跳过", command=lambda: cancelled.set()).pack(pady=(0, 16))
            win.protocol("WM_DELETE_WINDOW", lambda: cancelled.set())
            win.bind("<Escape>", lambda event: cancelled.set())
            win.grab_set()
        try:
            photo = tk.PhotoImage(data=base64.b64encode(png).decode())
            state["label"].configure(image=photo)
            state["photo"] = photo  # 保持引用，防止被 GC 回收。
            win.lift()
        except Exception:
            pass  # 二维码渲染失败时浏览器窗口仍可完成授权。

    def work():
        try:
            nickname = str(_read(cell.directory / "session.json").get("nickname") or "")
            print("信用分授权：开始等待扫码", flush=True)
            grant = _credit_login(cancelled, on_qr=lambda png: qr_images.put(png),
                                  expected_uin=cell.uin, expected_nickname=nickname)
            print("信用分授权：已取得授权" if grant else "信用分授权：未取得授权", flush=True)
            result.put((grant, "" if grant else "信用分授权未完成，可点击“补齐授权”重试。"))
        except CreditLoginError as error:
            result.put((None, str(error)))
        except Exception:
            result.put((None, "信用分授权中断，请检查网络和 Chrome 或 Edge 后重试。"))

    def poll():
        if cancelled.is_set():
            close_qr()
            on_done("已跳过信用分授权。")
            return
        while not qr_images.empty():
            png = qr_images.get_nowait()
            if not state.get("qr_logged"):
                state["qr_logged"] = True
                print("信用分授权：二维码已显示在窗口", flush=True)
            show_qr(png)
        if result.empty():
            parent.after(150, poll)
            return
        grant, message = result.get_nowait()
        print(f"信用分授权结束：{message or '授权成功'}", flush=True)
        close_qr()
        if grant:
            try:
                if _owner(grant.get("uin")) != cell.uin or not save_credit_grant(cell.directory, grant):
                    message = "信用分授权的 QQ 与当前账户不一致，请用同一 QQ 重试。"
            except OSError:
                message = "信用分授权保存失败，请检查目录权限。"
        on_done(message)

    threading.Thread(target=work, daemon=True).start()
    parent.after(150, poll)
    return cancelled
