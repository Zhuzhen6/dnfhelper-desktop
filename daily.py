#!/usr/bin/env python3
"""
每日任务一键脚本（纯接口，不依赖 App / 不做 UI 自动化）

流程
----
  1. 签到礼包：查 getmonthsigngifts，按 signStatus / giftStatus 分别处理。
  2. 任务：合并两套任务视图，按状态处理：
       1 = 已领取 → 不重复领取
       2 = 待领取 → claim-task 领经验
       0 = 未完成 → 按 actionId 走对应的完成方式
  3. 基础礼包：一键 claim-basic-all（需账号已绑定游戏角色）
  4. 输出 JSON 汇总；exit 0 = 无待跟进，1 = 有 pending

任务完成方式对照
----------------
  001 签到          claim-task 直接成功（服务端对 001 不校验完成状态）
  008 分享周报      actionreport（无需签名）→ 状态翻 2 → claim
  049 查看排行榜    actionreport → 状态翻 2 → claim（只在 App 视图里出现）
  043 浏览1篇内容   读取端游图文资讯，必要时打开一篇动态 → 状态翻 2 → claim
  045 进圈子详情页  circle/detail + momentlist → 状态翻 2 → claim
  009               尝试领取，由服务端校验游戏通关条件
  005               尝试领取，由服务端校验游戏登录条件

用法
----
    python3 daily.py            # 全量跑一遍
    python3 daily.py --check    # 只查状态，不做任何写操作
"""
import json
import sys
import time

import peak_client as pc
import native_client as nc
from activity_catalog import beijing_now
from activity_chronicle import record_chronicle_receipt
from activity_http import ActivityError, AssistantAuthError
from chronicle_article import check_content_access, load_article
from desktop_tasks import OBSOLETE_TOPIC_TASK_ID


def task_snapshot() -> list:
    """默认视图，排除接口仍返回但已拒绝领取的旧任务。"""
    tasks = pc.call("POST", "/yoyo/dnf/getusertasklist")["data"]["taskList"]
    return [task for task in tasks if task.get("mActionId") != OBSOLETE_TOPIC_TASK_ID]


def task_snapshot_app() -> list:
    """App 参数集视图，只有这个视图里才有 049「查看地区排行榜」。

    两套原始视图的差异见 peak_client.TASK_LIST_KEYS 的注释。
    """
    return pc.task_list_app()


def merged_tasks() -> list:
    """合并两套任务视图，按 mActionId 去重（同 id 取先出现的）。"""
    seen, out = set(), []
    for t in task_snapshot() + task_snapshot_app():
        aid = t.get("mActionId")
        if aid and aid not in seen:
            seen.add(aid)
            out.append(t)
    return out


def _task_status(task):
    value = str(task.get("mStatus"))
    return int(value) if value in ("0", "1", "2") else -1


def status_of(tasks: list, aid: str) -> int:
    for t in tasks:
        if t.get("mActionId") == aid:
            return _task_status(t)
    return -9


def wait_status(aid: str, want: int = 2, secs: int = 15,
                step: float = 2.0) -> int:
    """轮询任务状态，等服务端把 mStatus 推到 want。

    完成任务的那一步（打开动态、进圈子、actionreport）都是异步生效的，
    固定 sleep 几秒再查一次会误判成「没完成」。这里按时间轮询，拿到就返回。
    """
    deadline = time.time() + secs
    st = status_of(merged_tasks(), aid)
    while st != want and time.time() < deadline:
        if aid == "043" and st != 0:  # 已领取或状态不明，都不要继续浏览。
            break
        time.sleep(step)
        st = status_of(merged_tasks(), aid)
    return st


def _browse_content(log):
    article = load_article(nc._full_post)
    if article:
        title, excerpt = article
        print(f"[编年资讯] 《{title}》 {excerpt}", flush=True)
        log("编年史图文资讯", "已读取")
        status = wait_status("043", secs=4)
        if status != 0:
            return status

    # 原动态流程自带话题列表请求，避免为同一篇动态重复加载列表。
    for request in (nc.circle_reco, nc.chatgroups, nc.browse_one_moment):
        try:
            reply = request()
        except AssistantAuthError:
            raise
        except Exception as error:
            check_content_access(getattr(error, "code", None))
            reply = {}
        reply = reply if isinstance(reply, dict) else {}
        check_content_access(*(reply.get(k) for k in ("returnCode", "result", "code", "hottopiclist", "detail")))
        time.sleep(1)
    log("编年史社区动态", "已读取" if str(reply.get("detail")) == "0" else "未读取到动态")
    return wait_status("043", secs=20)


