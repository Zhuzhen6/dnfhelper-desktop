"""桌面界面的颜色、字体与控件样式。Created by 朱圳。"""
import tkinter as tk
import tkinter.font as tkfont
from tkinter import ttk


COLORS = {
    "background": "#EEF2F8",
    "surface": "#FFFFFF",
    "surface_alt": "#F6F8FC",
    "surface_hover": "#EFF4FB",
    "ink": "#172033",
    "muted": "#5F6F86",
    "subtle": "#94A3B8",
    "border": "#D9E2EF",
    "border_soft": "#E8EEF7",
    "accent": "#2563EB",
    "accent_hover": "#1D4ED8",
    "accent_pressed": "#1E40AF",
    "accent_soft": "#E8F1FF",
    "accent_text": "#1D4ED8",
    "selection": "#DBEAFE",
    "success": "#0F766E",
    "warning": "#B45309",
    "danger": "#C2413B",
}


def rounded_image(root, color, radius=8, outline=None):
    """用 Tk 自带图像绘制九宫格背景，无需额外图像依赖。"""
    size = 32
    image = tk.PhotoImage(master=root, width=size, height=size)
    for y in range(size):
        distance = max(radius - y - 0.5, y - (size - radius) + 0.5, 0)
        inset = max(0, round(radius - (radius * radius - distance * distance) ** 0.5))
        image.put(outline or color, to=(inset, y, size - inset, y + 1))
        if outline and 2 <= y < size - 2:
            inner_distance = max(radius - y - 0.5, y - (size - radius) + 0.5, 0)
            inner_inset = max(2, round(radius - ((radius - 2) ** 2 - min(inner_distance, radius - 2) ** 2) ** 0.5))
            image.put(color, to=(inner_inset, y, size - inner_inset, y + 1))
    return image


def install_rounded_styles(root, style):
    """保留 ttk 的键盘和状态行为，仅替换背景外观。"""
    images = []
    secondary = (
        (COLORS["surface_alt"], COLORS["border"]),
        (COLORS["surface_hover"], "#C6D5EA"),
        ("#E3ECF8", "#C0D1E8"),
        ("#F8FAFD", COLORS["border_soft"]),
    )
    primary = (
        (COLORS["accent"], COLORS["accent"]),
        (COLORS["accent_hover"], COLORS["accent_hover"]),
        (COLORS["accent_pressed"], COLORS["accent_pressed"]),
        ("#AFC6F2", "#AFC6F2"),
    )
    for name, palette, focus_color in (("Secondary", secondary, "#7DA9F5"),
                                       ("Primary", primary, "#8AB4F8")):
        normal, hover, pressed, disabled = [
            rounded_image(root, fill, outline=outline) for fill, outline in palette]
        focus = rounded_image(root, palette[0][0], outline=focus_color)
        images.extend((normal, hover, pressed, disabled, focus))
        element = f"{name}.rounded"
        style.element_create(element, "image", normal, ("disabled", disabled),
                             ("pressed", "!disabled", pressed), ("focus", focus), ("active", hover),
                             border=10, padding=0, sticky="nsew")
        layout = [(element, {"sticky": "nsew", "children": [
            ("Button.padding", {"sticky": "nsew", "children": [("Button.label", {"sticky": "nsew"})]})]})]
        style.layout("TButton" if name == "Secondary" else "Primary.TButton", layout)
    # 大面板使用原生填充，避免 4px 图块平铺产生数万次重绘，拖动时阻塞主线程。
    style.layout("Panel.TFrame", [("Frame.border", {"sticky": "nsew"})])
    # PhotoImage 需保留 Python 引用，防止窗口运行时被回收。
    root.theme_images = images


