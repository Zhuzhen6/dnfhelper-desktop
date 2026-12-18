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


def save_summary(directory, summary, action):
    """单项执行只覆盖该项；只读检查保留上次实际执行结果。"""
    path = directory / "result.json"
    try:
        previous = read_json(path)
        if not isinstance(previous, dict):
            previous = {}
    except (ValueError, OSError):
        previous = {}
    run = action == "run" or action.startswith("run:")
    completed = {item["id"] for item in summary["activities"]}
    if "chronicle" not in completed:
        for key in ("tasks", "tasks_updated_at", "exp_total", "level", "auth_expired"):
            if key in previous:
                summary[key] = previous[key]
    if previous.get("web_auth_fingerprint") == summary["web_auth_fingerprint"]:
        if not summary.get("web_verified") and not summary.get("web_auth_expired"):
            for field in ("web_auth_expired", "web_verified"):
                if field in previous:
                    summary[field] = previous[field]
    tasks = previous.get("activity_tasks", {})
    history = previous.get("history", [])
    if run and completed:
        current = summary.get("activity_tasks", {})
        tasks.update(current)
        entry = {"at": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
                 "activities": summary["activities"],
                 "pending": len(summary["pending"])}
        history = [entry, *history[:29]]
    summary.update(activity_tasks=tasks, history=history)
    write_json(path, summary, secret=True)


def run_worker(directory, action):
    directory = Path(directory).resolve()
    os.environ["DNFHELPER_ACCOUNT_DIR"] = str(directory)
    original_stdout, original_stderr = sys.stdout, sys.stderr
    with worker_log_path(directory, action).open("w", encoding="utf-8", buffering=1) as stream:
        sys.stdout = sys.stderr = SafeOutput(stream, directory)
        try:
            if action == "login":
                import qq_login
                import login_new_account
                # 重新授权时清除旧身份，避免上游设备参数带入旧账户。
                login_new_account.nc.S.clear()
                login_new_account.nc._AUTH.clear()
                sys.argv = ["qq_login.py", "qr"]
                code = qq_login.main()
                if code:
                    return code
                sys.argv = ["login_new_account.py"]
                code = login_new_account.main()
                if code:
                    return code
                from activity_login import finish_website_login
                print("助手已登录，正在验证同一 QQ 的官网授权…")
                (directory / "qr_login.png").unlink(missing_ok=True)
                try:
                    if finish_website_login(directory, qq_login.S):
                        print("助手与官网均已登录。")
                    else:
                        print("未确认官网授权，可选择补充授权。")
                except Exception as error:
                    print(f"官网验证未完成（{type(error).__name__}），助手登录已保留。")
                return 0
            if action == "verify":
                from activity_login import finish_website_login
                try:
                    if finish_website_login(directory, None):
                        print("官网授权已验证。")
                except Exception as error:
                    print(f"官网授权待验证（{type(error).__name__}）。")
                action = "check"
            if action == "pair":
                from activity_chronicle import pair_local_chronicle_accounts
                from peak_client import call
                return pair_local_chronicle_accounts(directory.parent.parent, call)
            command, separator, single = action.partition(":")
            if command not in ("run", "check", "details") or (separator and (not single or command != "run")):
                raise ValueError("不支持的操作")
            from activity_runner import run_activities
            summary = run_activities(directory, check_only=command != "run",
                                     details_only=command == "details", only=single or None)
            save_summary(directory, summary, action)
            if action != "details":
                print(f"经验：{summary.get('exp_total')}，等级：{summary.get('level', '未知')}")
            for pending in summary["pending"]:
                print(pending)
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
