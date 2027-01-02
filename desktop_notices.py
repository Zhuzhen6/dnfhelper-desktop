"""桌面活动提醒。用户的手动标记与官方领奖回执分开保存。"""
from __future__ import annotations

from dataclasses import dataclass
import tkinter as tk
import tkinter.font as tkfont
from tkinter import ttk
import webbrowser

from activity_assets import cached_credit
from activity_catalog import ACTIVITIES, PORTALS, available_portals, beijing_stamp, custom_activity_catalog
from activity_config import load_config
from activity_http import ActivityError
from desktop_authorization import AUTH_ACTIONS, service_alerts
from desktop_overview import _table, deadlines, reminders
from desktop_storage import read_json, write_json
from desktop_theme import attach_text_tooltip


START_GAME = "https://start.qq.com/game/special-all/?ADTAG=#/game/600016?safe=1"


@dataclass
class _Notice:
    account: dict
    alerts: list
    enabled: bool | None = True
    done: str = ""
    activities: frozenset | None = None
    result: dict | None = None
    owner: str = ""
    kazan_checked: bool | None = False

    @property
    def needs_authorization(self):
        return any(alert in AUTH_ACTIONS for alert in self.alerts)

    def status(self, month):
        if self.enabled is None:
            return "读取失败"
        if not self.enabled:
            return "提醒已关闭"
        return "本月已处理" if self.done == month else "本月待处理"

    def save(self, directory, enabled, month, toggle):
        if self.enabled is None or month != beijing_stamp()[:7]:
            raise ValueError("提醒状态已变化")
        done = self.done
        if toggle:
            done = "" if done == month else month
        write_json(directory / "gpoints_notice.json", {"enabled": enabled, "done": done})

    def check_account(self, directory):
        current = read_json(directory / "session.json")
        if not self.owner or not isinstance(current, dict) or str(current.get("uin")) != self.owner:
            raise ValueError

    def toggle_kazan(self, directory):
        if self.kazan_checked is None or "kazan" not in available_portals():
            raise ValueError
        self.check_account(directory)
        if _kazan_checked(directory) != self.kazan_checked:
            raise ValueError
        write_json(directory / "kazan_notice.json", {"checked_until": "" if self.kazan_checked else PORTALS["kazan"][1]})


def _kazan_checked(directory):
    try:
        saved = read_json(directory / "kazan_notice.json")
        if isinstance(saved, dict) and isinstance(saved.get("checked_until"), str):
            return saved["checked_until"] == PORTALS["kazan"][1]
    except FileNotFoundError:
        return False
    except (ValueError, OSError):
        pass
    return None


def _portal_hint(key, owner, credit):
    threshold = 50 if key == "kazan" else 100
    identity = f"QQ 尾号 {owner[-4:]}" if owner else "请核对官网 QQ"
    if credit is None:
        score = f"信用分须高于 {threshold}"
    else:
        score = f"今日信用分 {credit}，" + ("符合分数要求" if credit > threshold else f"未高于 {threshold}")
    tip = ("请在官网核对 QQ、预约并绑定角色。角色不可改，端游邮件有效期 14 天。"
           if key == "kazan" else "须绑定角色。每日启动云游戏、每周玩满 30 分钟、每月玩满 5 小时。")
    return f"{identity} · {score}。\n{tip}"


def _collect(app):
    rows = []
    kazan = "kazan" in available_portals()
    for account in app.accounts:
        directory = app.account_path(account)
        row = _Notice(account, [])
        try:
            _, session, result, _, _ = app.account_snapshots[account["id"]]
            uin = str(session.get("uin") or "")
            if uin.lstrip("o0").isdecimal():
                row.owner = uin
            settings = load_config(directory)
            row.activities = frozenset(settings["enabled"])
            row.result = result
            row.alerts = reminders(directory, session, result, settings) + service_alerts(app, account)
        except (ActivityError, KeyError, TypeError, ValueError, OSError, AttributeError):
            row.activities = None
            row.alerts = ["本地记录异常，请检查账户配置"]
        try:
            saved = read_json(directory / "gpoints_notice.json")
            if not isinstance(saved, dict) or type(saved.get("enabled")) is not bool or not isinstance(saved.get("done"), str):
                raise ValueError
            row.enabled, row.done = saved["enabled"], saved["done"]
        except FileNotFoundError:
            pass
        except (ValueError, OSError):
            row.enabled = None
        if kazan:
            row.kazan_checked = _kazan_checked(directory)
        rows.append(row)
    return rows


