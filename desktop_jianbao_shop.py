"""桌面助手内的单账户灵石兑换，仅支持本人确认后兑换一件。"""
import tkinter as tk
from concurrent.futures import ThreadPoolExecutor
from tkinter import messagebox, ttk

from activity_catalog import ACTIVITIES, available_activities
from activity_http import ActivityError, ActivityHttp
from activity_jianbao import KEY, query_shop, redeem_stone
from desktop_overview import record_assets
from desktop_storage import read_json
from desktop_theme import COLORS, apply_theme, attach_text_tooltip, attach_tree_tooltips


class StoneShop:
    def __init__(self, root, directory, http, executor):
        self.root, self.directory = root, directory
        self.http, self.executor = http, executor
        self.session = read_json(directory / "session.json")
        self.items = {}
        self.balance = 0
        self.busy = self.submitting = self.failed = False
        self.account = (f"QQ 尾号 {str(self.session.get('uin', ''))[-4:]}   ·   "
                        f"{self.session.get('serverName', '')}   {self.session.get('roleName', '')}")
        root.title("登仙录·鉴宝 · 灵石兑换")
        panel = ttk.Frame(root, padding=20)
        panel.pack(fill="both", expand=True)
        heading = ttk.Frame(panel)
        heading.pack(fill="x")
        ttk.Label(heading, text="灵石兑换", style="Title.TLabel").pack(side="left")
        self.balance_text = tk.StringVar(root, value="正在查询余额…")
        ttk.Label(heading, textvariable=self.balance_text, style="Badge.TLabel",
                  foreground=COLORS["accent"]).pack(side="right")
        account_label = ttk.Label(panel, text=self.account, style="Muted.TLabel")
        account_label.pack(anchor="w", pady=(4, 16))
        attach_text_tooltip(account_label)
        cols = ("name", "price", "used", "stock", "status")
        self.table = ttk.Treeview(panel, columns=cols, show="headings", height=8, selectmode="browse")
        for col, title, width in zip(cols, ("奖品", "所需灵石", "已兑 / 限购", "剩余库存", "状态"),
                                    (312, 104, 118, 116, 124)):
            anchor = "w" if col == "name" else "center"
            self.table.heading(col, text=title, anchor=anchor)
            self.table.column(col, width=width, minwidth=width, stretch=col == "name", anchor=anchor)
        self.table.tag_configure("ready", foreground=COLORS["success"])
        self.table.tag_configure("unavailable", foreground=COLORS["muted"])
        self.table.pack(fill="both", expand=True)
        attach_tree_tooltips(self.table)
        self.table.bind("<<TreeviewSelect>>", self.select)
        self.hint = tk.StringVar(root)
        hint_label = ttk.Label(panel, textvariable=self.hint, wraplength=750)
        hint_label.pack(fill="x", pady=(14, 16))
        attach_text_tooltip(hint_label, self.hint.get)
        controls = ttk.Frame(panel)
        controls.pack(fill="x")
        self.reload = ttk.Button(controls, text="刷新", command=self.refresh)
        self.reload.pack(side="left")
        ttk.Label(controls, text=f"活动至 {ACTIVITIES[KEY][1][:10]}，自动任务不兑换灵石。",
                  style="Muted.TLabel").pack(side="left", padx=12)
        self.submit = ttk.Button(controls, text="确认兑换", style="Primary.TButton", command=self.confirm)
        self.submit.pack(side="right")
        self.cancel = ttk.Button(controls, text="关闭", command=self.close)
        self.cancel.pack(side="right", padx=8)
        root.protocol("WM_DELETE_WINDOW", self.close)
        root.bind("<Escape>", self.close)
        root.update_idletasks()
        root.minsize(panel.winfo_reqwidth(), panel.winfo_reqheight())
        self.refresh()

    def close(self, event=None):
        if not self.submitting:
            self.root.destroy()

    def selected(self):
        selection = self.table.selection()
        return self.items.get(selection[0]) if selection else None

    def select(self, event=None):
        item = self.selected()
        self.submit.configure(state="normal" if not self.busy and item and item.available else "disabled")
        if self.busy or not item:
            return
        if item.available:
            self.hint.set(f"兑换「{item.name}」将扣除 {item.cost:,} 灵石，剩余 {self.balance - item.cost:,} 灵石。")
        else:
            suffix = " 灵石" if item.status.startswith("还差") else ""
            self.hint.set(f"「{item.name}」{item.status}{suffix}。")

    def refresh(self):
        if not self.busy:
            self.start()

    def confirm(self):
        item = self.selected()
        if self.busy or not item or not item.available:
            return
        prompt = (f"{self.account}\n\n兑换「{item.name}」× 1\n"
                  f"扣除 {item.cost:,} 灵石，剩余 {self.balance - item.cost:,} 灵石。\n\n确认兑换？")
        if messagebox.askyesno("确认灵石兑换", prompt, default="no", parent=self.root):
            self.start(item)

    def start(self, item=None):
        if self.busy:
            return
        self.busy, self.submitting = True, item is not None
        self.reload.configure(state="disabled")
        self.submit.configure(state="disabled")
        self.cancel.configure(state="disabled" if item else "normal")
        self.hint.set("正在核对价格并提交兑换，请勿重复操作…" if item else "正在查询官方奖品和库存…")
        selected = self.table.selection()
        self.table.selection_remove(*selected)
        self.items = {}
        future = (self.executor.submit(redeem_stone, self.http, self.directory, self.session, item, self.balance)
                  if item else self.executor.submit(query_shop, self.http, self.session))

        def finish():
            if not future.done():
                self.root.after(100, finish)
                return
            self.busy = self.submitting = False
            self.reload.configure(state="normal")
            self.cancel.configure(state="normal")
            try:
                result = future.result()
            except Exception as error:
                self.failed = True
                self.table.delete(*self.table.get_children())
                self.balance_text.set("余额待核对")
                message = str(error) if isinstance(error, ActivityError) else (
                    "兑换结果未确认，请核对记录，勿重复提交" if item else "无法获取奖品，请检查网络和助手登录后刷新")
                self.hint.set(message)
                print(f"[灵石兑换] {message}", flush=True)
                return
            self.failed = False
            if item:
                self.balance = result
                receipt = f"灵石兑换 · {item.name} × 1 · 扣除 {item.cost:,} 灵石"
                print(f"{receipt}，剩余 {result:,} 灵石。", flush=True)
                try:
                    record_assets(self.directory, {}, [receipt])
                except (OSError, ValueError, TypeError):
                    print("兑换已确认，本机回执未保存，请核对官方记录。", flush=True)
                self.table.delete(*self.table.get_children())
                self.table.insert("", "end", values=(item.name, f"{item.cost:,}",
                                  f"{item.used + 1} / {item.limit}", "待刷新", "兑换成功"), tags=("ready",))
                self.hint.set(f"已兑换「{item.name}」× 1。再次兑换前请刷新。")
            else:
                self.balance, self.items = result
                self.table.delete(*self.table.get_children())
                rows = sorted(self.items.values(), key=lambda row: (not row.available, row.cost))
                for reward in rows:
                    self.table.insert("", "end", iid=reward.key,
                                      values=(reward.name, f"{reward.cost:,}", f"{reward.used} / {reward.limit}",
                                              f"{reward.stock:,}", reward.status),
                                      tags=("ready" if reward.available else "unavailable",))
                if rows[0].available:
                    self.hint.set("选择一件奖品，确认后才会扣除灵石。")
                else:
                    self.hint.set("当前没有可兑换的奖品。选择奖品可查看原因。")
                if selected and selected[0] in self.items:
                    self.table.selection_set(selected[0])
                    self.table.see(selected[0])
            self.balance_text.set(f"可用灵石   {self.balance:,}")

        self.root.after(100, finish)


def show_stone_shop(directory):
    if KEY not in available_activities():
        raise ActivityError("鉴宝活动不在开放期")
    root = tk.Tk()
    apply_theme(root)
    http = ActivityHttp()
    try:
        with ThreadPoolExecutor(max_workers=1) as executor:
            shop = StoneShop(root, directory, http, executor)
            root.mainloop()
            return int(shop.failed)
    finally:
        http.session.close()
