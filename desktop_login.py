"""桌面登录窗口。WebView 只渲染本地界面，不加载第三方网页或读取浏览器会话。"""
import base64
import hashlib
import json
import queue
import sys
import threading

import requests

from activity_http import ActivityError
from activity_login import check_website, existing_account
from desktop_storage import read_json


PAGE = """<!doctype html><html lang="zh-CN"><head><meta charset="utf-8">
<meta http-equiv="Content-Security-Policy" content="default-src 'none'; img-src data:; style-src 'unsafe-inline'; script-src 'sha256-SCRIPT_HASH' 'unsafe-eval'; base-uri 'none'">
<style>
*{box-sizing:border-box}body{margin:0;padding:26px;text-align:center;color:#1d1d1f;
font:15px/1.5 system-ui,"Microsoft YaHei UI",sans-serif;background:#f5f5f7;user-select:none}
header{display:flex;align-items:center;gap:16px;text-align:left;color:#68717f;font-size:14px}
header span{flex:1;background:#dfe3ea;height:2px}
.active{color:#0066cc;font-weight:650}.ok{color:#18724c}
h1{font-size:22px;margin:19px 0 10px}main{background:white;border-radius:18px;padding:14px;
width:248px;height:248px;display:grid;place-items:center;margin:auto}
img{width:220px;height:220px;image-rendering:pixelated}
p{min-height:48px;margin:12px 0;color:#525c69;overflow-wrap:anywhere}
button{font:inherit;background:#e4e8ee;color:#242f40;border:none;border-radius:8px;
padding:8px 18px;cursor:pointer}button+button{background:#0066cc;color:white;margin-left:10px}
[hidden]{display:none!important}#waiting{font-size:16px;color:#53647a}
</style></head><body>
<header><b id="helper" class="active">1　扫码登录</b><span></span><b id="official">2　官网授权</b></header>
<h1 id="title">正在准备登录</h1>
<main><div id="waiting" role="status">正在加载…</div><img id="qr" alt="QQ 登录二维码" hidden></main>
<p id="message" aria-live="polite"></p>
<button id="cancel">取消登录</button>
<button id="retry" hidden>重试</button>
<script>
const el=id=>document.getElementById(id);
function render(web,title,message,image,retry,websiteOnly){
 const credit=web==='credit';
 el('helper').hidden=websiteOnly;
 el('helper').className=web?'ok':'active';
 el('official').textContent=websiteOnly?'官网授权':'2　官网授权';
 el('helper').textContent=web?'✓ 扫码成功，助手已登录':'1　扫码登录';
 el('official').className=web?'active':'';
 if(credit){
  el('helper').textContent='✓ 助手已登录';el('helper').className='ok';
  el('official').textContent='✓ 官网已验证';el('official').className='ok';
 }
 el('title').textContent=title;el('message').textContent=message;
 el('waiting').textContent=credit?'腾讯游戏信用':retry?'请重试':title;
 el('waiting').hidden=!!image;el('qr').hidden=!image;
 if(image)el('qr').src='data:image/png;base64,'+image;else el('qr').removeAttribute('src');
 el('cancel').textContent=credit?'跳过信用分':web?'暂时跳过':'取消登录';
 el('retry').disabled=false;el('retry').hidden=!retry;
}
el('cancel').onclick=()=>{el('cancel').disabled=true;window.pywebview.api.cancel()};
el('retry').onclick=()=>{el('retry').disabled=true;window.pywebview.api.retry()};
document.addEventListener('keydown',e=>{if(e.key==='Escape')el('cancel').click()});
</script></body></html>"""


# pywebview 的本地按钮桥接依赖动态函数。只允许打包的脚本，不加载网络资源。
_script = PAGE.split("<script>")[1].split("</script>")[0]
PAGE = PAGE.replace("SCRIPT_HASH", base64.b64encode(hashlib.sha256(_script.encode()).digest()).decode())


