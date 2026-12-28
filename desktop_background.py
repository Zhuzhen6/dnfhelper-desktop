"""Windows 登录启动和系统托盘。只在用户保存设置时更改启动项。"""
import os
from contextlib import suppress
from pathlib import Path
import subprocess
import sys
import tkinter as tk
from tkinter import messagebox, ttk

from desktop_storage import read_json, write_json


WINDOWS = os.name == "nt"
RUN_KEY = r"Software\Microsoft\Windows\CurrentVersion\Run"
APP_NAME = "DNFHelperDesktop"
TRAY_CLASS = "DNFHelperDesktop.Tray"
RESTORE_MESSAGE = 0x8001
TRAY_MESSAGE = 0x8002


def _command():
    args = [sys.executable]
    if not getattr(sys, "frozen", False):
        windowed = Path(sys.executable).with_name("pythonw.exe")
        if windowed.is_file():
            args[0] = str(windowed)
        args.append(str(Path(__file__).resolve().with_name("desktop.py")))
    return subprocess.list2cmdline([*args, "--background"])


def _startup_entry():
    import winreg
    try:
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, RUN_KEY) as key:
            return winreg.QueryValueEx(key, APP_NAME)[0]
    except FileNotFoundError:
        return None


def _set_startup(command):
    import winreg
    with winreg.CreateKeyEx(winreg.HKEY_CURRENT_USER, RUN_KEY, 0, winreg.KEY_SET_VALUE) as key:
        if command:
            winreg.SetValueEx(key, APP_NAME, 0, winreg.REG_SZ, command)
        else:
            try:
                winreg.DeleteValue(key, APP_NAME)
            except FileNotFoundError:
                pass


def restore_existing():
    """第二次双击时，将已在托盘的窗口交还给原进程显示。"""
    if WINDOWS:
        try:
            import win32gui
            hwnd = win32gui.FindWindow(TRAY_CLASS, APP_NAME)
            if hwnd:
                win32gui.PostMessage(hwnd, RESTORE_MESSAGE, 0, 0)
                return True
        except Exception:
            pass
    return False


class _Tray:
    """与 Tk 共用主线程的 Windows 消息循环，回调只安排主窗口事件。"""

    def __init__(self, show, quit_app):
        import win32api
        import win32con
        import win32gui
        self.gui, self.con = win32gui, win32con
        self.show, self.quit = show, quit_app
        self.hwnd = self.icon = self.atom = None
        self.instance = win32api.GetModuleHandle(None)
        self.restart = win32gui.RegisterWindowMessage("TaskbarCreated")
        window = win32gui.WNDCLASS()
        window.hInstance = self.instance
        window.lpszClassName = TRAY_CLASS
        window.lpfnWndProc = self._message
        try:
            self.atom = win32gui.RegisterClass(window)
            self.hwnd = win32gui.CreateWindow(self.atom, APP_NAME, win32con.WS_POPUP,
                                              0, 0, 0, 0, 0, 0, self.instance, None)
            icon = win32gui.LoadIcon(0, win32con.IDI_APPLICATION)
            if getattr(sys, "frozen", False):
                large, small = win32gui.ExtractIconEx(sys.executable, 0, 1)
                for handle in large:
                    win32gui.DestroyIcon(handle)
                if small:
                    self.icon = icon = small[0]
            flags = win32gui.NIF_ICON | win32gui.NIF_MESSAGE | win32gui.NIF_TIP
            self.info = (self.hwnd, 1, flags, TRAY_MESSAGE, icon, "DNF 助手 · 点击打开，右键退出")
            win32gui.Shell_NotifyIcon(win32gui.NIM_ADD, self.info)
        except Exception:
            self.close()
            raise

    def _message(self, hwnd, message, wparam, lparam):
        gui, con = self.gui, self.con
        if message == RESTORE_MESSAGE:
            self.show()
        elif message == con.WM_COMMAND:
            if wparam == 1:
                self.show()
            elif wparam == 2:
                self.quit()
        elif message == self.restart:
            # Explorer 重启会移除所有托盘图标。恢复失败时立即显示主窗口。
            try:
                gui.Shell_NotifyIcon(gui.NIM_ADD, self.info)
            except Exception:
                self.show()
        elif message == TRAY_MESSAGE:
            if lparam == con.WM_LBUTTONUP:
                self.show()
            elif lparam == con.WM_RBUTTONUP:
                menu = gui.CreatePopupMenu()
                try:
                    gui.AppendMenu(menu, con.MF_STRING, 1, "打开 DNF 助手")
                    gui.AppendMenu(menu, con.MF_STRING, 2, "退出")
                    x, y = gui.GetCursorPos()
                    gui.SetForegroundWindow(hwnd)
                    gui.TrackPopupMenu(menu, con.TPM_RIGHTBUTTON, x, y, 0, hwnd, None)
                    gui.PostMessage(hwnd, con.WM_NULL, 0, 0)
                except Exception:
                    self.show()
                finally:
                    gui.DestroyMenu(menu)
        else:
            return gui.DefWindowProc(hwnd, message, wparam, lparam)
        return 0

    def close(self):
        gui = self.gui
        if self.hwnd:
            with suppress(Exception):
                gui.Shell_NotifyIcon(gui.NIM_DELETE, (self.hwnd, 1))
            with suppress(Exception):
                gui.DestroyWindow(self.hwnd)
        if self.icon:
            with suppress(Exception):
                gui.DestroyIcon(self.icon)
        if self.atom:
            with suppress(Exception):
                gui.UnregisterClass(self.atom, self.instance)
        self.hwnd = self.icon = self.atom = None


