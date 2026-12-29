"""所有账户共用的活动勾选和自动化开关。"""
import tkinter as tk
import webbrowser
from tkinter import filedialog, messagebox, ttk

import activity_rules
from activity_catalog import available_activities, available_portals, beijing_stamp, custom_activity_catalog, unexpired_rules
from activity_config import SWITCHES, initial_selection, load_shared_config, save_shared_config
from activity_jianbao import DRAW_LABEL
from activity_rule_dialog import show_rule_editor
from activity_sniffer import show_sniffer_dialog
from desktop_theme import COLORS, create_checkbox_images


def deadline(end):
    if not end:
        return "长期"
    return "至 " + (end[:10] if end.endswith("23:59:59") else end[:16])


def show_activity_dialog(parent, root, accounts, on_save=None, on_change=None):
    try:
        config = initial_selection(root, accounts)
    except (ValueError, OSError) as error:
        messagebox.showerror("读取失败", str(error), parent=parent)
        return
    window = tk.Toplevel(parent)
    window.withdraw()
    window.title("活动配置 · 全部账户")
    window.geometry(f"820x{min(900, max(600, window.winfo_screenheight() - 100))}")
    window.minsize(760, 600)
    window.configure(background=COLORS["background"])
    window.transient(parent)
    heading = ttk.Frame(window, padding=(24, 20, 24, 0))
    heading.pack(fill="x")
    ttk.Label(heading, text="活动配置", style="Title.TLabel").pack(side="left")
    scope = f"当前 {len(accounts)} 个账户" if accounts else "全部账户"
    ttk.Label(heading, text=scope, style="Badge.TLabel").pack(side="right", pady=8)
    ttk.Label(window, text="现有和新增账户共用这份清单。保存后，下次执行、定时和补领都会使用新配置。\n"
                           "单独授权、指定搭档或设置兑换计划，请右键账户选择“授权与奖励”。",
              style="Muted.TLabel").pack(anchor="w", padx=24, pady=(8, 12))
    footer = ttk.Frame(window, padding=(24, 12, 24, 16))
    footer.pack(side="bottom", fill="x")
    count = tk.StringVar(window)
    ttk.Label(footer, textvariable=count, style="Muted.TLabel").pack(side="left")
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

    switches = {name: tk.BooleanVar(window, value=config[name]) for name in SWITCHES}
    activities = available_activities()
    options = {
        "chronicle": [("chronicle_auto_pair", "每月自动配对编年史搭档", "匹配本机账号，保留已有搭档")],
        "jianbao26": [("jianbao_like", "自动点赞明渊鉴宝动态", "每个账号每天最多公开点赞 1 条"),
                      ("jianbao_share", "打开每周分享面板", "仅显示活动链接，不发送消息"),
                      ("jianbao_draw", DRAW_LABEL, "用完可用鉴宝帖，保留全部灵石")],
        "festival26": [("lottery", "使用嘉年华免费抽奖次数", "只使用活动赠送的免费次数")],
        "xinyue": [("xinyue_auto_team", "荣耀镖局自动组队", "优先匹配本机账号，保留已有队伍")],
    }
    visible_switches = [switches[name] for key in activities for name, _, _ in options.get(key, ())]

    def selected_by_default(key):
        return key in config["enabled"] or key not in config["known"]

    def choices():
        return [*variables.values(), *visible_switches]

    def all_checked():
        return all(value.get() for value in choices())

    def update_select_all(*args):
        count.set(f"已选 {sum(value.get() for value in variables.values())} / {len(variables)} 项活动")
        select_all.configure(text="取消全选" if all_checked() else "全选")

    def toggle_all():
        checked = not all_checked()
        for value in choices():
            value.set(checked)
        update_select_all()

    select_all = ttk.Button(selection_bar, text="全选", command=toggle_all)
    select_all.pack(side="right")

    def activity_row(end, url):
        row = ttk.Frame(panel, style="Surface.TFrame")
        row.pack(fill="x", pady=3)

        def visit():
            if end and beijing_stamp() > end:
                messagebox.showinfo("活动已截止", "重新打开活动配置可更新清单。", parent=window)
                return
            try:
                if webbrowser.open(url):
                    return
            except (webbrowser.Error, OSError):
                pass
            messagebox.showerror("打开失败", "请检查系统默认浏览器后重试。", parent=window)

        ttk.Button(row, text="官方页面", command=visit).pack(side="right")
        ttk.Label(row, text=deadline(end), style="Hint.TLabel").pack(side="right", padx=10)
        return row

    def add_option(key, name, text, hint):
        value = switches[name]
        line = ttk.Frame(panel, style="Surface.TFrame")
        line.pack(fill="x", padx=(24, 0), pady=(0, 6))
        control = checkbox(line, text, value)
        ttk.Label(line, text=hint, style="Hint.TLabel").pack(side="right")

        def refresh_option(*args):
            control.configure(state="normal" if variables[key].get() else "disabled")

        variables[key].trace_add("write", refresh_option)
        value.trace_add("write", update_select_all)
        refresh_option()

    for key, (title, end, url) in activities.items():
        row = activity_row(end, url)
        variables[key] = tk.BooleanVar(value=selected_by_default(key))
        checkbox(row, title, variables[key])
        variables[key].trace_add("write", update_select_all)
        for option in options.get(key, ()):
            add_option(key, *option)
    update_select_all()

    # 自定义活动：采集官方页面请求生成，或直接导入规则 JSON。
    ttk.Separator(panel).pack(fill="x", pady=12)
    custom_bar = ttk.Frame(panel, style="Surface.TFrame")
    custom_bar.pack(fill="x", pady=(0, 6))
    ttk.Label(custom_bar, text="自定义活动（采集 / 导入）", style="Section.TLabel").pack(side="left")
    custom_list = ttk.Frame(panel, style="Surface.TFrame")
    custom_list.pack(fill="x")

    def edit_in_dialog(dialog, *args, **kwargs):
        child = dialog(window, *args, on_saved=lambda rule: render_custom_rules(), **kwargs)
        window.wait_window(child)
        if window.winfo_exists():
            window.grab_set()

    def edit_rule(rule):
        edit_in_dialog(show_rule_editor, rule, title="编辑活动规则")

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
        if not messagebox.askyesno("删除规则", f"从所有账户删除自定义活动「{rule_name}」？", parent=window):
            return
        try:
            activity_rules.delete_rule(rule_id)
            saved = load_shared_config(root)
            if saved and rule_id in saved["known"]:
                for field in ("enabled", "known"):
                    saved[field] = [key for key in saved[field] if key != rule_id]
                save_shared_config(root, saved)
            for field in ("enabled", "known"):
                config[field] = [key for key in config[field] if key != rule_id]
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
                                f"已导入规则「{rule['name']}」并勾选，点击“保存并应用到全部账户”后生效。",
                                parent=window)
        elif not unexpired_rules({rule["id"]: rule}):
            messagebox.showinfo("规则已过期", f"「{rule['name']}」已截止，保留规则文件，不展示或执行。", parent=window)
        else:
            messagebox.showinfo("导入成功",
                                f"规则「{rule['name']}」已保存，但当前不在开放期，可点击“编辑”调整时间。",
                                parent=window)

    ttk.Button(custom_bar, text="采集活动", command=lambda: edit_in_dialog(show_sniffer_dialog)).pack(side="right")
    ttk.Button(custom_bar, text="导入规则", command=import_rule_file).pack(side="right", padx=8)

    def render_custom_rules():
        for child in custom_list.winfo_children():
            child.destroy()
        choices = {key: value.get() for key, value in variables.items() if key.startswith("custom_")}
        for key in choices:
            del variables[key]
        try:
            stored = unexpired_rules(activity_rules.load_rules())
        except OSError:
            stored = {}
        if not stored:
            ttk.Label(custom_list, text="暂无自定义活动。可用“采集活动”捕获官方页面请求，或导入规则 JSON。",
                      style="Hint.TLabel").pack(anchor="w", pady=(2, 4))
        current = custom_activity_catalog(rules=stored)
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
            ttk.Label(row, text=deadline(end),
                      style="Hint.TLabel").pack(side="right", padx=10)
            if rule_id in current:
                variables[rule_id] = tk.BooleanVar(value=choices.get(rule_id, selected_by_default(rule_id)))
                checkbox(row, rule["name"], variables[rule_id])
                variables[rule_id].trace_add("write", update_select_all)
            else:
                ttk.Label(row, text=f"{rule['name']}（未开始）", style="Hint.TLabel").pack(side="left")
        update_select_all()

    render_custom_rules()
    ttk.Separator(panel).pack(fill="x", pady=12)
    ttk.Label(panel, text="全选不会创建消费计划。已确认的计划会在对应活动正常执行时生效。",
              style="Hint.TLabel", wraplength=710).pack(anchor="w", pady=(0, 12))
    ttk.Label(panel, text="手动参与", style="Section.TLabel").pack(anchor="w", pady=(0, 4))
    for key, (title, end, url) in available_portals().items():
        row = activity_row(end, url)
        if key == "kazan":
            title += "（需本人预约，角色绑定后不可更改）"
        elif key == "start":
            title += "（在“活动提醒”中查看任务和维护状态）"
        ttk.Label(row, text=title, style="Hint.TLabel").pack(side="left")

    def save():
        selected = [key for key, variable in variables.items() if variable.get()]
        try:
            settings = {name: value.get() for name, value in switches.items()}
            save_shared_config(root, {"enabled": selected, "known": list(variables), **settings})
        except (ValueError, OSError) as error:
            messagebox.showerror("保存失败", str(error), parent=window)
            return
        window.destroy()
        if on_save:
            on_save(len(selected))

    ttk.Button(footer, text="保存并应用到全部账户", style="Primary.TButton", command=save).pack(side="right")
    ttk.Button(footer, text="取消", command=window.destroy).pack(side="right", padx=8)
    window.bind("<Escape>", lambda event: window.destroy())
    window.deiconify()
    window.grab_set()
    window.focus_set()
    return window
