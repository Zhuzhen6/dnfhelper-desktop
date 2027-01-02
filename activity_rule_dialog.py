"""自定义活动规则 JSON 编辑、步骤管理与导入导出。"""
import json
import tkinter as tk
from pathlib import Path
from tkinter import filedialog, messagebox, ttk

import activity_rules as rules
from desktop_theme import COLORS, attach_tree_tooltips

KIND_LABELS = {"ams": "AMS", "ide": "星图 IDE", "ceiba": "心悦 Ceiba", "http": "HTTP"}


def show_rule_editor(parent, rule, on_saved=None, title="活动规则"):
    window = tk.Toplevel(parent)
    window.withdraw()
    window.title(title)
    window.geometry("780x720")
    window.minsize(660, 560)
    window.configure(background=COLORS["background"])
    window.transient(parent)

    heading = ttk.Frame(window, padding=(20, 16, 20, 0))
    heading.pack(fill="x")
    ttk.Label(heading, text="活动规则 JSON", style="Title.TLabel").pack(side="left")
    ttk.Label(heading, text="规则不保存任何 Cookie 或令牌，凭证在运行时注入。",
              style="Muted.TLabel").pack(side="left", padx=16, pady=(8, 0))

    steps_frame = ttk.Frame(window, padding=(20, 10, 20, 0))
    steps_frame.pack(fill="x")
    ttk.Label(steps_frame, text="执行步骤（双击切换启用，按列表顺序执行）",
              style="Hint.TLabel").pack(anchor="w", pady=(0, 4))
    table = ttk.Frame(steps_frame)
    table.pack(fill="x")
    tree = ttk.Treeview(table, columns=("enabled", "kind", "name"), show="headings",
                        selectmode="browse", height=6)
    attach_tree_tooltips(tree)
    tree.heading("enabled", text="启用")
    tree.heading("kind", text="类型")
    tree.heading("name", text="步骤名称")
    tree.column("enabled", width=60, anchor="center", stretch=False)
    tree.column("kind", width=100, anchor="center", stretch=False)
    tree.column("name", width=420, anchor="w")
    scroll = ttk.Scrollbar(table, orient="vertical", command=tree.yview)
    tree.configure(yscrollcommand=scroll.set)
    scroll.pack(side="right", fill="y")
    tree.pack(side="left", fill="x", expand=True)

    step_buttons = ttk.Frame(steps_frame)
    step_buttons.pack(fill="x", pady=(6, 0))
    ttk.Button(step_buttons, text="上移", width=6,
               command=lambda: move_selected(-1)).pack(side="left")
    ttk.Button(step_buttons, text="下移", width=6,
               command=lambda: move_selected(1)).pack(side="left", padx=6)
    ttk.Button(step_buttons, text="启用 / 停用", width=12,
               command=lambda: toggle_selected()).pack(side="left")
    ttk.Button(step_buttons, text="删除步骤", width=10,
               command=lambda: remove_selected()).pack(side="left", padx=6)

    frame = ttk.Frame(window, padding=(20, 12, 20, 8))
    frame.pack(fill="both", expand=True)
    scroll = ttk.Scrollbar(frame, orient="vertical")
    text = tk.Text(frame, wrap="none", font=("Menlo", 11), undo=True,
                   background=COLORS["surface"], foreground=COLORS["ink"],
                   insertbackground=COLORS["ink"], relief="flat", padx=10, pady=10)
    scroll.configure(command=text.yview)
    text.configure(yscrollcommand=scroll.set)
    scroll.pack(side="right", fill="y")
    text.pack(side="left", fill="both", expand=True)
    text.insert("1.0", json.dumps(rule, ensure_ascii=False, indent=2))

    footer = ttk.Frame(window, padding=(20, 10, 20, 16))
    footer.pack(fill="x")

    def raw_rule():
        data = json.loads(text.get("1.0", "end-1c"))
        if not isinstance(data, dict):
            raise ValueError("规则必须为 JSON 对象")
        return data

    def show_rule(data):
        text.delete("1.0", "end")
        text.insert("1.0", json.dumps(data, ensure_ascii=False, indent=2))

    def refresh_steps():
        for item in tree.get_children():
            tree.delete(item)
        try:
            data = raw_rule()
        except ValueError:
            return
        steps = data.get("steps")
        if not isinstance(steps, list):
            return
        for index, step in enumerate(steps):
            if not isinstance(step, dict):
                continue
            enabled = step.get("enabled", True)
            kind = KIND_LABELS.get(step.get("kind"), str(step.get("kind", "")))
            name = str(step.get("name") or f"步骤 {index + 1}")
            tree.insert("", "end", iid=str(index),
                        values=("✓ 启用" if enabled else "— 停用", kind, name))

    def selected_index():
        selection = tree.selection()
        if not selection:
            messagebox.showinfo("选择步骤", "请先在列表里选中一个步骤。", parent=window)
            return None
        return int(selection[0])

    def apply_change(transform, select=None):
        try:
            current = rules.validate_rule(raw_rule())
            changed = transform(current)
        except ValueError as error:
            messagebox.showerror("无法修改步骤", str(error), parent=window)
            return
        show_rule(changed)
        refresh_steps()
        target = select if select is not None else len(changed["steps"]) - 1
        target = max(0, min(target, len(changed["steps"]) - 1))
        if str(target) in tree.get_children():
            tree.selection_set(str(target))
            tree.see(str(target))

    def move_selected(delta):
        index = selected_index()
        if index is None:
            return
        apply_change(lambda current: rules.move_step(current, index, delta), select=index + delta)

    def toggle_selected():
        index = selected_index()
        if index is None:
            return
        try:
            current = rules.validate_rule(raw_rule())
        except ValueError as error:
            messagebox.showerror("无法修改步骤", str(error), parent=window)
            return
        enabled = current["steps"][index].get("enabled", True)
        apply_change(lambda value: rules.toggle_step(value, index, not enabled), select=index)

    def remove_selected():
        index = selected_index()
        if index is None:
            return
        if not messagebox.askyesno("删除步骤", "确定删除选中的步骤吗？", parent=window):
            return
        apply_change(lambda current: rules.remove_step(current, index), select=index - 1)

    tree.bind("<Double-1>", lambda _event: toggle_selected())
    text.bind("<FocusOut>", lambda _event: refresh_steps())
    refresh_steps()

    def current_rule():
        try:
            data = json.loads(text.get("1.0", "end-1c"))
        except ValueError as error:
            raise rules.RuleError(f"JSON 语法错误：{error}") from error
        return rules.validate_rule(data)

    def save():
        try:
            normalized = rules.validate_rule(json.loads(text.get("1.0", "end-1c")))
            rules.save_rule(normalized)
        except (ValueError, OSError) as error:
            messagebox.showerror("保存失败", str(error), parent=window)
            return
        if on_saved:
            on_saved(normalized)
        window.destroy()

    def import_file():
        path = filedialog.askopenfilename(parent=window, title="导入活动规则",
                                          filetypes=[("活动规则", "*.json"), ("所有文件", "*.*")])
        if not path:
            return
        try:
            raw = json.loads(Path(path).read_text(encoding="utf-8"))
            current = json.loads(text.get("1.0", "end-1c"))
            current_id = current.get("id") if isinstance(current, dict) else None
            existing = set(rules.load_rules()) - ({current_id} if current_id else set())
            imported = rules.prepare_import(raw, existing)
        except (OSError, ValueError) as error:
            messagebox.showerror("导入失败", str(error), parent=window)
            return
        show_rule(imported)
        refresh_steps()
        messagebox.showinfo("已载入", "规则已载入编辑区，点击“保存规则”后生效。", parent=window)

    def export_file():
        try:
            normalized = current_rule()
        except ValueError as error:
            messagebox.showerror("无法导出", str(error), parent=window)
            return
        path = filedialog.asksaveasfilename(parent=window, title="导出活动规则",
                                            defaultextension=".json",
                                            initialfile=f"{normalized['name']}.json",
                                            filetypes=[("活动规则", "*.json")])
        if not path:
            return
        try:
            rules.export_rule_file(normalized, path)
        except (OSError, ValueError) as error:
            messagebox.showerror("导出失败", str(error), parent=window)
            return
        messagebox.showinfo("已导出", f"规则已保存到：\n{path}", parent=window)

    ttk.Button(footer, text="保存规则", style="Primary.TButton", command=save).pack(side="right")
    ttk.Button(footer, text="取消", command=window.destroy).pack(side="right", padx=8)
    ttk.Button(footer, text="导出文件", command=export_file).pack(side="left")
    ttk.Button(footer, text="导入文件", command=import_file).pack(side="left", padx=8)

    window.bind("<Escape>", lambda event: window.destroy())
    window.deiconify()
    window.grab_set()
    window.focus_set()
    return window
