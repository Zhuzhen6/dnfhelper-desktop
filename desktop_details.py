"""选中账户的本地角色信息与最近一次任务结果。Created by 朱圳。"""
from tkinter import StringVar, ttk

from desktop_storage import read_json
from desktop_overview import ASSET_GROUPS, ASSET_STATES, FIELDS, asset_cells, read_overview
from activity_catalog import available_activities, custom_activity_catalog
from activity_chronicle import PARTNER_STATUS_FILE
from activity_config import SHARED_FILE, load_config
from activity_rules import load_rules, rules_directory
from activity_tasks import activity_task_rows
from desktop_theme import COLORS, attach_text_tooltip, attach_tree_tooltips
from desktop_tasks import OBSOLETE_TOPIC_TASK_ID


def _file_signature(path):
    try:
        metadata = path.stat()
        return metadata.st_mtime_ns, metadata.st_ctime_ns, metadata.st_size, metadata.st_ino
    except OSError:
        return None


def snapshot_signature(directory):
    """原子替换后的文件元数据变化才重新读取和解密。"""
    return tuple(_file_signature(directory / filename) for filename in
                 ("session.json", "result.json", "activity_settings.json", PARTNER_STATUS_FILE))


def _activity_signature(enabled, rules):
    active = available_activities().keys() | custom_activity_catalog(rules=rules).keys()
    custom = [key for key in enabled if key.startswith("custom_")]
    files = ()
    if custom:
        root = rules_directory()
        files = tuple(_file_signature(root / (key + ".json")) for key in custom)
    return active.intersection(enabled), files


def read_account_snapshot(directory):
    """只读取本机保存的信息，切换账户时不触发网络请求。"""
    values = []
    for filename in ("session.json", "result.json"):
        try:
            value = read_json(directory / filename)
            values.append(value if isinstance(value, dict) else {})
        except (OSError, ValueError):
            values.append({})
    session, result = values
    # 旧结果会保留到下次执行，缓存中的失效任务也不能计入完成率。
    if "tasks" in result:
        result["tasks"] = [task for task in result["tasks"]
                           if task.get("id") != OBSOLETE_TOPIC_TASK_ID]
    obsolete_prefix = f"{OBSOLETE_TOPIC_TASK_ID} "
    if "pending" in result:
        result["pending"] = [message for message in result["pending"]
                             if not str(message).startswith(obsolete_prefix)]
    activity_tasks = result.get("activity_tasks", {})
    if "chronicle" in activity_tasks:
        activity_tasks["chronicle"] = [row for row in activity_tasks["chronicle"]
                                       if not row["action"].startswith(obsolete_prefix)]
    return session, result


def compact_assets(row, settings, *, refreshing=False):
    cells = asset_cells(row, settings, refreshing=refreshing)
    team = ASSET_GROUPS["xinyue"]
    if len({cells[k] for k in team}) == 1:
        membership = f"心悦 {cells['xinyue_level']}"
    else:
        level = cells["xinyue_level"]
        membership = f"心悦 {level}" if level in ASSET_STATES else level
        membership += "".join(f"  ·  {FIELDS[k]} {cells[k]}" for k in team[1:])
    balances = "  ·  ".join(f"{FIELDS[k]} {cells[k]}" for k in ("fragments", "phone_points", "daoju", "diamond"))
    previous = any(cells[k] in ASSET_STATES for k in row["assets"] if k in cells)
    hint = "  ·  上次余额和时间见“资产与收益”" if previous else ""
    return f"{hint}\n{membership}\n{balances}"


