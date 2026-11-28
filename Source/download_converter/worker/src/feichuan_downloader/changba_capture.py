"""Download public Changba work audio from a shared work page."""

from __future__ import annotations

import json
import os
import re
import subprocess
import threading
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable, Mapping
from urllib.parse import urlsplit

import requests

from .chromium_session import ChromiumSession
from .config import FFPROBE_PATH, get_download_dir, sanitize_filename


LineCallback = Callable[[str], None]
ProgressCallback = Callable[[float | None], None]

_CHANGBA_PAGE_HOSTS = frozenset({"changba.com", "www.changba.com", "m.changba.com"})
_CHANGBA_SHARE_PATH_RE = re.compile(
    r"^/s(?:/[A-Za-z0-9_=-]{4,}|[0-9]+)/?$",
    re.IGNORECASE,
)
_URL_RE = re.compile(r"https?://[^\s\]\)>'\"]+", re.IGNORECASE)
_DEFAULT_TIMEOUT_SECONDS = 25.0
_DOWNLOAD_CHUNK_SIZE = 256 * 1024


def is_changba_url(url: str) -> bool:
    """Return whether *url* is a supported public Changba work page."""

    try:
        parts = urlsplit(str(url or "").strip())
        host = (parts.hostname or "").lower()
    except Exception:
        return False
    return (
        parts.scheme in {"http", "https"}
        and host in _CHANGBA_PAGE_HOSTS
        and bool(_CHANGBA_SHARE_PATH_RE.fullmatch(parts.path or ""))
    )


def _is_changba_media_host(host: str) -> bool:
    normalized = str(host or "").lower().rstrip(".")
    return normalized == "changba.com" or normalized.endswith(".changba.com")


def _validated_audio_url(url: str) -> str:
    value = str(url or "").strip()
    try:
        parts = urlsplit(value)
    except Exception as exc:
        raise RuntimeError("唱吧作品没有返回有效的音频地址。") from exc
    if (
        parts.scheme not in {"http", "https"}
        or not _is_changba_media_host(parts.hostname or "")
        or parts.path in {"", "/"}
    ):
        raise RuntimeError("唱吧作品返回的音频地址不在允许域名内。")
    return value


def _safe_failure(error: BaseException, secrets: tuple[str, ...] = ()) -> str:
    text = str(error or "").strip()
    for secret in secrets:
        if secret:
            text = text.replace(secret, "<redacted>")
    text = _URL_RE.sub("<redacted-url>", text)
    text = " ".join(text.split())
    return text[:240] or "未知错误"


@dataclass(slots=True)
class ChangbaMedia:
    """A resolved Changba work whose signed media URL stays in memory."""

    title: str
    author: str
    source_url: str = field(repr=False)
    _media_url: str = field(repr=False)
    _cleared: bool = field(default=False, init=False, repr=False)

    @property
    def media_url(self) -> str:
        return self._media_url

    @property
    def cleared(self) -> bool:
        return self._cleared

    def clear_sensitive(self) -> None:
        self._media_url = ""
        self.source_url = ""
        self._cleared = True

    def __repr__(self) -> str:
        return (
            "ChangbaMedia("
            f"title={self.title!r}, author={self.author!r}, sensitive=<in-memory-redacted>)"
        )

    __str__ = __repr__

    def __getstate__(self) -> object:
        raise TypeError("ChangbaMedia contains an in-memory media URL and cannot be serialized.")

    def __reduce_ex__(self, _protocol: int) -> object:
        raise TypeError("ChangbaMedia contains an in-memory media URL and cannot be pickled.")


@dataclass(frozen=True, slots=True)
class ChangbaDownload:
    path: Path
    title: str
    author: str


