#!/usr/bin/env python3
"""
用 QQ OAuth 凭证换 DNF 助手登录态，写出 session.json。

⚠ 思路示例。字段名与 App 版本相关，换版本需重新核对。

链路
----
    1. QQ 扫码           → openid + access_token   （见 qq_login.py）
    2. POST /user/login  → userId + token           （助手登录态）
    3. 直接可用          → 写 session.json 供 daily.py 使用

`/user/login` 的坑（这个错误码很有误导性）
-------------------------------------------
    -20002 服务器繁忙  ← 其实不是繁忙，是**少必填字段**
                         必须带 loginType=qqConnect（小写 l，不是 cLoginType）
    -20001 服务器繁忙  ← uin / cUin 是上一个账号的残留值
                         不要带 sdkp / sdkv / pf，带了也会退回 -20001

`uin` / `cUin` 必须都是当前账号的 QQ 号。

用法
----
    python login_new_account.py             # 有 qq_oauth.json 就直接换登录态
    python login_new_account.py --qr        # 一条龙：出码 → 扫码 → 换登录态 → 写 session.json
    python login_new_account.py --dry-run   # 只打印，不写 session.json
"""
import json
import os
import sys
from pathlib import Path

import native_client as nc
from activity_http import ActivityError
from desktop_roles import normalized_qq, save_login_roles
from desktop_storage import account_directory, read_json

BASE_DIR = os.path.dirname(os.path.abspath(__file__))
OAUTH = str(account_directory() / "qq_oauth.json")
SESS = str(account_directory() / "session.json")


def parse_oauth() -> dict:
    if not os.path.exists(OAUTH):
        raise SystemExit("没有 qq_oauth.json，先跑 python qq_login.py qr 扫码")
    d = read_json(OAUTH)
    for k in ("openid", "access_token"):
        if not d.get(k):
            raise SystemExit(f"qq_oauth.json 缺少 {k}，重新扫码")
    return d


def select_role(roles):
    """保留原有展示顺序，首次绑定仅使用唯一角色或唯一标记的主角色。"""
    mains = [role for role in roles if str(role.get("isMainRole")).lower() in ("1", "true")]
    return (mains or roles)[0], len(roles) == 1 or len(mains) == 1


def login_data(data, expected_uin=""):
    """只接受一个完整的助手账户。诊断日志不输出响应正文或凭证。"""
    if isinstance(data, str):
        try:
            data = json.loads(data)
        except ValueError:
            pass
    source = ""
    if isinstance(data, list):
        source = f"列表 {len(data)} 条"
        if len(data) != 1:
            if data:
                fields = {"userId", "uin", "token"}
                candidates = sum(isinstance(row, dict) and fields.issubset(row) for row in data)
                source += f"，含全部登录字段 {candidates} 条"
            print(f"/user/login 登录信息不完整（{source}）")
            if not data:
                raise ActivityError("QQ 已授权，助手返回空列表。请用同一 QQ 登录官方 DNF 助手 App 后重试。")
            raise ActivityError("QQ 已授权，助手返回多条记录，无法确认账户。请在官方 DNF 助手 App 核对后重试。")
        data = data[0]
        source += "，"
    if isinstance(data, dict):
        invalid = []
        user_id = data.get("userId")
        if type(user_id) not in (int, str) or not str(user_id or "").strip():
            invalid.append("userId")
        qq = normalized_qq(data.get("uin"))
        if not qq:
            invalid.append("uin")
        if not isinstance(data.get("token"), str) or not data["token"].strip():
            invalid.append("token")
        if not invalid:
            if expected_uin and qq != normalized_qq(expected_uin):
                print(f"/user/login 账户核对失败（{source}QQ 不一致）")
                raise ActivityError("QQ 已授权，助手返回的账户与扫码 QQ 不一致。请确认扫码账户后重试。")
            return data
        reason = "缺失或无效字段 " + ", ".join(invalid)
    else:
        reason = f"data 类型为 {type(data).__name__}"
    print(f"/user/login 登录信息不完整（{source}{reason}）")
    raise ActivityError("QQ 已授权，助手返回的登录信息不完整。请用同一 QQ 登录官方 DNF 助手 App 后重试。")