class AccountDetails:
    def __init__(self, parent):
        self.display_signature = None
        self.watch = None
        self.frame = ttk.Frame(parent, style="Panel.TFrame", padding=18)
        ttk.Label(self.frame, text="账户详情", style="Section.TLabel").pack(anchor="w")
        self.identity = StringVar(value="选择一个账户，查看角色与任务结果。")
        self.identity_label = ttk.Label(self.frame, textvariable=self.identity, style="Hint.TLabel",
                                        wraplength=438, justify="left")
        self.identity_label.pack(fill="x", pady=(10, 12))
        attach_text_tooltip(self.identity_label, self.identity.get)
        ttk.Separator(self.frame, orient="horizontal").pack(fill="x", pady=(0, 14))
        ttk.Label(self.frame, text="已选活动任务详情", style="Section.TLabel").pack(anchor="w", pady=(0, 8))
        self.note = StringVar(value="选择账户后自动刷新任务详情。")
        self.note_label = ttk.Label(self.frame, textvariable=self.note, style="Hint.TLabel",
                                    wraplength=438, justify="left")
        self.note_label.pack(side="bottom", fill="x", pady=(12, 0))
        attach_text_tooltip(self.note_label, self.note.get)
        table = ttk.Frame(self.frame, style="Surface.TFrame")
        table.pack(fill="both", expand=True)
        columns = ("my_exp", "my_status", "partner_exp", "partner_status")
        style = ttk.Style(parent)
        style.configure("ActivityTasks.Treeview.Heading", padding=(6, 10))
        self.tasks = ttk.Treeview(table, columns=columns, show="tree headings", height=9,
                                  style="ActivityTasks.Treeview")
        self.tasks.heading("#0", text="活动 / 任务", anchor="w")
        self.tasks.column("#0", width=184, minwidth=140, stretch=True)
        self.tasks.tag_configure("activity", background=COLORS["accent_soft"], foreground=COLORS["accent_text"])
        self.tasks.tag_configure("done", foreground=COLORS["success"])
        self.tasks.tag_configure("pending", foreground=COLORS["warning"])
        self.tasks.tag_configure("unfinished", foreground=COLORS["muted"])
        for key, title, width in zip(columns, ("我的经验", "我的状态", "队友经验", "队友状态"),
                                     (64, 70, 64, 70)):
            self.tasks.heading(key, text=title, anchor="w")
            self.tasks.column(key, width=width, minwidth=width, stretch=False)
        self.tasks.pack(fill="both", expand=True)
        attach_tree_tooltips(self.tasks)
        self.frame.bind("<Configure>", self._resize_wrap, add="+")
        self.frame.after(2000, self._check_activities)

    def _resize_wrap(self, event):
        width = max(240, event.width - 40)
        self.identity_label.configure(wraplength=width)
        self.note_label.configure(wraplength=width)

    def _check_activities(self):
        """只观察当前选中账户，开放期或已选规则变化后再重建详情。"""
        self.frame.after(2000, self._check_activities)
        if self.watch is None:
            return
        account, directory, enabled, rules, signature, refreshing = self.watch
        if _activity_signature(enabled, rules) != signature:
            self.display_signature = None
            self.show(account, directory, refreshing=refreshing)

    def show(self, account, directory=None, *, refreshing=False):
        signature = (tuple(sorted(account.items())), snapshot_signature(directory),
                     _file_signature(directory.parent.parent / SHARED_FILE),
                     _file_signature(directory / "overview.json"), refreshing) if account else None
        if signature == self.display_signature:
            return
        self.display_signature = signature
        self.watch = None
        expanded = {self.tasks.item(group, "text"): self.tasks.item(group, "open")
                    for group in self.tasks.get_children()}
        self.tasks.delete(*self.tasks.get_children())
        if account is None:
            self.identity.set("选择一个账户，查看角色与任务结果。")
            self.note.set("多选时可批量执行，详情只显示单个账户。")
            return
        session, result = read_account_snapshot(directory)
        config = None
        try:
            config = load_config(directory)
            balances = compact_assets(read_overview(directory), config, refreshing=refreshing)
        except (ValueError, OSError):
            balances = "\n无法读取资产，请检查账户配置"
        self.identity.set(
            f"{account['name']}    QQ  {session.get('uin') or '未登录'}\n"
            f"角色  {session.get('roleName') or '待同步'}    等级  {session.get('roleLevel') or '—'}\n"
            f"区服  {session.get('serverName') or '待同步'}\n"
            f"编年等级  {result.get('level') or '—'}    经验  {result.get('exp_total') if result.get('exp_total') is not None else '—'}\n"
            f"每日定时  {account['time'] if account['enabled'] else '未开启'}{balances}")
        expired = result.get("auth_expired") or any(
            "-30003" in str(message) or "auth verification failed" in str(message)
            for message in result.get("pending", []))
        if config is None:
            self.note.set("活动配置读取失败，请重新保存活动配置。")
            return
        try:
            enabled = config["enabled"]
            rules = load_rules() if any(key.startswith("custom_") for key in enabled) else {}
            self.watch = (account, directory, enabled, rules, _activity_signature(enabled, rules), refreshing)
            rows = activity_task_rows(config, result, rules=rules)
            group = ""
            for values in rows:
                status = values[2]
                if status == "活动":
                    group = self.tasks.insert("", "end", text=values[0], open=expanded.get(values[0], True),
                                              tags=("activity",), values=("", "", "", ""))
                    continue
                tag = ("done" if status in ("已领取", "完成") else
                       "pending" if status in ("待领取", "待处理", "待点赞", "待分享", "待核对") else "unfinished")
                self.tasks.insert(group, "end", text=values[0], tags=(tag,), values=values[1:])
        except (OSError, ValueError):
            self.note.set("活动配置读取失败，请重新保存活动配置。")
            return
        pending = len(result.get("pending", []))
        self.note.set(f"更新于 {result.get('tasks_updated_at', '未知')}，{pending} 项待处理。"
                      if "tasks" in result else "已列出所选活动计划；待查询不代表已完成。")
        if not rows:
            self.note.set("当前没有已选的开放活动，请在首页“活动配置”中勾选。")
        if expired:
            self.note.set("助手登录已过期，请点击“补齐授权”。")
        elif session.get("roleConfirmed") is False:
            self.note.set("未能确认主角色，请右键账户打开“角色管理”，选择本机首选角色。")


