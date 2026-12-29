"""每个账户的兑换窗口。即刻兑换和随活动执行的计划各自确认。"""
import json
import re
import tkinter as tk
import webbrowser
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, replace
from tkinter import messagebox, ttk

from activity_auto_rewards import BALANCES, SLOTS, limit_for, load_plans, make_plan, save_plan, slot_for
from activity_catalog import ACTIVITIES, available_activities, beijing_now
from activity_chronicle_rewards import DRAW_COST, query_fragment_catalog, run_fragment_rewards
from activity_config import load_config
from activity_daoju import daoju_balance, daoju_choices, exchange_daoju
from activity_http import ActivityError, ActivityHttp
from activity_ide import IdeActivity
from activity_xinyue_shop import query_xinyue_choices, redeem_xinyue
from desktop_storage import read_json
from desktop_theme import apply_theme


@dataclass(frozen=True)
class Choice:
    label: str
    key: str
    cost: int
    unit: str
    maximum: int = 1


def phone_goods(http):
    response = http.request("GET", ACTIVITIES["phone"][2] + "js/packConfig.js")
    if response.is_redirect:
        raise ActivityError("兑换目录已跳转，请到官网核实")
    raw = response.content
    try:
        text = raw.decode("utf-8-sig")
    except UnicodeDecodeError:
        text = raw.decode("gb18030")
    # 官网实际使用从 0 开始的 exchangePackMap2。仅解析数据，不执行远程脚本。
    match = re.search(r'\bvar\s+exchangePackMap2\s*=\s*(\{.*?\})\s*;', text, re.S)
    if not match:
        raise ActivityError("无法识别手机积分兑换目录，请在官网查看")
    items = json.loads(re.sub(r",\s*}", "}", match[1]))
    if not isinstance(items, dict) or not items:
        raise ActivityError("手机积分目录为空")
    choices = []
    for key, item in items.items():
        if (not key.isdecimal() or not isinstance(item, dict) or not isinstance(item.get("name"), str)
                or not item["name"] or type(item.get("req")) is not int or not 1 <= item["req"] <= 6):
            raise ActivityError("手机积分目录已变化，请在官网核实")
        choices.append(Choice(item["name"], key, item["req"], "积分"))
    return choices


def phone_state(activity):
    result = activity.call("414203")
    if not isinstance(result, dict):
        raise ActivityError("未确认手机积分状态")
    if str(result.get("bindFlag")) != "0":
        raise ActivityError("请先在官网完成手机绑定")
    points = result.get("iIntegral")
    if not str(points).isdecimal() or not 0 <= int(points) <= 6:
        raise ActivityError("未确认手机积分余额")
    return int(points), str(result.get("isMonthDo"))


def phone_info(http, session, config):
    activity = IdeActivity(http, "phone", ACTIVITIES["phone"][2], session, config)
    role = activity.query_binding()
    if not role:
        raise ActivityError("请先到官方页面确认领奖角色")
    return activity, role, *phone_state(activity)


def finish_phone_exchange(activity, choice, before, assets):
    uncertain = "积分扣减未确认，未补领本月积分，请在官网查看兑换记录，勿重复提交"
    try:
        after, monthly = phone_state(activity)
    except (ActivityError, OSError, ValueError) as error:
        raise ActivityError(uncertain) from error
    if after != before - choice.cost:
        raise ActivityError(uncertain)
    assets["phone_points"] = after
    completed = f"已兑换「{choice.label}」"
    if monthly != "0":
        note = "本月积分已领取" if monthly == "1" else "本月领取状态未知，未补领"
        return f"{completed}，剩余 {after} 积分。{note}"

    # 达到 6 分上限时，兑换腾出空间后才可领取本月积分。超时也只回查，不重发。
    try:
        activity.call("415262")
    except (ActivityError, OSError, ValueError):
        pass
    warning = f"{completed}，勿重复兑换。本月积分补领未确认，请在官网核实"
    try:
        balance, received = phone_state(activity)
    except (ActivityError, OSError, ValueError) as error:
        raise ActivityError(warning) from error
    if received != "1" or balance != after + 1:
        raise ActivityError(warning)
    assets["phone_points"] = balance
    return f"{completed}，已补领本月 1 积分，剩余 {balance} 积分"