def run(check_only: bool = False) -> dict:
    summary = {"actions": [], "pending": [], "exp_total": None}

    def log(action: str, result):
        summary["actions"].append({"action": action, "result": result})
        print(f"[{action}] {json.dumps(result, ensure_ascii=False)[:300]}",
              flush=True)

    def claim_task(aid, name):
        reply = pc.claim_task(aid)
        count = len(summary.get("receipts", ()))
        record_chronicle_receipt(summary, f"编年史任务 {name or aid}", reply, task=True)
        if aid == "043":
            if isinstance(reply, dict):
                check_content_access(reply.get("returnCode"), reply.get("result"), reply.get("code"))
            confirmed = len(summary.get("receipts", ())) > count
            log("043 浏览经验", "已领取" if confirmed else "待核对")
            if not confirmed:
                summary["pending"].append("043 浏览经验未确认，请稍后复查任务状态")
        else:
            log(f"claim-task-{aid}", reply)

    def claim_sign():
        reply = pc.claim_sign()
        log("claim-sign", reply)
        record_chronicle_receipt(summary, f"签到礼包 {day}", reply)
        if str(reply.get("code") or reply.get("result")) != "200":
            summary["pending"].append(
                f"签到已成功，但礼包领取失败："
                f"{reply.get('code') or reply.get('result')} {reply.get('msg', '')}"
                "（基础礼包需绑定游戏角色）")

    # ---- 1. 签到礼包 ----
    #
    # signStatus: 0=未签到, 1=已签到；giftStatus: 0=未领, 1=已领。
    # 这是独立的两件事，必须分开报 —— 别把「领奖失败」说成「没签到」。
    if not check_only:
        try:
            day = beijing_now().date().isoformat()

            def sign_state() -> dict:
                mg = pc.call("POST", "/yoyo/dnf/getmonthsigngifts")["data"]
                return mg.get(day) or {}

            def wait_sign(secs: int = 20, step: float = 2.0) -> dict:
                """等 signStatus 翻 1。

                埋点（/login/analysis）是异步落库的，发完立刻查大概率还是 0。
                固定 sleep 一两秒就重查会误报「签到未成功」，必须轮询。
                """
                deadline = time.time() + secs
                cur = sign_state()
                while str(cur.get("signStatus")) != "1" and time.time() < deadline:
                    time.sleep(step)
                    cur = sign_state()
                return cur

            st = sign_state()
            if st:
                if str(st.get("signStatus")) == "0":
                    # 签到埋点序列：eid 取自任务 001 的 mEventId
                    er = {}
                    for eid in ("21437", "21374"):
                        try:
                            er[eid] = pc.analysis(eid)
                        except Exception as ex:  # noqa: BLE001
                            er[eid] = f"ERR {ex}"
                        time.sleep(1)
                    log("sign-experiment-analysis", er)
                    st = wait_sign()

                if str(st.get("signStatus")) == "1":
                    if str(st.get("giftStatus")) == "1":
                        log("claim-sign", "今日已领取")
                    elif str(st.get("giftStatus")) == "0":
                        claim_sign()
                    else:
                        summary["pending"].append("签到礼包状态不明，请在助手核实")
                else:
                    summary["pending"].append(
                        "签到状态待确认（服务端尚未更新，将在任务结束后复查）")
        except Exception as ex:  # noqa: BLE001
            summary["pending"].append(f"签到流程异常：{ex}")

    # ---- 2. 任务 ----
    for t in merged_tasks():
        aid, name = t["mActionId"], t.get("name", "")
        st = _task_status(t)
        if st == 1:
            continue
        if check_only:
            summary["pending"].append(f"{aid} {name}：mStatus={st}（check 模式未动）")
            continue
        if aid == "043" and st == -1:
            summary["pending"].append(f"{aid} {name}：任务状态未知，请稍后复查")
            continue
        try:
            if st == 2 or st == 0 and aid in ("001", "005", "009"):
                # 001 可以直接领取，005 和 009 由服务端判断是否已登录或通关。
                claim_task(aid, name)
            elif st == 0:
                if aid == "008":
                    rep = pc.report_action("008")
                    log("report-action-008", rep)
                    if wait_status("008") == 2:
                        claim_task(aid, name)
                elif aid == "049":
                    # App 打开地区排行榜页时发 actionreport actionId=049
                    # （与 008 同一条无签名明文通道），服务端随即推到 2。
                    rep = pc.report_action("049")
                    log("report-action-049", rep)
                    if wait_status("049") == 2:
                        claim_task(aid, name)
                    else:
                        summary["pending"].append(
                            f"049 {name}：actionreport 后仍非 2"
                            f"（data={rep.get('data')}）")
                elif aid == "043":
                    status = _browse_content(log)
                    if status == 2:
                        claim_task(aid, name)
                    elif status != 1:
                        reason = "请在官方助手打开一篇图文后复查" if status == 0 else "任务状态未知，请稍后复查"
                        summary["pending"].append(f"{aid} {name}：{reason}")
                elif aid == "045":
                    # 「进入圈子详细页」= 圈子详情 + 动态列表 + 达人榜
                    calls = {}
                    for label, fn in (("circle/detail", nc.circle_detail_full),
                                      ("circle/momentlist",
                                       nc.circle_momentlist_full),
                                      ("getcircletalent", nc.circle_talent)):
                        try:
                            calls[label] = fn().get("returnCode")
                        except Exception as ex:  # noqa: BLE001
                            calls[label] = f"ERR {ex}"
                        time.sleep(1)
                    log(f"native-browse-{aid}", calls)
                    if wait_status(aid, secs=20) == 2:
                        claim_task(aid, name)
                    else:
                        summary["pending"].append(
                            f"{aid} {name}：原生接口浏览后仍 mStatus=0")
                else:
                    # 未知新任务：先 report 再看是否翻 2（report 无副作用）
                    rep = pc.report_action(aid)
                    log(f"report-action-{aid}", rep)
                    if wait_status(aid) == 2:
                        claim_task(aid, name)
                    else:
                        summary["pending"].append(
                            f"{aid} {name}：report 不认（data:1），待分析")
        except Exception as ex:  # noqa: BLE001
            if aid == "043":
                try:
                    check_content_access("-30003" if isinstance(ex, AssistantAuthError) else getattr(ex, "code", None))
                except ActivityError as error:
                    # 保留此前已经确认的签到和任务回执，同时通知外层停止继续请求。
                    summary["auth_expired" if isinstance(error, AssistantAuthError) else "rate_limited"] = True
                    summary["pending"].append(f"{aid} {name}：{error}")
                    return summary
                summary["pending"].append(f"{aid} {name}：处理失败，请稍后复查")
            else:
                summary["pending"].append(f"{aid} {name}：异常 {ex}")

    if not check_only and any(message.startswith("签到状态待确认") for message in summary["pending"]):
        try:
            final_sign = sign_state()
            received = str(final_sign.get("giftStatus"))
            if received == "1" or (str(final_sign.get("signStatus")) == "1" and received == "0"):
                summary["pending"] = [message for message in summary["pending"]
                                      if not message.startswith("签到状态待确认")]
                if received == "0":
                    claim_sign()
                else:
                    log("claim-sign", "今日已领取")
        except Exception as ex:
            summary["pending"].append(f"签到复查异常：{ex}")

    # ---- 3. 基础礼包 ----
    if not check_only:
        try:
            result = pc.claim_basic_all()
            log("claim-basic-all", result)
            record_chronicle_receipt(summary, "编年史等级礼包", result, batch=True)
        except ActivityError as ex:
            if ex.code == "200031":
                log("claim-basic-all", "当前无可领取礼包")
            else:
                summary["pending"].append(f"claim-basic-all 异常：{ex}")
        except Exception as ex:  # noqa: BLE001
            summary["pending"].append(f"claim-basic-all 异常：{ex}")

    # ---- 4. 汇总 ----
    try:
        top = pc.call("POST", "/yoyo/dnf/getuseractivitytopinfo")["data"]
        summary["exp_total"] = top.get("totalExp")
        summary["level"] = top.get("level")
        if str(top.get("point")).isdecimal():
            summary.setdefault("assets", {})["fragments"] = int(top["point"])
    except Exception:  # noqa: BLE001
        pass
    return summary


def main() -> int:
    check_only = "--check" in sys.argv[1:]
    summary = run(check_only=check_only)
    print(json.dumps(summary, ensure_ascii=False, indent=2))
    return 1 if summary["pending"] else 0


if __name__ == "__main__":
    raise SystemExit(main())
