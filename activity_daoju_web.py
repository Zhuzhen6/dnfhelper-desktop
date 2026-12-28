"""同一账户的官方浏览器只读查询。选择快捷头像和登录均由用户在官网完成。"""
import re
from urllib.parse import urlsplit

from activity_forum import _check_owner, _confirmed_identity, account_browser_page, other_account_dirs
from activity_http import ActivityError
from desktop_storage import read_json


COIN_URL = "https://daoju.qq.com/mall/coin.shtml"
DAOJU_MANUAL = "道聚城签到与兑换需授权"
_AMOUNT = re.compile(r"^\s*[0-9]{1,9}\s*$")


class DaojuLoginRequired(ActivityError):
    """官网需要用户在浏览器中确认身份。"""


def daoju_nickname(session):
    value = session.get("nickname") if isinstance(session, dict) else None
    name = value.strip() if isinstance(value, str) else ""
    return "" if name in {"道聚城用户", "QQ用户", "腾讯用户", "游客", "未登录", "--"} else name


def _verified_user(directory):
    identity = _confirmed_identity(directory)
    if not identity or not (directory / "forum_browser").is_dir():
        raise ActivityError("请先通过“补齐授权”登录论坛并确认身份")
    _check_owner(directory, identity["uin"], identity["author"])
    nickname = daoju_nickname(read_json(directory / "session.json"))
    if not nickname:
        raise ActivityError("无法核对助手昵称，请更新助手登录")
    for other in other_account_dirs(directory):
        try:
            if daoju_nickname(read_json(other / "session.json")) == nickname:
                raise ActivityError("本机有同名 QQ，无法核对网页身份，请单独授权道聚城")
        except FileNotFoundError:
            continue
    return identity["uin"], identity["author"], nickname


def _require_page(page):
    if urlsplit(page.url)._replace(fragment="") != urlsplit(COIN_URL):
        raise ActivityError("未进入道聚城官方聚豆页，请重新打开")


def _read_balance(page, nickname):
    _require_page(page)
    name = page.locator("#login_qq_span_index:visible")
    coin = page.locator("#my_coin:visible")
    if (name.count() != 1 or name.inner_text().strip() != nickname
            or not page.get_by_text("退出", exact=True).first.is_visible()):
        raise ActivityError("道聚城网页昵称与助手不符或未确认登录，请核对官方页面")
    text = coin.inner_text().strip() if coin.count() == 1 else ""
    if not _AMOUNT.fullmatch(text) or name.inner_text().strip() != nickname:
        raise ActivityError("未能核对聚豆余额，请稍后重试")
    _require_page(page)
    return int(text)


def web_balance(directory, *, visible=False):
    user = _verified_user(directory)
    with account_browser_page(directory, visible=visible) as page:
        from playwright.sync_api import Error, TimeoutError
        try:
            page.goto(COIN_URL, wait_until="domcontentloaded", timeout=30000)
            _require_page(page)
            if visible:
                print(f"请在道聚城官网选择 QQ 尾号 {user[0][-4:]} 对应的头像，关闭窗口可跳过。", flush=True)
            try:
                page.locator("#my_coin:visible").filter(has_text=_AMOUNT).first.wait_for(
                    state="visible", timeout=300000 if visible else 6500)
            except TimeoutError as error:
                _require_page(page)
                if page.get_by_text("退出", exact=True).first.is_visible():
                    raise ActivityError("道聚城未显示可核对的聚豆余额，请稍后重试") from error
                raise DaojuLoginRequired("道聚城网页未登录，请在“补齐授权”中选择“单独更新”→“快捷查聚豆”") from error
            balance = _read_balance(page, user[2])
        except Error:
            if visible and page.is_closed():
                return None
            raise
    if _verified_user(directory) != user:
        raise ActivityError("查询期间账户已切换，请重新核对")
    return balance
