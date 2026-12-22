"""启动时静默检查一次。手动检查复用进行中的请求，界面只在主线程刷新。"""
import os
from pathlib import Path
import queue
import shutil
import subprocess
import sys
import tempfile
import threading
import tkinter as tk
from tkinter import messagebox, ttk
from tkinter.scrolledtext import ScrolledText
import webbrowser

from desktop_theme import style_log
from desktop_update import PROXY_LABEL, VERSION, RELEASES_URL, download_release, latest_release, version_tuple


def _background(events, kind, callback):
    def work():
        try:
            events.put((kind, callback()))
        except Exception as error:
            message = str(error) if isinstance(error, ValueError) else "操作失败，请检查网络和文件权限后重试。"
            events.put(("error", message))
    threading.Thread(target=work, daemon=True).start()


def _newer(release):
    return version_tuple(release["tag_name"]) > version_tuple(VERSION)


def check_on_startup(app):
    if app.closing or hasattr(app, "startup_check"):
        return
    events = app.startup_check = queue.Queue()

    def poll():
        # 手动检查已接管时，结果只交给用户打开的窗口。
        if app.closing or app.startup_check is not events:
            return
        try:
            kind, value = events.get_nowait()
        except queue.Empty:
            app.root.after(150, poll)
            return
        app.startup_check = None
        if kind == "release" and _newer(value):
            show_update_dialog(app, value)

    _background(events, "release", latest_release)
    app.root.after(150, poll)


def _launch_installer(downloaded):
    helper = downloaded.parent / "DNFHelperUpdater.exe"
    shutil.copyfile(sys.executable, helper)
    environment = {**os.environ, "PYINSTALLER_RESET_ENVIRONMENT": "1"}
    subprocess.Popen([str(helper), "--apply-update", str(os.getpid()), sys.executable, str(downloaded)],
                     creationflags=subprocess.CREATE_NO_WINDOW, env=environment)


def show_update_dialog(app, release=None):
    if app.closing:
        return
    if getattr(app, "update_window", None) and app.update_window.winfo_exists():
        app.update_window.deiconify()
        app.update_window.lift()
        return
    window = app.update_window = tk.Toplevel(app.root)
    window.title("软件更新")
    window.geometry("620x490")
    window.minsize(530, 340)
    window.transient(app.root)
    panel = ttk.Frame(window, padding=20)
    panel.pack(fill="both", expand=True)
    heading = ttk.Label(panel, text="检查更新", style="Title.TLabel")
    heading.pack(anchor="w")
    status = tk.StringVar(window, value=f"当前版本 v{VERSION}，正在检查…")
    ttk.Label(panel, textvariable=status, wraplength=480).pack(anchor="w", pady=12)
    notes = ScrolledText(panel, height=12, wrap="word", state="disabled")
    style_log(notes)
    notes.pack(fill="both", expand=True)
    actions = ttk.Frame(panel)
    actions.pack(fill="x", pady=(12, 0))
    ttk.Button(actions, text="查看发布页", command=lambda: webbrowser.open(RELEASES_URL)).pack(side="left")
    packaged = os.name == "nt" and getattr(sys, "frozen", False)
    checking = getattr(app, "startup_check", None)
    app.startup_check = None
    events = checking or queue.Queue()
    cancelled = threading.Event()
    skip_proxy = threading.Event()
    installing = False
    directory = None

    def display(value):
        nonlocal release
        release = value
        newer = _newer(value)
        heading.configure(text=f"发现新版本 {value['tag_name']}" if newer else "已是最新版本")
        status.set(f"当前版本 v{VERSION}")
        notes.configure(state="normal")
        notes.insert("1.0", str(value.get("body") or "此版本没有更新说明。")[:20000])
        notes.configure(state="disabled")
        if newer:
            button.configure(state="normal")
            dismiss.configure(text="稍后再说")

    def close(event=None):
        if installing:
            return
        cancelled.set()
        if app.updating:
            app.updating = False
            if directory:
                shutil.rmtree(directory, ignore_errors=True)
        app.update_window = None
        window.destroy()

    def download():
        nonlocal directory
        directory = Path(tempfile.mkdtemp(prefix="dnfhelper-update-"))
        try:
            return download_release(release, directory, cancelled=cancelled, skip_proxy=skip_proxy,
                                    report=lambda label, percent: events.put(("progress", (label, percent))))
        finally:
            if cancelled.is_set():
                shutil.rmtree(directory, ignore_errors=True)

    def switch_to_direct():
        skip_proxy.set()
        button.configure(state="disabled")
        status.set("正在切换直连，将重新下载…")

    def install():
        if app.updating or not release or not _newer(release):
            return
        if not packaged:
            webbrowser.open(f"{RELEASES_URL}/tag/{release['tag_name']}")
            return
        if app.current or app.process or app.queue:
            messagebox.showinfo("任务进行中", "请等待任务结束或停止任务后更新。", parent=window)
            return
        if not messagebox.askyesno("安装更新", "下载并校验后将关闭程序、替换 exe 并重新启动。账户和配置会保留。现在更新？", parent=window):
            return
        if app.closing or cancelled.is_set():
            return
        if app.current or app.process or app.queue:
            status.set("请等待任务结束后再更新。")
            return
        app.updating = True
        skip_proxy.clear()
        button.configure(state="disabled")
        dismiss.configure(text="取消下载")
        status.set("正在获取更新文件的校验信息…")
        _background(events, "download", download)
        app.root.after(100, poll)

    button = ttk.Button(actions, text="下载并更新" if packaged else "打开下载页",
                        style="Primary.TButton", command=install, state="disabled")
    button.pack(side="right")
    dismiss = ttk.Button(actions, text="关闭", command=close)
    dismiss.pack(side="right", padx=8)
    window.protocol("WM_DELETE_WINDOW", close)
    window.bind("<Escape>", close)
    dismiss.focus_set()

    def poll():
        nonlocal installing
        if app.closing or cancelled.is_set():
            return
        try:
            while True:
                kind, value = events.get_nowait()
                if kind != "progress":
                    break
                label, percent = value
                if label == PROXY_LABEL and skip_proxy.is_set():
                    continue
                if percent == 0:
                    if label == PROXY_LABEL:
                        button.configure(text="切换直连", command=switch_to_direct, state="normal")
                    else:
                        button.configure(text="下载中", state="disabled")
                status.set(f"{label}  {percent}%" if percent < 100 else "正在校验更新文件…")
        except queue.Empty:
            app.root.after(100, poll)
            return
        if kind == "release":
            display(value)
        elif kind == "download":
            installing = True
            button.configure(text="安装中", state="disabled")
            dismiss.configure(state="disabled")
            status.set("校验完成，正在启动更新程序…")
            _background(events, "installer", lambda: _launch_installer(value))
            app.root.after(100, poll)
        elif kind == "installer":
            app.worker_launcher.shutdown(wait=False)
            app.root.destroy()
        else:
            installing = app.updating = False
            if directory:
                shutil.rmtree(directory, ignore_errors=True)
            status.set(value)
            dismiss.configure(text="关闭", state="normal")
            if release:
                button.configure(text="下载并更新", command=install, state="normal")
            else:
                heading.configure(text="检查更新失败")
                button.configure(text="重新检查", state="normal", command=retry)

    def retry():
        button.configure(state="disabled")
        status.set("正在检查…")
        heading.configure(text="检查更新")
        button.configure(text="下载并更新" if packaged else "打开下载页", command=install)
        _background(events, "release", latest_release)
        app.root.after(100, poll)

    if release:
        display(release)
    else:
        if checking is None:
            _background(events, "release", latest_release)
        app.root.after(100, poll)