def assistant_login(directory, show, closed, *, assistant_only=False):
    """助手登录：优先真实 WebView 一次扫码双登，失败回退纯脚本两次扫码。

    True 表示双登完成，None 表示只需继续官网步骤，False 表示脚本扫码后尚未同步官网。
    """
    result = webview_dual_login(directory, show, closed, assistant_only=assistant_only)
    if result is not False:
        return result
    if closed.is_set():
        raise ActivityError("已取消登录。")
    # 回退路径：原有纯 requests 扫码（拿助手票据后再单独授权官网）。
    import qq_login
    import login_new_account
    login_new_account.nc.S.clear()
    login_new_account.nc._AUTH.clear()
    qq_login.S.cookies.clear()  # 重试时不能沿用上一次扫码留下的票据
    path = directory / "qr_login.png"
    sys.argv = ["qq_login.py", "qr"]
    try:
        message = "请用原 QQ 扫码，登录后继续鉴宝" if assistant_only else "请用手机 QQ 扫码确认，随后自动核对官网授权"
        code = qq_login.main(lambda: show("扫码登录", message, path.read_bytes()), cancelled=closed)
    finally:
        path.unlink(missing_ok=True)
    if code or closed.is_set():
        raise ActivityError("助手二维码已失效或取消，请重试。")
    show("正在确认助手登录", "正在读取账户和角色信息")
    sys.argv = ["login_new_account.py"]
    if login_new_account.main():
        raise ActivityError("助手登录未完成，请确认扫码 QQ 与当前账户一致。")
    return False


def _confirm_credit(target, uin, page, show, closed):
    from credit_diamond import CreditLoginError, credit_login, saved_credit_cookie, save_credit_grant

    if saved_credit_cookie(target, uin):
        return "信用分将使用此 QQ 的已有授权查询。"

    message = "请用手机 QQ 再扫一次，完成腾讯游戏信用授权；可点「跳过信用分」。"

    def confirm(current):
        # 二维码由 on_qr 推到本窗口显示，无需把用户切到另一个浏览器窗口。
        show("确认信用分授权", message, credit=True)

    def on_qr(png):
        show("确认信用分授权", message, png, credit=True)

    try:
        show("正在检查信用分授权", "助手和官网已登录，正在检查腾讯游戏信用。", credit=True)
        try:
            nickname = str(read_json(target / "session.json").get("nickname") or "")
        except (OSError, ValueError):
            nickname = ""
        grant = credit_login(page.context, closed, page=page, on_confirm=confirm, on_qr=on_qr,
                              expected_uin=uin, expected_nickname=nickname)
    except CreditLoginError as error:
        return str(error)
    except Exception as error:
        if closed.is_set():
            return "已跳过信用分授权。"
        return f"信用分授权检查中断（{type(error).__name__}），可登录后单独确认。"
    if not grant or closed.is_set():
        return "已跳过信用分授权。"
    try:
        if save_credit_grant(target, grant):
            return "信用分授权已保存。"
        return "信用分授权的 QQ 与当前账户不一致，已保留原授权。"
    except OSError:
        return "信用分授权未能保存，请检查目录权限。"