def apply_theme(root):
    """使用系统中文字体，保证 Windows 与预览环境都能正常显示。"""
    families = set(tkfont.families(root))
    candidates = ("PingFang SC", "Helvetica Neue", "Arial Unicode MS") if root.tk.call("tk", "windowingsystem") == "aqua" else ("Microsoft YaHei UI", "Segoe UI", "Arial Unicode MS")
    default_font = tkfont.Font(root=root, name="TkDefaultFont", exists=True)
    family = next((name for name in candidates if name in families), default_font.cget("family"))
    for name in ("TkDefaultFont", "TkTextFont", "TkMenuFont", "TkHeadingFont"):
        tkfont.Font(root=root, name=name, exists=True).configure(family=family, size=10)
    root.configure(background=COLORS["background"])
    root.option_add("*Toplevel.background", COLORS["background"])
    root.option_add("*Menu.background", COLORS["surface"])
    root.option_add("*Menu.foreground", COLORS["ink"])
    root.option_add("*Menu.activeBackground", COLORS["accent_soft"])
    root.option_add("*Menu.activeForeground", COLORS["accent_text"])
    root.option_add("*Menu.selectColor", COLORS["accent_soft"])
    root.option_add("*Menu.relief", "flat")
    root.option_add("*Menu.borderWidth", 1)
    # 不设置 *Font：Tk 的全局选项会覆盖 ttk 标题和正文的字体层级。
    style = ttk.Style(root)
    style.theme_use("clam")
    style.configure(".", background=COLORS["background"], foreground=COLORS["ink"], font=(family, 10))
    install_rounded_styles(root, style)
    style.configure("TFrame", background=COLORS["background"])
    style.configure("Surface.TFrame", background=COLORS["surface"])
    style.configure("Panel.TFrame", background=COLORS["surface"], borderwidth=1, relief="solid",
                    bordercolor=COLORS["border"], lightcolor=COLORS["border"], darkcolor=COLORS["border"])
    style.configure("TLabel", background=COLORS["background"], foreground=COLORS["ink"])
    style.configure("Title.TLabel", font=(family, 21, "bold"), foreground=COLORS["ink"])
    style.configure("Hero.TLabel", background=COLORS["surface"], foreground=COLORS["ink"],
                    font=(family, 20, "bold"))
    style.configure("Muted.TLabel", foreground=COLORS["muted"])
    style.configure("Subtle.TLabel", foreground=COLORS["subtle"])
    style.configure("Surface.TLabel", background=COLORS["surface"])
    style.configure("SurfaceMuted.TLabel", background=COLORS["surface"], foreground=COLORS["muted"])
    style.configure("Section.TLabel", background=COLORS["surface"], foreground=COLORS["ink"],
                    font=(family, 11, "bold"))
    style.configure("Hint.TLabel", background=COLORS["surface"], foreground=COLORS["muted"])
    style.configure("Badge.TLabel", background=COLORS["accent_soft"], foreground=COLORS["accent_text"],
                    padding=(10, 4), font=(family, 9, "bold"))
    style.configure("TButton", padding=(13, 6), background=COLORS["surface"], relief="flat",
                    font=(family, 10))
    style.map("TButton", foreground=[("disabled", COLORS["subtle"]), ("active", COLORS["accent_text"])])
    style.configure("Primary.TButton", foreground="#FFFFFF", font=(family, 10, "bold"))
    style.map("Primary.TButton", foreground=[("disabled", "#FFFFFF"), ("!disabled", "#FFFFFF")])
    style.configure("Danger.TButton", foreground=COLORS["danger"])
    style.map("Danger.TButton", foreground=[("disabled", COLORS["subtle"]), ("active", COLORS["danger"])])
    style.configure("TMenubutton", padding=(12, 8), background=COLORS["surface"], relief="flat",
                    arrowsize=9, font=(family, 10))
    style.layout("Treeview", [("Treeview.treearea", {"sticky": "nsew"})])
    style.configure("Treeview", background=COLORS["surface"], fieldbackground=COLORS["surface"],
                    foreground=COLORS["ink"], rowheight=35, borderwidth=0, relief="flat",
                    font=(family, 10))
    style.configure("Treeview.Heading", background=COLORS["surface_alt"], foreground=COLORS["muted"],
                    padding=(10, 11), font=(family, 10, "bold"), relief="flat", borderwidth=0)
    style.layout("Treeview.Heading", [("Treeheading.padding", {"sticky": "nsew", "children": [
        ("Treeheading.text", {"sticky": "we"})]})])
    style.map("Treeview", background=[("selected", COLORS["selection"])],
              foreground=[("selected", COLORS["ink"])])
    style.map("Treeview.Heading", background=[("active", COLORS["border_soft"])],
              foreground=[("active", COLORS["ink"])])
    style.configure("TEntry", fieldbackground=COLORS["surface"], foreground=COLORS["ink"], padding=8,
                    bordercolor=COLORS["border"], lightcolor=COLORS["border"], darkcolor=COLORS["border"])
    style.map("TEntry", bordercolor=[("focus", COLORS["accent"])],
              lightcolor=[("focus", COLORS["accent"])], darkcolor=[("focus", COLORS["accent"])])
    style.configure("TCombobox", padding=6, fieldbackground=COLORS["surface"], background=COLORS["surface_alt"],
                    foreground=COLORS["ink"], arrowcolor=COLORS["muted"], bordercolor=COLORS["border"],
                    lightcolor=COLORS["border"], darkcolor=COLORS["border"])
    style.map("TCombobox", fieldbackground=[("readonly", COLORS["surface"])],
              foreground=[("readonly", COLORS["ink"])],
              selectbackground=[("readonly", COLORS["accent_soft"])],
              selectforeground=[("readonly", COLORS["ink"])])
    style.configure("TCheckbutton", background=COLORS["surface"], foreground=COLORS["ink"], padding=(4, 6))
    style.map("TCheckbutton", background=[("active", COLORS["surface_hover"])],
              indicatorbackground=[("selected", COLORS["accent"]), ("!selected", COLORS["surface"])],
              indicatorforeground=[("selected", "#FFFFFF")])
    style.configure("TNotebook", background=COLORS["background"], borderwidth=0, tabmargins=(0, 0, 0, 8))
    style.configure("TNotebook.Tab", padding=(20, 10), background=COLORS["border_soft"], borderwidth=0,
                    foreground=COLORS["muted"])
    style.map("TNotebook.Tab", background=[("selected", COLORS["surface"])],
              foreground=[("selected", COLORS["ink"])])
    style.configure("TSeparator", background=COLORS["border_soft"])
    for orientation in ("Vertical", "Horizontal"):
        style.configure(f"{orientation}.TScrollbar", background="#C8D5E7", troughcolor=COLORS["surface"],
                        bordercolor=COLORS["surface"], lightcolor=COLORS["surface"],
                        darkcolor=COLORS["surface"], arrowcolor=COLORS["muted"], borderwidth=0, arrowsize=12)
        style.map(f"{orientation}.TScrollbar", background=[("active", "#AFC2DF")])


