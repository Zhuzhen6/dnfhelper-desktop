"""本人手动查看 START 官网。仅切换任务页，不代操作账号、游戏或奖励。"""
from time import monotonic

from activity_catalog import available_portals
from activity_forum import account_browser_page
from activity_http import ActivityError


MAINTENANCE = 5
# 官网公告只有图片，桌面和窄屏使用不同版本。仅识别已核实的可见图片。
_NOTICES = {
    "https://start.gtimg.com/act/img/activity.21f98b96d5b28a060e08d45ce952217a.compressed.png",
    "https://start.gtimg.com/act/img/activity.5a1321ad301a762beb8cf5c0325c2cc2.compressed.png",
}
_BANNER = ".module-element .banner.pointer-none picture > img:visible"
_TAB = ".dnf nav > a.item.i-0[href='javascript:void(0)']:visible"
_TASKS = ".dnf .tab-pane.i-0.active a[data-task-id]:visible"


def _require_page(page, url):
    if page.url != url:
        raise ActivityError("未进入 START 官方 DNF 会员专区，请重新打开")


def _open_tasks(page, url):
    page.goto(url, wait_until="domcontentloaded", timeout=30000)
    _require_page(page, url)
    page.locator(f"{_BANNER}, {_TAB}").first.wait_for(state="visible", timeout=20000)
    _require_page(page, url)
    for image in page.locator(_BANNER).all():
        if image.evaluate("img => img.currentSrc") in _NOTICES:
            _require_page(page, url)
            image.scroll_into_view_if_needed()
            print("START 会员专区维护中，官网尚未公布恢复时间。公告窗口将在 30 秒后关闭。", flush=True)
            return MAINTENANCE
    # 只点一次已识别的导航，不能因同页存在隐藏任务、登录入口或默认券数推断用户状态。
    tab = page.locator(_TAB)
    if tab.count() != 1:
        raise ActivityError("未识别 START 任务入口，请查看官网公告")
    tasks = page.locator(_TASKS)
    if not tasks.count():
        _require_page(page, url)
        tab.click()
    tasks.first.wait_for(state="visible")
    _require_page(page, url)
    if tasks.count() != 7:
        raise ActivityError("START 日周月任务已变化，请在官网核实")
    tasks.first.scroll_into_view_if_needed()
    print("已打开 START 日周月任务。助手无法核对官网身份，请登录并核对 QQ、绑定角色和抽奖券。"
          "未登录时显示的 0 不代表实际余额。请勿误开通会员。", flush=True)
    return 0


def _wait_for_close(page, deadline):
    from playwright.sync_api import TimeoutError
    remaining = int((deadline - monotonic()) * 1000)
    if remaining > 0:
        try:
            page.wait_for_event("close", timeout=remaining)
            return True
        except TimeoutError:
            pass
    return page.is_closed()


def show_start_tasks(directory):
    portal = available_portals().get("start")
    if not portal:
        raise ActivityError("START 会员专区当前未开放")
    print("正在打开 START 官网。请核对 QQ 和角色，避免误开通会员。关闭窗口即可结束。", flush=True)
    with account_browser_page(directory, visible=True) as page:
        from playwright.sync_api import Error
        result = 4
        deadline = monotonic() + 9 * 60
        try:
            result = _open_tasks(page, portal[2])
            if result == MAINTENANCE:
                _wait_for_close(page, monotonic() + 30)
            elif not _wait_for_close(page, deadline - 60):
                print("START 官网窗口将在 1 分钟内关闭，需要更多时间可重新打开。", flush=True)
                _wait_for_close(page, deadline)
        except Error:
            if not page.is_closed():
                raise
        return result
