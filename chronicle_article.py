"""从助手端游资讯菜单读取一篇图文，只返回用于展示的短标题和正文摘录。"""
import json
import re
import time
from html.parser import HTMLParser
from itertools import islice

from activity_http import RATE_LIMIT_CODES, ActivityError, AssistantAuthError


GAME, PC_GAME = "1006", "10014"


def check_content_access(*codes):
    for code in map(str, codes):
        if code in {"-30003", "401", "403"}:
            raise AssistantAuthError("助手登录已过期，请点击“补齐授权”", code) from None
        if code in RATE_LIMIT_CODES:
            raise ActivityError("助手请求频繁，请稍后重试", code) from None


def _read(post, path, **params):
    if path != "/game/setting":
        time.sleep(1)
    try:
        reply = post(path, params)
    except AssistantAuthError:
        raise AssistantAuthError("助手登录已过期，请点击“补齐授权”") from None
    except Exception as error:
        check_content_access(getattr(error, "code", None))
        return {}
    if not isinstance(reply, dict):
        return {}
    check_content_access(reply.get("returnCode"), reply.get("result"), reply.get("code"))
    if str(reply.get("returnCode")) != "0" or str(reply.get("result", 0)) != "0":
        return {}
    return reply["data"] if isinstance(reply.get("data"), dict) else {}


def _items(value):
    return value if isinstance(value, list) else []


def _id(value):
    text = str(value)
    return text if re.fullmatch("[1-9][0-9]{0,19}", text) else ""


def _button(settings):
    fallback = None
    for game in _items(settings.get("games")):
        if not isinstance(game, dict) or str(game.get("id")) != GAME:
            continue
        menu = game.get("menuInfo")
        if isinstance(menu, str):
            try:
                menu = json.loads(menu)
            except ValueError:
                continue
        for entry in _items(menu):
            if not isinstance(entry, dict) or str(entry.get("type")) != "10002":
                continue
            target, button = str(entry.get("btnGameId", 0)), str(entry.get("buttonId"))
            if button != "0" and not _id(button):
                continue
            if target == PC_GAME:
                return button
            if target in {"0", GAME}:
                fallback = button
    return fallback


def _feeds(config):
    for parent in _items(config.get("channels")):
        if not isinstance(parent, dict) or str(parent.get("gameId")) != PC_GAME:
            continue
        subs = _items(parent.get("subChannels"))
        items = subs or [parent]
        # 首页的第二个标签通常是端游推荐，保留原位置供详情页使用。
        for pos in sorted(range(len(items)), key=lambda index: index != 1):
            channel = items[pos]
            if not isinstance(channel, dict) or channel.get("type") != "text":
                continue
            source = str(channel.get("contentSourceGameId") or "0")
            cid = _id(channel.get("channelId"))
            protocol = str(channel.get("protocolType", 0))
            if (not cid or protocol not in {"0", "2", "4"} or source not in {"0", PC_GAME}
                    or str(channel.get("gameId", PC_GAME)) != PC_GAME):
                continue
            params = dict(gameId=PC_GAME, type=cid, page="1", pos1="0")
            if source == PC_GAME:
                params["contentSourceGameId"] = source
            if protocol == "2":
                params.update(fromIds="", protocolType="2")
            else:
                params.update(chanType="text", parentType=_id(parent.get("channelId")) if subs else "", pos="0")
                if pos:
                    params["pos2"] = str(pos)
                if extra := _id(channel.get("additionalChan")):
                    params["additionalChan"] = extra
            yield pos, params


def _text_article(item):
    return (isinstance(item, dict) and _id(item.get("iInfoId"))
            and str(item.get("gameId", PC_GAME)) == PC_GAME
            and isinstance(item.get("sTitle"), str) and item["sTitle"].strip()
            and item.get("sInfoType", "info") == "info" and not item.get("moment")
            and not item.get("buttonInfo")
            and all(item.get(k) in (None, False, "0") for k in ("sIsVideo", "sIsRedirect")))


class _Text(HTMLParser):
    hidden = {"head", "script", "style", "title", "noscript", "template", "iframe"}

    def __init__(self):
        super().__init__()
        self.depth = 0
        self.parts = []

    def handle_starttag(self, tag, attrs):
        if tag in self.hidden:
            self.depth += 1

    def handle_endtag(self, tag):
        if tag in self.hidden:
            self.depth = max(0, self.depth - 1)

    def handle_data(self, data):
        if not self.depth:
            self.parts.append(data)


def _plain(html):
    parser = _Text()
    try:
        parser.feed(html)
        parser.close()
    except (ValueError, AssertionError):
        return ""
    text = " ".join(" ".join(parser.parts).split())
    text = "".join(c for c in text if c.isprintable() and c not in "<>")
    return re.sub(r"(?i)(?:https?://|www\.|\S{1,64}@|(?:token|skey|openid)\s*[:=])\S+|\d{5,}", "…", text)


def load_article(post):
    """最多查三个频道，取首篇合格图文的详情。任务达成与否须由编年史另行确认。"""
    settings = _read(post, "/game/setting", md5="", lastLoginTime="0", apiVersion="5")
    button = _button(settings)
    if button is None:
        return None
    config = _read(post, "/game/newsconfig", gameId=GAME, buttonId=button)
    for channel_pos, feed in islice(_feeds(config), 3):
        items = _read(post, "/game/listinfov2", **feed).get("list")
        for pos, item in enumerate(_items(items), 1):
            if not _text_article(item):
                continue
            extra = {}
            for field in ("algoType", "recommendId", "taskId"):
                value = item.get(field) or ""
                extra[field] = str(value) if isinstance(value, (str, int)) and len(str(value)) <= 256 else ""
            article_id = _id(item["iInfoId"])
            info = _read(post, "/game/detailinfov2", iInfoId=article_id, gameId=PC_GAME,
                         pos=str(pos), apiVersion="1", pos1="0", pos2=str(channel_pos), type=feed["type"], **extra)
            body = info.get("sContent")
            if (not _text_article(info) or _id(info["iInfoId"]) != article_id
                    or not isinstance(body, str) or len(body) > 2_000_000):
                return None
            title = _plain(info["sTitle"])
            excerpt = _plain(body).removeprefix(title).strip()
            if title and excerpt:
                return title[:40], excerpt[:48]
            return None
    return None
