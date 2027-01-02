"""按北京时间记录已确认的回执和余额变动，使用各账户独立的本地快照。"""
from datetime import date, datetime, timedelta
import tkinter as tk
from tkinter import ttk

from activity_catalog import WEB_ACTIVITIES, available_activities, available_portals, beijing_stamp
from activity_config import load_config
from activity_daoju_web import DAOJU_MANUAL
from activity_forum import forum_linked
from activity_http import ActivityError, require_cookie_identity
from activity_login import website_status
from desktop_storage import read_json, write_json


FIELDS = {"fragments": "碎片", "phone_points": "手机积分", "daoju": "聚豆",
          "xinyue_coins": "勇士币", "xinyue_points": "成就点", "xinyue_tickets": "抽奖券",
          "diamond": "黑钻到期", "xinyue_level": "会员", "xinyue_team": "队伍"}
ASSET_GROUPS = {"chronicle": ("fragments",), "phone": ("phone_points",),
                "xinyue": ("xinyue_level", "xinyue_team", "xinyue_coins", "xinyue_points", "xinyue_tickets"),
                "daoju": ("daoju",), "diamond": ("diamond",)}
ASSET_ERRORS = {"未授权", "待登录", "需绑定", "请求频繁", "查询失败"}
ASSET_STATES = ASSET_ERRORS | {"未启用", "未查询", "查询中"}


def active_asset_groups(settings):
    return (available_activities().keys() & set(settings["enabled"]) & ASSET_GROUPS.keys()) | {"diamond"}


def _asset_value(key, value):
    return f"{value}/2" if key == "xinyue_team" else str(value)


def asset_cells(row, settings, *, refreshing=False):
    """首页和资产表共用当前状态。历史值只在上次记录中展示。"""
    active = active_asset_groups(settings)
    values, errors = row["assets"], row.get("errors", {})
    cells = {}
    for group, fields in ASSET_GROUPS.items():
        for key in fields:
            if group not in active:
                cells[key] = "未启用"
            elif refreshing is True or (refreshing and group in refreshing):
                cells[key] = "查询中"
            elif key in errors:
                error = errors[key]
                cells[key] = error if isinstance(error, str) and error in ASSET_ERRORS else "查询失败"
            elif values.get(key) is None:
                cells[key] = "未查询"
            else:
                cells[key] = _asset_value(key, values[key])
    return cells


def asset_times(row, cells):
    current, previous = {}, {}
    for key, cell in cells.items():
        value = row.get("assets", {}).get(key)
        if value is None:
            continue
        try:
            stamp = datetime.fromisoformat(row["dates"][key]).strftime("%m-%d %H:%M")
        except (KeyError, TypeError, ValueError):
            stamp = "时间未知"
        if cell in ASSET_STATES:
            previous.setdefault(stamp, []).append(f"{FIELDS[key]} {_asset_value(key, value)}")
        else:
            current.setdefault(stamp, []).append(FIELDS[key])
    parts = []
    if len(current) == 1:
        parts.append("更新于 " + next(iter(current)))
    else:
        parts.extend(f"{'、'.join(labels)} {stamp}" for stamp, labels in current.items())
    parts.extend(f"上次记录 {stamp}  {'、'.join(labels)}" for stamp, labels in previous.items())
    return "  ·  ".join(parts)


def due_asset_groups(directory, settings):
    """启动时按组补查。跨北京时间自然日需重新建立当日基线。"""
    row = read_overview(directory)
    now = datetime.fromisoformat(beijing_stamp())

    def stale(key):
        if key not in row["assets"] or key in row.get("errors", {}):
            return True
        try:
            stamp = datetime.fromisoformat(row["dates"][key])
            return now.date() != stamp.date() or not timedelta() <= now - stamp < timedelta(hours=1)
        except (KeyError, ValueError, TypeError):
            return True

    return {group for group in active_asset_groups(settings) if any(stale(k) for k in ASSET_GROUPS[group])}


def read_overview(directory):
    try:
        data = read_json(directory / "overview.json")
    except FileNotFoundError:
        return {"assets": {}, "dates": {}, "days": {}, "errors": {}}
    if (not isinstance(data, dict) or any(not isinstance(data.get(k), dict) for k in ("assets", "dates", "days"))
            or not isinstance(data.setdefault("errors", {}), dict)):
        raise ValueError("资产记录无法读取")
    return data


