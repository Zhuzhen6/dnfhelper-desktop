"""从固定 GitHub Releases 检查更新并校验下载文件。Created by 朱圳。"""
import hashlib
import re
import json
from urllib.parse import quote, unquote, urlparse
from pathlib import Path

import requests

VERSION = "0.5.2"
REPOSITORY = "Zhuzhen6/dnfhelper-desktop"
RELEASES_URL = f"https://github.com/{REPOSITORY}/releases"
WINDOWS_EXE = "DNF助手.exe"
LEGACY_EXE = "DNFHelperDesktop.exe"
UPDATE_NAMES = (WINDOWS_EXE, LEGACY_EXE)
DOWNLOAD_PROXY = "https://gh-proxy.com/"
PROXY_LABEL = "加速下载"
SOURCE_FILE = Path(__file__).with_name("update_sources.json")


def gitee_repository():
    configuration = json.loads(SOURCE_FILE.read_text(encoding="utf-8"))
    repository = configuration.get("gitee_repository", "")
    if not isinstance(repository, str) or (repository and not re.fullmatch(r"[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+", repository)):
        raise ValueError("Gitee 仓库配置无效")
    return repository


def gitee_release(repository):
    with requests.get(f"https://gitee.com/{repository}/raw/master/update.json", timeout=(4, 6)) as response:
        response.raise_for_status()
        if len(response.content) > 128 * 1024:
            raise ValueError("版本信息过大")
        metadata = response.json()
    if not isinstance(metadata, dict):
        raise ValueError("Gitee 版本信息无效")
    version_tuple(metadata.get("version"))
    release = {"tag_name": metadata["version"], "body": metadata.get("notes", ""),
               "source": "gitee", "assets": [{"name": LEGACY_EXE,
               "browser_download_url": metadata.get("url"), "size": metadata.get("size"),
               "digest": "sha256:" + str(metadata.get("sha256", ""))}]}
    release_asset(release)
    return release


def version_tuple(value):
    if not isinstance(value, str) or not re.fullmatch(r"v?\d+\.\d+\.\d+", value):
        raise ValueError("版本格式无效，仅支持正式版本")
    return tuple(int(part) for part in value.lstrip("v").split("."))


def latest_release():
    repository = gitee_repository()
    if repository:
        try:
            return gitee_release(repository)
        except (requests.RequestException, ValueError, KeyError, TypeError):
            pass
    try:
        return github_release()
    except (requests.RequestException, ValueError):
        # GitHub 匿名 API 限流时，latest 仍会重定向到最新正式版。
        with requests.head(f"{RELEASES_URL}/latest", allow_redirects=False, timeout=(5, 10)) as response:
            response.raise_for_status()
            location = response.headers.get("Location", "")
            if not response.is_redirect or not location.startswith(f"{RELEASES_URL}/tag/"):
                raise ValueError("无法确认最新正式版本")
            tag = location.removeprefix(f"{RELEASES_URL}/tag/")
            version_tuple(tag)
            return {"tag_name": tag, "source": "github-page",
                    "body": "可点击「查看发布页」查看本次更新内容。"}


def github_release():
    with requests.get(f"https://api.github.com/repos/{REPOSITORY}/releases/latest", timeout=(5, 10),
                      headers={"Accept": "application/vnd.github+json"}) as response:
        response.raise_for_status()
        release = response.json()
    if not isinstance(release, dict) or release.get("draft") or release.get("prerelease"):
        raise ValueError("未找到正式版本")
    version_tuple(release.get("tag_name"))
    return release


def github_download_url(tag, name=WINDOWS_EXE):
    version_tuple(tag)
    if name not in UPDATE_NAMES:
        raise ValueError("更新文件名无效")
    return f"{RELEASES_URL}/download/{tag}/{quote(name)}"


def page_asset(tag):
    """仅在确认下载后查询该版本的官方校验文件和附件大小。"""
    version_tuple(tag)
    with requests.get(f"{RELEASES_URL}/download/{tag}/SHA256SUMS.txt", timeout=(8, 15)) as response:
        response.raise_for_status()
        for name in UPDATE_NAMES:
            pattern = rb"^([0-9a-fA-F]{64})[ \t]+\*?" + re.escape(name.encode("utf-8")) + rb"\r?$"
            hashes = re.findall(pattern, response.content, re.M)
            if hashes:
                break
        if len(hashes) != 1:
            raise ValueError("未找到唯一的官方 SHA256 校验值，请到发布页核实")
    url = github_download_url(tag, name)
    with requests.head(url, allow_redirects=True, timeout=(8, 15)) as response:
        response.raise_for_status()
        size = int(response.headers.get("Content-Length", "0"))
    return {"name": name, "browser_download_url": url,
            "size": size, "digest": "sha256:" + hashes[0].decode("ascii").lower()}