def webview_dual_login(directory, show, closed, *, assistant_only=False):
    """只有助手尚未登录时才返回 False，允许启动备用扫码。"""
    import time
    from webview_dual import APP_ID, scan, connect_cookie
    from desktop_storage import write_json

    def display_qr(png):
        if assistant_only:
            show("扫码后继续鉴宝", "请用原 QQ 扫码确认，核对角色后继续领帖", png)
        else:
            show("扫码登录 · 一码双登", "请用手机 QQ 扫码并确认，助手与官网一次登录", png)

    show("正在准备扫码", "正在打开登录页面…")
    assistant_saved = False
    state = "待验证"
    try:
        with scan(display_qr, closed) as (access_token, openid, page):
            if not access_token or not openid or closed.is_set():
                return False
            import login_new_account
            login_new_account.nc.S.clear()
            login_new_account.nc._AUTH.clear()
            write_json(directory / "qq_oauth.json", {
                "openid": openid, "access_token": access_token,
                "appid": APP_ID, "ts": int(time.time()),
                "_url": (f"https://imgcache.qq.com/open/connect/widget/mobile/login/proxy.htm"
                         f"#&openid={openid}&access_token={access_token}&appid={APP_ID}"),
            }, secret=True)
            show("正在确认助手登录", "正在读取账户和角色信息")
            sys.argv = ["login_new_account.py"]
            try:
                if login_new_account.main():
                    return False
                assistant_saved = True
                if assistant_only:
                    return True
                show("正在同步官网授权", "助手已登录，正在核对官网授权。可暂时跳过。", website=True)
            finally:
                (directory / "qq_oauth.json").unlink(missing_ok=True)

            if closed.is_set():
                return None
            uin = read_json(directory / "session.json").get("uin", "")
            target = existing_account(directory, uin)
            state = check_website(target, connect_cookie(uin, openid, access_token), cancelled=closed)
            print(f"一码双登官网授权：{state}", flush=True)
            if state == "已验证" and not closed.is_set():
                notice = _confirm_credit(target, uin, page, show, closed)
                print(notice, flush=True)
                try:
                    write_json(target / "credit_login_status.json",
                               {"time": int(time.time()), "message": notice})
                except OSError:
                    pass
    except Exception as error:
        # 信用分页面关闭、浏览器退出都不能触发已经成功的助手重新扫码。
        if not assistant_saved and not closed.is_set():
            # QQ 已授权但助手没有返回可用的登录态，换扫码方式仍会调用同一接口。
            if isinstance(error, ActivityError):
                raise
            fallback = "使用备用助手二维码" if assistant_only else "回退两次扫码"
            print(f"一码双登不可用，{fallback}（{type(error).__name__}）。", flush=True)
    if not assistant_saved:
        return False
    if assistant_only or state == "已验证":
        return True
    if state == "待验证" and not closed.is_set():
        raise ActivityError("助手已登录。官网暂时无法验证，可重试官网授权或暂时跳过。")
    return None


def website_login(directory, show, closed):
    """官网授权单独确认，界面只接收二维码和固定提示。"""
    from activity_web_login import collect_web_cookie
    events = queue.Queue()
    stopped = threading.Event()

    def collect():
        try:
            collect_web_cookie(events, stopped)
        except Exception:
            events.put(("error", None))

    show("正在获取官网二维码", "请使用与助手账户相同的 QQ 确认授权")
    threading.Thread(target=collect, daemon=True).start()
    try:
        while not closed.is_set():
            try:
                kind, value = events.get(timeout=0.15)
            except queue.Empty:
                continue
            if closed.is_set():
                return
            if kind == "qr":
                show("扫码授权官网", "请用同一 QQ 扫码，确认后自动检查", value)
            elif kind == "status" and value.startswith("已扫码"):
                show("请在手机 QQ 确认", "正在等待官网授权")
            elif kind == "success":
                show("正在验证官网授权", "核对账户后将自动返回")
                try:
                    return check_website(directory, value, cancelled=closed)
                except ActivityError as error:
                    raise ActivityError("扫码账号与助手不一致，请使用同一 QQ 重试。") from error
            elif kind == "error":
                raise ActivityError("二维码已失效或连接中断，请重新获取。")
    finally:
        stopped.set()


def scan_login_jump(directory):
    """本次扫码返回的登录跳转地址；临时文件缺失或损坏时视为没有。"""
    try:
        return str(read_json(directory / "qq_oauth.json").get("_url") or "")
    except (OSError, ValueError, AttributeError):
        return ""


def sync_website(directory, success_url, show, closed):
    """一码双登：用助手扫码留下的票据同步官网授权，只读验证通过后才保存。

    先尝试 graph→QQ 互联（上游主路线），失败再尝试 pt4→uin/skey；两者都不成立
    时由调用方回退到官网二维码。directory 是要保存授权的账户目录，
    success_url 是本次扫码返回的登录跳转地址。
    """
    import qq_login
    from dual_login import website_cookie_from_session
    from qq_connect import qq_connect_cookie
    show("正在同步官网授权", "一次扫码同时登录助手和官网，正在核对账户")
    try:
        uin = read_json(directory / "session.json").get("uin", "")
    except (OSError, ValueError, AttributeError):
        uin = ""
    candidates = (
        lambda: qq_connect_cookie(qq_login.S, uin, closed),
        lambda: website_cookie_from_session(qq_login.S, success_url, closed),
    )
    for make_cookie in candidates:
        if closed.is_set():
            return False
        try:
            cookie = make_cookie()
            if not cookie or closed.is_set():
                continue
            state = check_website(directory, cookie, cancelled=closed)
            print(f"一码双登官网授权：{state}", flush=True)
            if state == "已验证":
                return True
        except (ActivityError, requests.RequestException, OSError, ValueError, KeyError, TypeError):
            continue
    print("未能自动同步官网授权，请用同一 QQ 扫码授权官网。", flush=True)
    return False


