"""账户管理、任务队列与桌面界面。"""
import os
import re
import shutil
import time
import tkinter as tk
import uuid
import webbrowser
from collections import deque
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime
from tkinter import messagebox, ttk
from tkinter.scrolledtext import ScrolledText

from desktop_schedule import is_due, recovery_due, validate_time
from desktop_background import Background, restore_existing
from desktop_storage import data_directory, read_json, write_json
from desktop_theme import (COLORS, apply_theme, attach_text_tooltip, attach_tree_tooltips,
                           create_checkbox_images, fit_table_columns, style_log)
from desktop_details import AccountDetails, read_account_snapshot, snapshot_signature
from activity_dialog import show_activity_dialog
from activity_config import load_config
from activity_login import existing_account, website_status
from activity_catalog import available_activities, available_all_activities, beijing_now
from activity_start import MAINTENANCE
from activity_chronicle import current_partner_status, read_partner_status
from desktop_process import launch_worker, worker_log_path
from credit_diamond import AccountQueries, SERVICES
from desktop_overview import clear_grant_errors, due_asset_groups


PASSIVE = ("details", "check", "assets:stale", "assets:login")


def load_accounts(path):
    if not path.exists():
        return []
    accounts = read_json(path)
    if not isinstance(accounts, list):
        raise ValueError("账户配置格式错误")
    identifiers = set()
    for account in accounts:
        identifier = account["id"]
        if not re.fullmatch(r"[a-f0-9]{32}", identifier) or identifier in identifiers:
            raise ValueError("账户标识无效或重复")
        identifiers.add(identifier)
        if not isinstance(account["name"], str) or not account["name"].strip():
            raise ValueError("账户名称无效")
        if not isinstance(account["enabled"], bool):
            raise ValueError("账户定时设置无效")
        validate_time(account["time"])
        validate_time(account.get("recovery_time", "21:30"))
        if not isinstance(account.get("recovery", True), bool):
            raise ValueError("补领设置无效")
    return accounts