def show_history(parent, account, directory):
    """只展示当前账户最近 30 次执行的状态，不展示原始响应。"""
    from tkinter import Toplevel
    _, result = read_account_snapshot(directory)
    window = Toplevel(parent)
    window.title(f"执行记录 · {account['name']}")
    window.transient(parent)
    window.geometry("640x420")
    panel = ttk.Frame(window, padding=16)
    panel.pack(expand=True, fill="both")
    history = result.get("history", [])
    title = "最近 30 次执行" if history else "还没有执行记录"
    ttk.Label(panel, text=title, style="Section.TLabel").pack(anchor="w", pady=(0, 10))
    ttk.Button(panel, text="关闭", command=window.destroy).pack(side="bottom", anchor="e", pady=(10, 0))
    tree = ttk.Treeview(panel, columns=("status",), show="tree headings")
    tree.heading("#0", text="执行时间 / 活动", anchor="w")
    tree.heading("status", text="结果", anchor="w")
    tree.column("status", width=160, stretch=False)
    scroll = ttk.Scrollbar(panel, orient="vertical", command=tree.yview)
    tree.configure(yscrollcommand=scroll.set)
    scroll.pack(side="right", fill="y")
    tree.pack(fill="both", expand=True)
    attach_tree_tooltips(tree)
    for index, entry in enumerate(history):
        status = f"{entry['pending']} 项待处理" if entry["pending"] else "执行完成"
        label = entry["at"] + (" · 补领" if entry.get("action") == "recover" else "")
        group = tree.insert("", "end", text=label, open=index == 0, values=(status,))
        for item in entry["activities"]:
            tree.insert(group, "end", text=item["name"], values=(item["status"],))
    window.bind("<Escape>", lambda event: window.destroy())
    window.grab_set()
    return window
