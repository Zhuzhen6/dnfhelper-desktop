"""本机单个账户的授权、奖励与心悦搭档。"""
import tkinter as tk
from tkinter import messagebox, ttk

from activity_catalog import available_activities
from activity_config import load_config, save_team_preferences
from activity_login import website_status
from desktop_storage import read_json
from desktop_theme import COLORS


def show_account_dialog(parent, directory, name, on_change=None, start_action=None, busy=lambda: False,
                        authorize=None):
    try:
        config = load_config(directory)
        session = read_json(directory / "session.json")
        if not isinstance(session, dict) or not session.get("uin"):
            raise ValueError
    except (OSError, ValueError):
        messagebox.showerror("读取失败", "请检查该账户的登录状态和本机配置后重试。", parent=parent)
        return

    window = tk.Toplevel(parent)
    window.withdraw()
    window.title(f"授权与奖励 · {name}")
    window.resizable(False, False)
    window.configure(background=COLORS["background"])
    window.transient(parent)
    body = ttk.Frame(window, padding=20)
    body.pack(fill="both", expand=True)
    ttk.Label(body, text="授权与奖励", style="Title.TLabel").pack(anchor="w")
    ttk.Label(body, text=f"{name}    QQ {session['uin']}", style="Muted.TLabel",
              wraplength=530).pack(anchor="w", pady=(4, 6))

    def section(title):
        panel = ttk.Frame(body, style="Panel.TFrame", padding=14)
        panel.pack(fill="x", pady=(10, 0))
        ttk.Label(panel, text=title, style="Section.TLabel").pack(anchor="w", pady=(0, 8))
        return panel

    login = section("登录与授权")
    status = tk.StringVar(window)
    ttk.Label(login, textvariable=status, style="Hint.TLabel", wraplength=520).pack(anchor="w", pady=(0, 8))
    controls = ttk.Frame(login, style="Surface.TFrame")
    controls.pack(fill="x")
    buttons = []

    active = available_activities()

    def refresh_login():
        try:
            result = read_json(directory / "result.json")
        except (OSError, ValueError):
            result = {}
        current = load_config(directory)
        state = website_status(current, result if isinstance(result, dict) else {})
        updated = current["web_authorized_at"]
        status.set(f"官网{state}" + (f" · {updated}" if updated else ""))

    def open_action(button, action):
        if not start_action or not start_action(action):
            messagebox.showinfo("暂时无法打开", "请先登录助手，等当前任务结束后重试。", parent=window)
            return
        label = button.cget("text")
        for item in buttons:
            item.configure(state="disabled")
        button.configure(text="处理中…")

        def poll():
            if busy():
                window.after(300, poll)
                return
            button.configure(text=label)
            for item in buttons:
                item.configure(state="normal")
            refresh_login()
            if on_change:
                on_change()

        window.after(300, poll)

    def add_button(row, text, action):
        button = ttk.Button(row, text=text)
        command = action if callable(action) else lambda: open_action(button, action)
        button.configure(command=command)
        button.pack(side="left", padx=(0, 8))
        buttons.append(button)
        return button

    add_button(controls, "补齐授权", lambda: authorize(window, refresh_login))
    refresh_login()
    rewards = section("奖励与自动计划")
    reward_row = ttk.Frame(rewards, style="Surface.TFrame")
    reward_row.pack(fill="x")
    for key, title in (("chronicle", "碎片兑换与抽奖"), ("phone", "积分兑换"),
                       ("daoju", "聚豆兑换"), ("xinyue", "心悦余额与抽奖"), ("jianbao26", "灵石兑换")):
        if key in active:
            add_button(reward_row, title, "rewards:" + key)
    ttk.Label(rewards, text="自动兑换与抽奖需在对应奖励窗口单独确认，仅对当前账户生效。",
              style="Hint.TLabel").pack(anchor="w", pady=(8, 0))

    team = section("心悦 · 荣耀镖局搭档")
    partners = {"": "自动匹配本机账号"}
    try:
        for entry in read_json(directory.parent.parent / "accounts.json"):
            if entry["id"] != directory.name:
                partners[entry["id"]] = f"{len(partners)} · {entry['name']}"
    except (OSError, ValueError, KeyError, TypeError):
        pass
    fixed = config["xinyue_partner"]
    if fixed and fixed not in partners:
        partners[fixed] = "原搭档不可用，请重新选择"
    team_row = ttk.Frame(team, style="Surface.TFrame")
    team_row.pack(fill="x")
    partner = tk.StringVar(window, value=partners[fixed])
    picker = ttk.Combobox(team_row, state="readonly", width=22, values=list(partners.values()),
                          textvariable=partner)
    picker.pack(side="left", fill="x", expand=True)
    ttk.Label(team_row, text="或邀请码", style="Hint.TLabel").pack(side="left", padx=10)
    invitation = tk.StringVar(window, value=config["xinyue_invitation"])
    code_box = ttk.Entry(team_row, textvariable=invitation, width=20)
    code_box.pack(side="left")
    hint = ("固定搭档需双方互选。加入指定队伍时，请填写以 DNF 开头的邀请码。"
            if "xinyue" in config["enabled"] and config["xinyue_auto_team"]
            else "搭档偏好可先保存。在首页“活动配置”开启心悦和自动组队后生效。")
    ttk.Label(team, text=hint, style="Hint.TLabel", wraplength=520).pack(anchor="w", pady=(8, 0))

    def update_team(*args):
        code_box.configure(state="normal" if partner.get() == partners[""] else "disabled")
        picker.configure(state="disabled" if invitation.get().strip() else "readonly")

    partner.trace_add("write", update_team)
    invitation.trace_add("write", update_team)
    update_team()

    def save():
        try:
            if picker.current() < 0:
                raise ValueError("请重新选择心悦搭档")
            save_team_preferences(directory, list(partners)[picker.current()], invitation.get().strip())
        except (ValueError, OSError) as error:
            messagebox.showerror("保存失败", str(error), parent=window)
            return
        if on_change:
            on_change()
        window.destroy()

    footer = ttk.Frame(body)
    footer.pack(fill="x", pady=(14, 0))
    buttons.append(ttk.Button(footer, text="保存搭档设置", style="Primary.TButton", command=save))
    buttons[-1].pack(side="right")
    ttk.Button(footer, text="关闭", command=window.destroy).pack(side="right", padx=8)
    window.bind("<Escape>", lambda event: window.destroy())
    window.update_idletasks()
    window.geometry(f"{window.winfo_reqwidth()}x{window.winfo_reqheight()}")
    window.deiconify()
    window.grab_set()
    window.focus_set()
    return window
