"""用每个账户独立的 Chrome 用户目录打开官方论坛，只操作可见的签到页面。"""
from contextlib import contextmanager
import re
from urllib.parse import urlsplit

from activity_catalog import ACTIVITIES, beijing_stamp
from activity_http import ActivityError
from desktop_storage import read_json, write_json


FORUM_URL = ACTIVITIES["forum"][2]
_AUTHOR = ".qdright .mainCon .user .author"
_LOGIN = "a.aclogin:visible"
_STATE = ".qdleft .paiming .font"
_BUTTON = ".qdleft #JD_sign"


def _account(directory):
    account = read_json(directory / "session.json")
    uin = str(account.get("uin", "")).lstrip("o0") if isinstance(account, dict) else ""
    if not uin.isdigit():
        raise ActivityError("请先完成助手扫码登录")
    return uin


def _confirmed_identity(directory):
    try:
        identity = read_json(directory / "forum_identity.json")
        if isinstance(identity, dict) and identity.get("uin") == _account(directory):
            author = identity.get("author")
            if isinstance(author, str) and author:
                return identity
    except (OSError, ValueError, ActivityError):
        pass
    return {}


def forum_linked(directory):
    """表示已确认过论坛身份，实际登录是否有效需在官网检查。"""
    return bool(_confirmed_identity(directory))


def other_account_dirs(directory):
    """按添加顺序返回同一账户列表中的其他目录，只接受有效且唯一的账户标识。"""
    if directory.parent.name != "accounts":
        return []
    try:
        accounts = read_json(directory.parent.parent / "accounts.json")
        if not isinstance(accounts, list):
            raise ValueError
        identifiers = [item["id"] for item in accounts]
        if (directory.name not in identifiers or len(set(identifiers)) != len(identifiers)
                or not all(re.fullmatch("[a-f0-9]{32}", key) for key in identifiers)):
            raise ValueError
    except (OSError, ValueError, TypeError, KeyError) as error:
        raise ActivityError("无法核对本机账户，请检查账户列表") from error
    return [directory.parent / key for key in identifiers if key != directory.name]


def _check_owner(directory, uin, author):
    if uin != _account(directory):
        raise ActivityError("当前助手账户已切换，请重新核对论坛身份")
    try:
        for path in other_account_dirs(directory):
            try:
                other = read_json(path / "forum_identity.json")
            except FileNotFoundError:
                continue
            if not isinstance(other, dict):
                raise ValueError
            if other.get("author") == author:
                raise ActivityError("该论坛昵称已关联其他本机账户，请通过“单独更新”切换论坛用户")
    except (OSError, ValueError, TypeError, KeyError) as error:
        raise ActivityError("无法核对本机论坛账户，请检查账户列表和论坛身份记录") from error


@contextmanager
def account_browser_page(directory, *, visible):
    """每个助手账户使用独立的 Chrome 目录，由调用者打开对应官方页面。"""
    try:
        from playwright.sync_api import Error, sync_playwright
    except ImportError as error:
        raise ActivityError("打开官方页面需要 Playwright 和 Google Chrome，请检查安装") from error
    try:
        with sync_playwright() as browser:
            context = browser.chromium.launch_persistent_context(
                str(directory / "forum_browser"), channel="chrome", headless=not visible,
                locale="zh-CN", accept_downloads=False,
            )
            try:
                page = next((tab for tab in context.pages if tab.url == "about:blank"), None) or context.new_page()
                page.set_default_timeout(10000)
                yield page
            finally:
                context.close()
    except Error as error:
        raise ActivityError("未能确认官方页面状态，请检查 Chrome 和网络后重试") from error


@contextmanager
def _forum_page(directory, *, visible):
    with account_browser_page(directory, visible=visible) as page:
        _open_sign_page(page)
        yield page


def _open_sign_page(page):
    page.goto(FORUM_URL, wait_until="domcontentloaded", timeout=30000)
    _require_sign_page(page)


def _require_sign_page(page):
    if urlsplit(page.url)._replace(fragment="") != urlsplit(FORUM_URL):
        raise ActivityError("未进入官方论坛签到页，请稍后重试")


def _author(page):
    _require_sign_page(page)
    # 只有签到页明确展示唯一登录入口时才判为未登录。页面加载慢或身份不明确时停止。
    page.wait_for_load_state("load")
    page.locator(f"{_AUTHOR}:visible, {_LOGIN}").first.wait_for(state="visible")
    _require_sign_page(page)
    author = page.locator(_AUTHOR)
    count = author.count()
    name = author.inner_text().strip() if count == 1 and author.is_visible() else ""
    login_count = page.locator(_LOGIN).count()
    _require_sign_page(page)
    if count <= 1 and not name and login_count == 1:
        return ""
    if name and not login_count:
        return name
    raise ActivityError("暂无法核对论坛身份，请稍后重试")