def release_asset(release):
    assets = release.get("assets")
    if not isinstance(assets, list):
        raise ValueError("版本附件信息无效")
    for name in UPDATE_NAMES:
        matches = [a for a in assets if isinstance(a, dict) and a.get("name") == name]
        if matches:
            break
    if not matches:
        raise ValueError("该版本尚未提供 Windows exe")
    if len(matches) != 1:
        raise ValueError("该版本有重复的 Windows 附件")
    asset = matches[0]
    expected_url = github_download_url(release["tag_name"], name)
    if release.get("source") == "gitee":
        repository = gitee_repository()
        url = urlparse(str(asset.get("browser_download_url", "")))
        allowed = (repository and url.scheme == "https" and url.netloc == "gitee.com"
                   and url.path.startswith(f"/{repository}/") and not url.username and not url.fragment)
    else:
        allowed = asset.get("browser_download_url") in (expected_url, unquote(expected_url))
    if not allowed:
        raise ValueError("更新文件地址无效")
    digest = asset.get("digest", "")
    if not isinstance(digest, str) or not re.fullmatch(r"sha256:[a-f0-9]{64}", digest):
        raise ValueError("该版本缺少 SHA256 校验，暂不支持直接更新")
    size = asset.get("size")
    if type(size) is not int or not 0 < size <= 200 * 1024 * 1024:
        raise ValueError("更新文件大小无效")
    return asset


def download_release(release, directory, *, report=None, cancelled=None, skip_proxy=None):
    if cancelled and cancelled.is_set():
        return None
    if release.get("source") == "github-page":
        release = {**release, "assets": [page_asset(release["tag_name"])]}
    asset = release_asset(release)
    official = github_download_url(release["tag_name"], asset["name"])
    # 加速站只能提供文件内容，不参与版本选择、下载地址或校验值的生成。
    sources = [(PROXY_LABEL, DOWNLOAD_PROXY + official)]
    if release.get("source") == "gitee":
        sources.append(("Gitee 直连", asset["browser_download_url"]))
    sources.append(("GitHub 直连", official))
    for label, url in sources:
        if cancelled and cancelled.is_set():
            return None

        def stopped():
            return ((cancelled and cancelled.is_set()) or
                    (label == PROXY_LABEL and skip_proxy and skip_proxy.is_set()))

        def progress(percent):
            if report:
                report(label, percent)

        if stopped():
            continue
        progress(0)
        try:
            path = download_asset(asset, directory, url, progress, stopped)
            if path:
                return path
        except (requests.RequestException, ValueError):
            if url == official:
                raise


def download_asset(asset, directory, url, progress, stopped):
    directory = Path(directory)
    directory.mkdir(parents=True, exist_ok=True)
    path = (directory / WINDOWS_EXE).with_suffix(".new.exe")
    digest = hashlib.sha256()
    size = 0
    percent = 0
    try:
        with requests.get(url, stream=True, timeout=(8, 25)) as response:
            response.raise_for_status()
            with path.open("wb") as stream:
                for chunk in response.iter_content(64 * 1024):
                    if stopped():
                        break
                    size += len(chunk)
                    if size > asset["size"]:
                        raise ValueError("下载大小超出声明值")
                    digest.update(chunk)
                    stream.write(chunk)
                    current = size * 100 // asset["size"]
                    if current != percent:
                        percent = current
                        progress(percent)
        if stopped():
            path.unlink(missing_ok=True)
            return None
        if size != asset["size"] or digest.hexdigest() != asset["digest"][7:]:
            raise ValueError("下载不完整或 SHA256 校验失败，请重试")
        with path.open("rb") as stream:
            if stream.read(2) != b"MZ":
                raise ValueError("更新文件不是 Windows 程序")
        return path
    except Exception:
        path.unlink(missing_ok=True)
        raise