def record_assets(directory, assets, receipts=(), *, errors=None, daoju_web_only=False):
    """首次看到一项资产时只记基线。跨天仅沿用昨天的末值，断档不推算收益。"""
    stamp = beijing_stamp()
    today = stamp[:10]
    data = read_overview(directory)
    balances, dates, days = data["assets"], data["dates"], data["days"]
    for key, status in (errors or {}).items():
        if key in FIELDS and status in ASSET_ERRORS:
            data["errors"][key] = status
    daily = days.get(today, {"start": {}, "end": {}, "receipts": []})
    for key, value in assets.items():
        if key not in FIELDS or value is None:
            continue
        if key in ("diamond", "xinyue_level"):
            if not isinstance(value, str) or not value:
                continue
            value = value[:10] if key == "diamond" else value[:30]
        elif not str(value).isascii() or not str(value).isdigit():
            continue
        else:
            value = int(value)
        if key == "daoju":
            if daoju_web_only:
                data["daoju_web_only"] = True
            else:
                data.pop("daoju_web_only", None)
        if key not in daily["start"]:
            yesterday = key in dates and (date.fromisoformat(today) - date.fromisoformat(dates[key][:10])).days == 1
            daily["start"][key] = balances[key] if yesterday else value
        balances[key] = daily["end"][key] = value
        dates[key] = stamp
        data["errors"].pop(key, None)
    for name in receipts:
        if isinstance(name, str) and name:
            daily["receipts"].append([stamp[11:16], name[:100]])
    if daily["end"] or daily["receipts"]:
        days[today] = daily
    data["days"] = {k: days[k] for k in sorted(days)[-31:]}
    write_json(directory / "overview.json", data, secret=True)


def changes(day):
    rows = []
    for key, end in day.get("end", {}).items():
        start = day["start"].get(key)
        if key == "diamond":
            try:
                delta = (date.fromisoformat(end) - date.fromisoformat(start)).days
            except (ValueError, TypeError):
                continue
            if delta:
                rows.append(f"黑钻 {delta:+d} 天")
        elif key not in ("xinyue_level", "xinyue_team") and isinstance(start, int) and start != end:
            rows.append(f"{FIELDS[key]} {end-start:+d}")
    return "，".join(rows) or "暂无可确认变动"


def deadlines(now=None):
    now = beijing_stamp(now)
    from activity_catalog import custom_activity_catalog
    today = date.fromisoformat(now[:10])
    clock = datetime.fromisoformat(now)
    catalog = available_activities(clock) | available_portals(clock)
    catalog.update(custom_activity_catalog(clock))
    return sorted((end, name, url) for name, end, url in catalog.values()
                  if end and 0 <= (date.fromisoformat(end[:10]) - today).days <= 3)


def clear_grant_errors(directory, *groups):
    """新授权已保存，旧授权的失败提示不再适用。余额和查询时间等复查后再更新。"""
    row = read_overview(directory)
    expired = {field for group in groups for field in ASSET_GROUPS[group]
               if row["errors"].get(field) in ("未授权", "待登录")}
    restored = "daoju" in groups and row.pop("daoju_web_only", False)
    if expired or restored:
        for field in expired:
            del row["errors"][field]
        write_json(directory / "overview.json", row, secret=True)


def daoju_needs_grant(row, session, result, settings, *, custom=False):
    if (row.get("daoju_web_only") or "daoju" in result.get("service_errors", {})
            or row["errors"].get("daoju") in ("未授权", "待登录")):
        return True
    try:
        cookie = settings["daoju_cookie"] or ("" if custom else settings["web_cookie"])
        grant = require_cookie_identity(cookie, session.get("uin"))
    except ActivityError:
        return True
    return not (grant.get("uin") and grant.get("skey"))