def style_log(widget):
    """日志保持可复制、可键盘访问，采用较舒适的行距。"""
    widget.configure(background=COLORS["surface"], foreground=COLORS["ink"], borderwidth=0,
                     highlightthickness=0, padx=14, pady=10, spacing1=4, spacing3=4,
                     selectbackground=COLORS["selection"], selectforeground=COLORS["ink"],
                     insertbackground=COLORS["ink"])


class _ToolTip:
    """轻量悬浮提示，所有表格与标签共用同一套外观。"""
    active = None

    def __init__(self, widget):
        self.widget = widget
        self.tip = None
        self.after_id = None
        self.key = None

    def schedule(self, delay, text, key, x_root, y_root):
        self.cancel()
        self.key = key
        try:
            self.after_id = self.widget.after(delay, lambda: self._show(text, key, x_root, y_root))
        except tk.TclError:
            self.after_id = None

    def cancel(self):
        if self.after_id is not None:
            try:
                self.widget.after_cancel(self.after_id)
            except tk.TclError:
                pass
            self.after_id = None
        self.key = None
        self.hide()

    def hide(self):
        if self.tip is not None:
            try:
                self.tip.destroy()
            except tk.TclError:
                pass
            self.tip = None
        if _ToolTip.active is self:
            _ToolTip.active = None

    def _show(self, text, key, x_root, y_root):
        self.after_id = None
        try:
            if key != self.key or not self.widget.winfo_exists():
                return
        except tk.TclError:
            return
        if _ToolTip.active is not None and _ToolTip.active is not self:
            _ToolTip.active.hide()
        _ToolTip.active = self
        tip = tk.Toplevel(self.widget)
        tip.withdraw()
        tip.overrideredirect(True)
        try:
            tip.attributes("-topmost", True)
        except tk.TclError:
            pass
        label = tk.Label(tip, text=text, justify="left", wraplength=420,
                         background="#1B2438", foreground="#FFFFFF", padx=12, pady=8,
                         font="TkDefaultFont", relief="flat", highlightthickness=1,
                         highlightbackground="#334768", highlightcolor="#334768")
        label.pack()
        tip.update_idletasks()
        width, height = tip.winfo_reqwidth(), tip.winfo_reqheight()
        screen_width, screen_height = tip.winfo_screenwidth(), tip.winfo_screenheight()
        x = min(max(8, x_root + 14), max(8, screen_width - width - 8))
        y = y_root + 20
        if y + height > screen_height - 8:
            y = max(8, y_root - height - 14)
        tip.geometry(f"+{x}+{y}")
        tip.deiconify()
        self.tip = tip


