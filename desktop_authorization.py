"""按当前账户依次处理缺失的官方授权。只读取状态，登录由原有窗口完成。"""
import tkinter as tk
from tkinter import ttk

from activity_config import load_config, save_daoju_authorization
from activity_daoju_web import DAOJU_MANUAL, daoju_nickname
from activity_forum import forum_linked
from activity_http import ActivityError
from desktop_overview import clear_grant_errors, reminders


DAOJU_HINT = "领奖授权请选「单独更新」→「道聚城签到与兑换」。"
AUTH_ACTIONS = {
    "助手需扫码": "login", "心悦需重新授权": "login", "黑钻需重新登录": "login",
    "官网未授权": "website", "官网已失效": "website",
    "道聚城需授权": "daoju", "论坛需登录": "forum_login", "信用分需授权": "credit",
    DAOJU_MANUAL: "daoju",
}
LABELS = {"login": "助手与官网", "website": "官网", "daoju": "道聚城签到与兑换",
          "forum_login": "官方论坛", "daoju_web": "快捷查聚豆", "credit": "信用分"}


def service_alerts(app, account):
    cells = getattr(getattr(app, "queries", None), "cells", {})
    path = app.account_path(account)
    alerts = []
    for kind, expected, hint in (("credit", "去授权", "信用分需授权"),
                                 ("diamond", "重新登录", "黑钻需重新登录")):
        cell = cells.get((path, kind))
        if cell and not cell.pending and cell.text == expected:
            alerts.append(hint)
    return alerts


def authorization_steps(alerts, attempted=(), *, quick_balance=False):
    needed = {AUTH_ACTIONS.get(alert) for alert in alerts} - set(attempted)
    if DAOJU_MANUAL in alerts or "daoju_web" in attempted:
        needed.discard("daoju")
    if quick_balance and "daoju" in needed:
        needed.remove("daoju")
        if "论坛需登录" not in alerts or "forum_login" not in attempted:
            needed.add("daoju_web")
    if "login" in needed or "login" in attempted:
        # 助手登录窗口已处理官网和可选的信用分，尊重用户在其中的跳过操作。
        needed.difference_update(("website", "credit"))
    return [action for action in LABELS if action in needed]


def account_alerts(app, account, settings=None):
    path = app.account_path(account)
    _, session, result, _, _ = app.account_snapshots[account["id"]]
    if settings is None:
        settings = load_config(path)
    return reminders(path, session, result, settings) + service_alerts(app, account)