def reminders(directory, session, result, settings):
    enabled = available_activities().keys() & set(settings["enabled"])
    custom = set()
    if any(k.startswith("custom_") for k in settings["enabled"]):
        from activity_catalog import custom_activity_catalog
        from activity_custom import required_scopes
        from activity_rules import load_rules
        rules = load_rules()
        for key in custom_activity_catalog(rules=rules).keys() & set(settings["enabled"]):
            custom.update(required_scopes(rules[key]))
    alerts = []
    row = read_overview(directory)
    failures = row["errors"]
    def unauthorized(group):
        return group in enabled and any(failures.get(field) == "未授权" for field in ASSET_GROUPS[group])

    if result.get("auth_expired") or unauthorized("chronicle") or not all(session.get(k) for k in ("uin", "userId", "token")):
        alerts.append("助手需扫码")
    elif session.get("roleConfirmed") is False:
        alerts.append("请确认首选角色")
    if (enabled & WEB_ACTIVITIES) - {"daoju"} or "web" in custom:
        status = website_status(settings, result)
        if status in ("未授权", "已失效"):
            alerts.append("官网" + status)
        elif unauthorized("phone"):
            alerts.append("官网已失效")
    errors = result.get("service_errors", {})
    if "daoju" in enabled or "daoju" in custom:
        if (row.get("daoju_web_only") and "daoju" in enabled and "daoju" in row["assets"]
                and "daoju" not in failures):
            alerts.append(DAOJU_MANUAL)
        elif daoju_needs_grant(row, session, result, settings, custom="daoju" in custom):
            alerts.append("道聚城需授权")
    if "forum" in enabled:
        if "forum" in errors or not forum_linked(directory):
            alerts.append("论坛需登录")
        elif (directory / "forum_identity.json").exists():
            identity = read_json(directory / "forum_identity.json")
            if identity.get("denied_on") == beijing_stamp()[:10]:
                alerts.append("论坛用户组受限")
    if "xinyue" in enabled and ("xinyue" in errors or unauthorized("xinyue")):
        alerts.append("心悦需重新授权")
    from activity_auto_rewards import load_plans
    for plan in load_plans(directory).values():
        if plan.get("pending"):
            alerts.append("自动兑换待核实")
            break
    return alerts


def _table(parent, titles, widths, height=6):
    from desktop_theme import attach_tree_tooltips
    frame = ttk.Frame(parent)
    frame.pack(fill="both", expand=True)
    keys = list(range(len(titles)))
    tree = ttk.Treeview(frame, columns=keys, show="headings", height=height, selectmode="browse")
    for col, title, width in zip(keys, titles, widths):
        tree.heading(col, text=title, anchor="w")
        tree.column(col, width=width, minwidth=width, anchor="w")
    bar = ttk.Scrollbar(frame, command=tree.yview)
    bar.pack(side="right", fill="y")
    xbar = ttk.Scrollbar(frame, orient="horizontal", command=tree.xview)
    xbar.pack(side="bottom", fill="x")
    tree.configure(yscrollcommand=bar.set, xscrollcommand=xbar.set)
    tree.pack(fill="both", expand=True)
    attach_tree_tooltips(tree)
    return tree


