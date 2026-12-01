"""Manual, verified installer updates for 飞船工具箱."""

from __future__ import annotations

import hashlib
import os
import re
import tempfile
from dataclasses import dataclass
from pathlib import Path
from urllib.parse import urlparse

import requests
from packaging.version import InvalidVersion, Version

from bookworm import app


CHECK_URL = "https://update.327802521.xyz/api/v1/updates/check"
PRODUCT_KEY = "feichuan-reader"
PLATFORM = "windows"
CHANNEL = "stable"
TIMEOUT = (10, 30)


class UpdateError(RuntimeError):
    pass


@dataclass(frozen=True)
class AvailableUpdate:
    version: str
    download_url: str
    sha256: str


def _https_url(value):
    parsed = urlparse(str(value or ""))
    return parsed.scheme == "https" and bool(parsed.hostname) and not parsed.username and not parsed.password


def check_for_update(session=None):
    """Return the newer release supplied by the server, or None."""
    session = session or requests.Session()
    try:
        response = session.get(CHECK_URL, params={
            "product_key": PRODUCT_KEY,
            "platform": PLATFORM,
            "channel": CHANNEL,
            "current_version": app.version,
        }, timeout=TIMEOUT)
        response.raise_for_status()
        payload = response.json()
    except (requests.RequestException, ValueError) as exc:
        raise UpdateError("检查更新失败，请稍后重试。") from exc
    if not isinstance(payload, dict):
        raise UpdateError("更新服务器返回了无效的数据。")
    if payload.get("update_available") is False or payload.get("has_update") is False:
        return None
    release = payload.get("data", payload)
    if not isinstance(release, dict):
        raise UpdateError("更新服务器返回了无效的数据。")
    if release.get("update_available") is False or release.get("has_update") is False:
        return None
    version = str(release.get("version") or release.get("latest_version") or "")
    if not version and payload.get("status") in ("no_update", "up_to_date"):
        return None
    try:
        if Version(version) <= Version(app.version):
            return None
    except InvalidVersion as exc:
        raise UpdateError("更新服务器返回了无效的版本号。") from exc
    url = release.get("download_url")
    digest = str(release.get("sha256") or release.get("sha256_hash") or "").lower()
    if not _https_url(url) or not re.fullmatch(r"[0-9a-f]{64}", digest):
        raise UpdateError("更新服务器缺少有效的下载地址或 SHA-256 校验值。")
    if not urlparse(url).path.lower().endswith(".exe"):
        raise UpdateError("更新服务器提供的不是 EXE 安装包。")
    return AvailableUpdate(version, url, digest)


def download_verified_installer(update, session=None, destination=None):
    """Download to a temporary file and expose it only after SHA-256 matches."""
    session = session or requests.Session()
    folder = Path(destination or Path(os.environ["LOCALAPPDATA"]) / "Bookworm" / "updates")
    folder.mkdir(parents=True, exist_ok=True)
    target = folder / f"{app.display_name}-Setup-{update.version}.exe"
    fd, temporary = tempfile.mkstemp(prefix="download-", suffix=".part", dir=folder)
    digest = hashlib.sha256()
    try:
        with os.fdopen(fd, "wb") as output:
            with session.get(update.download_url, stream=True, timeout=TIMEOUT) as response:
                response.raise_for_status()
                if not _https_url(response.url):
                    raise UpdateError("更新下载地址不安全。")
                for chunk in response.iter_content(chunk_size=1024 * 1024):
                    if chunk:
                        digest.update(chunk)
                        output.write(chunk)
        if digest.hexdigest().lower() != update.sha256.lower():
            raise UpdateError("安装包 SHA-256 校验失败，已取消安装。")
        os.replace(temporary, target)
        return target
    except requests.RequestException as exc:
        raise UpdateError("下载更新安装包失败，请稍后重试。") from exc
    finally:
        if os.path.exists(temporary):
            os.unlink(temporary)