class Background:
    def __init__(self, root, directory, quit_app, log):
        self.root, self.quit_app, self.log = root, quit_app, log
        self.path = Path(directory) / "background.json"
        self.tray = self.settings = None
        self.hide_when_closed = False
        if WINDOWS:
            try:
                data = read_json(self.path)
                self.hide_when_closed = isinstance(data, dict) and data.get("hide_when_closed") is True
            except FileNotFoundError:
                pass
            except (OSError, ValueError):
                self.log("后台设置读取失败，本次关闭窗口时将正常退出。")

    def _save(self, startup, hide):
        previous = _startup_entry()
        command = _command() if startup else None
        if command and len(command) > 260:
            raise ValueError("启动路径过长，请将程序移至较短的路径后重试。")
        if previous != command:
            _set_startup(command)
        try:
            write_json(self.path, {"hide_when_closed": hide})
        except OSError:
            if previous != command:
                _set_startup(previous)
            raise
        self.hide_when_closed = hide

    def show_settings(self):
        if not WINDOWS:
            messagebox.showinfo("后台运行", "开机启动和系统托盘仅支持 Windows。当前可最小化窗口继续定时任务。",
                                parent=self.root)
            return
        if self.settings and self.settings.winfo_exists():
            self.settings.lift()
            return
        try:
            startup = bool(_startup_entry())
        except OSError:
            messagebox.showerror("读取失败", "无法读取 Windows 启动项，请检查当前用户权限。", parent=self.root)
            return
        window = self.settings = tk.Toplevel(self.root)
        window.withdraw()
        window.title("后台运行")
        window.transient(self.root)
        window.resizable(False, False)
        panel = ttk.Frame(window, padding=20)
        panel.pack(fill="both", expand=True)
        launch = tk.BooleanVar(window, value=startup)
        hide = tk.BooleanVar(window, value=self.hide_when_closed)
        ttk.Checkbutton(panel, text="登录 Windows 时自动启动到托盘", variable=launch).pack(anchor="w")
        ttk.Checkbutton(panel, text="关闭主窗口时保留在系统托盘", variable=hide).pack(anchor="w", pady=8)
        ttk.Label(panel, text="点击托盘图标恢复窗口，右键可退出。退出后定时任务暂停。",
                  style="Muted.TLabel", wraplength=380).pack(anchor="w", pady=(0, 16))

        def save():
            try:
                self._save(launch.get(), hide.get())
            except (OSError, ValueError) as error:
                hint = str(error) if isinstance(error, ValueError) else "请检查当前用户的启动项和数据目录权限。"
                messagebox.showerror("后台设置保存失败", hint, parent=window)
                return
            self.log("后台运行设置已保存。")
            window.destroy()

        buttons = ttk.Frame(panel)
        buttons.pack(fill="x")
        ttk.Button(buttons, text="保存", style="Primary.TButton", command=save).pack(side="right")
        ttk.Button(buttons, text="取消", command=window.destroy).pack(side="right", padx=8)
        window.bind("<Escape>", lambda _: window.destroy())
        window.deiconify()
        window.grab_set()

    def hide(self):
        if not WINDOWS:
            return False
        if self.tray is None:
            try:
                self.tray = _Tray(lambda: self.root.after_idle(self._restore),
                                  lambda: self.root.after_idle(self._restore, True))
            except Exception as error:
                self.log(f"系统托盘不可用（{type(error).__name__}），请保持窗口最小化。")
                return False
        self.root.withdraw()
        return True

    def start_hidden(self):
        return "--background" in sys.argv[1:] and self.hide()

    def hide_on_close(self):
        return self.hide_when_closed and self.hide()

    def _restore(self, quit_requested=False):
        if self.tray is None:
            return
        self.root.deiconify()
        self.root.lift()
        self.close()
        if quit_requested:
            self.quit_app()

    def close(self):
        if self.tray is not None:
            self.tray.close()
            self.tray = None
