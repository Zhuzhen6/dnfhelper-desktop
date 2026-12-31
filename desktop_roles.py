"""按 QQ 单独保存助手角色与本机首选。不会调用官网换绑。"""
import re
import tkinter as tk
from pathlib import Path
from tkinter import ttk, messagebox

from desktop_storage import read_json, write_json


ROLE_FIELDS = {
    "sRoleId": "originalRoleId", "uniqueRoleId": "roleId", "sPartition": "serverId",
    "serverName": "serverName", "roleName": "roleName", "roleJob": "roleJob",
    "roleLevel": "level", "areaName": "areaName", "areaId": "areaId",
}


def normalized_qq(value):
    """扫码和角色数据共用同一 QQ 格式，无法确认时返回空串。"""
    qq = str(value).lstrip("o0")
    return qq if re.fullmatch(r"[1-9][0-9]{4,19}", qq) else ""


def _qq(data):
    qq = normalized_qq(data.get("uin")) if isinstance(data, dict) else ""
    if not qq:
        raise ValueError("无法确认角色所属 QQ，请重新扫码")
    return qq


def _key(role):
    return f"{role.get('sPartition', '')}:{role.get('sRoleId', '')}:{role.get('uniqueRoleId', '')}"


def _roles(items, *, login_qq=None):
    if not isinstance(items, list):
        raise ValueError("角色列表无效，请重新扫码")
    result = {}
    seen = set()
    for item in items:
        if not isinstance(item, dict):
            if login_qq:
                continue
            raise ValueError("角色数据不完整，请重新扫码")
        if login_qq and item.get("uin") and _qq(item) != login_qq:
            raise ValueError("角色列表与当前 QQ 不一致")
        role = {key: str(item.get(source if login_qq else key) or "")
                for key, source in ROLE_FIELDS.items()}
        key = _key(role)
        duplicate = key in seen
        seen.add(key)
        if (duplicate or not re.fullmatch(r"[1-9][0-9]*:[1-9][0-9]*:[^:\s]+", key)
                or not role["roleName"].strip() or not role["serverName"].strip()):
            if login_qq:
                result.pop(key, None)
                continue
            raise ValueError("角色编号重复或资料不完整，请重新扫码")
        result[key] = role
    return result


def _cache(directory, session):
    path = directory / "roles.json"
    if not path.exists():
        return {}, ""
    data = read_json(path)
    if _qq(data) != _qq(session):
        raise ValueError("角色缓存与当前 QQ 不一致，请重新扫码")
    preferred = data.get("preferred", "")
    if not isinstance(preferred, str):
        raise ValueError("首选角色记录无效，请重新扫码")
    return _roles(data.get("roles")), preferred


def _store(directory, session, roles, preferred):
    if preferred:
        # 角色消失或区服变化时不擅自改选另一个角色。
        session.update(roles.get(preferred, dict.fromkeys(ROLE_FIELDS, "")))
        session["roleConfirmed"] = preferred in roles
    cache = {"uin": _qq(session), "roles": list(roles.values()), "preferred": preferred}
    write_json(directory / "roles.json", cache, secret=True)
    write_json(directory / "session.json", session, secret=True)
    return session


def save_login_roles(directory, session, raw_roles, select_role):
    """将助手字段映射为当前活动所用字段，登录凭据中仅保留所选的一组。"""
    directory = Path(directory)
    qq = _qq(session)
    path = directory / "session.json"
    if path.exists() and _qq(read_json(path)) != qq:
        raise ValueError("扫码 QQ 与原账户不一致")
    _, preferred = _cache(directory, session)
    roles = _roles(raw_roles, login_qq=qq)
    # 扫码结果缺项或重复时，保留可供手动选择的角色，但不能推断唯一主角色。
    if not preferred:
        session.update(dict.fromkeys(ROLE_FIELDS, ""), roleConfirmed=False)
        if roles and len(roles) == len(raw_roles):
            chosen, confirmed = select_role(raw_roles)
            if confirmed:
                key = _key({field: chosen.get(source) for field, source in ROLE_FIELDS.items()})
                session.update(roles[key], roleConfirmed=True)
    return _store(directory, session, roles, preferred)