class DesktopApp:
    def __init__(self, root, directory, accounts):
        self.root = root
        self.directory = directory
        self.accounts = accounts
        self.queue = deque()
        self.background_reads = {}
        self.refresh_groups = None
        self.authorization = None
        self.current = None
        self.process = None
        self.started = 0
        self.offset = 0
        self.cancelled = False
        self.adding_account = None
        self.statuses = {}
        self.checked_accounts = set()
        self.updating = False
        self.details_requested_at = {}
        self.schedule_retry_after = {}
        self.selected_identifier = None
        self.account_snapshots = {}
        self.queries = AccountQueries()
        root.bind("<Destroy>", lambda event: self.queries.close() if event.widget == root else None, add="+")
        self.closing = False
        self.worker_launcher = ThreadPoolExecutor(max_workers=1, thread_name_prefix="dnf-launch")
        self.launch_future = None
        root.title("DNF 助手 · 多账户任务")
        screen_width, screen_height = root.winfo_screenwidth(), root.winfo_screenheight()
        width = min(1520, max(1260, screen_width - 60))
        height = min(920, max(800, screen_height - 100))
        root.geometry(f"{width}x{height}")
        root.minsize(min(1260, width), min(800, height))
        root.protocol("WM_DELETE_WINDOW", self.window_close)
        apply_theme(root)
        frame = ttk.Frame(root, padding=(16, 12))
        frame.pack(fill="both", expand=True)
        frame.columnconfigure(0, weight=1)
        frame.rowconfigure(2, weight=4, minsize=370)
        frame.rowconfigure(3, weight=1, minsize=140)
        header = ttk.Frame(frame, style="Panel.TFrame", padding=(18, 13))
        header.grid(row=0, column=0, sticky="ew", pady=(0, 10))
        brand = ttk.Frame(header, style="Surface.TFrame")
        brand.pack(side="left")
        accent = tk.Frame(brand, background=COLORS["accent"], width=4, height=30)
        accent.pack(side="left", padx=(0, 12))
        accent.pack_propagate(False)
        ttk.Label(brand, text="DNF 助手", style="Hero.TLabel").pack(side="left")
        self.overview = tk.StringVar()
        self.overview_label = ttk.Label(header, textvariable=self.overview, style="SurfaceMuted.TLabel")
        self.overview_label.pack(side="left", padx=(18, 0), pady=(7, 0))
        attach_text_tooltip(self.overview_label, self.overview.get)
        ttk.Button(header, text="＋ QQ 扫码登录", style="Primary.TButton", command=self.add_account).pack(side="right")
        from desktop_overview import show_overview
        from desktop_notices import show_notices
        ttk.Button(header, text="资产与收益", command=lambda: show_overview(self)).pack(side="right", padx=6)
        ttk.Button(header, text="活动配置", command=self.configure_activities).pack(side="right")
        ttk.Button(header, text="一键补领", command=lambda: self.enqueue_selected("recover")).pack(side="right", padx=6)
        notices = ttk.Frame(frame, style="Panel.TFrame", padding=(12, 8))
        notices.grid(row=1, column=0, sticky="ew", pady=(0, 10))
        self.notice_text = tk.StringVar()
        ttk.Button(notices, text="活动提醒", command=lambda: show_notices(self)).pack(side="left")
        self.auth_button = ttk.Button(notices, text="补齐授权", command=self.complete_authorization)
        self.auth_button.pack(side="left", padx=(6, 0))
        self.notice_label = ttk.Label(notices, textvariable=self.notice_text, style="SurfaceMuted.TLabel")
        self.notice_label.pack(side="left", padx=12)
        attach_text_tooltip(self.notice_label, self.notice_text.get)
        workspace = ttk.Frame(frame)
        workspace.grid(row=2, column=0, sticky="nsew")
        workspace.columnconfigure(0, weight=1)
        workspace.columnconfigure(1, minsize=510)
        workspace.rowconfigure(0, weight=1)
        account_panel = ttk.Frame(workspace, style="Panel.TFrame", padding=(12, 10, 12, 8))
        account_panel.grid(row=0, column=0, sticky="nsew", padx=(0, 10))
        self.details = AccountDetails(workspace)
        self.details.frame.grid(row=0, column=1, sticky="nsew")
        account_heading = ttk.Frame(account_panel, style="Surface.TFrame")
        account_heading.pack(fill="x", pady=(0, 8))
        ttk.Label(account_heading, text="账户任务总览", style="Section.TLabel").pack(side="left")
        self.checked_summary = tk.StringVar(value="")
        self.checked_summary_label = ttk.Label(account_heading, textvariable=self.checked_summary, style="Hint.TLabel")
        self.run_button = ttk.Button(account_heading, text="执行", style="Primary.TButton",
                                     command=lambda: self.enqueue_selected("run"))
        self.run_button.pack(side="right")
        self.select_all_button = ttk.Button(account_heading, text="全选", command=self.toggle_all_checked)
        self.select_all_button.pack(side="right", padx=6)
        self.pair_button = ttk.Button(account_heading, text="配对编年史搭档", command=self.enqueue_chronicle_pairing)
        self.pair_button.pack(side="right")
        columns = ("name", "qq", "role", "level", "experience", "completion", "partner", "assistant_login", "web_login", "schedule", "status", "credit", "diamond")
        table = ttk.Frame(account_panel, style="Surface.TFrame")
        table.pack(fill="both", expand=True)
        self.tree = ttk.Treeview(table, columns=columns, show="tree headings", selectmode="browse", height=6)
        self.tree.column("#0", width=46, minwidth=46, stretch=False, anchor="center")
        self.tree.heading("#0", text="勾选", command=self.toggle_all_checked)
        self.checkbox_images = create_checkbox_images(self.root)
        for column, title, width in zip(columns, ("备注", "QQ", "角色", "编年", "经验", "任务", "搭档", "助手登录", "网页授权", "定时", "状态", "信用分", "黑钻到期"),
                                        (80, 90, 90, 44, 48, 50, 60, 76, 76, 60, 100, 62, 86)):
            self.tree.heading(column, text=title, anchor="w")
            self.tree.column(column, width=width, minwidth=36, anchor="w")
        fit_table_columns(self.tree)
        self.tree.pack(fill="both", expand=True)
        self.empty_label = ttk.Label(table, text="还没有账户\n点击顶部“QQ 扫码登录”开始。",
                                     style="Hint.TLabel", justify="center")
        self.notice = tk.StringVar(value="就绪")
        log_panel = ttk.Frame(frame, style="Panel.TFrame", padding=(14, 10))
        log_panel.grid(row=3, column=0, sticky="nsew", pady=(10, 0))
        log_heading = ttk.Frame(log_panel, style="Surface.TFrame")
        log_heading.pack(fill="x", pady=(0, 6))
        ttk.Label(log_heading, text="执行日志", style="Section.TLabel").pack(side="left")
        ttk.Button(log_heading, text="清空显示", command=self.clear_log_display).pack(side="right")
        self.logs = ScrolledText(log_panel, height=6, state="disabled", wrap="word")
        style_log(self.logs)
        self.logs.pack(fill="both", expand=True)
        self.background = Background(root, directory, self.close, self.log)
        self.last_notice = 0
        root.bind("<Destroy>", self.destroy_background, add="+")
        status_label = ttk.Label(frame, textvariable=self.notice, style="Muted.TLabel")
        status_label.grid(row=4, column=0, sticky="w", pady=(6, 2))
        attach_text_tooltip(status_label, self.notice.get)
        footer = ttk.Frame(frame)
        footer.grid(row=5, column=0, sticky="ew", pady=(2, 0))
        footer_hint = ttk.Label(footer, text="定时按电脑时间执行，需保持程序运行；休眠时暂停，唤醒后补执行。",
                                style="Muted.TLabel")
        footer_hint.pack(side="left")
        attach_text_tooltip(footer_hint)
        ttk.Button(footer, text="最小化到后台", command=lambda: self.background.hide() or root.iconify()).pack(side="right")
        ttk.Button(footer, text="后台设置", command=self.background.show_settings).pack(side="right", padx=(8, 0))
        from desktop_update import VERSION
        from desktop_update_dialog import show_update_dialog
        ttk.Button(footer, text="检查更新", command=lambda: show_update_dialog(self)).pack(side="right", padx=8)
        ttk.Label(footer, text=f"v{VERSION}", style="Muted.TLabel").pack(side="right", padx=4)
        community = ttk.Frame(frame)
        community.grid(row=6, column=0, sticky="ew", pady=(8, 0))
        ttk.Label(community, text="交流与反馈", style="Muted.TLabel").pack(side="left", padx=(0, 8))
        for title, url in (("QQ 交流群", "https://qm.qq.com/q/5yQlfQPCX"),
                           ("TG 交流群", "https://t.me/+KcwbvZdqOqU5YmZl")):
            ttk.Button(community, text=title, command=lambda url=url: webbrowser.open(url)).pack(side="left", padx=(0, 8))
        self.tree.bind("<<TreeviewSelect>>", self.update_selection)
        self.tree.bind("<Button-1>", self.account_click)
        self.tree.bind("<space>", self.toggle_checked_keyboard)
        self.tree.bind("<Button-3>", self.show_account_menu)
        if root.tk.call("tk", "windowingsystem") == "aqua":
            self.tree.bind("<Button-2>", self.show_account_menu)
            self.tree.bind("<Control-Button-1>", self.show_account_menu)
        self.tree.bind("<Shift-F10>", self.show_account_menu_keyboard)
        self.refresh()
        if len(self.accounts) == 1:
            self.tree.selection_set(self.accounts[0]["id"])
            self.update_selection()
        self.log(f"数据目录：{directory}")
        self.plan_startup_reads()
        root.after(300, self.tick)

    def plan_startup_reads(self):
        month = beijing_now().strftime("%Y-%m")
        for account in self.accounts:
            uid = account["id"]
            _, session, result, _, partner = self.account_snapshots[uid]
            if result.get("auth_expired") or not all(session.get(k) for k in ("uin", "userId", "token")):
                continue
            if current_partner_status(partner, session, month) is None:
                self.background_reads[uid, "details"] = "details"
            path = self.account_path(account)
            try:
                if due_asset_groups(path, load_config(path)):
                    self.background_reads[uid, "assets"] = "assets:stale"
            except (OSError, ValueError, TypeError):
                self.log(f"{account['name']}：无法读取资产或活动配置，请检查后手动刷新。")

    def assets_refreshing(self, uid):
        return bool(self.current and self.current[0]["id"] == uid
                    and self.current[1].partition(":")[0] in ("assets", "daoju_web"))

    def refreshing_groups(self, uid):
        if not self.assets_refreshing(uid):
            return False
        return self.refresh_groups or True

    def request_assets(self, account):
        key = (account["id"], "assets")
        self.background_reads.pop(key, None)
        self.background_reads[key] = "assets:login"

    def start_background_read(self):
        if (not self.background_reads or self.current or self.queue or self.updating or self.closing
                or self.root.grab_current() is not None):
            return
        # 一次只取一个，保留用户操作和定时任务的优先级。
        key = next((key for key, op in self.background_reads.items() if op == "assets:login"),
                   next(iter(self.background_reads)))
        action = self.background_reads.pop(key)
        account = next((a for a in self.accounts if a["id"] == key[0]), None)
        if account is None:
            return
        _, session, result, _, _ = self.account_snapshots[key[0]]
        if result.get("auth_expired") or not all(session.get(k) for k in ("uin", "userId", "token")):
            return
        if action == "details":
            self.details_requested_at[key[0]] = time.monotonic()
        self.enqueue(account, action)

    def destroy_background(self, event):
        if event.widget == self.root:
            self.background.close()

    def window_close(self):
        if self.updating or not self.background.hide_on_close():
            self.close()

    def account_path(self, account):
        return self.directory / "accounts" / account["id"]

    def persist(self):
        write_json(self.directory / "accounts.json", self.accounts)

    def refresh(self):
        month = beijing_now().strftime("%Y-%m")
        self.checked_accounts.intersection_update(account["id"] for account in self.accounts)
        identifiers = {account["id"] for account in self.accounts}
        for identifier in self.tree.get_children():
            if identifier not in identifiers:
                self.queries.forget(self.directory / "accounts" / identifier)
                self.tree.delete(identifier)
                self.account_snapshots.pop(identifier, None)
        for index, account in enumerate(self.accounts):
            directory = self.account_path(account)
            signature = snapshot_signature(directory)
            cached = self.account_snapshots.get(account["id"])
            if cached is None or cached[0] != signature:
                if cached and cached[0][0] != signature[0]:
                    # 同一 QQ 重新登录也要丢弃旧登录发起的查询。
                    self.queries.forget(directory)
                session, result = read_account_snapshot(directory)
                try:
                    settings = load_config(directory)
                    web_login = website_status(settings, result)
                except (OSError, ValueError):
                    web_login = "读取失败"
                partner_status = read_partner_status(directory)
                self.account_snapshots[account["id"]] = (signature, session, result, web_login, partner_status)
            else:
                _, session, result, web_login, partner_status = cached
            assistant_login = "已失效" if result.get("auth_expired") else "已登录" if all(session.get(key) for key in ("uin", "userId", "token")) else "未登录"
            tasks = result.get("tasks", [])
            completion = f"{sum(task.get('my_status') == '已领取' for task in tasks)}/{len(tasks)}" if "tasks" in result else "待查询"
            paired = current_partner_status(partner_status, session, month)
            partner = {True: "已配对", False: "未配对", None: "待查询"}[paired]
            credit_text, diamond_text = self.queries.values(directory, session.get("uin"))
            values = (
                account["name"], session.get("uin") or "未登录", session.get("roleName") or "待同步",
                result.get("level") or "—", result.get("exp_total") if result.get("exp_total") is not None else "—",
                completion, partner, assistant_login, web_login, account["time"] if account["enabled"] else "未启用",
                self.statuses.get(account["id"], "登录已过期" if result.get("auth_expired") else "待执行" if session else "请扫码登录"),
                credit_text, diamond_text)
            identifier = account["id"]
            if self.tree.exists(identifier):
                if tuple(self.tree.item(identifier, "values")) != tuple(str(value) for value in values):
                    self.tree.item(identifier, values=values)
            else:
                self.tree.insert("", "end", iid=identifier, image=self.checkbox_images[identifier in self.checked_accounts],
                                 tags=("even" if index % 2 == 0 else "odd",), values=values)
        self.tree.tag_configure("even", background=COLORS["surface"])
        self.tree.tag_configure("odd", background=COLORS["surface_alt"])
        self.overview.set(f"{len(self.accounts)} 个账户，{sum(account['enabled'] for account in self.accounts)} 个已开启每日定时")
        if self.accounts:
            self.empty_label.place_forget()
        else:
            self.empty_label.place(relx=0.5, rely=0.6, anchor="center")
        self.update_selection()
        if getattr(self, "overview_window", None) and self.overview_window.winfo_exists():
            self.refresh_overview()

    def update_checked_controls(self):
        count = len(self.checked_accounts)
        self.select_all_button.configure(text="取消全选" if self.accounts and count == len(self.accounts) else "全选")
        self.checked_summary.set(f"已勾选 {count} 个" if count else "")
        if count:
            if not self.checked_summary_label.winfo_manager():
                self.checked_summary_label.pack(side="left", padx=12)
        else:
            self.checked_summary_label.pack_forget()
        self.run_button.configure(state="normal" if self.accounts else "disabled")
        self.auth_button.configure(state="normal" if self.accounts else "disabled")
        self.pair_button.configure(state="normal" if len(self.accounts) >= 2 and not self.is_pairing() else "disabled")

    def update_selection(self, event=None):
        selected = self.selected_accounts()
        identifier = selected[0]["id"] if len(selected) == 1 else None
        if event is not None and identifier == self.selected_identifier:
            return
        self.selected_identifier = identifier
        self.update_checked_controls()
        account = selected[0] if len(selected) == 1 else None
        self.details.show(account, self.account_path(account) if account else None,
                          refreshing=self.refreshing_groups(identifier))
        if event is not None and account and not self.updating and not self.is_busy(account):
            identifier = account["id"]
            if ((self.account_path(account) / "session.json").exists()
                    and time.monotonic() - self.details_requested_at.get(identifier, float("-inf")) >= 60):
                self.details_requested_at[identifier] = time.monotonic()
                self.enqueue(account, "details")


    def set_all_checked(self, checked):
        identifiers = {account["id"] for account in self.accounts} if checked else set()
        for identifier in self.checked_accounts.symmetric_difference(identifiers):
            if self.tree.exists(identifier):
                self.tree.item(identifier, image=self.checkbox_images[identifier in identifiers])
        self.checked_accounts = identifiers
        self.update_checked_controls()

    def toggle_all_checked(self):
        self.set_all_checked(len(self.checked_accounts) != len(self.accounts))

    def toggle_checked(self, identifier):
        if not identifier or not self.tree.exists(identifier):
            return
        if identifier in self.checked_accounts:
            self.checked_accounts.remove(identifier)
        else:
            self.checked_accounts.add(identifier)
        self.tree.item(identifier, image=self.checkbox_images[identifier in self.checked_accounts])
        self.update_checked_controls()

    def account_click(self, event):
        region = self.tree.identify_region(event.x, event.y)
        column = self.tree.identify_column(event.x)
        identifier = self.tree.identify_row(event.y)
        if region == "cell" and identifier:
            kind = self.tree.column(column, "id")
            if kind in SERVICES and self.tree.set(identifier, kind) != "—":
                self.service_action(identifier, kind)
                return "break"
        if region == "tree" and column == "#0":
            self.tree.selection_set(identifier)
            self.tree.focus(identifier)
            self.tree.focus_set()
            self.toggle_checked(identifier)
            return "break"

    def toggle_checked_keyboard(self, event):
        self.toggle_checked(self.tree.focus())
        return "break"

    def show_account_menu(self, event):
        identifier = self.tree.identify_row(event.y)
        if identifier and self.tree.identify_region(event.x, event.y) in ("cell", "tree"):
            self.open_account_menu(identifier, event.x_root, event.y_root)
        return "break"

    def show_account_menu_keyboard(self, event):
        identifier = self.tree.focus()
        if identifier:
            bounds = self.tree.bbox(identifier)
            if bounds:
                self.open_account_menu(identifier, self.tree.winfo_rootx() + bounds[0] + 30,
                                       self.tree.winfo_rooty() + bounds[1] + bounds[3])
        return "break"

    def open_account_menu(self, identifier, x, y):
        if not self.tree.exists(identifier):
            return
        # 弹菜单不切换账户，避免同步读凭证、重建详情及触发自动查询。
        menu = tk.Menu(self.tree, tearoff=False)
        menu.add_command(label="执行此账户", command=lambda: self.run_account_menu_action(identifier, "run"))
        single = tk.Menu(menu, tearoff=False)
        try:
            account = next(item for item in self.accounts if item["id"] == identifier)
            enabled = load_config(self.account_path(account))["enabled"]
        except (OSError, ValueError, StopIteration):
            enabled = []
        for key, (title, _, _) in available_all_activities().items():
            if key in enabled:
                single.add_command(label=title, command=lambda key=key: self.run_account_menu_action(identifier, "run:" + key))
        if single.index("end") is None:
            single.add_command(label="请先在活动配置中勾选", state="disabled")
        menu.add_cascade(label="单独执行", menu=single)
        menu.add_command(label="一键补领", command=lambda: self.run_account_menu_action(identifier, "recover"))
        menu.add_command(label="刷新资产", command=lambda: self.run_account_menu_action(identifier, "assets"))
        menu.add_command(label="执行记录", command=lambda: self.run_account_menu_action(identifier, "history"))
        if "jianbao26" in available_activities():
            if "jianbao26" in enabled:
                from desktop_jianbao_share import needs_like
                result = self.account_snapshots[identifier][2]
                if needs_like(result):
                    menu.add_command(label="鉴宝点赞…", command=lambda: self.run_account_menu_action(identifier, "like"))
            menu.add_command(label="灵石兑换", command=lambda: self.run_account_menu_action(identifier, "rewards:jianbao26"))
        menu.add_separator()
        for label, action in (("补齐授权", "authorize"), ("授权与奖励", "rewards_settings"),
                              ("角色管理", "roles"), ("备注与定时", "edit")):
            menu.add_command(label=label, command=lambda action=action: self.run_account_menu_action(identifier, action))
        if self.tree.set(identifier, "credit") != "—":
            menu.add_command(label="查询信用分和黑钻", command=lambda: self.service_action(identifier))
        menu.add_separator()
        menu.add_command(label="删除此账户…", command=lambda: self.run_account_menu_action(identifier, "delete"))
        try:
            menu.tk_popup(x, y)
        finally:
            menu.grab_release()

    def run_account_menu_action(self, identifier, action):
        # 右键执行锁定该行，不能借用批量勾选列表。
        account = next((account for account in self.accounts if account["id"] == identifier), None)
        if account is None:
            return
        if action == "history":
            from desktop_details import show_history
            show_history(self.root, account, self.account_path(account))
            return
        if action == "like":
            from desktop_jianbao_share import show_like_steps
            if self.is_busy(account) or self.updating:
                self.log(f"{account['name']}：请等当前任务结束再打开鉴宝点赞。")
                return
            directory = self.account_path(account)
            session, result = read_account_snapshot(directory)
            try:
                settings = load_config(directory)
            except (OSError, ValueError):
                self.log("无法读取鉴宝配置，请重新保存活动配置。")
                return
            if not show_like_steps(self.root, session, result, settings,
                                   lambda: self.run_account_menu_action(identifier, "run:jianbao26:collect")):
                self.log("鉴宝进度已变化，请单独执行鉴宝核对今日任务。")
            return
        if action == "rewards_settings":
            self.account_rewards(account)
            return
        if action == "authorize":
            self.complete_authorization(account)
            return
        if action == "roles":
            if self.is_busy(account) or self.current or self.queue:
                messagebox.showinfo("账户忙碌", "请等任务结束后再切换角色。", parent=self.root)
                return
            from desktop_roles import show_roles
            show_roles(self.root, self.account_path(account), account["name"], self.refresh)
            return
        self.tree.selection_set(identifier)
        if action in ("run", "login", "website", "assets", "recover") or action.startswith(("run:", "rewards:")):
            self.enqueue(account, action)
            return
        commands = {"edit": self.edit_account,
                    "delete": self.delete_account}
        commands[action]()

    def log(self, message):
        self.logs.configure(state="normal")
        self.logs.insert("end", f"{datetime.now():%H:%M:%S}  {message.rstrip()}\n")
        if int(self.logs.index("end-1c").split(".")[0]) > 2500:
            self.logs.delete("1.0", "500.0")
        self.logs.see("end")
        self.logs.configure(state="disabled")

    def clear_log_display(self):
        self.logs.configure(state="normal")
        self.logs.delete("1.0", "end")
        self.logs.configure(state="disabled")

    def selected_accounts(self):
        identifiers = self.tree.selection()
        return [account for account in self.accounts if account["id"] in identifiers]

    def one_account(self):
        selected = self.selected_accounts()
        if len(selected) != 1:
            messagebox.showinfo("选择账户", "请先选中一个账户", parent=self.root)
            return None
        return selected[0]

    def is_pairing(self):
        return ((self.current and self.current[1] == "pair")
                or any(action == "pair" for _, action in self.queue))

    def is_busy(self, account):
        # 新增账户在扫码后才知道 QQ，期间避免另一个操作修改同一账户。
        return ((self.adding_account is not None and self.adding_account is not account)
                or self.is_pairing()
                or (self.current and self.current[0]["id"] == account["id"])
                or any(queued[0]["id"] == account["id"] for queued in self.queue))

    def account_dialog(self, account):
        if self.is_busy(account):
            messagebox.showinfo("账户忙碌", "请等待该账户操作结束后再编辑", parent=self.root)
            return
        dialog = tk.Toplevel(self.root)
        dialog.title("编辑账户")
        dialog.configure(background=COLORS["background"])
        dialog.resizable(False, False)
        dialog.transient(self.root)
        panel = ttk.Frame(dialog, padding=20)
        panel.pack()
        ttk.Label(panel, text="安排每日任务", style="Title.TLabel").grid(
            row=0, column=0, columnspan=2, sticky="w", pady=(0, 12))
        name = tk.StringVar(value=account["name"])
        schedule = tk.StringVar(value=account["time"])
        enabled = tk.BooleanVar(value=account["enabled"])
        recovery = tk.BooleanVar(value=account.get("recovery", True))
        recovery_time = tk.StringVar(value=account.get("recovery_time", "21:30"))
        ttk.Label(panel, text="账户备注").grid(row=1, column=0, sticky="w", pady=8)
        entry = ttk.Entry(panel, textvariable=name, width=30)
        entry.grid(row=1, column=1, padx=10)
        ttk.Label(panel, text="每日时间 HH:MM").grid(row=2, column=0, sticky="w", pady=8)
        ttk.Entry(panel, textvariable=schedule, width=30).grid(row=2, column=1, padx=10)
        ttk.Checkbutton(panel, text="启用每日定时（电脑本地时间）", variable=enabled).grid(row=3, columnspan=2, pady=10)
        ttk.Checkbutton(panel, text="定时后自动补领", variable=recovery).grid(row=4, column=0, sticky="w")
        ttk.Entry(panel, textvariable=recovery_time, width=30).grid(row=4, column=1, padx=10)
        ttk.Label(panel, text="每天最多补领一次，与全量执行至少间隔 30 分钟。", style="Muted.TLabel").grid(
            row=5, columnspan=2, pady=10, sticky="w")

        def save():
            try:
                title = name.get().strip()
                if not title or len(title) > 40:
                    raise ValueError("账户备注需为 1～40 个字符")
                clock = validate_time(schedule.get().strip())
                updated = dict(account)
                updated.update(name=title, time=clock, enabled=enabled.get(), recovery=recovery.get(),
                               recovery_time=validate_time(recovery_time.get().strip()))
                accounts = [updated if existing is account else existing for existing in self.accounts]
                write_json(self.directory / "accounts.json", accounts)
                self.accounts = accounts
                self.refresh()
                self.tree.selection_set(updated["id"])
                dialog.destroy()
            except (ValueError, OSError) as error:
                messagebox.showerror("无法保存", str(error), parent=dialog)

        ttk.Button(panel, text="保存账户", style="Primary.TButton", command=save).grid(row=6, columnspan=2, pady=8)
        dialog.bind("<Escape>", lambda event: dialog.destroy())
        dialog.grab_set()
        entry.focus_set()

    def add_account(self):
        if self.updating:
            return
        if self.queue or self.adding_account or (self.current and self.current[1] not in PASSIVE):
            messagebox.showinfo("任务进行中", "请等待当前任务结束，再扫码添加账户。", parent=self.root)
            return
        self.adding_account = {"id": uuid.uuid4().hex, "name": "新账户", "enabled": False, "time": "09:00"}
        self.enqueue(self.adding_account, "login")
        self.start_next()

    def finish_account_addition(self, account, success):
        """扫码成功才保存账户；取消或失败不留下空账户。"""
        if self.adding_account is not account:
            return
        path = self.account_path(account)
        try:
            if success:
                session = read_json(path / "session.json")
                if any(not session.get(key) for key in ("uin", "userId", "token")):
                    raise ValueError("登录态不完整")
                target = existing_account(path, session["uin"])
                if target != path:
                    existing = next((item for item in self.accounts if item["id"] == target.name), None)
                    if existing is None:
                        raise ValueError("账户记录已变更")
                    if (path / "roles.json").is_file():
                        from desktop_roles import transfer_roles
                        transfer_roles(path, target)
                    else:
                        write_json(target / "session.json", session, secret=True)
                    self.refresh()
                    self.log(f"已更新账户「{existing['name']}」的登录，保留原有备注、定时和活动配置。")
                    return existing
                account["name"] = str(session.get("nickname") or f"QQ {session['uin']}")[:40]
                updated = [*self.accounts, account]
                write_json(self.directory / "accounts.json", updated)
                self.accounts = updated
                self.refresh()
                self.tree.selection_set(account["id"])
                self.log(f"已添加账户：{account['name']}，可在“备注与定时”中修改备注和执行时间。")
                return account
        except (OSError, ValueError, TypeError) as error:
            self.log(f"账户添加未完成（{type(error).__name__}），请重新扫码。")
        finally:
            if account not in self.accounts:
                try:
                    shutil.rmtree(path, ignore_errors=False)
                except FileNotFoundError:
                    pass
                except OSError:
                    self.log("临时登录文件清理失败，请检查本机文件权限。")
                self.statuses.pop(account["id"], None)
            self.adding_account = None

    def edit_account(self):
        account = self.one_account()
        if account:
            self.account_dialog(account)

    def service_action(self, identifier, kind=None):
        if self.updating or not self.tree.exists(identifier):
            return
        directory = self.directory / "accounts" / identifier
        if kind is None:
            # 右键只刷新查询，不主动打开登录或授权窗口。
            for key in SERVICES:
                cell = self.queries.cells.get((directory, key))
                if cell:
                    self.queries.request(cell)
            self.refresh()
            return

        cell = self.queries.cells.get((directory, kind))
        if not cell or cell.pending:
            return
        if cell.text in ("去授权", "重新登录"):
            self.run_account_menu_action(identifier, "authorize")
            return
        self.queries.request(cell)
        self.refresh()

    def complete_authorization(self, account=None, *, parent=None, on_change=None):
        from desktop_authorization import AuthorizationDialog
        if self.authorization:
            self.authorization.window.lift()
            return self.authorization.window
        if account is None:
            account = self.accounts[0] if len(self.accounts) == 1 else self.one_account()
        if not account or account not in self.accounts or self.updating:
            return
        if self.queue or (self.current and self.current[1] not in PASSIVE):
            messagebox.showinfo("任务进行中", "请等当前任务结束后再补齐授权。", parent=parent or self.root)
            return
        self.authorization = AuthorizationDialog(self, account, parent or self.root, on_change)
        return self.authorization.window

    def activities_changed(self):
        self.last_notice = 0
        self.refresh()

    def configure_activities(self):
        def saved(count):
            self.activities_changed()
            self.log(f"已保存 {count} 项活动，所有现有和新增账户将在下次执行时使用。")

        return show_activity_dialog(self.root, self.directory, self.accounts, saved, self.activities_changed)

    def account_rewards(self, account):
        from activity_account_dialog import show_account_dialog

        if self.is_busy(account):
            messagebox.showinfo("账户忙碌", "请等待任务结束后再更新授权或查看奖励。", parent=self.root)
            return

        def start_action(action):
            if self.is_busy(account) or self.current or self.queue or self.updating:
                return False
            self.enqueue(account, action)
            self.start_next()
            return bool(self.current)

        return show_account_dialog(self.root, self.account_path(account), account["name"], self.activities_changed,
                                   start_action, lambda: self.is_busy(account),
                                   lambda parent, changed: self.complete_authorization(
                                       account, parent=parent, on_change=changed))

    def delete_account(self):
        account = self.one_account()
        if not account:
            return
        if self.is_busy(account):
            messagebox.showinfo("账户忙碌", "请先停止该账户的操作", parent=self.root)
            return
        if not messagebox.askyesno("删除账户", f"删除「{account['name']}」及本机凭证和日志？此操作无法撤销。", parent=self.root):
            return
        try:
            remaining = [existing for existing in self.accounts if existing is not account]
            write_json(self.directory / "accounts.json", remaining)
            self.accounts = remaining
            path = self.account_path(account)
            if path.exists():
                shutil.rmtree(path)
            self.refresh()
        except OSError as error:
            self.refresh()
            messagebox.showerror("删除未完全成功", str(error), parent=self.root)

    def enqueue_selected(self, action):
        accounts = [account for account in self.accounts if account["id"] in self.checked_accounts]
        if not accounts:
            accounts = self.accounts if len(self.accounts) == 1 else self.selected_accounts()
        if not accounts:
            messagebox.showinfo("选择账户", "请选中一个账户，或勾选多个账户批量领奖。", parent=self.root)
        for account in accounts:
            self.enqueue(account, action)

    def enqueue_chronicle_pairing(self):
        if self.updating or self.is_pairing():
            return
        if self.adding_account:
            self.log("请等待扫码添加完成，再配对编年史搭档。")
            return
        accounts = []
        for account in self.accounts:
            session, _ = read_account_snapshot(self.account_path(account))
            if all(session.get(key) for key in ("uin", "userId", "token")):
                accounts.append(account)
        if len(accounts) < 2:
            self.log("配对编年史搭档至少需要两个已扫码登录的本机账户。")
            return
        self.queue.append((accounts[0], "pair"))
        self.log("已安排本机编年史搭档配对，将按添加顺序处理当前没有搭档的账户。")
        self.start_next()
        self.update_checked_controls()

    def enqueue(self, account, action):
        if self.updating:
            self.log("正在更新，暂不启动任务。")
            return
        if action == "assets" and self.assets_refreshing(account["id"]):
            self.log(f"{account['name']}：正在刷新资产，请勿重复点击。")
            return
        if action in ("login", "website", "run", "recover", "assets", "start_tasks") or action.startswith(("run:", "rewards:")):
            # 用户操作优先于排队中的只读刷新，已开始的刷新结束后再执行一次。
            self.queue = deque((a, op) for a, op in self.queue if a != account or op not in PASSIVE)
            running_check = self.current and self.current[0] == account and self.current[1] in PASSIVE
            pending = [op for a, op in self.queue if a == account]
            if not self.is_pairing() and running_check and not pending:
                self.background_reads.pop((account["id"], action), None)
                self.queue.append((account, action))
                next_step = {"website": "打开官网授权", "login": "打开助手登录", "rewards:jianbao26": "打开灵石兑换",
                             "assets": "刷新资产", "recover": "复查补领",
                             "start_tasks": "查看 START 任务"}.get(action, "自动领奖")
                self.log(f"{account['name']}：检查完成后{next_step}")
                return
        if self.is_busy(account):
            if action != "details":
                self.log(f"{account['name']}：已运行或排队，跳过重复点击")
            return
        if action != "login" and not (self.account_path(account) / "session.json").exists():
            self.statuses[account["id"]] = "请先扫码登录"
            self.refresh()
            return
        self.background_reads.pop((account["id"], action), None)
        self.queue.append((account, action))
        if action != "details":
            self.statuses[account["id"]] = "排队中"
        self.refresh()

    def start_next(self):
        if self.current or self.process or not self.queue or self.closing:
            return
        account, action = self.queue.popleft()
        self.refresh_groups = {"daoju"} if action == "daoju_web" else None
        if action == "assets:stale":
            path = self.account_path(account)
            try:
                self.refresh_groups = due_asset_groups(path, load_config(path))
                if not self.refresh_groups:
                    self.statuses.pop(account["id"], None)
                    self.refresh()
                    return
            except (OSError, ValueError, TypeError):
                self.statuses[account["id"]] = "资产记录异常"
                self.log(f"{account['name']}：请检查活动配置和资产记录后手动刷新。")
                self.refresh()
                return
        try:
            self.current = (account, action)
            self.started = time.monotonic()
            self.offset = 0
            self.cancelled = False
            self.launch_future = self.worker_launcher.submit(launch_worker, self.account_path(account), action)
            if action not in ("details", "pair"):
                self.statuses[account["id"]] = "正在启动"
            self.refresh()
        except (OSError, RuntimeError) as error:
            self.current = None
            if action != "pair":
                self.schedule_retry_after[account["id"]] = time.monotonic() + 60
                self.statuses[account["id"]] = "启动失败"
            self.log(f"启动失败：{type(error).__name__}")
            self.finish_account_addition(account, False)
            if self.authorization:
                self.authorization.worker_done(account, action, False)
            self.refresh()

    def poll_worker_launch(self):
        """仅接收已完成的后台启动结果，取消后立即终止迟到的进程。"""
        if self.launch_future is None or not self.launch_future.done():
            return
        future, self.launch_future = self.launch_future, None
        account, action = self.current
        try:
            self.process = future.result()
            if self.cancelled or self.closing:
                self.process.terminate()
            elif action == "pair":
                self.log("正在配对本机编年史搭档")
            elif action != "details":
                states = {"login": "等待扫码", "website": "官网授权中", "run": "领奖中", "check": "检查中",
                          "forum_login": "论坛登录中", "daoju_web": "快捷查聚豆", "rewards": "查看奖励",
                          "recover": "复查待领取项", "assets": "刷新资产", "start_tasks": "查看 START 任务"}
                self.statuses[account["id"]] = states[action.partition(":")[0]]
                self.log(f"{account['name']}：{self.statuses[account['id']]}")
        except OSError as error:
            self.process = self.current = None
            if action != "pair":
                self.schedule_retry_after[account["id"]] = time.monotonic() + 60
                self.statuses[account["id"]] = "启动失败"
            self.log(f"启动失败：{type(error).__name__}")
            self.finish_account_addition(account, False)
            if self.authorization:
                self.authorization.worker_done(account, action, False)
        if self.process and not self.cancelled and not self.closing and (
                action == "recover" or (action == "run" and is_due(account, datetime.now()))):
            field = "last_recovery" if action == "recover" else "last_scheduled"
            account[field] = datetime.now().date().isoformat()
            try:
                self.persist()
            except OSError:
                self.log("定时执行记录保存失败，重启后可能再次执行，请检查文件权限。")
        if not self.closing:
            self.refresh()

    def read_output(self):
        account, action = self.current
        path = worker_log_path(self.account_path(account), action)
        try:
            with path.open("rb") as stream:
                stream.seek(self.offset)
                content = stream.read(64 * 1024)
            # 只消费完整行，防止拆开 UTF-8 汉字。
            end = content.rfind(b"\n") + 1
            if end:
                self.offset += end
                self.log(content[:end].decode("utf-8", errors="replace"))
        except OSError:
            pass

    def after_login(self, account, website_only=False):
        self.set_all_checked(False)
        self.tree.selection_set(account["id"])
        self.details_requested_at[account["id"]] = time.monotonic()
        _, _, result, state, _ = self.account_snapshots[account["id"]]
        if not website_only and result.get("auth_expired"):
            path = self.account_path(account) / "result.json"
            updated = read_json(path)
            updated.pop("auth_expired", None)
            write_json(path, updated, secret=True)
            self.refresh()
        self.log(f"{account['name']}：官网{state}。")
        groups = []
        if not website_only:
            groups.extend(("chronicle", "diamond"))
            self.background_reads[account["id"], "details"] = "details"
        if state == "已验证":
            groups.extend(("phone", "xinyue"))
            settings = load_config(self.account_path(account))
            if not settings["daoju_cookie"]:
                groups.append("daoju")
        self.request_assets(account)
        try:
            clear_grant_errors(self.account_path(account), *groups)
        except (ValueError, OSError):
            self.log("资产历史暂时无法读取，授权结果已保留。")

    def tick(self):
        if self.closing:
            return
        try:
            if self.queries.poll():
                self.last_notice = 0
                self.refresh()
                if self.authorization:
                    self.authorization.refresh()
            self.poll_worker_launch()
            if self.process:
                self.read_output()
                code = self.process.poll()
                interactive = ("login", "website", "forum_login", "daoju_web", "start_tasks")
                limit = 600 if self.current[1].partition(":")[0] in interactive else 7200
                if code is None and time.monotonic() - self.started > limit:
                    self.log("执行超时，正在停止；可检查网络后重新执行")
                    self.stop()
                if code is not None:
                    self.read_output()
                    account, action = self.current
                    status = ("已停止，部分任务可能已完成" if self.cancelled else
                              {0: "已查看 START 任务页", 4: "已关闭 START 页面", MAINTENANCE: "START 维护中"}.get(
                                  code, "START 查看失败，请查看日志") if action == "start_tasks" else
                              "资产已刷新" if action.startswith("assets") and code == 0 else
                              "部分资产待处理，请查看日志" if action.startswith("assets") and code == 1 else
                              "资产刷新失败，请查看日志" if action.startswith("assets") else
                              "助手已登录" if action == "login" and code == 0 else
                              "已取消登录" if action == "login" and code == 4 else
                              "已跳过官网授权" if action == "website" and code == 4 else
                              "已跳过快捷查聚豆" if action == "daoju_web" and code == 4 else
                              "聚豆已更新" if action == "daoju_web" and code == 0 else
                              "任务详情已刷新（未执行任务）" if action == "details" and code == 0 else
                              "完成" if code == 0 else
                              "有待处理项目，请查看日志" if code == 1 and action != "login" else
                              "失败，请查看日志或重新登录")
                    check_login = code == 1 and action.partition(":")[0] in ("run", "details", "check", "recover")
                    single_jianbao = code == 0 and action in ("run:jianbao26", "run:jianbao26:collect")
                    if not self.cancelled and (check_login or single_jianbao):
                        try:
                            match read_json(self.account_path(account) / "result.json"):
                                case {"auth_expired": expired} if check_login and expired:
                                    status = "登录已过期，请扫码更新"
                                case {"activities": [{"id": "jianbao26", "status": str(progress)}]} if single_jianbao:
                                    if progress.startswith("待"):
                                        status = progress
                        except (OSError, ValueError):
                            pass
                    if action == "pair":
                        self.log(f"本机编年史搭档配对：{status}")
                    elif action != "details" or code != 0:
                        self.statuses[account["id"]] = f"{datetime.now():%H:%M} {status}"
                    elif any(word in self.statuses.get(account["id"], "") for word in ("登录已过期", "扫码更新", "刷新任务", "任务详情已刷新")):
                        self.statuses.pop(account["id"], None)
                    if action != "pair" and (action != "details" or code != 0 or self.cancelled):
                        self.log(f"{account['name']}：{status}")
                    login_account = self.finish_account_addition(account, action == "login" and code == 0 and not self.cancelled)
                    for filename in ("qq_oauth.json", "qr_state.json", "qr_login.png"):
                        (self.account_path(account) / filename).unlink(missing_ok=True)
                    self.process = self.current = None
                    self.last_notice = 0
                    self.refresh()
                    if action == "website" and code == 0 and not self.cancelled:
                        self.after_login(account, website_only=True)
                    if action == "login" and code == 0 and not self.cancelled:
                        target = login_account or (account if account in self.accounts else None)
                        if target:
                            self.after_login(target)
                    if self.authorization:
                        self.authorization.worker_done(account, action, code == 0 and not self.cancelled,
                                                       skipped=action in ("website", "daoju_web") and code == 4 and not self.cancelled)
            now = datetime.now()
            if not self.last_notice or time.monotonic() - self.last_notice >= 60:
                from desktop_notices import homepage_notice
                self.last_notice = time.monotonic()
                try:
                    self.notice_text.set(homepage_notice(self))
                except (OSError, ValueError, TypeError, KeyError, tk.TclError):
                    self.notice_text.set("暂时无法刷新提醒，请检查活动配置")
            for account in self.accounts:
                if (self.updating or self.is_busy(account) or not account["enabled"]
                        or time.monotonic() < self.schedule_retry_after.get(account["id"], 0)
                        or self.root.grab_current() is not None):
                    continue
                result = self.account_snapshots[account["id"]][2]
                if is_due(account, now):
                    if (self.account_path(account) / "session.json").exists():
                        self.enqueue(account, "run")
                elif recovery_due(account, result, now) and (self.account_path(account) / "session.json").exists():
                    self.enqueue(account, "recover")
            self.start_background_read()
            self.start_next()
            running = "无"
            if self.current and self.current[1] != "details":
                account, action = self.current
                running = "编年史搭档配对" if action == "pair" else account["name"]
            waiting = sum(action != "details" for _, action in self.queue)
            self.notice.set(f"运行中：{running}    排队：{waiting}    当前电脑时间：{now:%Y-%m-%d %H:%M:%S}")
        except (OSError, ValueError, tk.TclError) as error:
            self.log(f"操作异常：{type(error).__name__}，请检查本机文件权限")
        finally:
            self.root.after(300, self.tick)

    def stop(self):
        self.background_reads.clear()
        for account, action in self.queue:
            if action == "pair":
                continue
            self.statuses[account["id"]] = "已取消排队"
            # 停止后当天不再自动入队，次日照常执行。
            if account["enabled"] and action == "run":
                account["last_scheduled"] = datetime.now().date().isoformat()
            if account["enabled"] and action in ("run", "recover"):
                account["last_recovery"] = datetime.now().date().isoformat()
        self.queue.clear()
        if self.current:
            account, action = self.current
            if action == "run" and is_due(account, datetime.now()):
                account["last_scheduled"] = datetime.now().date().isoformat()
            if account["enabled"] and action in ("run", "recover"):
                account["last_recovery"] = datetime.now().date().isoformat()
            self.cancelled = True
        if self.process and self.process.poll() is None:
            self.process.terminate()
        try:
            self.persist()
        except OSError:
            self.log("停止状态保存失败，请检查本机文件权限")
        self.refresh()

    def close(self):
        if self.closing:
            return
        if self.updating:
            messagebox.showinfo("正在更新", "请等待下载和校验完成。", parent=self.root)
            return
        if self.current or self.process or self.queue or any(account["enabled"] for account in self.accounts):
            if not messagebox.askyesno("退出程序", "退出会停止当前任务与后续定时。需要后台运行时请选择最小化。确定退出？", parent=self.root):
                return
        self.stop()
        self.closing = True
        self.close_deadline = time.monotonic() + 3
        self.finish_close()

    def finish_close(self):
        """退出时轮询子进程，避免主线程 wait 使窗口未响应。"""
        self.poll_worker_launch()
        if self.launch_future is not None:
            self.root.after(100, self.finish_close)
            return
        if self.process:
            if self.process.poll() is None:
                if time.monotonic() >= self.close_deadline:
                    try:
                        self.process.kill()
                    except OSError:
                        pass
                self.root.after(100, self.finish_close)
                return
            for filename in ("qq_oauth.json", "qr_state.json", "qr_login.png"):
                (self.account_path(self.current[0]) / filename).unlink(missing_ok=True)
            self.finish_account_addition(self.current[0], False)
        self.worker_launcher.shutdown(wait=False)
        self.root.destroy()