def _confirm_login(page, directory, uin, name, *, force):
    from tkinter import Tk, messagebox
    root = Tk()
    root.withdraw()
    try:
        if not name or force:
            if not name:
                _require_sign_page(page)
                page.locator(_LOGIN).click()
                prompt = f"请在 Chrome 中点击 QQ 尾号 {uin[-4:]} 对应的快捷登录头像，或在官网手动登录。"
            else:
                prompt = f"当前论坛用户为「{name}」。如需切换，请先在官网退出，再用 QQ 尾号 {uin[-4:]} 登录。"
            if not messagebox.askokcancel("论坛登录", prompt + "\n完成后点“确定”核对论坛昵称。", parent=root):
                raise ActivityError("已取消论坛登录")
            _open_sign_page(page)
            name = _author(page)
            if not name:
                raise ActivityError("官网尚未确认论坛登录，请完成登录后重试")
        _check_owner(directory, uin, name)
        if not messagebox.askyesno(
                "确认论坛身份", f"将论坛用户「{name}」关联到助手 QQ 尾号 {uin[-4:]}？\n"
                "关联后，该账户的论坛签到将使用此身份。", default="no", parent=root):
            raise ActivityError("未确认论坛身份，已取消")
        return name
    finally:
        root.destroy()


def login_forum(directory, *, force=False):
    from activity_config import clear_service_error
    uin = _account(directory)
    print("正在核对官方论坛身份。", flush=True)
    with _forum_page(directory, visible=True) as page:
        name = _author(page)
        confirm = force or not name or name != _confirmed_identity(directory).get("author")
        if confirm:
            name = _confirm_login(page, directory, uin, name, force=force)
            _open_sign_page(page)
            if _author(page) != name:
                raise ActivityError("确认期间论坛身份已变更，请重新核对")
        _check_owner(directory, uin, name)
        if confirm:
            write_json(directory / "forum_identity.json", {"uin": uin, "author": name}, secret=True)
    clear_service_error(directory, "forum")
    print("论坛身份已确认。", flush=True)
    return 0


def _signed(page, expected):
    author = _author(page)
    if not author:
        raise ActivityError("论坛登录失效，请点击“补齐授权”重新登录论坛")
    if author != expected:
        raise ActivityError("官网显示的论坛用户与上次确认不一致，请重新登录论坛")
    status = page.locator(_STATE)
    text = status.inner_text().strip() if status.is_visible() else ""
    if re.search(r"还没有签到|今日尚未签到|今天未签到", text):
        return False
    if re.search(r"已(?:经)?签到|签到成功|(?:今日|今天)签到的?排名|您是(?:今日|今天)第", text):
        return True
    raise ActivityError("未确认今日论坛签到状态，请打开官方页面查看")


def _sign(page, directory, identity, check_only):
    expected = identity["author"]
    if _signed(page, expected):
        print("官方论坛今日已签到。", flush=True)
        return
    if check_only:
        print("官方论坛已登录，今日尚未签到。", flush=True)
        return
    today = beijing_stamp()[:10]
    if identity.get("denied_on") == today:
        raise ActivityError("论坛今日已提示用户组无签到权限，明天自动重查。身份有变可更新论坛登录")
    button = page.locator(_BUTTON)
    if not button.is_visible() or not button.is_enabled():
        raise ActivityError("论坛签到按钮不可用，请在官网检查")
    _check_owner(directory, identity["uin"], expected)
    if _confirmed_identity(directory) != identity or _author(page) != expected:
        raise ActivityError("论坛身份已变化，请重新核对")
    button.click()
    # 论坛会先显示提示页，再跳回签到页，直接刷新会丢掉拒绝原因。
    notice = page.locator("#messagetext")
    if notice.is_visible():
        text = notice.inner_text()
        if "plugin_groupontallow" in text or "用户组" in text:
            if identity == _confirmed_identity(directory):
                write_json(directory / "forum_identity.json", {**identity, "denied_on": today}, secret=True)
            raise ActivityError("论坛未允许此用户组签到，请在官网核实论坛身份和权限")
        if "验证码" in text or "安全验证" in text:
            raise ActivityError("请在官方论坛手动完成验证和签到")
    _open_sign_page(page)
    if not _signed(page, expected):
        raise ActivityError("官网尚未确认签到成功，请在论坛核实")
    print("官方论坛已确认今日签到成功。", flush=True)
    return True


def run_forum(directory, check_only):
    identity = _confirmed_identity(directory)
    if not identity:
        raise ActivityError("请点击“补齐授权”登录论坛并确认身份")
    _check_owner(directory, identity["uin"], identity["author"])
    with _forum_page(directory, visible=False) as page:
        return _sign(page, directory, identity, check_only)
