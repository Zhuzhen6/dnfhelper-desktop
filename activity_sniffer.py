"""活动采集器：在真实浏览器中捕获领奖请求，生成可自动执行的活动规则。"""
import json
import queue
import threading
import time
import tkinter as tk
from tkinter import messagebox, ttk

import activity_rules as rules
from activity_http import parse_cookie
from activity_rule_dialog import show_rule_editor
from desktop_theme import COLORS


def seed_cookies(cookie):
    """把当前账户的官网 Cookie 注入采集浏览器，减少重复登录。"""
    if not cookie:
        return []
    values = parse_cookie(cookie)
    return [{"name": name, "value": value, "domain": ".qq.com", "path": "/"}
            for name, value in values.items() if name and value]


def _worker(url, cookie, messages, stop_event):
    try:
        from playwright.sync_api import sync_playwright
    except Exception:
        messages.put(("error", "未安装 Playwright，无法打开采集浏览器。"))
        messages.put(("done",))
        return
    try:
        with sync_playwright() as playwright:
            try:
                browser = playwright.chromium.launch(channel="chrome", headless=False)
            except Exception:
                browser = playwright.chromium.launch(channel="msedge", headless=False)
            context = browser.new_context(locale="zh-CN")
            try:
                cookies = seed_cookies(cookie)
                if cookies:
                    context.add_cookies(cookies)
            except Exception:
                pass
            seen = set()

            def remember(record):
                key = json.dumps(record["step"], sort_keys=True, ensure_ascii=False)
                if key in seen:
                    return
                seen.add(key)
                messages.put(("capture", record))

            def attach(page):
                def on_request(request):
                    try:
                        record = rules.analyze_request(
                            request.method, request.url, request.headers,
                            request.post_data or "", request.resource_type)
                    except Exception:
                        return
                    if record:
                        remember(record)
                page.on("request", on_request)

            context.on("page", attach)
            page = context.new_page()
            attach(page)
            try:
                page.goto(url, wait_until="domcontentloaded", timeout=45000)
            except Exception:
                messages.put(("status", "页面未完全加载，可在浏览器中刷新或手动操作。"))
            messages.put(("status", "采集已开始：请在弹出的浏览器窗口中登录并点击领奖。"))
            while not stop_event.is_set():
                try:
                    if not browser.is_connected():
                        break
                except Exception:
                    break
                pages = [item for item in context.pages if not item.is_closed()]
                if not pages:
                    break
                try:
                    pages[-1].wait_for_timeout(150)
                except Exception:
                    time.sleep(0.15)
            try:
                browser.close()
            except Exception:
                pass
    except Exception as error:
        messages.put(("error", f"采集浏览器启动失败：{type(error).__name__}"))
    finally:
        messages.put(("done",))