def _deadline_keys(ending):
    # 不用名称猜活动，同名或自定义活动的执行记录不能串用。
    catalog = ACTIVITIES | PORTALS
    if ending:
        catalog.update(custom_activity_catalog())
    keys = {}
    for key, (name, end, url) in catalog.items():
        entry = (end, name, url)
        keys[entry] = key if entry not in keys else None
    return [keys.get(entry) for entry in ending]


def _deadline_status(row, key, today):
    if key == "kazan" and row and row.owner:
        if row.kazan_checked is None:
            return "标记读取失败"
        return "本人已核对" if row.kazan_checked else "待本人核对"
    if key == "start":
        return "以官网为准"
    if key in PORTALS:
        return "手动参与"
    if row is None:
        return "请选择账户"
    if key is None or row.activities is None or not isinstance(row.result, dict):
        return "待核实"
    result = row.result
    rewards = result.get("completed_rewards", {})
    complete = rewards.get(key) if isinstance(rewards, dict) and key in ("dxl26", "gbot26") else None
    if complete is True:
        return "已确认领完"
    if key not in row.activities:
        return "未勾选"
    todo = result.get("recoverable", [])
    if complete is False or (result.get("recovery_day") == today and isinstance(todo, list) and key in todo):
        return "待补领"
    history = result.get("history", [])
    if not isinstance(history, list):
        return "待核实"
    for entry in history:
        if not isinstance(entry, dict) or not isinstance(entry.get("activities"), list):
            return "待核实"
        if any(isinstance(item, dict) and item.get("id") == key for item in entry["activities"]):
            return "待核实"
    # 历史只保存最近 30 次，截断后无法断言更早没有执行过。
    tasks = result.get("activity_tasks", {})
    if (len(history) >= 30 or not isinstance(tasks, dict) or key in tasks
            or isinstance(todo, list) and key in todo):
        return "待核实"
    return "尚未执行"


def _summary(rows, keys, today):
    month = today[:7]
    login = sum(row.needs_authorization for row in rows)
    points = sum(bool(row.enabled) and row.done != month for row in rows)
    other = sum(row.enabled is None or any(a not in AUTH_ACTIONS for a in row.alerts) for row in rows)
    pending = sum(any(_deadline_status(row, key, today) == "待补领" for key in keys) for row in rows)
    due = f"近期截止 {len(keys)} 项" + (f"（{pending} 个账户待补领）" if pending else "")
    if "kazan" in keys:
        unchecked = sum(bool(row.owner) and not row.kazan_checked for row in rows)
        if unchecked:
            due += f" · 卡赞待核对 {unchecked} 个账户"
    text = f"{due} · 待登录授权 {login} 个账户 · G 分待办 {points} 个账户"
    return text + (f" · 其他提醒 {other} 个账户" if other else "")


def homepage_notice(app):
    return _summary(_collect(app), _deadline_keys(deadlines()), beijing_stamp()[:10])


