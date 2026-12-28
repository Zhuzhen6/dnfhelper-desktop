"""根据已选活动展示计划任务和最近执行结果。Created by 朱圳。"""
from activity_catalog import available_activities, custom_activity_catalog
from activity_benefits import STEPS
from activity_rules import load_rules


PLANNED_TASKS = {
    "chronicle": ("日常任务与签到", "连续签到奖励", "现有搭档任务与等级礼包"),
    "forum": ("论坛每日签到",),
    "phone": ("首次绑定奖励", "本月积分"),
    "dxl26": ("编年史 7 个节点", "参悟六卷", "测算并保存本命法宝图", "领取四项修行奖励"),
    "festival26": ("盛典见面礼", "每日活跃奖励", "指定网页补签", "助手资讯补签", "累计抽奖奖励"),
    "guide26": ("浏览回流引导秘籍", "回流指引礼包"),
    **{key: tuple(name for name, _ in steps) for key, steps in STEPS.items()},
}


def planned_tasks(key, rules=None):
    if key in PLANNED_TASKS:
        return PLANNED_TASKS[key]
    rule = (rules if rules is not None else load_rules()).get(key)
    if not rule:
        return ()
    return tuple(step["name"] for step in rule["steps"] if step.get("enabled", True))


def activity_task_rows(config, result, rules=None):
    """执行结果仅表示最近一次尝试，不推断游戏内完成状态。"""
    rows = []
    rules = load_rules() if rules is None else rules
    catalog = available_activities() | custom_activity_catalog(rules=rules)
    for key, (title, _, _) in catalog.items():
        if key not in config["enabled"]:
            continue
        rows.append((title, "—", "活动", "—", "—"))
        if key == "chronicle" and result.get("tasks"):
            for task in result["tasks"]:
                rows.append((task.get("name", "任务"), task.get("my_exp", "—"),
                             task.get("my_status", "未知"), task.get("partner_exp", "—"),
                             task.get("partner_status", "未知")))
        previous = result.get("activity_tasks", {}).get(key)
        if previous and key in rules:
            previous_plan = result.get("custom_plans", {}).get(key)
            if previous_plan != list(planned_tasks(key, rules)):
                previous = None
        if previous:
            for action in previous:
                rows.append((action["action"], "—", action["result"], "—", "—"))
        else:
            for label in planned_tasks(key, rules):
                rows.append((label, "—", "待查询", "—", "—"))
        if config["lottery"] and key == "festival26" and not previous:
            rows.append(("使用免费抽奖次数", "—", "待查询", "—", "—"))
    return rows