def priced_choices(choices, balance):
    """保留可浏览的目录，余额不足时禁止确认。"""
    return [choice if balance >= choice.cost else replace(choice, maximum=0) for choice in choices]


def query_choices(key, http, session, config, *, assets=None, automatic=False):
    assets = assets if assets is not None else {}
    if key not in available_activities():
        raise ActivityError("活动已截止")
    if key == "phone":
        _, role, points, _ = phone_info(http, session, config)
        assets["phone_points"] = points
        return f"手机积分 {points} 分 · 绑定角色尾号 {role[1][-4:]}", priced_choices(phone_goods(http), points), role
    if key == "daoju":
        points = daoju_balance(http, session, config)
        assets["daoju"] = points
        items = [Choice(title.rsplit(" · ", 1)[0], code, int(code.split(":")[1]), "聚豆")
                 for code, title in daoju_choices(http).items()]
        return f"可用聚豆 {points} 个 · 助手主角色", priced_choices(items, points), None
    if key == "xinyue":
        return query_xinyue_choices(http, session, config, assets=assets)
    if key == "chronicle":
        catalog = query_fragment_catalog()
        assets["fragments"] = catalog["points"]
        choices = [Choice(item["name"], item["id"], item["cost"], "碎片", int(item["used"] < item["limit"]))
                   for item in catalog["items"] if not item["locked"] and (automatic or item["used"] < item["limit"])
                   and catalog["level"] >= item["level"]]
        choices.append(Choice("碎片抽奖", "draw", DRAW_COST, "碎片", min(100, catalog["points"] // DRAW_COST)))
        info = "编年史 {level} 级 · 可用碎片 {points} 个".format(**catalog)
        return info, priced_choices(choices, catalog["points"]), None
    raise ActivityError("此活动没有独立兑换操作")


def redeem(key, http, session, config, choice, count, role, *, reserve=0, assets=None, before_submit=None):
    assets = assets if assets is not None else {}
    if key not in available_activities():
        raise ActivityError("活动已截止，未提交兑换")
    if type(count) is not int or not 1 <= count <= choice.maximum:
        raise ActivityError("数量超出可选范围")
    if type(reserve) is not int or reserve < 0:
        raise ActivityError("保留数量无效")
    if key == "phone":
        activity, current, before, monthly = phone_info(http, session, config)
        assets["phone_points"] = before
        if role != current or choice not in phone_goods(http):
            raise ActivityError("绑定角色或商品已变化，请刷新后再选")
        if before_submit and (before != 6 or monthly != "0"):
            if monthly not in ("0", "1"):
                raise ActivityError("未确认本月积分领取状态，未自动兑换")
            return "积分未满或本月已领，未自动兑换"
        if before < choice.cost + reserve:
            raise ActivityError(f"当前仅有 {before} 积分，需保留 {reserve} 积分，未提交兑换")
        if before_submit:
            before_submit()
        activity.call("415424", iIndex=choice.key)
        return finish_phone_exchange(activity, choice, before, assets)
    if key == "daoju":
        name = exchange_daoju(http, session, config, choice.key, reserve=reserve, before_submit=before_submit)
        try:
            assets["daoju"] = daoju_balance(http, session, config)
        except (ActivityError, OSError, ValueError):
            assets.pop("daoju", None)
            return f"已兑换 {name}，暂时无法刷新余额，请在道聚城核实"
        return f"已兑换 {name}，剩余 {assets['daoju']} 聚豆"
    if key == "xinyue":
        return redeem_xinyue(http, session, config, choice, count, role, reserve=reserve,
                             assets=assets, before_submit=before_submit)
    if key == "chronicle":
        summary = {"actions": [], "pending": []}
        options = ({"fragment_draws": count} if choice.key == "draw" else
                   {"fragment_item": choice.key, "fragment_cost": choice.cost, "fragment_name": choice.label})
        run_fragment_rewards(summary, options, reserve=reserve, before_submit=before_submit)
        if summary["pending"]:
            raise ActivityError(summary["pending"][0])
        assets["fragments"] = summary["fragment_catalog"]["points"]
        return f"已完成「{choice.label}」，剩余 {summary['fragment_catalog']['points']} 个碎片"
    raise ActivityError("未知的兑换操作")


def configure_plan(root, directory, key, item, session, role, on_save):
    slot = slot_for(key, item)
    old = load_plans(directory).get(slot, {})
    trigger = {
        "phone": "满 6 分且本月未领时兑换 1 次，成功后补领本月积分。",
        "chronicle_draw": "仅在每月最后一天抽奖，用保留数量以上的剩余碎片。",
        "xinyue_draw": "每日最多一批，每批最多使用 30 张抽奖券。",
    }.get(slot, "满足条件时每天最多兑换 1 件。")
    if key == "chronicle":
        trigger += "先兑换后抽奖，两项共用较高的保留数量。"
    box = tk.Toplevel(root)
    box.title("设置自动抽奖" if item.key == "draw" else "设置自动兑换")
    box.resizable(False, False)
    box.transient(root)
    body = ttk.Frame(box, padding=20)
    body.pack(fill="both", expand=True)
    ttk.Label(body, text=f"{item.label} · 每次 {item.cost} {item.unit}", wraplength=360).pack(anchor="w")
    ttk.Label(body, text=trigger, wraplength=360, style="Muted.TLabel").pack(anchor="w", pady=(6, 12))
    reserve = tk.StringVar(value=str(old.get("reserve", 0)))
    limit = tk.StringVar(value=str(old.get("limit", 1)))
    cap_title = "每月最多 1 次" if key == "phone" else f"每月最多（1–{limit_for(slot)} 次）"
    for title, variable in ((f"至少保留（{item.unit}）", reserve), (cap_title, limit)):
        row = ttk.Frame(body)
        row.pack(fill="x", pady=3)
        ttk.Label(row, text=title).pack(side="left")
        ttk.Entry(row, width=8, textvariable=variable,
                  state="disabled" if variable is limit and key == "phone" else "normal").pack(side="right")
    error = tk.StringVar()
    ttk.Label(body, textvariable=error, wraplength=360).pack(anchor="w", pady=5)

    def confirm():
        try:
            plan = make_plan(key, item, session, role, int(reserve.get()), int(limit.get()))
            text = (f"QQ 尾号 {plan['account'][-4:]} · 角色尾号 {plan['role'].split(':')[1][-4:]}\n"
                    f"{item.label} · 每次 {item.cost} {item.unit}\n{trigger}\n"
                    f"每月最多 {plan['limit']} 次，最多消耗 {plan['limit'] * item.cost} {item.unit}，"
                    f"至少保留 {plan['reserve']} {item.unit}。")
            if old.get("enabled"):
                text += f"\n将替换原计划「{old['label']}」，保留本月已用次数。"
            if old.get("pending"):
                text += "\n上次提交结果不明。请先到官网核实，确认后将恢复执行。"
            text += "\n\n今后执行该活动时自动扣减，不再逐次询问。确认开启？"
            if not messagebox.askyesno("确认自动执行", text, parent=box, default="no"):
                return
            save_plan(directory, slot, plan, reviewed=bool(old.get("pending")))
        except (ActivityError, OSError, ValueError) as exc:
            error.set(str(exc) if isinstance(exc, ActivityError) else
                      "请输入整数" if isinstance(exc, ValueError) else "保存失败，请检查账户目录")
            return
        box.destroy()
        on_save()

    buttons = ttk.Frame(body)
    buttons.pack(fill="x")
    ttk.Button(buttons, text="确认设置", style="Primary.TButton", command=confirm).pack(side="right")
    ttk.Button(buttons, text="取消", command=box.destroy).pack(side="right", padx=6)
    box.bind("<Escape>", lambda event: box.destroy())
    box.grab_set()


def show_rewards(directory, key):
    if key == "jianbao26":
        from desktop_jianbao_shop import show_stone_shop
        return show_stone_shop(directory)
    if key not in SLOTS:
        raise ActivityError("未识别的兑换活动")
    config = load_config(directory)
    session = read_json(directory / "session.json")
    http = ActivityHttp()
    http.deadline = ACTIVITIES[key][1]
    root = tk.Tk()
    apply_theme(root)
    title = ACTIVITIES[key][0]
    root.title(title + " · 兑换与抽奖")
    root.resizable(False, False)
    panel = ttk.Frame(root, padding=24)
    panel.pack(fill="both", expand=True)
    ttk.Label(panel, text=title, style="Title.TLabel").pack(anchor="w")
    account = "QQ 尾号 " + str(session["uin"])[-4:]
    if key in ("daoju", "chronicle"):
        account += f" · {session.get('serverName', '')} {session.get('roleName', '')}"
    ttk.Label(panel, text=account, style="Muted.TLabel").pack(anchor="w", pady=(5, 16))
    status = tk.StringVar()
    ttk.Label(panel, textvariable=status, wraplength=430, width=53).pack(anchor="w")
    select = ttk.Combobox(panel, state="disabled", width=46)
    select.pack(fill="x", pady=(16, 8))
    options = ttk.Frame(panel)
    options.pack(fill="x")
    ttk.Label(options, text="本次数量").pack(side="left")
    quantity = ttk.Combobox(options, state="disabled", width=8)
    quantity.pack(side="left", padx=6)
    hint = tk.StringVar()
    ttk.Label(panel, textvariable=hint, style="Muted.TLabel", wraplength=420).pack(anchor="w", pady=(12, 20))
    plans = ttk.Frame(panel)
    plans.pack(fill="x", pady=(0, 12))
    footer = ttk.Frame(panel)
    footer.pack(fill="x")
    executor = ThreadPoolExecutor(max_workers=1)
    choices = []
    role = None
    submitting = False
    failed = False

    def close():
        if not submitting:
            root.destroy()

    def disable(slot, review=False):
        if review and not messagebox.askyesno(
                "核对上次记录", "请在官网核实上次是否已扣费。\n已核对记录并停用此计划？本月已占用次数会保留。",
                parent=root, default="no"):
            return
        try:
            save_plan(directory, slot, None, reviewed=review)
            refresh_plans()
        except (ActivityError, OSError, ValueError):
            hint.set("未能停用，请稍后重试")

    def refresh_plans():
        for child in plans.winfo_children():
            child.destroy()
        saved = load_plans(directory)
        for slot in SLOTS[key]:
            plan = saved.get(slot, {})
            if not plan.get("enabled") and not plan.get("pending"):
                continue
            row = ttk.Frame(plans, style="Surface.TFrame", padding=6)
            row.pack(fill="x", pady=2)
            prefix = "暂停，待核对" if plan["pending"] else "自动"
            used = plan["used"] if plan["date"][:7] == beijing_now().strftime("%Y-%m") else 0
            title = (f"{prefix} · {plan['label']}\n本月 {used}/{plan['limit']} 次 · "
                     f"至少保留 {plan['reserve']} {plan['unit']}")
            ttk.Label(row, text=title, style="Surface.TLabel", wraplength=340).pack(side="left")
            if plan["pending"]:
                ttk.Button(row, text="核对并停用", command=lambda s=slot: disable(s, True)).pack(side="right")
            else:
                ttk.Button(row, text="停用", command=lambda s=slot: disable(s)).pack(side="right")

    def changed(event=None):
        if select.current() < 0:
            return
        item = choices[select.current()]
        reference = item.label.startswith("参考 · ")
        automatic.configure(state="disabled" if reference else "normal",
                            text="设置自动抽奖" if item.key == "draw" else "设置自动兑换")
        if not item.maximum:
            quantity.set("")
            quantity.configure(state="disabled", values=())
            hint.set("官网单价尚未核实，请到官网查看或兑换" if reference else
                     f"余额不足，需要 {item.cost} {item.unit}。可预设自动计划")
            submit.configure(state="disabled", text="确认兑换")
            return
        if event and event.widget is select:
            quantity.configure(values=[f"{n} 次" for n in range(1, item.maximum + 1)],
                               state="readonly" if item.maximum > 1 else "disabled")
            quantity.current(0)
        cost = (quantity.current() + 1) * item.cost
        hint.set(f"本次消耗 {cost} {item.unit}，不会加入定时任务")
        submit.configure(state="normal", text="确认抽奖" if item.key == "draw" else "确认兑换")

    def start(item=None):
        nonlocal submitting
        if submitting:
            return
        count = quantity.current() + 1
        if item:
            text = f"{account}\n{status.get()}\n\n{item.label} × {count}\n将消耗 {item.cost * count} {item.unit}。"
            if key == "phone":
                text += "\n兑换成功后，若本月积分尚未领取，将自动补领一次。"
            saved = load_plans(directory)
            resource = BALANCES[slot_for(key, item)]
            if any(saved.get(s, {}).get("enabled") and BALANCES[s] == resource for s in SLOTS[key]):
                text += "\n已设置自动计划。本次手动操作不计入自动限额，也不受保留数量限制。"
            text += "\n确认继续？"
            if not messagebox.askyesno("确认本次操作", text, parent=root, default="no"):
                return
        submitting = item is not None
        for widget in (select, quantity, submit, reload_button, automatic):
            widget.configure(state="disabled")
        status.set("正在提交并核对结果…" if item else "正在查询余额与可用奖励…")
        hint.set("请勿关闭窗口或重复提交" if item else "查询不会消耗余额")
        select.set("")
        quantity.set("")
        assets = {}
        future = (executor.submit(redeem, key, http, session, config, item, count, role, assets=assets) if item
                  else executor.submit(query_choices, key, http, session, config, assets=assets))

        def finish():
            nonlocal submitting, choices, role, failed
            if not future.done():
                root.after(120, finish)
                return
            submitting = False
            reload_button.configure(state="normal")
            try:
                result = future.result()
                failed = False
                if assets or item:
                    from desktop_overview import record_assets
                    try:
                        receipts = [f"手动 · {item.label} × {count}"] if item else []
                        record_assets(directory, assets, receipts)
                    except (ActivityError, OSError, ValueError):
                        print("余额概览更新失败，请稍后刷新", flush=True)
                if item:
                    status.set(result)
                    print(result, flush=True)
                    hint.set("如需再次操作，请先刷新余额")
                    return
                info, choices, role = result
                status.set(info)
                if not choices:
                    hint.set("当前没有可以执行的兑换或抽奖")
                    return
                select.configure(values=[f"{row.label} · {row.cost} {row.unit}" for row in choices], state="readonly")
                hint.set("请选择一项，确认前不会扣减余额")
            except (Exception, SystemExit) as error:
                failed = True
                status.set(str(error) if isinstance(error, ActivityError) else "未能确认结果，请检查网络或账户授权")
                hint.set("请先核对账户记录，勿重复提交" if item else "可点击刷新重试")
                print(status.get(), flush=True)
        root.after(120, finish)

    select.bind("<<ComboboxSelected>>", changed)
    quantity.bind("<<ComboboxSelected>>", changed)
    automatic = ttk.Button(options, text="设置自动兑换", state="disabled", command=lambda: configure_plan(
        root, directory, key, choices[select.current()], session, role, refresh_plans))
    automatic.pack(side="right")
    submit = ttk.Button(footer, text="确认兑换", state="disabled", style="Primary.TButton",
                        command=lambda: start(choices[select.current()]))
    submit.pack(side="right")
    reload_button = ttk.Button(footer, text="刷新", command=start)
    reload_button.pack(side="left")
    ttk.Button(footer, text="官网", command=lambda: webbrowser.open(ACTIVITIES[key][2])).pack(side="left", padx=6)
    ttk.Button(footer, text="关闭", command=close).pack(side="right", padx=8)
    refresh_plans()
    root.protocol("WM_DELETE_WINDOW", close)
    root.bind("<Escape>", lambda event: close())
    root.after_idle(start)
    try:
        root.mainloop()
    finally:
        executor.shutdown(wait=True)
        http.session.close()
    return int(failed)
