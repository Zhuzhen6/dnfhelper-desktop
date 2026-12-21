"""仅通过扫码授权的账户活动选择。Created by 朱圳。"""
import tkinter as tk
import webbrowser
from tkinter import filedialog, messagebox, ttk

import activity_rules
from activity_catalog import (ACTIVITIES, WEB_ACTIVITIES, available_activities,
                              available_all_activities, available_portals, beijing_now)
from activity_login import website_status
from activity_config import load_config, save_config, save_daoju_authorization, save_web_authorization
from activity_rule_dialog import show_rule_editor
from activity_sniffer import show_sniffer_dialog
from desktop_storage import read_json
from desktop_theme import COLORS, create_checkbox_images


def show_activity_dialog(parent, directory, name, on_change=None):
    try:
        config = load_config(directory)
    except (ValueError, OSError) as error:
        messagebox.showerror("读取失败", str(error), parent=parent)
        return
    window = tk.Toplevel(parent)
    window.withdraw()
    window.title(f"活动配置 · {name}")
    window.geometry(f"820x{min(900, max(600, window.winfo_screenheight() - 100))}")
    window.minsize(760, 600)
    window.configure(background=COLORS["background"])
    window.transient(parent)
    heading = ttk.Frame(window, padding=(24, 20, 24, 0))
    heading.pack(fill="x")
    ttk.Label(heading, text="活动配置", style="Title.TLabel").pack(side="left")
    ttk.Label(heading, text=name, style="Badge.TLabel").pack(side="right", pady=8)
    ttk.Label(window, text="手动领奖和每日定时共用勾选项。道聚城和免费抽奖默认关闭。",
              style="Muted.TLabel").pack(anchor="w", padx=24, pady=(8, 16))
    footer = ttk.Frame(window, padding=(24, 12, 24, 16))
    footer.pack(side="bottom", fill="x")
    content = ttk.Frame(window)
    content.pack(fill="both", expand=True, padx=16)
    canvas = tk.Canvas(content, background=COLORS["background"], highlightthickness=0,
                       borderwidth=0, yscrollincrement=20)
    scroll = ttk.Scrollbar(content, orient="vertical", command=canvas.yview)
    scroll.pack(side="right", fill="y")
    canvas.configure(yscrollcommand=scroll.set)
    canvas.pack(side="left", fill="both", expand=True)
    panel = ttk.Frame(canvas, padding=16, style="Panel.TFrame")
    panel_item = canvas.create_window((0, 0), window=panel, anchor="nw")
    panel.bind("<Configure>", lambda event: canvas.configure(scrollregion=canvas.bbox("all")))
    canvas.bind("<Configure>", lambda event: canvas.itemconfigure(panel_item, width=event.width))

    def scroll_content(event):
        if canvas.yview() != (0.0, 1.0):
            if getattr(event, "num", None) in (4, 5):
                amount = -1 if event.num == 4 else 1
            elif not event.delta:
                return
            else:
                amount = -int(event.delta / 120) if abs(event.delta) >= 120 else (-1 if event.delta > 0 else 1)
            canvas.yview_scroll(amount, "units")
        return "break"

    window.bind("<MouseWheel>", scroll_content)
    window.bind("<Button-4>", scroll_content)
    window.bind("<Button-5>", scroll_content)
    def authorization_text():
        if not config["web_cookie"]:
            return "○ 未授权 · 官网类活动需扫码授权"
        try:
            result = read_json(directory / "result.json")
        except (OSError, ValueError):
            result = {}
        state = website_status(config, result)
        updated = config["web_authorized_at"]
        return f"官网授权{state}" + (f" · {updated}" if updated else "")

    authorization_status = tk.StringVar(value=authorization_text())
    authorization = ttk.Frame(panel, style="Surface.TFrame")
    authorization.pack(fill="x", pady=(0, 14))
    authorization_label = ttk.Label(authorization, textvariable=authorization_status, style="Hint.TLabel",
                                    foreground=COLORS["muted"])
    authorization_label.pack(side="left")

    def authorize_web(daoju=False):
        try:
            session = read_json(directory / "session.json")
        except (ValueError, OSError):
            session = {}
        if not session.get("uin"):
            messagebox.showinfo("请先登录", "请先为该账户扫码登录助手。", parent=window)
            return
        from activity_web_login import show_web_login

        def received(cookie):
            if daoju:
                save_daoju_authorization(directory, cookie)
                config.update(load_config(directory))
                variables["daoju"].set(True)
                daoju_button.configure(text="已授权 · 更新")
                return
            target, target_name = save_web_authorization(directory, cookie)
            if target == directory:
                config.update(load_config(target))
                for key, variable in variables.items():
                    if key in WEB_ACTIVITIES and key in config["enabled"]:
                        variable.set(True)
            authorization_status.set(authorization_text())
            if on_change:
                on_change()
            window.after(100, lambda: messagebox.showinfo(
                "扫码授权成功", f"已更新「{target_name}」的网页登录授权，已自动保存。", parent=window))

        show_web_login(window, received, account_name=name if daoju else None)

    ttk.Button(authorization, text="扫码授权", command=authorize_web).pack(side="right")
    window.checkbox_images = create_checkbox_images(window)
    variables = {}
    style = ttk.Style(window)
    style.layout("Activity.TCheckbutton", [("Checkbutton.padding", {"sticky": "nswe", "children": [
        ("Checkbutton.focus", {"sticky": "nswe", "children": [("Checkbutton.label", {"sticky": "nswe"})]})]})])

    def checkbox(parent_frame, text, variable):
        control = ttk.Checkbutton(parent_frame, text=text, variable=variable, compound="left")
        # 保留键盘操作和焦点，只用首页图像替换系统小勾选框。
        control.configure(style="Activity.TCheckbutton", image=(window.checkbox_images[0], "selected", window.checkbox_images[1]))
        control.pack(side="left")
        return control

    selection_bar = ttk.Frame(panel, style="Surface.TFrame")
    selection_bar.pack(fill="x", pady=(0, 8))
    ttk.Label(selection_bar, text="自动领奖", style="Section.TLabel").pack(side="left")

    copy_button = None

    def update_select_all():
        select_all.configure(text="取消全选" if variables and all(value.get() for value in variables.values()) else "全选")
        if copy_button is not None:
            copy_button.configure(state="normal" if variables["wegame26"].get() else "disabled")

    def toggle_all():
        checked = not all(value.get() for value in variables.values())
        for value in variables.values():
            value.set(checked)
        update_select_all()

    select_all = ttk.Button(selection_bar, text="全选", command=toggle_all)
    select_all.pack(side="right")

    def activity_row(end, url):
        row = ttk.Frame(panel, style="Surface.TFrame")
        row.pack(fill="x", pady=3)
        ttk.Button(row, text="官方页面", command=lambda: webbrowser.open(url)).pack(side="right")
        ttk.Label(row, text=f"至 {end[:10]}" if end else "长期", style="Hint.TLabel").pack(side="right", padx=10)
        return row

    copy_date = config["wegame_copy_date"]

    def copy_wegame():
        nonlocal copy_date
        try:
            window.clipboard_clear()
            window.clipboard_append(ACTIVITIES["wegame26"][2])
        except tk.TclError:
            copy_button.configure(text="复制失败，重试")
            return
        copy_date = beijing_now().date().isoformat()
        copy_button.configure(text="已复制 · 请保存")

    for key, (title, end, url) in available_activities().items():
        row = activity_row(end, url)
        variables[key] = tk.BooleanVar(value=key in config["enabled"])
        checkbox(row, title, variables[key])
        variables[key].trace_add("write", lambda *args: update_select_all())
        if key == "daoju":
            daoju_button = ttk.Button(row, text="更新道聚城授权" if config["daoju_cookie"] else "道聚城授权",
                                      command=lambda: authorize_web(daoju=True))
            daoju_button.pack(side="right", padx=6)
        if key == "wegame26":
            copy_button = ttk.Button(row, text="复制分享链接", command=copy_wegame)
            copy_button.pack(side="right", padx=6)
    update_select_all()

    # 自定义活动：采集官方页面请求生成，或直接导入规则 JSON。
    ttk.Separator(panel).pack(fill="x", pady=12)
    custom_bar = ttk.Frame(panel, style="Surface.TFrame")
    custom_bar.pack(fill="x", pady=(0, 6))
    ttk.Label(custom_bar, text="自定义活动（采集 / 导入）", style="Section.TLabel").pack(side="left")
    custom_list = ttk.Frame(panel, style="Surface.TFrame")
    custom_list.pack(fill="x")

    def custom_changed(rule=None):
        render_custom_rules()
        if rule and rule.get("id") in variables:
            variables[rule["id"]].set(True)
        update_select_all()

    def edit_rule(rule):
        show_rule_editor(window, rule, on_saved=custom_changed, title="编辑活动规则")

    def export_rule(rule):
        path = filedialog.asksaveasfilename(parent=window, title="导出活动规则",
                                            defaultextension=".json",
                                            initialfile=f"{rule['name']}.json",
                                            filetypes=[("活动规则", "*.json")])
        if not path:
            return
        try:
            activity_rules.export_rule_file(rule, path)
        except (OSError, ValueError) as error:
            messagebox.showerror("导出失败", str(error), parent=window)
            return
        messagebox.showinfo("已导出", f"规则已保存到：\n{path}", parent=window)

    def remove_rule(rule_id, rule_name):
        if not messagebox.askyesno("删除规则", f"删除自定义活动「{rule_name}」？", parent=window):
            return
        try:
            activity_rules.delete_rule(rule_id)
            saved = load_config(directory)
            if rule_id in saved["enabled"]:
                save_config(directory, {**saved,
                                        "enabled": [key for key in saved["enabled"] if key != rule_id]})
                config["enabled"] = [key for key in config["enabled"] if key != rule_id]
        except (OSError, ValueError) as error:
            messagebox.showerror("删除失败", str(error), parent=window)
            return
        render_custom_rules()
        update_select_all()
        if on_change:
            on_change()

    def import_rule_file():
        path = filedialog.askopenfilename(parent=window, title="导入活动规则",
                                          filetypes=[("活动规则", "*.json"), ("所有文件", "*.*")])
        if not path:
            return
        try:
            rule = activity_rules.import_rule_file(path)
        except (OSError, ValueError) as error:
            messagebox.showerror("导入失败", str(error), parent=window)
            return
        render_custom_rules()
        if rule["id"] in variables:
            variables[rule["id"]].set(True)
            update_select_all()
            messagebox.showinfo("导入成功",
                                f"已导入规则「{rule['name']}」并勾选，点击“保存活动配置”后生效。",
                                parent=window)
        else:
            messagebox.showinfo("导入成功",
                                f"规则「{rule['name']}」已保存，但当前不在开放期，可点击“编辑”调整时间。",
                                parent=window)

    def open_sniffer():
        show_sniffer_dialog(window, default_url="", cookie=config.get("web_cookie", ""),
                            on_saved=custom_changed)

    ttk.Button(custom_bar, text="采集活动", command=open_sniffer).pack(side="right")
    ttk.Button(custom_bar, text="导入规则", command=import_rule_file).pack(side="right", padx=8)

    def render_custom_rules():
        for child in custom_list.winfo_children():
            child.destroy()
        for key in [name for name in variables if name.startswith("custom_")]:
            del variables[key]
        try:
            stored = activity_rules.load_rules()
        except OSError:
            stored = {}
        if not stored:
            ttk.Label(custom_list, text="暂无自定义活动。可用“采集活动”捕获官方页面请求，或导入规则 JSON。",
                      style="Hint.TLabel").pack(anchor="w", pady=(2, 4))
        current = available_all_activities()
        for rule_id, rule in stored.items():
            row = ttk.Frame(custom_list, style="Surface.TFrame")
            row.pack(fill="x", pady=3)
            ttk.Button(row, text="官方页面",
                       command=lambda url=rule["url"]: webbrowser.open(url)).pack(side="right")
            ttk.Button(row, text="删除",
                       command=lambda rid=rule_id, title=rule["name"]: remove_rule(rid, title)).pack(
                side="right", padx=(0, 6))
            ttk.Button(row, text="导出", command=lambda item=rule: export_rule(item)).pack(
                side="right", padx=6)
            ttk.Button(row, text="编辑", command=lambda item=rule: edit_rule(item)).pack(side="right")
            end = rule["end"]
            ttk.Label(row, text=f"至 {end[:10]}" if end else "长期",
                      style="Hint.TLabel").pack(side="right", padx=10)
            if rule_id in current:
                variables[rule_id] = tk.BooleanVar(value=rule_id in config["enabled"])
                checkbox(row, rule["name"], variables[rule_id])
                variables[rule_id].trace_add("write", lambda *args: update_select_all())
            else:
                now_text = beijing_now().strftime("%Y-%m-%d %H:%M:%S")
                state = "已截止" if rule["end"] and rule["end"] < now_text else "未开始"
                ttk.Label(row, text=f"{rule['name']}（{state}）", style="Hint.TLabel").pack(side="left")
        update_select_all()

    render_custom_rules()
    ttk.Separator(panel).pack(fill="x", pady=12)
    lottery = tk.BooleanVar(value=config["lottery"])
    if variables.keys() & {"wegame26", "festival26"}:
        row = ttk.Frame(panel, style="Surface.TFrame")
        row.pack(fill="x", pady=2)
        checkbox(row, "使用嘉年华免费抽奖次数", lottery)
    ttk.Label(panel, text="未绑定的官网活动优先绑定助手角色。盛典补签和回流秘籍会自动访问指定网页。\n"
                          "组队、浏览助手资讯和游戏任务需本人完成。",
              style="Hint.TLabel", wraplength=710).pack(anchor="w", pady=(10, 12))
    ttk.Separator(panel).pack(fill="x", pady=8)
    ttk.Label(panel, text="手动参与", style="Section.TLabel").pack(anchor="w", pady=(0, 4))
    for title, end, url in available_portals().values():
        row = activity_row(end, url)
        ttk.Label(row, text=title, style="Hint.TLabel").pack(side="left")

    def save():
        selected = [key for key, variable in variables.items() if variable.get()]
        if (WEB_ACTIVITIES - {"daoju"}).intersection(selected) and not config["web_cookie"]:
            messagebox.showinfo("需要扫码授权", "所选官网类活动需要网页登录授权，请先点击“扫码授权”。", parent=window)
            return
        try:
            saved = load_config(directory)
            save_config(directory, {**saved, "enabled": selected,
                                    "wegame_copy_date": copy_date, "lottery": lottery.get()})
            if on_change:
                on_change()
            window.destroy()
        except (ValueError, OSError) as error:
            messagebox.showerror("保存失败", str(error), parent=window)

    ttk.Button(footer, text="保存活动配置", style="Primary.TButton", command=save).pack(side="right")
    ttk.Button(footer, text="取消", command=window.destroy).pack(side="right", padx=8)
    window.bind("<Escape>", lambda event: window.destroy())
    window.deiconify()
    window.grab_set()
    window.focus_set()
