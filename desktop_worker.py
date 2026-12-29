"""每次操作独立进程，隔离上游模块的账户级全局状态。"""
import os
import re
import sys
from datetime import datetime
from pathlib import Path

from activity_http import ActivityError
from desktop_process import worker_log_path
from desktop_storage import read_json, write_json


class SafeOutput:
    """过滤接口 URL 和凭证，日志中保留任务结果。"""
    def __init__(self, stream, directory):
        self.stream = stream
        self.directory = directory
        self.redaction_cache = {}

    def write(self, message):
        message = re.sub(r"https?://[^\s\"'<>]+", "[接口地址已隐藏]", message)
        message = re.sub(
            r"(?i)((?:access_?token|token|skey|openkey|openid|appOpenid|pay_token|pfkey|qrsig)"
            r"[\"']?\s*[:=]\s*[\"']?)[^\s,\"'}]+", r"\1[已隐藏]", message)
        def redact(value, key=""):
            nonlocal message
            if isinstance(value, dict):
                for field, nested in value.items():
                    redact(nested, field)
            elif isinstance(value, list):
                for nested in value:
                    redact(nested, key)
            elif isinstance(value, str) and value and any(word in key.lower() for word in ("token", "cookie", "openid", "body_hex")):
                message = message.replace(value, "[已隐藏]")
        for filename in ("session.json", "activity_settings.json"):
            try:
                path = self.directory / filename
                metadata = path.stat()
                signature = (metadata.st_mtime_ns, metadata.st_ctime_ns, metadata.st_size, metadata.st_ino)
                cached = self.redaction_cache.get(filename)
                if cached is None or cached[0] != signature:
                    cached = (signature, read_json(path))
                    self.redaction_cache[filename] = cached
                redact(cached[1])
            except (OSError, ValueError):
                pass
        self.stream.write(message)
        self.stream.flush()
        return len(message)

    def flush(self):
        self.stream.flush()


def _include_diamond(directory, summary):
    """首页已经查询过的当天黑钻余额可以复用，授权和账户必须匹配。"""
    from activity_assets import cached_diamond
    from credit_diamond import _owner
    try:
        session = read_json(directory / "session.json")
        value = cached_diamond(directory, _owner(session.get("uin")))
        if value:
            summary.setdefault("assets", {})["diamond"] = value
    except (OSError, ValueError, AttributeError):
        pass


def save_summary(directory, summary, action):
    """单项执行只覆盖该项；只读检查保留上次实际执行结果。"""
    path = directory / "result.json"
    try:
        previous = read_json(path)
        if not isinstance(previous, dict):
            previous = {}
    except (ValueError, OSError):
        previous = {}
    run = action in ("run", "recover") or action.startswith("run:")
    completed = {item["id"] for item in summary["activities"]}
    if action == "run" and completed:
        summary["last_full_run"] = datetime.now().isoformat(timespec="seconds")
    elif "last_full_run" in previous:
        summary["last_full_run"] = previous["last_full_run"]
    if action != "run":
        old = previous.get("recoverable", []) if previous.get("recovery_day") == summary.get("recovery_day") else []
        retained = set(old) - completed if run else set(old)
        summary["recoverable"] = sorted(retained | set(summary.get("recoverable", ())))
    errors = previous.get("service_errors", {}).copy()
    for key in completed:
        if not (action == "check" and key == "xinyue"):
            errors.pop(key, None)
    errors.update(summary.get("service_errors", {}))
    summary["service_errors"] = errors
    summary["completed_rewards"] = {**previous.get("completed_rewards", {}), **summary.get("completed_rewards", {})}
    if "jianbao26" not in completed and previous.get("jianbao_day") == summary.get("recovery_day"):
        for key in ("jianbao_interactions", "jianbao_day"):
            if key in previous:
                summary[key] = previous[key]
    if "chronicle" not in completed:
        for key in ("tasks", "tasks_updated_at", "exp_total", "level"):
            if key in previous:
                summary[key] = previous[key]
        if "auth_expired" in previous:
            summary.setdefault("auth_expired", previous["auth_expired"])
    if previous.get("web_auth_fingerprint") == summary["web_auth_fingerprint"]:
        if not summary.get("web_verified") and not summary.get("web_auth_expired"):
            for field in ("web_auth_expired", "web_verified"):
                if field in previous:
                    summary[field] = previous[field]
    tasks = previous.get("activity_tasks", {})
    plans = previous.get("custom_plans", {})
    history = previous.get("history", [])
    if run and completed:
        current = summary.get("activity_tasks", {})
        tasks.update(current)
        plans.update(summary.get("custom_plans", {}))
        entry = {"at": datetime.now().strftime("%Y-%m-%d %H:%M:%S"), "action": action,
                 "activities": summary["activities"],
                 "pending": len(summary["pending"])}
        history = [entry, *history[:29]]
    summary.update(activity_tasks=tasks, custom_plans=plans, history=history)
    write_json(path, summary, secret=True)
    if summary.get("assets") or (run and summary.get("receipts")):
        from desktop_overview import record_assets
        try:
            record_assets(directory, summary.get("assets", {}), summary.get("receipts", []) if run else ())
        except (ValueError, OSError, TypeError, KeyError):
            print("活动结果已保存，但资产与回执记录写入失败，请检查账户目录。勿重复提交兑换。", flush=True)