def attach_text_tooltip(widget, text_getter=None, *, always=False):
    """文本被裁切时，鼠标停留显示完整内容。"""
    if getattr(widget, "_text_tooltip", None) is not None:
        return
    tip = _ToolTip(widget)
    widget._text_tooltip = tip

    def current_text():
        try:
            if text_getter is not None:
                return str(text_getter() or "")
            return str(widget.cget("text") or "")
        except tk.TclError:
            return ""

    def is_clipped():
        if always:
            return True
        try:
            width, height = widget.winfo_width(), widget.winfo_height()
            if width <= 1 or height <= 1:
                return False
            wrap = int(float(widget.cget("wraplength") or 0))
            if wrap:
                return widget.winfo_reqheight() > height + 1 or widget.winfo_reqwidth() > width + 1
            return widget.winfo_reqwidth() > width + 1
        except (tk.TclError, ValueError):
            return False

    def enter(event):
        text = current_text().strip()
        if text and is_clipped():
            tip.schedule(320, text, text, event.x_root, event.y_root)

    def leave(event=None):
        tip.cancel()

    widget.bind("<Enter>", enter, add="+")
    widget.bind("<Leave>", leave, add="+")
    widget.bind("<ButtonPress>", leave, add="+")
    widget.bind("<Destroy>", leave, add="+")


def attach_tree_tooltips(tree):
    """Treeview 单元格或表头放不下时悬浮显示完整值。"""
    if getattr(tree, "_cell_tooltip", None) is not None:
        return
    tip = _ToolTip(tree)
    tree._cell_tooltip = tip
    state = {"key": None}
    style_cache = {}

    def lookup_font(style_name, fallback):
        key = (style_name, fallback)
        if key not in style_cache:
            style = ttk.Style(tree)
            desc = style.lookup(style_name, "font") or style.lookup(fallback, "font") or "TkDefaultFont"
            style_cache[key] = tkfont.Font(root=tree, font=desc)
        return style_cache[key]

    def cell_text(event):
        region = tree.identify_region(event.x, event.y)
        column = tree.identify_column(event.x)
        row = tree.identify_row(event.y)
        if not column:
            return None
        style_name = str(tree.cget("style") or "Treeview") or "Treeview"
        if region == "heading":
            text = str(tree.heading(column, "text") or "")
            if not text:
                return None
            width = tree.column(column, "width")
            font = lookup_font(style_name + ".Heading", "Treeview.Heading")
            return region, row, column, text, width, font.measure(text) + 18 > width
        if region in ("cell", "tree"):
            if not row:
                return None
            if column == "#0":
                text = str(tree.item(row, "text") or "")
            else:
                try:
                    text = str(tree.set(row, column) or "")
                except tk.TclError:
                    return None
            if not text:
                return None
            width = tree.column(column, "width")
            font = lookup_font(style_name, "Treeview")
            return region, row, column, text, width, font.measure(text) + 10 > width
        return None

    def motion(event):
        info = cell_text(event)
        if not info:
            if state["key"] is not None:
                state["key"] = None
                tip.cancel()
            return
        region, row, column, text, width, clipped = info
        key = (region, row, column, text, width)
        if key == state["key"]:
            return
        state["key"] = key
        tip.cancel()
        if clipped:
            tip.schedule(420, text, key, event.x_root, event.y_root)

    def leave(event=None):
        state["key"] = None
        tip.cancel()

    tree.bind("<Motion>", motion, add="+")
    tree.bind("<Leave>", leave, add="+")
    tree.bind("<ButtonPress>", leave, add="+")
    tree.bind("<MouseWheel>", leave, add="+")
    tree.bind("<Button-4>", leave, add="+")
    tree.bind("<Button-5>", leave, add="+")
    tree.bind("<KeyPress>", leave, add="+")
    tree.bind("<Destroy>", leave, add="+")