class ChangbaCapture:
    """Resolve one shared Changba work through an isolated headless browser."""

    def __init__(
        self,
        *,
        session_factory: Callable[[], Any] | None = None,
        timeout_seconds: float = _DEFAULT_TIMEOUT_SECONDS,
    ) -> None:
        self._session_factory = session_factory or (
            lambda: ChromiumSession(headless=True, incognito=True)
        )
        self._timeout_seconds = max(5.0, float(timeout_seconds))

    def resolve(
        self,
        url: str,
        *,
        cancel_event: threading.Event | None = None,
        on_line: LineCallback | None = None,
    ) -> ChangbaMedia:
        source_url = str(url or "").strip()
        if not is_changba_url(source_url):
            raise RuntimeError("请粘贴唱吧公开作品分享页链接。")
        if cancel_event and cancel_event.is_set():
            raise RuntimeError("唱吧作品解析已取消。")
        self._emit("正在打开唱吧作品页解析音频……", on_line)

        session: Any = None
        client: Any = None
        metadata_response_id = ""
        metadata: Mapping[str, Any] = {}
        audio_url = ""
        page_title = ""
        audio_found_at: float | None = None
        last_page_poll = 0.0
        deadline = time.monotonic() + self._timeout_seconds
        try:
            session = self._session_factory()
            start = getattr(session, "start", None)
            if callable(start):
                start()
            client = session.open_page("about:blank")
            client.command("Page.enable")
            client.command("Network.enable")
            client.command("Runtime.enable")
            client.command("Page.navigate", {"url": source_url})

            while time.monotonic() < deadline:
                self._raise_if_cancelled(cancel_event)
                event = client.next_event(timeout=0.05)
                if isinstance(event, Mapping):
                    method = str(event.get("method") or "")
                    params = event.get("params")
                    if method == "Network.requestWillBeSent" and isinstance(params, Mapping):
                        request = params.get("request")
                        if isinstance(request, Mapping):
                            request_url = str(request.get("url") or "")
                            if self._is_metadata_endpoint(request_url):
                                metadata_response_id = str(params.get("requestId") or "")
                    elif method == "Network.responseReceived" and isinstance(params, Mapping):
                        response = params.get("response")
                        if isinstance(response, Mapping):
                            request_url = str(response.get("url") or "")
                            if self._is_metadata_endpoint(request_url):
                                metadata_response_id = (
                                    str(params.get("requestId") or "")
                                    or metadata_response_id
                                )

                if metadata_response_id and not metadata:
                    metadata = self._read_metadata(client, metadata_response_id)

                now = time.monotonic()
                if not event or now - last_page_poll >= 0.25:
                    page = self._read_page_state(client)
                    last_page_poll = now
                    page_title = str(page.get("title") or "").strip() or page_title
                    audio_values = page.get("audio")
                    if isinstance(audio_values, list):
                        audio_url = next(
                            (
                                str(value).strip()
                                for value in audio_values
                                if str(value).strip().startswith(("http://", "https://"))
                            ),
                            "",
                        )
                if audio_url:
                    if audio_found_at is None:
                        audio_found_at = time.monotonic()
                    if metadata or time.monotonic() - audio_found_at >= 2.0:
                        break
                if not event:
                    time.sleep(0.05)

            if not audio_url:
                if metadata:
                    raise RuntimeError("没有从唱吧作品页找到可下载的音频。")
                raise RuntimeError("唱吧作品页加载超时，请确认链接仍有效后重试。")

            audio_url = _validated_audio_url(audio_url)
            title, author = self._public_metadata(metadata, page_title)
            self._emit("已找到唱吧作品音频，开始下载。", on_line)
            return ChangbaMedia(
                title=title,
                author=author,
                source_url=source_url,
                _media_url=audio_url,
            )
        except RuntimeError:
            raise
        except Exception as exc:
            safe_reason = _safe_failure(exc, (source_url,))
            raise RuntimeError(f"唱吧作品解析失败：{safe_reason}") from exc
        finally:
            if client is not None:
                close_client = getattr(client, "close", None)
                if callable(close_client):
                    try:
                        close_client()
                    except Exception:
                        pass
            if session is not None:
                close_session = getattr(session, "close", None)
                if callable(close_session):
                    try:
                        close_session()
                    except Exception:
                        pass

    @staticmethod
    def _is_metadata_endpoint(url: str) -> bool:
        try:
            return urlsplit(str(url or "")).path.rstrip("/") == "/redirect_song_main.php"
        except Exception:
            return False

    @staticmethod
    def _read_metadata(client: Any, request_id: str) -> Mapping[str, Any]:
        if not request_id:
            return {}
        try:
            body = client.command(
                "Network.getResponseBody",
                {"requestId": request_id},
                timeout=5,
            ).get("body", "")
            payload = json.loads(str(body or ""))
        except Exception:
            return {}
        if not isinstance(payload, Mapping):
            return {}
        if str(payload.get("data_type") or "").strip().lower() != "pc":
            return {}
        data = payload.get("data")
        return data if isinstance(data, Mapping) else {}

    @staticmethod
    def _read_page_state(client: Any) -> Mapping[str, Any]:
        expression = (
            "JSON.stringify({"
            "title:document.title||'',"
            "audio:[...document.querySelectorAll('audio')]"
            ".map(value=>value.currentSrc||value.src).filter(Boolean)"
            "})"
        )
        try:
            result = client.command(
                "Runtime.evaluate",
                {"expression": expression, "returnByValue": True},
                timeout=5,
            )
            value = result.get("result", {}).get("value", "{}")
            payload = json.loads(str(value or "{}"))
        except Exception:
            return {}
        return payload if isinstance(payload, Mapping) else {}

    @classmethod
    def _public_metadata(
        cls,
        metadata: Mapping[str, Any],
        page_title: str,
    ) -> tuple[str, str]:
        userwork = metadata.get("userwork")
        if not isinstance(userwork, Mapping):
            userwork = {}
        song = userwork.get("song")
        if not isinstance(song, Mapping):
            song = {}
        user = userwork.get("user")
        if not isinstance(user, Mapping):
            user = {}
        title = str(userwork.get("title") or song.get("name") or "").strip()
        author = str(user.get("nickname") or "").strip()
        if not title:
            prefix = str(page_title or "").split(" - ", 1)[0].strip()
            if prefix and "唱吧" not in prefix:
                title = prefix
        if not author and " - " in str(page_title or ""):
            suffix = str(page_title).split(" - ", 1)[1]
            author = suffix.split(" 唱吧", 1)[0].strip()
        return title or "作品", author

    @staticmethod
    def _raise_if_cancelled(cancel_event: threading.Event | None) -> None:
        if cancel_event and cancel_event.is_set():
            raise RuntimeError("唱吧作品解析已取消。")

    @staticmethod
    def _emit(message: str, callback: LineCallback | None) -> None:
        if callback:
            callback(message)


