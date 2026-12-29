# 第三方来源与署名

## bingaha/dnfhelper-helper

来源：https://github.com/bingaha/dnfhelper-helper

基准版本：`883a74b6d28e780cde5f280fbe261382bb01eede`。

原项目为 GPL-3.0，保留根目录 LICENSE。本桌面程序在其基础上增加多账户、调度、界面和活动实现。

## fzls/djc_helper

作者：fzls（风之凌殇）。

来源：https://github.com/fzls/djc_helper

参考版本：`66337b46d908bd41c482c32ad5c3e10c72a4bad8`（2026-11-03）。

活动接口、流程 ID、签名方式、活动日期与礼包处理参考其 `djc_helper.py`、`urls.py`、`sign.py` 等源码。

本期目录和截止时间核对了 [fzls/djc_helper 的在用活动清单](https://github.com/fzls/djc_helper/blob/7fccf19574e5edf61ef0bd23b98aa7dd774719c3/djc_helper.py#L673) 和 [活动日期](https://github.com/fzls/djc_helper/blob/7fccf19574e5edf61ef0bd23b98aa7dd774719c3/urls.py#L53)。道聚城签到及奖励、心悦会员礼包及运镖、编年史碎片、论坛签到和手机积分参考同版本 `djc_helper.py` 中对应活动的流程和条件。桌面端使用独立确认窗口处理兑换，论坛通过 Chrome 操作官方页面，心悦 App 的 G 分兑换留在官方 App 内。

「登仙录预热」另参考 [fzls/djc_helper 的 dnf_dxl](https://github.com/fzls/djc_helper/blob/7fccf19574e5edf61ef0bd23b98aa7dd774719c3/djc_helper.py#L11190) 和同版本的 `urls.py`。进度回查、法宝图保存和领取条件依据[官网活动页](https://dnf.qq.com/cp/a20261218dxl/index.html)及其公开脚本实现。

「登仙录·鉴宝」参考 [fzls/djc_helper 的土罐活动](https://github.com/fzls/djc_helper/blob/7fccf19574e5edf61ef0bd23b98aa7dd774719c3/djc_helper.py#L9596)的领取顺序，依据[本期官方活动页](https://dzhu.qq.com/fe/dnf/sword-campaign/dz_share/dz_hb0qwna1eshg/?share=1&gameId=10014&fromSource=3)和官方返回的任务、累计奖励与余额实现。灵石兑换由用户自行操作。

项目使用者于 2026-11-06 明确表示已获得作者授权，要求接入并公开发布。本次依据该授权确认实施；这份记录不替代或扩大作者对原仓库代码的授权，也不声称原仓库采用 GPL-3.0。

荣耀镖局参考同版本的[队伍查询、入队和建队流程](https://github.com/fzls/djc_helper/blob/7fccf19574e5edf61ef0bd23b98aa7dd774719c3/djc_helper.py#L1928)和[心悦角色服务](https://github.com/fzls/djc_helper/blob/7fccf19574e5edf61ef0bd23b98aa7dd774719c3/djc_helper.py#L2260)。桌面端使用助手角色核定首次绑定，支持本机自动匹配、双方互选固定搭档和邀请码。心悦勇士币与成就点商品参考同版本的 [config_ui.py](https://github.com/fzls/djc_helper/blob/7fccf19574e5edf61ef0bd23b98aa7dd774719c3/config_ui.py)，提交前须根据心悦官网核对商品、编号、币种及价格。

自动计划的本机授权、额度与保留数量、资产快照和补领条件由桌面端单独实现。

新增桌面集成代码与修改遵循本项目 GPL-3.0，保留原作者的权利和署名。未接入原项目的付费检查、统计上报、云端匹配、自动更新或密码登录机制。

## 运行依赖

[Requests](https://github.com/psf/requests) 和 [Playwright for Python](https://github.com/microsoft/playwright-python) 遵循 Apache-2.0。[tzdata](https://github.com/python/tzdata) 使用 Apache-2.0 和 IANA 时区数据。Python/Tk 与 PyInstaller 按各自许可证分发。PyInstaller 的打包例外允许分发生成的可执行文件。

### [Segno 1.6.6](https://github.com/heuer/segno)

鉴宝分享窗口使用 Segno 在本机生成公开活动链接的二维码。

```text
Copyright (c) 2016 - 2025, Lars Heuer
All rights reserved.

Redistribution and use in source and binary forms, with or without modification,
are permitted provided that the following conditions are met:

1. Redistributions of source code must retain the above copyright notice,
   this list of conditions and the following disclaimer.

2. Redistributions in binary form must reproduce the above copyright notice,
   this list of conditions and the following disclaimer in the documentation
   and/or other materials provided with the distribution.

3. Neither the name of the copyright holder nor the names of its contributors
   may be used to endorse or promote products derived from this software
   without specific prior written permission.

THIS SOFTWARE IS PROVIDED BY THE COPYRIGHT HOLDERS AND CONTRIBUTORS "AS IS" AND
ANY EXPRESS OR IMPLIED WARRANTIES, INCLUDING, BUT NOT LIMITED TO, THE IMPLIED
WARRANTIES OF MERCHANTABILITY AND FITNESS FOR A PARTICULAR PURPOSE ARE
DISCLAIMED. IN NO EVENT SHALL THE COPYRIGHT HOLDER OR CONTRIBUTORS BE LIABLE
FOR ANY DIRECT, INDIRECT, INCIDENTAL, SPECIAL, EXEMPLARY, OR CONSEQUENTIAL
DAMAGES (INCLUDING, BUT NOT LIMITED TO, PROCUREMENT OF SUBSTITUTE GOODS OR
SERVICES; LOSS OF USE, DATA, OR PROFITS; OR BUSINESS INTERRUPTION) HOWEVER
CAUSED AND ON ANY THEORY OF LIABILITY, WHETHER IN CONTRACT, STRICT LIABILITY,
OR TORT (INCLUDING NEGLIGENCE OR OTHERWISE) ARISING IN ANY WAY OUT OF THE USE
OF THIS SOFTWARE, EVEN IF ADVISED OF THE POSSIBILITY OF SUCH DAMAGE.
```

### [pywin32 311](https://github.com/mhammond/pywin32/tree/b311)

Windows 系统托盘使用 pywin32。以下保留上游 [win32/License.txt](https://github.com/mhammond/pywin32/blob/b311/win32/License.txt) 的版权和许可声明。

```text
Unless stated in the specfic source file, this work is
Copyright (c) 1994-2008, Mark Hammond
All rights reserved.

Redistribution and use in source and binary forms, with or without
modification, are permitted provided that the following conditions
are met:

Redistributions of source code must retain the above copyright notice,
this list of conditions and the following disclaimer.

Redistributions in binary form must reproduce the above copyright
notice, this list of conditions and the following disclaimer in
the documentation and/or other materials provided with the distribution.

Neither name of Mark Hammond nor the name of contributors may be used
to endorse or promote products derived from this software without
specific prior written permission.

THIS SOFTWARE IS PROVIDED BY THE COPYRIGHT HOLDERS AND CONTRIBUTORS ``AS
IS'' AND ANY EXPRESS OR IMPLIED WARRANTIES, INCLUDING, BUT NOT LIMITED
TO, THE IMPLIED WARRANTIES OF MERCHANTABILITY AND FITNESS FOR A
PARTICULAR PURPOSE ARE DISCLAIMED. IN NO EVENT SHALL THE REGENTS OR
CONTRIBUTORS BE LIABLE FOR ANY DIRECT, INDIRECT, INCIDENTAL, SPECIAL,
EXEMPLARY, OR CONSEQUENTIAL DAMAGES (INCLUDING, BUT NOT LIMITED TO,
PROCUREMENT OF SUBSTITUTE GOODS OR SERVICES; LOSS OF USE, DATA, OR
PROFITS; OR BUSINESS INTERRUPTION) HOWEVER CAUSED AND ON ANY THEORY OF
LIABILITY, WHETHER IN CONTRACT, STRICT LIABILITY, OR TORT (INCLUDING
NEGLIGENCE OR OTHERWISE) ARISING IN ANY WAY OUT OF THE USE OF THIS
SOFTWARE, EVEN IF ADVISED OF THE POSSIBILITY OF SUCH DAMAGE.
```

## 桌面功能参考

参考 [TimeEternal/dnf-helper](https://github.com/TimeEternal/dnf-helper/tree/b6dc6edc9f28c98e34f8836bc212a9fed8951d87) 的活动范围、登录与绑定交互。该项目采用 CC BY-NC-SA 4.0。本项目沿用原 Python 桌面程序实现，未打包其代码、配置文件、字体或图标。其中 `webview_dual.py` 的一码双登方案（真实 WebView 加载 openmobile 授权页、一次扫码同时登录助手与官网）参考其 QQ 登录 WebView 页面与 Cookie 同步模块（`qq_login_webview_page.dart`、`webview_cookie_sync.dart`）的实现思路，以 Python + Playwright 重写；`dual_login.py` 的官网授权同步（`pt4_auth` 静默登录流程）参考其 `lib/data/services/auth_service.dart` 的 `_pt4HydrateDomain`，`qq_connect.py` 的 graph→QQ 互联路线参考同一文件的 `hydrateWebSessionFromGraphCookie`、`lib/data/services/gtk_utils.dart` 的 g_tk 算法，以及 `lib/data/services/ams_engine.dart` / `server_role_service.dart` 的 `needGopenid` 等参数，均以 Python 重写。活动日期、任务与角色绑定流程以腾讯公开活动页和活动配置为准。

活动目录、手动参与入口、神迹和心悦奖励、道聚城签到与网页补签顺序另参考 [TimeEternal/dnf-helper 的活动定义](https://github.com/TimeEternal/dnf-helper/blob/f6e6a6d2a0d4dd89f903c470328c3e10fec472e0/lib/data/services/builtin_activities.dart)，以及同一版本的 [AMS 与 Ceiba 活动服务](https://github.com/TimeEternal/dnf-helper/blob/f6e6a6d2a0d4dd89f903c470328c3e10fec472e0/lib/data/services/ams_engine.dart)，结合官网页面用 Python 实现。自定义活动采集器与规则模型参考同一项目 `lib/data/services/request_analyzer.dart` 与 `lib/domain/models/activity_models.dart` 的请求识别与步骤分类思路，剥离 Flutter/WebView 依赖后以 Python + Playwright + Tk 重写，规则文件格式与字段名称独立设计。

「登仙录·鉴宝」的每日点赞参考 [TimeEternal/dnf-helper 的活动定义](https://github.com/TimeEternal/dnf-helper/blob/c905f1f713c1ba68c1d99b5d2c96f41ebedf4169/cloud/default_activities.json#L18-L27)和[动态点赞与进度复查流程](https://github.com/TimeEternal/dnf-helper/blob/c905f1f713c1ba68c1d99b5d2c96f41ebedf4169/lib/data/services/helper_act_engine.dart#L373-L403)。桌面端以 Python 独立实现话题内的动态选择、各账户每日提交限制和官方进度复查。灵石奖品由用户手动选择并确认兑换。

编年史月累签与 043 的活动范围参考 TimeEternal/dnf-helper 的[编年任务](https://github.com/TimeEternal/dnf-helper/blob/c905f1f713c1ba68c1d99b5d2c96f41ebedf4169/lib/data/services/chronicle_engine.dart#L1035-L1051)和[资讯流程说明](https://github.com/TimeEternal/dnf-helper/blob/c905f1f713c1ba68c1d99b5d2c96f41ebedf4169/docs/activities.md#L13-L21)。桌面端基于现有 Python 客户端实现当月档位校验、回执去重、资讯摘录与进度复查。卡赞和 START 入口参考[活动清单](https://github.com/TimeEternal/dnf-helper/blob/c905f1f713c1ba68c1d99b5d2c96f41ebedf4169/lib/data/services/builtin_activities.dart#L56-L68)，参与条件以[卡赞官网](https://kazan.qq.com/act/a20251210milestone/)及 [START 会员专区](https://my.start.qq.com/act/my_activity_v2/?group_id=7&act_id=320&ts=2026072310#/index)为准。

## [pywebview 6.2.1](https://github.com/r0x0r/pywebview)

BSD 3-Clause License

Copyright (c) 2014-2017, Roman Sirokov
All rights reserved.

Redistribution and use in source and binary forms, with or without
modification, are permitted provided that the following conditions are met:

* Redistributions of source code must retain the above copyright notice, this
  list of conditions and the following disclaimer.

* Redistributions in binary form must reproduce the above copyright notice,
  this list of conditions and the following disclaimer in the documentation
  and/or other materials provided with the distribution.

* Neither the name of the copyright holder nor the names of its
  contributors may be used to endorse or promote products derived from
  this software without specific prior written permission.

THIS SOFTWARE IS PROVIDED BY THE COPYRIGHT HOLDERS AND CONTRIBUTORS "AS IS"
AND ANY EXPRESS OR IMPLIED WARRANTIES, INCLUDING, BUT NOT LIMITED TO, THE
IMPLIED WARRANTIES OF MERCHANTABILITY AND FITNESS FOR A PARTICULAR PURPOSE ARE
DISCLAIMED. IN NO EVENT SHALL THE COPYRIGHT HOLDER OR CONTRIBUTORS BE LIABLE
FOR ANY DIRECT, INDIRECT, INCIDENTAL, SPECIAL, EXEMPLARY, OR CONSEQUENTIAL
DAMAGES (INCLUDING, BUT NOT LIMITED TO, PROCUREMENT OF SUBSTITUTE GOODS OR
SERVICES; LOSS OF USE, DATA, OR PROFITS; OR BUSINESS INTERRUPTION) HOWEVER
CAUSED AND ON ANY THEORY OF LIABILITY, WHETHER IN CONTRACT, STRICT LIABILITY,
OR TORT (INCLUDING NEGLIGENCE OR OTHERWISE) ARISING IN ANY WAY OUT OF THE USE
OF THIS SOFTWARE, EVEN IF ADVISED OF THE POSSIBILITY OF SUCH DAMAGE.
