"""桌面登录窗口。WebView 只渲染本地界面，不加载第三方网页或读取浏览器会话。"""
import base64
import hashlib
import json
import queue
import sys
import threading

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
<header><b id="helper" class="active">1　助手登录</b><span></span><b id="official">2　官网授权</b></header>
<h1 id="title">正在准备登录</h1>
<main><div id="waiting" role="status">正在加载…</div><img id="qr" alt="QQ 登录二维码" hidden></main>
<p id="message" aria-live="polite"></p>
<button id="cancel">取消登录</button>
<button id="retry" hidden>重试</button>
<script>
const el=id=>document.getElementById(id);
function render(web,title,message,image,retry,websiteOnly){
 el('helper').hidden=websiteOnly;
 el('helper').className=web?'ok':'active';
 el('official').textContent=websiteOnly?'官网授权':'2　官网授权';
 el('helper').textContent=web?'✓ 助手已登录':'1　助手登录';
 el('official').className=web?'active':'';
 el('title').textContent=title;el('message').textContent=message;
 el('waiting').textContent=retry?'请重试':title;
 el('waiting').hidden=!!image;el('qr').hidden=!image;
 if(image)el('qr').src='data:image/png;base64,'+image;else el('qr').removeAttribute('src');
 el('cancel').textContent=web?'暂时跳过':'取消登录';
 el('retry').disabled=false;el('retry').hidden=!retry;
}
el('cancel').onclick=()=>{el('cancel').disabled=true;window.pywebview.api.cancel()};
el('retry').onclick=()=>{el('retry').disabled=true;window.pywebview.api.retry()};
document.addEventListener('keydown',e=>{if(e.key==='Escape')el('cancel').click()});
</script></body></html>"""


# pywebview 的本地按钮桥接依赖动态函数。只允许打包的脚本，不加载网络资源。
_script = PAGE.split("<script>")[1].split("</script>")[0]
PAGE = PAGE.replace("SCRIPT_HASH", base64.b64encode(hashlib.sha256(_script.encode()).digest()).decode())


def assistant_login(directory, show, closed):
    import qq_login
    import login_new_account
    login_new_account.nc.S.clear()
    login_new_account.nc._AUTH.clear()
    path = directory / "qr_login.png"
    sys.argv = ["qq_login.py", "qr"]
    try:
        code = qq_login.main(lambda: show("扫码登录助手", "请用手机 QQ 扫码并确认", path.read_bytes()), cancelled=closed)
    finally:
        path.unlink(missing_ok=True)
    if code or closed.is_set():
        raise ActivityError("助手二维码已失效或取消，请重试。")
    show("正在确认助手登录", "正在读取账户和角色信息")
    sys.argv = ["login_new_account.py"]
    if login_new_account.main():
        raise ActivityError("助手登录未完成，请确认扫码 QQ 与当前账户一致。")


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


class LoginFlow:
    def __init__(self, directory, website_only=False):
        self.directory = directory
        self.web = website_only
        self.closed = threading.Event()
        self.retry = threading.Event()
        self.result = 4

    def run(self, render):
        def show(title, message, image=None, retry=False):
            if not self.closed.is_set():
                render(self.web, title, message, image, retry)

        while not self.closed.is_set():
            self.retry.clear()
            try:
                if not self.web:
                    show("正在获取助手二维码", "请准备好手机 QQ")
                    assistant_login(self.directory, show, self.closed)
                    self.result = 0
                    self.web = True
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
                state = check_website(target)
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


def run_login(directory, website_only=False):
    try:
        import webview
    except ImportError as error:
        raise ActivityError("缺少扫码组件，请重新安装桌面版依赖。") from error
    flow = LoginFlow(directory, website_only)
    window = webview.create_window("QQ 登录 · DNF 助手", html=PAGE, width=432, height=542,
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