def show_overview(app):
    old = getattr(app, "overview_window", None)
    if old and old.winfo_exists():
        old.lift()
        return
    window = app.overview_window = tk.Toplevel(app.root)
    window.title("资产与收益")
    window.transient(app.root)
    window.geometry(f"{min(window.winfo_screenwidth()-60, 1190)}x{min(window.winfo_screenheight()-90, 790)}")
    panel = ttk.Frame(window, padding=18)
    panel.pack(fill="both", expand=True)
    heading = ttk.Frame(panel)
    heading.pack(fill="x", pady=(0, 10))
    ttk.Label(heading, text="资产与收益", style="Title.TLabel").pack(side="left")
    query = ttk.Button(heading, text="刷新所选账户", command=lambda: start("assets"))
    query.pack(side="right")
    authorize = ttk.Button(heading, text="补齐授权", command=lambda: start("authorize"))
    authorize.pack(side="right", padx=8)
    recover = ttk.Button(heading, text="补领待处理项", command=lambda: start("recover"))
    recover.pack(side="right")
    ttk.Label(panel, text="选择账户查看最近 31 个有记录的日期。刷新只查余额，补领不使用兑换计划。",
              style="Muted.TLabel").pack(anchor="w", pady=(0, 8))
    columns = ("fragments", "phone_points", "daoju", *ASSET_GROUPS["xinyue"], "diamond")
    accounts = _table(panel, ["账户", *(FIELDS[k] for k in columns), "今日回执"],
                      [120, 80, 96, 80, 125, 80, 85, 85, 85, 124, 105], 5)
    detail = tk.StringVar(window)
    note = ttk.Label(panel, textvariable=detail, wraplength=1050, style="Muted.TLabel")
    note.pack(fill="x", pady=8)
    panel.bind("<Configure>", lambda e: note.configure(wraplength=max(240, e.width - 40)))
    from desktop_theme import attach_text_tooltip
    attach_text_tooltip(note, detail.get)
    history = _table(panel, ["日期", "余额净变化", "领奖回执"], [135, 430, 490], 4)
    from tkinter.scrolledtext import ScrolledText
    from desktop_theme import style_log
    info = ScrolledText(panel, height=3, wrap="word", state="disabled")
    style_log(info)
    info.pack(fill="x", pady=6)
    footer = ttk.Frame(panel)
    footer.pack(fill="x")
    ttk.Label(footer, text="首次查询只建立基线。净变化包含游戏内收支，回执不代表邮件已到账。",
              style="Muted.TLabel").pack(side="left")
    ttk.Button(footer, text="关闭", command=window.destroy).pack(side="right")
    data = {}

    def show_day(event=None):
        selected = history.selection()
        text = "暂无记录"
        if selected and selected[0] in day_rows:
            items = day_rows[selected[0]]["receipts"]
            text = "  ·  ".join(" ".join(r) for r in items) or "当日没有已确认的回执"
        info.configure(state="normal")
        info.delete("1.0", "end")
        info.insert("1.0", text)
        info.configure(state="disabled")

    day_rows = {}
    def select(event=None):
        chosen = accounts.selection()
        uid = chosen[0] if chosen else None
        running = uid in data and app.assets_refreshing(uid)
        query.configure(text="查询中…" if running else "刷新所选账户")
        for button in (query, authorize, recover):
            button.configure(state="normal" if uid in data and not running else "disabled")
        if uid not in data:
            detail.set("暂无账户，请先扫码登录")
            history.delete(*history.get_children())
            day_rows.clear()
            show_day()
            return
        previous = history.selection()
        row, alerts, cells = data[uid]
        status = "正在查询资产" if running else app.statuses.get(uid, "")
        moments = asset_times(row, cells)
        if not moments and "未查询" in cells.values():
            moments = "点击“刷新所选账户”查询余额"
        detail.set("  ·  ".join(filter(None, [status, *alerts, moments])))
        history.delete(*history.get_children())
        day_rows.clear()
        day_rows.update(row.get("days", {}))
        for day in sorted(day_rows, reverse=True):
            row = day_rows[day]
            history.insert("", "end", iid=day, values=(day, changes(row), f"{len(row['receipts'])} 条 · " +
                           "、".join(r[1] for r in row["receipts"]) if row["receipts"] else "—"))
        if history.get_children():
            history.selection_set(previous[0] if previous and previous[0] in day_rows else history.get_children()[0])
        show_day()

    def start(action):
        selected = accounts.selection()
        target = next((a for a in app.accounts if a["id"] in selected), None)
        if not target or app.assets_refreshing(target["id"]):
            return
        if action == "authorize":
            app.complete_authorization(target, parent=window)
        else:
            app.enqueue(target, action)

    def refresh():
        before = accounts.selection()
        data.clear()
        for account in app.accounts:
            path = app.account_path(account)
            uid = account["id"]
            _, session, result, _, _ = app.account_snapshots[uid]
            row = {}
            try:
                row = read_overview(path)
                settings = load_config(path)
                cells = asset_cells(row, settings, refreshing=app.refreshing_groups(uid))
                alerts = reminders(path, session, result, settings)
            except (ActivityError, OSError, TypeError, ValueError):
                cells, alerts = dict.fromkeys(FIELDS, "查询失败"), ["本地记录异常，请检查账户配置"]
            data[uid] = row, alerts, cells
            today = row.get("days", {}).get(beijing_stamp()[:10], {})
            values = [account["name"], *(cells[k] for k in columns), len(today.get("receipts", []))]
            if accounts.exists(uid):
                accounts.item(uid, values=values)
            else:
                accounts.insert("", "end", iid=uid, values=values)
        for uid in set(accounts.get_children()) - data.keys():
            accounts.delete(uid)
        if data and not (before and before[0] in data):
            accounts.selection_set(app.selected_identifier if app.selected_identifier in data else next(iter(data)))
        select()

    accounts.bind("<<TreeviewSelect>>", select)
    history.bind("<<TreeviewSelect>>", show_day)
    window.bind("<Escape>", lambda event: window.destroy())
    app.refresh_overview = refresh
    refresh()