def show_notices(app):
    old = getattr(app, "notice_window", None)
    if old and old.winfo_exists():
        old.lift()
        return old
    window = app.notice_window = tk.Toplevel(app.root)
    window.title("活动提醒")
    window.transient(app.root)
    window.geometry(f"{min(990, window.winfo_screenwidth()-60)}x{min(680, window.winfo_screenheight()-90)}")
    window.minsize(780, 535)
    panel = ttk.Frame(window, padding=18)
    panel.pack(fill="both", expand=True)
    heading = ttk.Frame(panel)
    heading.pack(fill="x", pady=(0, 10))
    ttk.Label(heading, text="活动提醒", style="Title.TLabel").pack(side="left")
    ttk.Button(heading, text="刷新提醒", command=lambda: refresh()).pack(side="right")
    summary_label = ttk.Label(panel, textvariable=app.notice_text, style="Muted.TLabel")
    summary_label.pack(anchor="w", pady=(0, 8))
    attach_text_tooltip(summary_label, app.notice_text.get)
    accounts = _table(panel, ["账户", "登录、授权与其他提醒", "心悦 App · G 分"], [155, 400, 150], height=1)
    controls = ttk.Frame(panel)
    controls.pack(fill="x", pady=6)
    authorize = ttk.Button(controls, text="补齐授权", command=lambda: start())
    authorize.pack(side="left")
    auth_status = ttk.Label(controls, style="Muted.TLabel")
    auth_status.pack(side="left", padx=8)
    gbar = ttk.Frame(panel, style="Surface.TFrame", padding=(10, 4))
    gbar.pack(fill="x", pady=(0, 12))
    enabled = tk.BooleanVar(window)
    switch = ttk.Checkbutton(gbar, text="每月提醒 G 分", variable=enabled, command=lambda: save(False))
    switch.pack(side="left")
    ttk.Label(gbar, text="在心悦 App 内兑换后，手动标记所选账户。", style="Hint.TLabel").pack(side="left", padx=8)
    mark = ttk.Button(gbar, command=lambda: save(True))
    mark.pack(side="right")
    ttk.Button(gbar, text="心悦官网", command=lambda: visit(PORTALS["xinyue_app"][2])).pack(side="right", padx=6)

    events = _table(panel, ["截止时间（北京）", "所选账户状态", "近期截止与手动活动"], [180, 145, 360], height=2)
    font = tkfont.Font(window, font=ttk.Style(window).lookup("Treeview", "font") or "TkDefaultFont")
    footer = ttk.Frame(panel)
    footer.pack(side="bottom", fill="x", pady=(6, 0), before=heading)
    hint = ttk.Label(panel, style="Muted.TLabel", wraplength=700, justify="left")
    hint.pack(side="bottom", fill="x", pady=(6, 0), before=heading)
    attach_text_tooltip(hint)
    info = tk.StringVar(window)
    ttk.Button(footer, text="关闭", command=window.destroy).pack(side="right")
    go = ttk.Button(footer, text="打开活动官网", command=lambda: open_event())
    go.pack(side="right", padx=8)
    check = ttk.Button(footer, command=lambda: mark_kazan())
    tasks = ttk.Button(footer, text="查看 START 任务", style="Primary.TButton", command=lambda: start_tasks())
    game = ttk.Button(footer, text="打开云游戏页", command=lambda: visit(START_GAME))
    info_label = ttk.Label(footer, textvariable=info, style="Muted.TLabel", wraplength=290)
    info_label.pack(side="left")
    attach_text_tooltip(info_label, info.get)
    rows, links, keys = {}, {}, {}
    month = ""
    current = None

    def selected():
        choice = accounts.selection()
        return rows.get(choice[0]) if choice else None

    def select(event=None):
        row = selected()
        if row:
            accounts.see(row.account["id"])
        today = beijing_stamp()[:10]
        for iid, key in keys.items():
            events.set(iid, 1, _deadline_status(row, key, today))
        authorize.configure(state="normal" if row and row.needs_authorization else "disabled")
        if not row:
            prompt = "请选择账户查看提醒" if rows else "请先在首页扫码添加账户"
        elif row.activities is None:
            prompt = "无法核对授权，请检查账户配置"
        else:
            prompt = "" if row.needs_authorization else "暂无待补授权"
        auth_status.configure(text=prompt)
        enabled.set(bool(row and row.enabled))
        switch.configure(state="normal" if row and row.enabled is not None else "disabled")
        mark.configure(text="撤销本月标记" if row and row.done == month else "标记本月已处理",
                       state="normal" if enabled.get() else "disabled")
        choose_event()

    def mark_kazan():
        row = selected()
        if event_key() != "kazan":
            return
        try:
            if not row or row.account not in app.accounts:
                raise ValueError
            row.toggle_kazan(app.account_path(row.account))
        except (ValueError, FileNotFoundError):
            refresh()
            info.set("账户、标记或活动已变化，请重新选择。")
        except OSError:
            info.set("无法保存，请检查账户目录权限。")
        else:
            refresh()
            info.set("已撤销标记。" if row.kazan_checked else "仅作本人核对记录，不计入收益。")

    def start_tasks():
        row = selected()
        if (not row or not row.owner or row.account not in app.accounts or event_key() != "start"
                or "start" not in available_portals()):
            refresh()
            return
        if app.is_busy(row.account) or app.updating:
            info.set("账户忙碌，请等待任务结束后再试。")
            return
        try:
            row.check_account(app.account_path(row.account))
        except (ValueError, OSError):
            refresh()
            info.set("账户已变化，请在首页核对后重试。")
            return
        app.enqueue(row.account, "start_tasks")
        window.destroy()

    def save(toggle):
        row = selected()
        try:
            if not row or row.account not in app.accounts:
                raise ValueError
            row.save(app.account_path(row.account), enabled.get(), month, toggle)
        except ValueError:
            refresh()
            info.set("账户或月份已变化，请重新选择。")
            return
        except OSError:
            select()
            info.set("无法保存，请检查账户目录的写入权限后重试。")
            return
        refresh()
        info.set(f"已保存「{row.account['name']}」的 G 分提醒。")

    def start():
        row = selected()
        if not row or not row.needs_authorization or row.account not in app.accounts:
            refresh()
            return
        account = row.account
        if app.is_busy(account) or app.updating:
            info.set("账户忙碌，请等待任务结束后再试。")
            return
        app.complete_authorization(account, parent=window, on_change=refresh)

    def visit(url):
        if not url:
            return
        try:
            if webbrowser.open(url):
                return
        except (OSError, webbrowser.Error):
            pass
        info.set("未能打开官网，请检查系统默认浏览器后重试。")

    def refresh():
        nonlocal month
        if not window.winfo_exists():
            return
        info.set("")
        month = beijing_stamp()[:7]
        previous = accounts.selection()
        rows.clear()
        rows.update((row.account["id"], row) for row in _collect(app))
        for uid in set(accounts.get_children()) - rows.keys():
            accounts.delete(uid)
        alert_width = 400
        for uid, row in rows.items():
            values = (row.account["name"], " · ".join(row.alerts) or "暂无提醒", row.status(month))
            alert_width = max(alert_width, font.measure(values[1]) + 30)
            if accounts.exists(uid):
                accounts.item(uid, values=values)
            else:
                accounts.insert("", "end", iid=uid, values=values)
        accounts.column(1, minwidth=alert_width)
        if rows and not (previous and previous[0] in rows):
            uid = app.selected_identifier if app.selected_identifier in rows else next(iter(rows))
            accounts.selection_set(uid)
            accounts.focus(uid)
            accounts.see(uid)
        previous_key = event_key()
        ending = deadlines()
        due_keys = _deadline_keys(ending)
        events.delete(*events.get_children())
        links.clear()
        keys.clear()
        items = list(zip(ending, due_keys))
        for key, (name, end, url) in available_portals().items():
            if key in {"kazan", "start"} and key not in due_keys:
                items.append(((end or "未公布", name, url), key))
        for (end, name, url), key in items:
            iid = events.insert("", "end", values=(end, "", name))
            links[iid], keys[iid] = url, key
        if keys:
            choice = next((iid for iid, key in keys.items() if key and key == previous_key), next(iter(keys)))
            events.selection_set(choice)
            events.focus(choice)
            events.see(choice)
        else:
            events.insert("", "end", values=("—", "—", "未来三天暂无活动截止"))
        select()
        longest = max(font.measure(events.item(iid, "values")[2]) for iid in events.get_children())
        events.column(2, minwidth=max(300, longest + 30))
        app.notice_text.set(_summary(rows.values(), due_keys, beijing_stamp()[:10]))

    def event_key():
        selection = events.selection()
        return keys.get(selection[0]) if selection else None

    def open_event():
        key = event_key()
        if key in PORTALS and key not in available_portals():
            refresh()
            info.set("活动已截止。")
            return
        selection = events.selection()
        if selection:
            visit(links.get(selection[0]))

    def choose_event(event=None):
        nonlocal current
        row, key = selected(), event_key()
        if events.selection():
            events.see(events.selection()[0])
        choice = (row.account["id"] if row else None, key)
        if choice != current:
            current = choice
            info.set("")
        go.configure(state="normal" if events.selection() and events.selection()[0] in links else "disabled")
        for button in (check, tasks, game):
            button.pack_forget()
        if key not in ("kazan", "start"):
            hint.configure(text="打开官网后，请核对登录的 QQ 和领奖角色。\n未确认的奖励以游戏内记录为准。")
            return
        owner = row.owner if row else ""
        credit = cached_credit(app.account_path(row.account), owner) if owner else None
        hint.configure(text=_portal_hint(key, owner, credit))
        if key == "kazan":
            check.configure(text="撤销核对标记" if row and row.kazan_checked else "标记本人已核对",
                            state="normal" if owner and row.kazan_checked is not None else "disabled")
            check.pack(side="right")
        else:
            game.pack(side="right")
            tasks.configure(state="normal" if owner else "disabled")
            tasks.pack(side="right", padx=8)

    def check_day(day):
        today = beijing_stamp()[:10]
        if today != day:
            refresh()
        window.after(60000, check_day, today)

    accounts.bind("<<TreeviewSelect>>", select)
    events.bind("<<TreeviewSelect>>", choose_event)
    window.bind("<Escape>", lambda e: window.destroy())
    refresh()
    check_day(beijing_stamp()[:10])
    window.grab_set()
    return window