def show_sniffer_dialog(parent, default_url="", cookie="", default_name="", on_saved=None):
    window = tk.Toplevel(parent)
    window.withdraw()
    window.title("活动采集器")
    window.geometry("820x640")
    window.minsize(700, 520)
    window.configure(background=COLORS["background"])
    window.transient(parent)

    messages = queue.Queue()
    stop_event = threading.Event()
    worker = {"thread": None}
    records = {}
    keys = set()

    heading = ttk.Frame(window, padding=(20, 16, 20, 0))
    heading.pack(fill="x")
    ttk.Label(heading, text="活动采集器", style="Title.TLabel").pack(side="left")
    ttk.Label(heading, text="捕获官方活动页发出的领奖请求并生成规则",
              style="Muted.TLabel").pack(side="left", padx=16, pady=(8, 0))

    form = ttk.Frame(window, padding=(20, 12, 20, 4))
    form.pack(fill="x")
    url_var = tk.StringVar(value=default_url)
    name_var = tk.StringVar(value=default_name)
    end_var = tk.StringVar(value="")
    existing_rules = rules.load_rules()
    target_labels = {"__new__": "新建活动"}
    for rule_id, rule in existing_rules.items():
        target_labels[f"{rule['name']}（{rule_id}）"] = rule_id
    target_var = tk.StringVar(value="新建活动")
    ttk.Label(form, text="活动页面", style="Hint.TLabel").grid(row=0, column=0, sticky="w", pady=4)
    url_entry = ttk.Entry(form, textvariable=url_var)
    url_entry.grid(row=0, column=1, columnspan=3, sticky="ew", padx=(10, 0), pady=4)
    ttk.Label(form, text="活动名称", style="Hint.TLabel").grid(row=1, column=0, sticky="w", pady=4)
    ttk.Entry(form, textvariable=name_var).grid(row=1, column=1, sticky="ew", padx=(10, 0), pady=4)
    ttk.Label(form, text="截止时间", style="Hint.TLabel").grid(row=1, column=2, sticky="w", padx=(12, 0), pady=4)
    ttk.Entry(form, textvariable=end_var).grid(row=1, column=3, sticky="ew", padx=(10, 0), pady=4)
    ttk.Label(form, text="保存到", style="Hint.TLabel").grid(row=2, column=0, sticky="w", pady=4)
    target_box = ttk.Combobox(form, textvariable=target_var, state="readonly",
                              values=list(target_labels), width=42)
    target_box.grid(row=2, column=1, columnspan=3, sticky="ew", padx=(10, 0), pady=4)
    form.columnconfigure(1, weight=1)
    form.columnconfigure(3, weight=1)

    def target_changed(_event=None):
        rule_id = target_labels.get(target_var.get(), "__new__")
        rule = existing_rules.get(rule_id)
        if not rule:
            return
        url_var.set(rule.get("url", ""))
        name_var.set(rule.get("name", ""))
        end_var.set(rule.get("end", ""))

    target_box.bind("<<ComboboxSelected>>", target_changed)

    controls = ttk.Frame(window, padding=(20, 8, 20, 4))
    controls.pack(fill="x")
    start_button = ttk.Button(controls, text="开始采集")
    stop_button = ttk.Button(controls, text="停止采集", state="disabled")
    start_button.pack(side="left")
    stop_button.pack(side="left", padx=8)
    status_var = tk.StringVar(value="先填写活动页面地址，再点击“开始采集”。")
    ttk.Label(controls, textvariable=status_var, style="Muted.TLabel").pack(side="left", padx=10)

    ttk.Label(window, text="在弹出的浏览器窗口中登录并点击领奖；关键请求会自动出现在下方。"
                           "按住 Shift 或 Command 可多选步骤，然后生成规则。",
              style="Hint.TLabel", wraplength=760).pack(anchor="w", padx=20, pady=(4, 6))

    list_frame = ttk.Frame(window, padding=(20, 0, 20, 8))
    list_frame.pack(fill="both", expand=True)
    tree = ttk.Treeview(list_frame, columns=("kind", "method", "summary"), show="headings",
                        selectmode="extended", height=12)
    tree.heading("kind", text="类型")
    tree.heading("method", text="方法")
    tree.heading("summary", text="捕获内容")
    tree.column("kind", width=80, anchor="center")
    tree.column("method", width=70, anchor="center")
    tree.column("summary", width=560, anchor="w")
    scroll = ttk.Scrollbar(list_frame, orient="vertical", command=tree.yview)
    tree.configure(yscrollcommand=scroll.set)
    scroll.pack(side="right", fill="y")
    tree.pack(side="left", fill="both", expand=True)

    footer = ttk.Frame(window, padding=(20, 8, 20, 16))
    footer.pack(fill="x")

    def set_running(running):
        start_button.configure(state="disabled" if running else "normal")
        stop_button.configure(state="normal" if running else "disabled")

    def start():
        try:
            url = rules.check_activity_url(url_var.get().strip())
        except ValueError as error:
            messagebox.showerror("地址无效", str(error), parent=window)
            return
        url_var.set(url)
        if worker["thread"] is not None and worker["thread"].is_alive():
            stop_event.set()
        stop_event.clear()
        for item in tree.get_children():
            tree.delete(item)
        records.clear()
        keys.clear()
        set_running(True)
        status_var.set("正在启动采集浏览器…")
        worker["thread"] = threading.Thread(
            target=_worker, args=(url, cookie, messages, stop_event), daemon=True)
        worker["thread"].start()

    def stop():
        stop_event.set()
        status_var.set("正在停止采集…")

    def poll():
        while True:
            try:
                kind, payload = messages.get_nowait()
            except queue.Empty:
                break
            if kind == "capture":
                key = json.dumps(payload["step"], sort_keys=True, ensure_ascii=False)
                if key in keys:
                    continue
                keys.add(key)
                iid = tree.insert("", "end", values=(payload["kind"].upper(), payload["method"],
                                                     payload["summary"]))
                records[iid] = payload
                tree.selection_add(iid)
            elif kind == "status":
                status_var.set(payload)
            elif kind == "error":
                status_var.set(payload)
            elif kind == "done":
                set_running(False)
                status_var.set("采集已结束。选中步骤后点击“生成规则”。" if records
                               else "采集已结束，未捕获到可识别的领奖请求。")
        if window.winfo_exists():
            window.after(150, poll)

    def clear():
        for item in tree.get_children():
            tree.delete(item)
        records.clear()
        keys.clear()

    def generate():
        selected = [iid for iid in tree.get_children() if iid in set(tree.selection())]
        if not selected:
            messagebox.showinfo("选择步骤", "请先在列表中选中需要自动执行的请求。", parent=window)
            return
        try:
            url = rules.check_activity_url(url_var.get().strip())
            name = name_var.get().strip() or "自定义活动"
            target_id = target_labels.get(target_var.get(), "__new__")
            target_rule = existing_rules.get(target_id)
            if target_rule:
                draft = rules.append_steps(target_rule, [records[iid] for iid in selected])
                title = "追加活动步骤"
            else:
                draft = rules.build_rule(name, url, [records[iid] for iid in selected],
                                         end=end_var.get().strip(),
                                         existing=set(rules.load_rules()))
                title = "确认活动规则"
        except ValueError as error:
            messagebox.showerror("无法生成规则", str(error), parent=window)
            return

        def saved(rule):
            status_var.set(f"已保存规则：{rule['name']}")
            existing_rules[rule["id"]] = rule
            if on_saved:
                on_saved(rule)

        show_rule_editor(window, draft, on_saved=saved, title=title)

    def close():
        stop_event.set()
        window.destroy()

    start_button.configure(command=start)
    stop_button.configure(command=stop)
    ttk.Button(footer, text="生成规则", style="Primary.TButton", command=generate).pack(side="right")
    ttk.Button(footer, text="关闭", command=close).pack(side="right", padx=8)
    ttk.Button(footer, text="清空列表", command=clear).pack(side="left")

    window.protocol("WM_DELETE_WINDOW", close)
    window.bind("<Escape>", lambda event: close())
    window.deiconify()
    window.grab_set()
    window.focus_set()
    window.after(150, poll)
    return window
