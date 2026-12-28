"""每日定时规则，按电脑本地时间判断。"""
from datetime import datetime


def validate_time(value):
    try:
        parsed = datetime.strptime(value, "%H:%M")
    except (ValueError, TypeError) as error:
        raise ValueError("时间请填写为 HH:MM，例如 09:30") from error
    if parsed.strftime("%H:%M") != value:
        raise ValueError("时间请填写为 HH:MM，例如 09:30")
    return value


def is_due(account, now):
    return (account["enabled"] and now.strftime("%H:%M") >= account["time"]
            and account.get("last_scheduled") != now.date().isoformat())


def recovery_due(account, result, now):
    """定时全量执行结束至少半小时后，当天最多补领一次。"""
    if not account["enabled"] or not account.get("recovery", True):
        return False
    today = now.date().isoformat()
    if (account.get("last_scheduled") != today or account.get("last_recovery") == today
            or now.strftime("%H:%M") < account.get("recovery_time", "21:30")
            or not result.get("recoverable") or result.get("auth_expired")):
        return False
    try:
        finished = datetime.fromisoformat(result["last_full_run"])
    except (KeyError, TypeError, ValueError):
        return False
    return (finished.tzinfo == now.tzinfo and finished.date() == now.date()
            and (now - finished).total_seconds() >= 1800)