def transfer_roles(source, target):
    """重复扫码合并账户时，使用本次角色清单与原账户的本机首选。"""
    source, target = Path(source), Path(target)
    session = read_json(source / "session.json")
    if _qq(read_json(target / "session.json")) != _qq(session):
        raise ValueError("扫码账户不一致，未迁移角色")
    roles, _ = _cache(source, session)
    _, preferred = _cache(target, session)
    return _store(target, session, roles, preferred)


def _choose(directory, expected_qq, key):
    session = read_json(directory / "session.json")
    if _qq(session) != expected_qq:
        raise ValueError("当前账户已变化，请重新打开角色管理")
    roles, _ = _cache(directory, session)
    if key not in roles:
        raise ValueError("角色列表已变化，请重新打开角色管理")
    return _store(directory, session, roles, key)


def show_roles(parent, directory, name, on_change):
    directory = Path(directory)
    try:
        session = read_json(directory / "session.json")
        qq = _qq(session)
        roles, preferred = _cache(directory, session)
    except (OSError, ValueError):
        messagebox.showerror("角色管理", "无法核实角色列表，请为该账户重新扫码登录。", parent=parent)
        return
    if not roles:
        messagebox.showinfo("角色管理", "暂无本机角色列表，请为该账户重新扫码登录。", parent=parent)
        return

    window = tk.Toplevel(parent)
    window.title(f"角色管理 · {name}")
    window.transient(parent)
    panel = ttk.Frame(window, padding=18)
    panel.pack(fill="both", expand=True)
    panel.columnconfigure(0, weight=1)
    panel.rowconfigure(2, weight=1)
    ttk.Label(panel, text="选择首选角色", style="Title.TLabel").grid(row=0, column=0, sticky="w")
    hint = "用于后续首次绑定和助手领奖，已绑定的官网活动保持原角色。"
    if preferred and preferred not in roles:
        hint = "原首选角色已不在列表中，请重新选择。已有官网绑定保持不变。"
    ttk.Label(panel, text=hint, style="Muted.TLabel").grid(row=1, column=0, sticky="w", pady=(6, 12))
    tree = ttk.Treeview(panel, columns=("name", "server", "job", "level"), show="headings",
                        selectmode="browse", height=min(11, max(4, len(roles))))
    for column, title, width in (("name", "角色", 165), ("server", "区服", 140),
                                  ("job", "职业", 125), ("level", "等级", 60)):
        tree.heading(column, text=title, anchor="w")
        tree.column(column, width=width, anchor="w")
    scrollbar = ttk.Scrollbar(panel, orient="vertical", command=tree.yview)
    tree.configure(yscrollcommand=scrollbar.set)
    tree.grid(row=2, column=0, sticky="nsew")
    scrollbar.grid(row=2, column=1, sticky="ns")
    for key, role in roles.items():
        tree.insert("", "end", iid=key, values=(role["roleName"], role["serverName"],
                                                role["roleJob"] or "—", role["roleLevel"] or "—"))

    def save():
        if not tree.selection():
            return
        try:
            _choose(directory, qq, tree.selection()[0])
        except (OSError, ValueError):
            messagebox.showerror("保存失败", "账户或角色列表已变化，请重新打开角色管理后再试。", parent=window)
            return
        window.destroy()
        if on_change:
            on_change()

    footer = ttk.Frame(panel)
    footer.grid(row=3, column=0, sticky="e", pady=(16, 0))
    ttk.Button(footer, text="取消", command=window.destroy).pack(side="left", padx=8)
    confirm = ttk.Button(footer, text="设为首选", style="Primary.TButton", command=save, state="disabled")
    confirm.pack(side="left")
    tree.bind("<<TreeviewSelect>>", lambda event: confirm.configure(state="normal" if tree.selection() else "disabled"))
    current = preferred or (_key(session) if session.get("roleConfirmed") else "")
    if current in roles:
        tree.selection_set(current)
        tree.focus(current)
        tree.see(current)
    window.bind("<Escape>", lambda event: window.destroy())
    window.grab_set()
    tree.focus_set()
    return window