class AuthorizationDialog:
    def __init__(self, app, account, parent, on_change):
        self.app, self.account = app, account
        self.directory = app.account_path(account)
        self.on_change = on_change
        self.previous_grab = parent.grab_current()
        self.active = None
        # 仅本窗口内记住已完成或主动跳过的步骤。取消和失败仍可从主按钮重试。
        self.handled = set()
        self.quick_balance = False
        self.single = False
        self.cancel_credit = None
        win = self.window = tk.Toplevel(parent)
        win.title("补齐授权")
        win.transient(parent)
        win.resizable(False, False)
        body = ttk.Frame(win, padding=20)
        body.pack(fill="both", expand=True)
        ttk.Label(body, text="补齐授权", style="Title.TLabel").pack(anchor="w")
        uin = str(app.account_snapshots[account["id"]][1].get("uin") or "")
        identity = account["name"] + (f"    QQ 尾号 {uin[-4:]}" if uin else "")
        ttk.Label(body, text=identity, wraplength=430, style="Muted.TLabel").pack(anchor="w", pady=(4, 14))
        panel = ttk.Frame(body, padding=14, style="Panel.TFrame")
        panel.pack(fill="x")
        self.title = ttk.Label(panel, style="Section.TLabel", width=44, wraplength=400)
        self.title.pack(anchor="w")
        self.hint = ttk.Label(panel, style="Hint.TLabel", wraplength=410)
        self.hint.pack(anchor="w", pady=(6, 0))
        actions = ttk.Frame(body)
        actions.pack(fill="x", pady=(16, 0))
        self.manual = ttk.Menubutton(actions, text="单独更新")
        menu = tk.Menu(self.manual, tearoff=False)
        for action, label in LABELS.items():
            menu.add_command(label=label, command=lambda op=action: self.start(op))
        self.manual.configure(menu=menu)
        self.manual.pack(side="left")
        self.start_button = ttk.Button(actions, text="开始补齐", style="Primary.TButton", command=self.start)
        self.start_button.pack(side="right")
        self.close_button = ttk.Button(actions, text="关闭", command=self.close)
        self.close_button.pack(side="right", padx=8)
        win.bind("<Escape>", lambda event: self.close())
        win.protocol("WM_DELETE_WINDOW", self.close)
        win.bind("<Destroy>", self.destroyed, add="+")
        self.refresh()
        win.grab_set()
        win.focus_set()

    def destroyed(self, event):
        if event.widget is self.window:
            self.app.authorization = None
            if self.cancel_credit:
                self.cancel_credit.set()

    def close(self):
        self.window.destroy()
        if self.previous_grab and self.previous_grab.winfo_exists():
            self.previous_grab.grab_set()
        if self.on_change:
            self.on_change()

    def plan(self, single=None):
        settings = load_config(self.directory)
        enabled = settings["enabled"]
        alerts = account_alerts(self.app, self.account, settings)
        session = self.app.account_snapshots[self.account["id"]][1]
        nickname = daoju_nickname(session)
        eligible = "daoju" in enabled and "forum" in enabled and bool(nickname)
        steps = [single] if single else authorization_steps(
            alerts, self.handled, quick_balance=eligible or self.quick_balance)
        if steps and steps[0] == "daoju_web":
            if "daoju" not in enabled:
                return alerts, steps[1:], "请先在活动配置中启用道聚城。"
            if not forum_linked(self.directory):
                return alerts, steps[1:], "请先通过「单独更新」确认官方论坛身份。"
            if not nickname:
                return alerts, steps[1:], "无法核对助手昵称，请先更新助手登录。"
        return alerts, steps, ""

    def refresh(self, message=""):
        if self.active:
            return
        pending = any(cell.pending for (path, _), cell in self.app.queries.cells.items() if path == self.directory)
        waiting = bool(pending or self.app.current or self.app.queue)
        try:
            alerts, steps, prompt = self.plan()
            if steps:
                title = "待补齐  ·  " + "、".join(LABELS[op] for op in steps)
                hint = ("请在官网点本人 QQ 头像，已登录时自动跳过。" if steps[0] in ("forum_login", "daoju_web")
                        else "请用同一 QQ 确认。已授权的项目会自动跳过。")
            elif waiting:
                title = "正在核对账户"
                hint = ""
            elif DAOJU_MANUAL in alerts:
                title = "聚豆余额已查到，签到与兑换待授权"
                hint = "账户详情已显示余额。"
            elif authorization_steps(alerts):
                title = "本轮确认已结束"
                hint = "跳过的项目可以稍后单独更新。"
            else:
                title = "当前没有待补授权"
                hint = "需要重新登录某一项时，可选择「单独更新」。"
            self.title.configure(text=title)
            hint = message or prompt or ("等待当前查询结束…" if waiting else hint)
            if DAOJU_MANUAL in alerts or ("道聚城需授权" in alerts and
                                         ("daoju_web" in steps or self.quick_balance)):
                hint = "\n".join(filter(None, (hint, DAOJU_HINT)))
            self.hint.configure(text=hint)
        except (ActivityError, KeyError, OSError, ValueError, TypeError):
            waiting, steps = True, []
            self.title.configure(text="暂时无法核对授权")
            self.hint.configure(text="请检查当前账户的登录信息和活动配置后重试。")
        self.start_button.configure(state="normal" if steps and not waiting else "disabled")
        self.manual.configure(state="disabled" if waiting else "normal")
        self.close_button.configure(text="关闭")

    def start(self, single=None):
        if self.active or self.app.current or self.app.queue or self.app.updating:
            return
        self.single = bool(single)
        self.advance(single)

    def advance(self, single=None):
        if not self.window.winfo_exists() or self.app.closing:
            return
        if self.account not in self.app.accounts:
            self.close()
            return
        try:
            alerts, steps, prompt = self.plan(single)
        except (ActivityError, KeyError, OSError, ValueError, TypeError):
            self.refresh()
            return
        if not steps:
            self.refresh(prompt or ("已完成本轮确认，跳过的项目可稍后单独更新。" if authorization_steps(alerts) else ""))
            return
        if "daoju_web" in steps:
            self.quick_balance = True
        action = steps[0]
        self.active = "forum_login:force" if single == "forum_login" else action
        if action == "daoju_web":
            self.title.configure(text="快捷查聚豆  ·  仅查询余额")
            self.hint.configure(text="请本人在官网选择该 QQ 的快捷登录头像。关闭官网窗口可跳过。\n" + DAOJU_HINT)
        else:
            self.title.configure(text=f"正在授权  ·  {LABELS[action]}")
            hint = "请在登录窗口完成确认。停止后不会再打开后续授权。"
            if DAOJU_MANUAL in alerts and action != "daoju":
                hint += "\n" + DAOJU_HINT
            self.hint.configure(text=hint)
        self.manual.configure(state="disabled")
        self.start_button.configure(state="disabled")
        self.close_button.configure(text="停止后续步骤")
        if action == "daoju":
            self.daoju()
        elif action == "credit":
            self.credit()
        else:
            self.app.enqueue(self.account, self.active)
            self.app.start_next()
            if self.app.current != (self.account, self.active):
                self.finish(False)

    def worker_done(self, account, action, success, *, skipped=False):
        if account is self.account and action == self.active:
            self.finish(success, skipped=skipped)
        elif not self.active:
            self.refresh()

    def finish(self, success, *, skipped=False):
        if not self.active or not self.window.winfo_exists():
            return
        action = self.active.partition(":")[0]
        label = LABELS[action]
        if success or skipped:
            self.handled.add(action)
        self.active = None
        self.app.activities_changed()
        if self.on_change:
            self.on_change()
        if not (success or skipped):
            self.refresh(f"{label}未完成，可重试或选择「单独更新」。")
        elif self.single and action == "daoju_web" and success:
            self.refresh("账户详情已显示余额。")
        elif self.single:
            self.refresh(f"已跳过{label}，可选择「单独更新」。" if skipped else f"{label}已处理，请核对授权状态。")
        else:
            self.advance()

    def daoju(self):
        from activity_web_login import show_web_login
        saved = False

        def received(cookie):
            nonlocal saved
            if self.account not in self.app.accounts or self.app.is_busy(self.account):
                raise ActivityError("账户已变化")
            save_daoju_authorization(self.directory, cookie)
            saved = True
            self.app.request_assets(self.account)
            try:
                clear_grant_errors(self.directory, "daoju")
            except (OSError, ValueError):
                self.app.log("已授权，资产记录暂时无法刷新。")

        child = show_web_login(self.window, received, account_name=self.account["name"])
        if child:
            self.window.wait_window(child)
        self.finish(saved, skipped=bool(child and getattr(child, "skipped", False)))

    def credit(self):
        from credit_diamond import authorize_credit
        key = self.directory, "credit"
        cell = self.app.queries.cells.get(key)
        if not cell or cell.pending:
            self.finish(False)
            return
        previous = cell.text
        cell.pending, cell.text = True, "授权中"
        self.app.refresh()

        def done(message):
            self.cancel_credit = None
            if self.app.queries.cells.get(key) is not cell:
                return
            cell.pending, cell.text = False, previous
            if message:
                self.app.log(message)
            else:
                self.app.queries.request(cell)
            self.app.refresh()
            if self.window.winfo_exists():
                self.window.grab_set()
                self.finish(not message, skipped=message == "已跳过信用分授权。")

        self.cancel_credit = authorize_credit(self.app.root, cell, done)
