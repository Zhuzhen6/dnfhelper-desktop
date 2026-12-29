"""鉴宝手动点赞指引和每周分享窗口。"""
import re
import sys
import tkinter as tk
from contextlib import suppress
from pathlib import Path
from tkinter import ttk

from activity_catalog import ACTIVITIES, available_activities, beijing_stamp
from activity_jianbao import KEY, LIKE_TASK
from desktop_theme import COLORS, apply_theme

TITLE, _, URL = ACTIVITIES[KEY]
CLOSE_SECONDS = 8
MAC_ASSISTANT = Path("/Applications/腾讯应用宝/com.tencent.macapk.com.tencent.gamehelper.dnf.app")
ASSISTANT_PAGE = "https://sj.qq.com/appdetail/com.tencent.gamehelper.dnf"


def needs_like(result):
    progress = result.get("jianbao_interactions")
    return (result.get("jianbao_day") == beijing_stamp()[:10] and isinstance(progress, dict)
            and progress.get(LIKE_TASK) == 0)


def show_like_steps(parent, session, result, config, resume):
    if KEY not in available_activities() or KEY not in config["enabled"] or not needs_like(result):
        return
    suffix = str(session.get("uin") or "")[-4:]
    if not re.fullmatch("[0-9]{4}", suffix):
        return
    win = tk.Toplevel(parent)
    win.withdraw()
    win.title("鉴宝点赞")
    win.transient(parent)
    win.resizable(False, False)
    frame = ttk.Frame(win, padding=20)
    frame.pack()
    ttk.Label(frame, text=f"鉴宝点赞 · QQ 尾号 {suffix}", style="Section.TLabel").pack(anchor="w")
    ttk.Label(frame, text="在官方 DNF 助手中核对账号，打开「活动中心」→「登仙录·鉴宝」。"
              "若还没点赞，点「去点赞」，给「明渊鉴宝」话题下的一条动态点赞。"
              "看到「领取」后回到这里，领帖时不会再点赞或分享。", wraplength=400, justify="left").pack(
                  anchor="w", pady=(12, 8))
    hint = ttk.Label(frame, text="登录官方助手可能让同号桌面登录失效。领帖时会按需提示扫码。",
                     wraplength=400, style="Muted.TLabel")
    hint.pack(anchor="w")
    controls = ttk.Frame(frame)
    controls.pack(fill="x", pady=(18, 0))
    local = sys.platform == "darwin" and MAC_ASSISTANT.is_dir()

    def launch():
        try:
            if local:
                import subprocess
                subprocess.Popen(["/usr/bin/open", str(MAC_ASSISTANT)])
            else:
                import webbrowser
                if not webbrowser.open(ASSISTANT_PAGE):
                    raise OSError
        except OSError:
            hint.configure(text="无法自动打开，请到腾讯应用宝中打开 DNF 助手。")

    def collect():
        win.destroy()
        resume()

    ttk.Button(controls, text="打开官方助手" if local else "打开应用宝页面", command=launch).pack(side="left")
    label = "已点赞，领帖并抽奖" if config["jianbao_draw"] else "已点赞，领帖"
    ttk.Button(controls, text=label, command=collect, style="Primary.TButton").pack(side="right", padx=(18, 0))
    win.bind("<Escape>", lambda event: win.destroy())
    win.deiconify()
    win.grab_set()
    win.focus_set()
    return win


def activity_qr():
    import segno
    return segno.make_qr(URL, error="m").png_data_uri(scale=4).partition(",")[2]


def show_worker_share(suffix):
    """仅在本周尚未分享时从鉴宝工作进程打开，主窗口始终可以操作。"""
    try:
        root = tk.Tk()
    except tk.TclError:
        return False
    try:
        root.withdraw()
        apply_theme(root)
        panel = JianbaoShare(root)
        if not panel.show(suffix):
            return False
        root.wait_window(panel.window)
        return True
    except tk.TclError:
        return False
    finally:
        with suppress(tk.TclError):
            root.destroy()


class JianbaoShare:
    def __init__(self, parent):
        self.parent = parent
        self.window = self.timer = None

    def _build(self):
        win = self.window = tk.Toplevel(self.parent)
        win.withdraw()
        win.title(f"分享 · {TITLE}")
        win.resizable(False, False)
        if self.parent.winfo_viewable():
            win.transient(self.parent)
        win.protocol("WM_DELETE_WINDOW", self.close)
        win.bind("<Escape>", self.close)
        frame = ttk.Frame(win, padding=20)
        frame.pack(fill="both", expand=True)
        head = ttk.Frame(frame)
        head.pack(fill="x", pady=(0, 14))
        ttk.Label(head, text=TITLE, style="Title.TLabel").pack(side="left")
        self.identity = ttk.Label(head, style="Muted.TLabel")
        self.identity.pack(side="right")
        content = ttk.Frame(frame, padding=12, style="Panel.TFrame")
        content.pack(fill="x")
        win.qr = tk.PhotoImage(master=win, data=activity_qr())
        ttk.Label(content, image=win.qr, style="Surface.TLabel").pack(side="left")
        panel = ttk.Frame(content, padding=(12, 8), style="Surface.TFrame")
        panel.pack(side="left", expand=True, fill="both")
        ttk.Label(panel, text="公开活动链接", style="Section.TLabel").pack(anchor="w")
        self.link = tk.Text(panel, width=36, height=4, wrap="char", borderwidth=0, highlightthickness=0,
                            font="TkTextFont", background=COLORS["surface"], foreground=COLORS["muted"])
        self.link.insert("1.0", URL)
        self.link.configure(state="disabled")
        self.link.pack(fill="x", pady=(10, 14))
        ttk.Button(panel, text="复制链接", command=self.copy, style="Primary.TButton").pack(anchor="w")
        footer = ttk.Frame(frame)
        footer.pack(fill="x", pady=(14, 0))
        self.feedback = ttk.Label(footer, style="Muted.TLabel")
        self.feedback.pack(side="left")
        ttk.Button(footer, text="关闭", command=self.close).pack(side="right")

    def show(self, suffix) -> bool:
        """同一时刻只展示一个分享面板，未能显示时返回 False。"""
        if not re.fullmatch("[0-9]{4}", str(suffix)) or KEY not in available_activities():
            return False
        try:
            if self.parent.grab_current() or self.parent.state() == "iconic":
                return False
            if not self.window or not self.window.winfo_exists():
                self._build()
            self.identity.configure(text=f"QQ 尾号 {suffix}")
            self.feedback.configure(text=f"不会自动发送消息。{CLOSE_SECONDS} 秒后自动收起。")
            win = self.window
            win.deiconify()
            win.lift()
            win.update_idletasks()
            if not win.winfo_ismapped() or not self.link.winfo_viewable() or win.grab_current():
                self.close()
                return False
            if self.timer:
                win.after_cancel(self.timer)
            self.timer = win.after(CLOSE_SECONDS * 1000, self.close)
            return True
        except (tk.TclError, ImportError):
            self.close()
            return False

    def copy(self):
        try:
            self.window.clipboard_clear()
            self.window.clipboard_append(URL)
            self.feedback.configure(text="已复制活动链接，未发送消息。")
        except tk.TclError:
            self.feedback.configure(text="复制失败，请选中上方链接手动复制。")

    def close(self, event=None):
        win, timer = self.window, self.timer
        self.window = self.timer = None
        # 有可能与父窗口退出同时发生。
        with suppress(tk.TclError):
            if win and win.winfo_exists():
                if timer:
                    win.after_cancel(timer)
                win.destroy()
