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

项目使用者于 2026-11-06 明确表示已获得作者授权，要求接入并公开发布。本次依据该授权确认实施；这份记录不替代或扩大作者对原仓库代码的授权，也不声称原仓库采用 GPL-3.0。

新增桌面集成代码与修改遵循本项目 GPL-3.0；原作者的权利和署名保留。未整包引入原项目的付费检查、统计上报、云端匹配、自动更新或密码登录机制。

## 运行依赖

requests：Apache-2.0；tzdata：Apache-2.0 / IANA 时区数据；Python/Tk 与 PyInstaller 按各自许可证分发。PyInstaller 的打包例外允许分发生成的可执行文件。

## 桌面功能参考

参考 [TimeEternal/dnf-helper](https://github.com/TimeEternal/dnf-helper/tree/b6dc6edc9f28c98e34f8836bc212a9fed8951d87) 的活动范围、登录与绑定交互。该项目采用 CC BY-NC-SA 4.0。本项目沿用原 Python 桌面程序实现，未打包其代码、配置文件、字体或图标。其中 `webview_dual.py` 的一码双登方案（真实 WebView 加载 openmobile 授权页、一次扫码同时登录助手与官网）参考其 QQ 登录 WebView 页面与 Cookie 同步模块（`qq_login_webview_page.dart`、`webview_cookie_sync.dart`）的实现思路，以 Python + Playwright 重写；`dual_login.py` 的官网授权同步（`pt4_auth` 静默登录流程）参考其 `lib/data/services/auth_service.dart` 的 `_pt4HydrateDomain`，`qq_connect.py` 的 graph→QQ 互联路线参考同一文件的 `hydrateWebSessionFromGraphCookie`、`lib/data/services/gtk_utils.dart` 的 g_tk 算法，以及 `lib/data/services/ams_engine.dart` / `server_role_service.dart` 的 `needGopenid` 等参数，均以 Python 重写。活动日期、任务与角色绑定流程以腾讯公开活动页和活动配置为准。

活动目录、手动参与入口、神迹和心悦奖励、道聚城签到与网页补签顺序另参考 [TimeEternal/dnf-helper 的活动定义](https://github.com/TimeEternal/dnf-helper/blob/f6e6a6d2a0d4dd89f903c470328c3e10fec472e0/lib/data/services/builtin_activities.dart)，以及同一版本的 [AMS 与 Ceiba 活动服务](https://github.com/TimeEternal/dnf-helper/blob/f6e6a6d2a0d4dd89f903c470328c3e10fec472e0/lib/data/services/ams_engine.dart)，结合官网页面用 Python 实现。自定义活动采集器与规则模型参考同一项目 `lib/data/services/request_analyzer.dart` 与 `lib/domain/models/activity_models.dart` 的请求识别与步骤分类思路，剥离 Flutter/WebView 依赖后以 Python + Playwright + Tk 重写，规则文件格式与字段名称独立设计。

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