def main() -> int:
    args = sys.argv[1:]
    dry = "--dry-run" in args

    # --qr：一条龙 —— 出二维码、等扫码、换登录态、写 session.json
    if "--qr" in args or not os.path.exists(OAUTH):
        if not os.path.exists(OAUTH):
            print("没有 qq_oauth.json，先走扫码流程。\n")
        import subprocess
        r = subprocess.run([sys.executable,
                            os.path.join(BASE_DIR, "qq_login.py"), "qr"])
        if r.returncode != 0:
            return r.returncode

    oauth = parse_oauth()
    print("QQ 授权凭证已读取")

    # uin 不作为前置条件。
    #
    # ptuiCB 的成功 URL 有两种形态：一种带 uin=，一种（proxy.htm 形态）不带。
    # 但 `/user/login` 本身不需要 uin —— 它从 access_token 反查身份，
    # 响应里会直接返回 uin。所以这里能拿到就带上，拿不到就不带，
    # 不要因为缺 uin 就中止流程。
    uin = str(oauth.get("uin") or "")
    if not uin:
        url = oauth.get("_url", "")
        import re as _re
        m = _re.search(r"[?&#]uin=(\d+)", url)
        if m:
            uin = m.group(1)
    print(f"uin          = {uin or '（由服务端返回）'}")

    p = nc._device_params("1006")
    p.update({
        "appOpenid": oauth["openid"],
        "openid": oauth["openid"],
        "accessToken": oauth["access_token"],
        "loginType": "qqConnect",   # ★ 必需，且必须是这个大小写
    })
    # 这两个是上一个账号的残留，登录成功后才有值
    for k in ("userId", "token", "cUin", "uin"):
        p.pop(k, None)
    if uin:
        p.update({"uin": uin, "cUin": uin})

    r = nc.post("/user/login", p, auth=False)
    code = r.get("returnCode")
    print(f"/user/login -> returnCode={code}")
    if code != 0:
        print(r.get("returnMsg", ""))
        return 3

    d = login_data(r.get("data"), expected_uin=uin)
    sess = {
        "userId": d["userId"],
        "uin": d["uin"],
        "token": d["token"],
        "accessToken": oauth["access_token"],
        "appOpenid": oauth["openid"],
        "gameId": "1006", "game_code": "dnf",
        "nickname": d.get("userName", ""),
        "appidTask": "1000042",
    }

    # 拿角色。礼包接口要这几组字段，缺了或填错就是
    #   2009 角色错误，请点击页面的[切换角色]按钮
    # 注意两个 ID 是**交叉对应**的，很容易填反：
    #   sRoleId      ← chatroles.originalRoleId   （活动页 URL 里叫 roleId）
    #   uniqueRoleId ← chatroles.roleId           （活动页 URL 里叫 uniqueRoleId）
    roles = []
    try:
        nc.use_auth(d["userId"], d["token"], d["uin"])
        result = nc.chat_roles()
        if isinstance(result, list):
            roles = result
    except Exception:
        print("本次未能查询角色，请重新扫码后再领取角色礼包。")

    print("\n登录成功：")
    print(f"  昵称   = {sess['nickname']}")
    print(f"  userId = {sess['userId']}")
    print(f"  角色   = 共 {len(roles)} 个")
    if dry:
        print("\n--dry-run，未写 session.json")
        return 0

    try:
        save_login_roles(Path(SESS).parent, sess, roles, select_role)
    except (ValueError, OSError):
        print("未能核实或保存角色列表，请确认扫码 QQ 与原账户一致，并检查本机读写权限。")
        return 3
    if sess.get("roleConfirmed"):
        print(f"  首选角色 = {sess['roleName']} {sess['serverName']} Lv.{sess['roleLevel']}")
    else:
        print("未确认首选角色，首次绑定已暂停，请打开“角色管理”核实。")
    print(f"\n已安全保存登录态：{SESS}，请勿外传")
    print("下一步：python daily.py --check")
    return 0


if __name__ == "__main__":
    try:
        raise SystemExit(main())
    except ActivityError as error:
        print(error)
        raise SystemExit(3) from None