class LoginFlow:
    def __init__(self, directory, website_only=False, *, assistant_only=False):
        self.directory = directory
        self.web = website_only
        self.assistant_only = assistant_only
        self.closed = threading.Event()
        self.retry = threading.Event()
        self.result = 4

    def run(self, render):
        def show(title, message, image=None, retry=False, *, website=False, credit=False):
            if website or credit:
                # 进入可跳过的步骤前即保留成功结果，关闭窗口也不会丢失新账户。
                self.result = 0
                self.web = True
            if not self.closed.is_set():
                render("credit" if credit else self.web, title, message, image, retry)

        fresh = False
        while not self.closed.is_set():
            self.retry.clear()
            try:
                if not self.web:
                    show("正在获取助手二维码", "请准备好手机 QQ")
                    dual_done = assistant_login(self.directory, show, self.closed, assistant_only=self.assistant_only)
                    self.result = 0
                    self.web = True
                    if self.assistant_only or dual_done is True:
                        return
                    fresh = dual_done is not None
                if self.closed.is_set():
                    return
                show("正在验证官网授权", "正在检查该账户的官网授权")
                path = self.directory / "session.json"
                session = read_json(path) if path.exists() else {}
                if not session.get("uin"):
                    print("未找到助手账户，请先扫码登录助手。", flush=True)
                    self.result = 2
                    return
                target = existing_account(self.directory, session["uin"])
                synced = False
                if fresh:
                    # 刚扫码才尝试自动同步；重试时直接检查已有授权。
                    fresh = False
                    synced = sync_website(target, scan_login_jump(self.directory), show, self.closed)
                if self.closed.is_set():
                    return
                state = "已验证" if synced else check_website(target)
                print(f"官网授权检查：{state}", flush=True)
                if self.closed.is_set():
                    return
                if state in ("未授权", "已失效"):
                    state = website_login(target, show, self.closed)
                if self.closed.is_set():
                    return
                if state == "已验证":
                    self.result = 0
                    print("官网授权已验证。", flush=True)
                    return
                message = ("官网暂时无法验证，请检查网络后重试。" if state == "待验证"
                           else "授权已失效，请使用同一 QQ 重新扫码。")
            except ActivityError as error:
                message = str(error)
            except (Exception, SystemExit) as error:
                print(f"登录检查中断（{type(error).__name__}）。", flush=True)
                message = "暂时无法完成登录，请检查网络后重试。"
            show("官网授权未完成" if self.web else "助手登录未完成", message, retry=True)
            while not self.closed.is_set() and not self.retry.wait(0.15):
                pass


def _account_suffix(directory):
    try:
        uin = str(read_json(directory / "session.json").get("uin", ""))
    except (OSError, ValueError, AttributeError):
        return ""
    return f" · 尾号 {uin[-4:]}" if len(uin) >= 4 and uin.isdecimal() else ""