def launch():
    root = tk.Tk()
    root.withdraw()
    directory = data_directory()
    lock = None
    try:
        directory.mkdir(parents=True, exist_ok=True)
        lock = open(directory / "desktop.lock", "a+b")
        lock.seek(0)
        if os.name == "nt":
            import msvcrt
            if not lock.read(1):
                lock.write(b"0")
                lock.flush()
            lock.seek(0)
            msvcrt.locking(lock.fileno(), msvcrt.LK_NBLCK, 1)
        else:
            import fcntl
            fcntl.flock(lock.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
        accounts = load_accounts(directory / "accounts.json")
        from desktop_update_dialog import check_on_startup
        app = DesktopApp(root, directory, accounts)
        if not app.background.start_hidden():
            root.deiconify()
            check_on_startup(app)
        root.mainloop()
        return 0
    except (OSError, ValueError, KeyError, TypeError) as error:
        if isinstance(error, OSError) and restore_existing():
            root.destroy()
            return 0
        messagebox.showerror("无法启动", f"程序可能已运行，或本机配置无法读取。\n"
                             f"请检查：{directory}\n错误类型：{type(error).__name__}\n"
                             "配置文件会保留，不会自动覆盖。", parent=root)
        root.destroy()
        return 2
    finally:
        if lock:
            lock.close()