class ChangbaDownloader:
    """Download resolved Changba audio without overwriting existing files."""

    def __init__(
        self,
        *,
        capture_factory: Callable[[], Any] | None = None,
        http_get: Callable[..., Any] | None = None,
        probe_has_audio: Callable[[Path], bool] | None = None,
    ) -> None:
        self._capture_factory = capture_factory or ChangbaCapture
        self._http_get = http_get or requests.get
        self._probe_has_audio = probe_has_audio or self._ffprobe_has_audio

    def download(
        self,
        url: str,
        *,
        on_line: LineCallback | None = None,
        on_progress: ProgressCallback | None = None,
        cancel_event: threading.Event | None = None,
        download_dir: str | os.PathLike[str] | None = None,
    ) -> ChangbaDownload:
        capture = self._capture_factory()
        media = capture.resolve(
            url,
            cancel_event=cancel_event,
            on_line=on_line,
        )
        target: Path | None = None
        partial: Path | None = None
        try:
            directory = (
                Path(download_dir) if download_dir is not None else get_download_dir()
            )
            directory.mkdir(parents=True, exist_ok=True)
            target = self._target_path(directory, media.title, media.author)
            partial = target.with_name(target.name + ".part")
            headers = {
                "User-Agent": (
                    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
                    "AppleWebKit/537.36 Chrome/140.0 Safari/537.36"
                ),
                "Referer": media.source_url,
                "Origin": "https://changba.com",
                "Accept": "*/*",
            }
            existing = partial.stat().st_size if partial.is_file() else 0
            if existing:
                headers["Range"] = f"bytes={existing}-"
            response = self._http_get(
                media.media_url,
                headers=headers,
                stream=True,
                timeout=(20, 60),
                allow_redirects=True,
            )
            with response:
                status_code = int(getattr(response, "status_code", 200) or 200)
                range_already_complete = status_code == 416 and existing > 0
                raise_for_status = getattr(response, "raise_for_status", None)
                if callable(raise_for_status) and not range_already_complete:
                    raise_for_status()
                content_type = str(
                    getattr(response, "headers", {}).get("Content-Type", "")
                ).lower()
                if content_type and "audio" not in content_type:
                    raise RuntimeError("唱吧返回的内容不是音频。")
                append = bool(existing and status_code == 206)
                if not append:
                    existing = existing if range_already_complete else 0
                response_length = self._content_length(response)
                total = (
                    existing
                    if range_already_complete
                    else existing + response_length if response_length else 0
                )
                content_range = str(getattr(response, "headers", {}).get("Content-Range", ""))
                match = re.fullmatch(r"bytes\s+(\d+)-(\d+)/(\d+|\*)", content_range.strip())
                if append and not match:
                    raise RuntimeError("唱吧媒体服务器没有返回有效的续传范围。")
                if append and match:
                    if int(match.group(1)) != existing:
                        raise RuntimeError("唱吧媒体服务器返回了无效的续传范围。")
                    if match.group(3) != "*":
                        total = int(match.group(3))
                written = existing
                if not range_already_complete:
                    with partial.open("ab" if append else "wb") as stream:
                        for chunk in response.iter_content(_DOWNLOAD_CHUNK_SIZE):
                            self._raise_if_cancelled(cancel_event)
                            if not chunk:
                                continue
                            stream.write(chunk)
                            written += len(chunk)
                            if on_progress and total:
                                on_progress(min(100.0, written * 100.0 / total))
                if written <= 0:
                    raise RuntimeError("唱吧音频下载结果为空。")
                if total and partial.stat().st_size != total:
                    raise RuntimeError("唱吧音频下载不完整。")
            if not self._probe_has_audio(partial):
                raise RuntimeError("唱吧下载结果没有通过音频校验。")
            if target.exists():
                raise RuntimeError("目标文件已被占用，未覆盖原文件。")
            os.replace(partial, target)
            partial = None
            if on_progress:
                on_progress(100.0)
            return ChangbaDownload(path=target, title=media.title, author=media.author)
        except Exception as exc:
            if cancel_event and cancel_event.is_set():
                raise RuntimeError("唱吧音频下载已取消。") from exc
            safe_reason = _safe_failure(exc, (media.media_url, media.source_url))
            raise RuntimeError(f"唱吧音频下载失败：{safe_reason}") from exc
        finally:
            media.clear_sensitive()
            if partial is not None:
                try:
                    partial.unlink(missing_ok=True)
                except OSError:
                    pass

    @staticmethod
    def _target_path(directory: Path, title: str, author: str) -> Path:
        pieces = [
            "唱吧",
            sanitize_filename(str(title or "").strip(), "作品"),
            sanitize_filename(str(author or "").strip(), "作者"),
        ]
        base = "_".join(value for value in pieces if value)
        candidate = directory / f"{base}.mp3"
        index = 1
        while candidate.exists():
            candidate = directory / f"{base}_{index:03d}.mp3"
            index += 1
        return candidate

    @staticmethod
    def _content_length(response: Any) -> int:
        try:
            return int(getattr(response, "headers", {}).get("Content-Length") or 0)
        except (TypeError, ValueError):
            return 0

    @staticmethod
    def _raise_if_cancelled(cancel_event: threading.Event | None) -> None:
        if cancel_event and cancel_event.is_set():
            raise RuntimeError("唱吧音频下载已取消。")

    @staticmethod
    def _ffprobe_has_audio(path: Path) -> bool:
        try:
            completed = subprocess.run(
                [
                    str(FFPROBE_PATH),
                    "-v",
                    "error",
                    "-show_entries",
                    "stream=codec_type",
                    "-of",
                    "json",
                    str(path),
                ],
                capture_output=True,
                text=True,
                timeout=20,
                check=False,
                creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
            )
            if completed.returncode != 0:
                return False
            payload = json.loads(completed.stdout or "{}")
            streams = payload.get("streams")
            return isinstance(streams, list) and any(
                isinstance(item, Mapping) and item.get("codec_type") == "audio"
                for item in streams
            )
        except (OSError, ValueError, TypeError, subprocess.TimeoutExpired):
            return False


__all__ = [
    "ChangbaCapture",
    "ChangbaDownload",
    "ChangbaDownloader",
    "ChangbaMedia",
    "is_changba_url",
]