def fit_table_columns(tree):
    """压缩空白并分配列宽，默认窗口下尽量完整显示，放不下时提供横向滚动和悬浮提示。"""
    columns = tuple(tree["columns"])
    style = ttk.Style(tree)
    style.configure("Account.Treeview.Heading", padding=(8, 10))
    tree.configure(style="Account.Treeview")
    cell_font = tkfont.Font(root=tree, font=style.lookup("Account.Treeview", "font")
                           or style.lookup("Treeview", "font") or "TkDefaultFont")
    head_font = tkfont.Font(root=tree, font=style.lookup("Account.Treeview.Heading", "font")
                           or style.lookup("Treeview.Heading", "font") or cell_font)
    samples = {"qq": "1234567890", "role": "四字角色", "experience": "10000", "partner": "未配对",
               "completion": "12/12", "schedule": "未启用", "status": "21:30 任务完成",
               "diamond": "2026-12-31", "credit": "去授权", "name": "示例账户"}
    minimum_widths = {"name": 68, "qq": 78, "role": 78, "level": 42, "experience": 44,
                      "completion": 48, "partner": 58, "assistant_login": 74, "web_login": 74,
                      "schedule": 58, "status": 86, "credit": 60, "diamond": 82}
    weights = {"name": 2.2, "qq": 1.2, "role": 2.0, "level": 0.7, "experience": 0.9,
               "completion": 0.8, "partner": 1.1, "assistant_login": 1.1, "web_login": 1.1,
               "schedule": 0.8, "status": 3.0, "credit": 1.0, "diamond": 1.5}
    natural = {}
    minimum = {}
    for key in columns:
        heading = tree.heading(key, "text")
        desired = max(head_font.measure(heading) + 24, cell_font.measure(samples.get(key, "")) + 20)
        floor = minimum_widths.get(key, max(48, head_font.measure(heading) + 20))
        minimum[key] = min(desired, floor)
        natural[key] = max(desired, minimum[key])
    total_min = sum(minimum.values())
    total_natural = sum(natural.values())
    scroll = ttk.Scrollbar(tree.master, orient="horizontal", command=tree.xview)
    tree.configure(xscrollcommand=scroll.set)
    spacer = int(tree.column("#0", "width")) + 2

    def resize(event):
        available = max(120, event.width - spacer)
        if available >= total_natural:
            remaining = available - total_natural
            weight_total = sum(weights.get(key, 1.0) for key in columns)
            widths = {key: natural[key] + int(remaining * weights.get(key, 1.0) / weight_total)
                      for key in columns}
        elif available >= total_min:
            capacity = {key: natural[key] - minimum[key] for key in columns}
            total_capacity = sum(capacity.values()) or 1
            shortfall = total_natural - available
            widths = {key: natural[key] - int(shortfall * capacity[key] / total_capacity)
                      for key in columns}
            used = sum(widths.values())
            for key in sorted(columns, key=lambda item: capacity[item], reverse=True):
                if used >= available:
                    break
                if widths[key] < natural[key]:
                    widths[key] += 1
                    used += 1
        else:
            widths = dict(minimum)
        for key, size in widths.items():
            tree.column(key, width=max(minimum[key], size), minwidth=minimum[key], stretch=False)
        if available < total_min:
            if not scroll.winfo_manager():
                scroll.pack(side="bottom", fill="x", before=tree)
        else:
            if scroll.winfo_manager():
                scroll.pack_forget()
            tree.xview_moveto(0)

    tree.bind("<Configure>", resize, add="+")
    attach_tree_tooltips(tree)


def create_checkbox_images(root):
    """首页和活动选择共用 24px 勾选图像。"""
    images = []
    for checked in (False, True):
        image = tk.PhotoImage(master=root, width=24, height=24)
        image.put(COLORS["accent"] if checked else COLORS["subtle"], to=(2, 2, 22, 22))
        image.put(COLORS["accent"] if checked else COLORS["surface"], to=(4, 4, 20, 20))
        if checked:
            for x, y in ((6, 11), (7, 12), (8, 13), (9, 14), (10, 13), (11, 12),
                         (12, 11), (13, 10), (14, 9), (15, 8), (16, 7)):
                image.put("#FFFFFF", to=(x, y, x + 2, y + 3))
        images.append(image)
    return images