def _renew_for_jianbao(directory):
    from activity_config import JIANBAO_SWITCHES, load_config
    from desktop_login import run_login
    before = load_config(directory)
    if run_login(directory, assistant_only=True) != 0:
        return None
    settings = load_config(directory)
    if ("jianbao26" not in settings["enabled"]
            or any(before[key] != settings[key] for key in JIANBAO_SWITCHES)):
        raise ActivityError("鉴宝设置已变化，未继续执行，请核对后重试")
    return read_json(directory / "session.json")


def run_worker(directory, action, *, show_share=None):
    directory = Path(directory).resolve()
    os.environ["DNFHELPER_ACCOUNT_DIR"] = str(directory)
    original_stdout, original_stderr = sys.stdout, sys.stderr
    with worker_log_path(directory, action).open("w", encoding="utf-8", buffering=1) as stream:
        sys.stdout = sys.stderr = SafeOutput(stream, directory)
        try:
            if action in ("login", "website"):
                from desktop_login import run_login
                return run_login(directory, website_only=action == "website")
            if action in ("forum_login", "forum_login:force"):
                from activity_forum import login_forum
                return login_forum(directory, force=action == "forum_login:force")
            if action == "daoju_web":
                from activity_assets import quick_daoju
                return quick_daoju(directory)
            if action == "start_tasks":
                from activity_start import show_start_tasks
                return show_start_tasks(directory)
            if action in ("assets", "assets:stale", "assets:login"):
                from activity_assets import refresh_assets
                return refresh_assets(directory, stale_only=action == "assets:stale", after_login=action == "assets:login")
            if action.startswith("rewards:"):
                from activity_rewards import show_rewards
                return show_rewards(directory, action.split(":", 1)[1])
            if action == "pair":
                from activity_chronicle import pair_local_chronicle_accounts
                from peak_client import call
                return pair_local_chronicle_accounts(directory.parent.parent, call)
            command, separator, single = action.partition(":")
            options = {}
            if action == "run:jianbao26:collect":
                # 手动点赞后即使任务进度尚未同步，也不能再发起互动。
                single = "jianbao26"
                options["collect_only"] = True
                show_share = None
            if (command not in ("run", "recover", "check", "details")
                    or (separator and (not single or ":" in single or command != "run"))):
                raise ValueError("不支持的操作")
            from activity_runner import run_activities
            summary = run_activities(directory, check_only=command in ("details", "check"),
                                     details_only=command == "details", only=single or None,
                                     recovery=command == "recover", show_share=show_share,
                                     renew=(lambda: _renew_for_jianbao(directory)) if single == "jianbao26" else None,
                                     **options)
            if command == "recover" and not summary["activities"]:
                return 0
            if action == "run":
                _include_diamond(directory, summary)
            save_summary(directory, summary, action)
            if command in ("run", "recover"):
                print(f"本次处理 {len(summary['activities'])} 项活动，确认 {len(summary.get('receipts', []))} 条领奖回执。")
            if action != "details" and summary.get("exp_total") is not None:
                print(f"经验：{summary.get('exp_total')}，等级：{summary.get('level', '未知')}")
            if summary["pending"]:
                print(f"共 {len(summary['pending'])} 项待处理，原因见对应活动日志。")
            return 1 if summary["pending"] else 0
        except ActivityError as error:
            print(f"操作未完成：{error}")
            return 2
        except SystemExit as error:
            print(f"操作未完成：{error}")
            return 2
        except Exception as error:
            print(f"操作失败（{type(error).__name__}），请检查网络、登录态或活动接口版本。")
            return 2
        finally:
            # 解释器退出时仍会刷新标准流，不能让它指向已关闭的日志。
            sys.stdout, sys.stderr = original_stdout, original_stderr
            for filename in ("qq_oauth.json", "qr_state.json", "qr_login.png"):
                (directory / filename).unlink(missing_ok=True)