def _native_login(flow):
    """登录线程只发状态，主线程固定位置显示二维码。"""
    import tkinter as tk
    from tkinter import ttk
    from desktop_theme import apply_theme

    window = tk.Tk()
    window.withdraw()
    apply_theme(window)
    suffix = _account_suffix(flow.directory)
    window.title(f"QQ 登录 · DNF 助手{suffix}")
    window.resizable(False, False)
    title = ttk.Label(window, text="正在准备登录", style="Section.TLabel")
    title.pack(pady=(22, 14))
    preview = tk.Label(window, bg="white", borderwidth=0, highlightthickness=0)
    preview.place(x=62, y=64, width=300, height=300)
    note = ttk.Label(window, wraplength=380, justify="center", style="Muted.TLabel")
    note.place(x=22, y=372, width=380, height=64)
    actions = ttk.Frame(window)
    actions.place(relx=.5, y=449, anchor="n")
    cancel = ttk.Button(actions, text="取消登录", command=flow.closed.set)
    cancel.pack(side="left")

    def restart():
        retry.pack_forget()
        flow.retry.set()

    retry = ttk.Button(actions, text="重试", style="Primary.TButton", command=restart)
    window.protocol("WM_DELETE_WINDOW", flow.closed.set)
    window.bind("<Escape>", lambda _event: flow.closed.set())
    window.geometry("424x510")
    events = queue.Queue()

    def work():
        try:
            flow.run(lambda *state: events.put(state))
        finally:
            events.put(None)

    def update():
        if flow.closed.is_set():
            window.destroy()
            return
        while not events.empty():
            state = events.get_nowait()
            if state is None:
                window.destroy()
                return
            web, heading, message, png, again = state
            title.configure(text=heading + suffix)
            note.configure(text=message)
            cancel.configure(text="跳过信用分" if web == "credit" else "暂时跳过" if web else "取消登录")
            if again:
                retry.pack(side="left", padx=(12, 0))
            else:
                retry.pack_forget()
            if png:
                try:
                    image = tk.PhotoImage(master=window, data=png)
                except tk.TclError:
                    preview.configure(image="", text="二维码显示失败，请关闭后重试")
                    preview.image = None
                    continue
                size = max(1, image.width(), image.height())
                if size <= 140:
                    image = image.zoom(280 // size)
                elif size > 280:
                    image = image.subsample((size + 279) // 280)
                preview.configure(image=image, text="")
                preview.image = image
            else:
                preview.configure(image="", text="请重试" if again else heading)
                preview.image = None
        window.after(80, update)

    window.deiconify()
    window.lift()
    threading.Thread(target=work, daemon=True).start()
    window.after(0, update)
    window.mainloop()
    flow.closed.set()
    return flow.result


def run_login(directory, website_only=False, *, assistant_only=False):
    flow = LoginFlow(directory, website_only, assistant_only=assistant_only)
    if sys.platform == "darwin" or assistant_only:
        return _native_login(flow)
    try:
        import webview
    except ImportError as error:
        raise ActivityError("缺少扫码组件，请重新安装桌面版依赖。") from error
    window = webview.create_window("QQ 登录 · DNF 助手" + _account_suffix(directory), html=PAGE, width=432, height=542,
                                   resizable=False, background_color="#F5F5F7")

    def cancel():
        if not flow.closed.is_set():
            flow.closed.set()
            # 等本地按钮回调返回后再销毁 WebView，避免关闭时卡住。
            threading.Timer(0.2, dismiss).start()

    def dismiss():
        if not window.events.closing.is_set():
            window.destroy()

    def retry():
        flow.retry.set()

    def render(web, title, message, image, retryable):
        encoded = base64.b64encode(image).decode("ascii") if image else ""
        data = json.dumps([web, title, message, encoded, retryable, website_only])
        window.run_js(f"render(...{data})")

    def start():
        for _ in range(150):
            if flow.closed.is_set():
                return
            if window.events.loaded.wait(0.1):
                break
        else:
            print("登录窗口加载失败，请确认 WebView2 运行时已安装。")
            flow.result = 2
            cancel()
            return
        try:
            if sys.platform == "win32" and webview.renderer != "edgechromium":
                print("请安装 Microsoft Edge WebView2 运行时后重新登录。")
                flow.result = 2
                return
            if window.run_js("typeof render") != "function":
                print("扫码界面初始化失败，请更新 WebView2 运行时后再试。")
                flow.result = 2
                return
            flow.run(render)
        finally:
            cancel()

    window.expose(cancel, retry)
    window.events.closing += flow.closed.set
    try:
        webview.start(start, private_mode=True, http_server=False)
    except Exception as error:
        raise ActivityError("无法打开扫码窗口，请检查 WebView2 运行时和桌面依赖。") from error
    finally:
        flow.closed.set()
    return flow.result
