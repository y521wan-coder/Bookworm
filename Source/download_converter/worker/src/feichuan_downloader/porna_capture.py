"""Public 91porna list resolution and temporary Chromium HLS capture.

The site exposes only a ``blob:`` player URL to generic downloaders.  This
module resolves public list entries, then observes the page's own HLS request
inside an isolated temporary Chromium profile.  Media URLs and short-lived
request headers stay in memory and are never logged or serialized.
"""

from __future__ import annotations

import os
import re
import subprocess
import time
from dataclasses import dataclass
from html.parser import HTMLParser
from pathlib import Path
from typing import Any, Callable, Mapping
from urllib.parse import parse_qs, urljoin, urlsplit

import requests

from .chromium_session import ChromiumSession
from .config import FFMPEG_PATH, FFPROBE_PATH, sanitize_filename


LineCallback = Callable[[str], None]
ProgressCallback = Callable[[float | None], None]
PlaylistProgressCallback = Callable[[int, int, str], None]

_HOSTS = {"91porna.com", "www.91porna.com"}
_DETAIL_PATHS = {"/comic/index/detail", "/comic/index/avdetail"}
_LIST_PATHS = {"/comic/index/search"}
_USER_AGENT = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/150.0 Safari/537.36"
)
_SAFE_REQUEST_HEADERS = {
    "accept": "Accept",
    "origin": "Origin",
    "referer": "Referer",
    "user-agent": "User-Agent",
    "x-cdn-auth": "x-cdn-auth",
}


def is_porna_url(url: str) -> bool:
    try:
        parts = urlsplit(str(url or "").strip())
    except Exception:
        return False
    return parts.scheme in {"http", "https"} and (parts.hostname or "").lower() in _HOSTS


def _is_detail_url(url: str) -> bool:
    if not is_porna_url(url):
        return False
    parts = urlsplit(url)
    values = parse_qs(parts.query).get("video_key", ())
    return parts.path.lower().rstrip("/") in _DETAIL_PATHS and bool(values and values[0])


def _is_list_url(url: str) -> bool:
    return is_porna_url(url) and urlsplit(url).path.lower().rstrip("/") in _LIST_PATHS


@dataclass(frozen=True, slots=True)
class PornaEntry:
    url: str
    title: str
    position: int


@dataclass(frozen=True, slots=True)
class PornaInspection:
    title: str
    entries: tuple[PornaEntry, ...]


@dataclass(frozen=True, slots=True)
class PornaDownloadResult:
    path: Path
    paths: tuple[Path, ...]
    partial_success: bool = False
    warnings: tuple[str, ...] = ()


class SensitiveHlsCapture:
    """One short-lived HLS request which must never be serialized or printed."""

    __slots__ = ("title", "_url", "_headers", "_cleared")

    def __init__(self, url: str, headers: Mapping[str, str], title: str = "") -> None:
        if not _is_http_hls(url):
            raise ValueError("HLS 地址无效。")
        self.title = str(title or "").strip()
        self._url = str(url)
        self._headers = {str(key): str(value) for key, value in headers.items()}
        self._cleared = False

    @property
    def url(self) -> str:
        return self._url

    @property
    def headers(self) -> dict[str, str]:
        return dict(self._headers)

    def clear_sensitive(self) -> None:
        self._url = ""
        self._headers.clear()
        self._cleared = True

    def __repr__(self) -> str:
        return f"SensitiveHlsCapture(title={self.title!r}, sensitive=<in-memory-redacted>)"

    __str__ = __repr__

    def __getstate__(self) -> object:
        raise TypeError("HLS 捕获包含临时敏感字段，禁止序列化。")

    def __reduce_ex__(self, _protocol: int) -> object:
        raise TypeError("HLS 捕获包含临时敏感字段，禁止序列化。")


class _ListParser(HTMLParser):
    def __init__(self, page_url: str) -> None:
        super().__init__(convert_charrefs=True)
        self.page_url = page_url
        self.page_title = ""
        self._in_title = False
        self._title_parts: list[str] = []
        self._active_position: int | None = None
        self._entries: dict[int, PornaEntry] = {}

    @property
    def entries(self) -> tuple[PornaEntry, ...]:
        return tuple(self._entries[key] for key in sorted(self._entries))

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        values = {str(key).lower(): str(value or "") for key, value in attrs}
        if tag.lower() == "title":
            self._in_title = True
            return
        if tag.lower() == "a":
            self._active_position = None
            if values.get("data-click_item_type_key") != "video":
                return
            try:
                position = int(values.get("data-click_position", ""))
            except ValueError:
                return
            entry_url = urljoin(self.page_url, values.get("href", ""))
            if position <= 0 or not _is_detail_url(entry_url):
                return
            self._entries[position] = PornaEntry(entry_url, "", position)
            self._active_position = position
            return
        if tag.lower() == "img" and self._active_position in self._entries:
            title = values.get("alt", "").strip()
            if title:
                current = self._entries[self._active_position]
                self._entries[self._active_position] = PornaEntry(
                    current.url,
                    title,
                    current.position,
                )

    def handle_endtag(self, tag: str) -> None:
        if tag.lower() == "title":
            self._in_title = False
            self.page_title = "".join(self._title_parts).strip()
        elif tag.lower() == "a":
            self._active_position = None

    def handle_data(self, data: str) -> None:
        if self._in_title:
            self._title_parts.append(data)


def parse_public_list(page_url: str, html: str) -> PornaInspection:
    if not _is_list_url(page_url):
        raise RuntimeError("当前 91porna 地址不是受支持的公开视频搜索列表。")
    parser = _ListParser(page_url)
    parser.feed(str(html or ""))
    entries = parser.entries
    if not entries:
        raise RuntimeError("搜索列表没有返回可下载的视频条目。")
    title = re.sub(r"\s*[-|].*$", "", parser.page_title).strip() or "91porna 搜索列表"
    return PornaInspection(title=title, entries=entries)


def _is_http_hls(url: str) -> bool:
    try:
        parts = urlsplit(str(url or ""))
    except Exception:
        return False
    return parts.scheme in {"http", "https"} and bool(parts.hostname) and parts.path.lower().endswith(".m3u8")


class PornaDownloader:
    def __init__(
        self,
        *,
        session_factory: Callable[[], Any] | None = None,
        http_get: Callable[..., Any] | None = None,
        hls_downloader: Callable[[str, Path, Mapping[str, str], Any], None] | None = None,
        media_validator: Callable[[Path], None] | None = None,
        capture_timeout: float = 45.0,
    ) -> None:
        self._session_factory = session_factory or (
            lambda: ChromiumSession(headless=True, incognito=True)
        )
        self._http_get = http_get or requests.get
        self._hls_downloader = hls_downloader or self._download_hls
        self._media_validator = media_validator or self._validate_media
        self.capture_timeout = max(5.0, float(capture_timeout))

    def inspect(self, url: str, *, cancel_event: Any = None) -> PornaInspection:
        if cancel_event and cancel_event.is_set():
            raise RuntimeError("检测已取消。")
        if _is_detail_url(url):
            return PornaInspection("91porna 单视频", (PornaEntry(url, "", 1),))
        if not _is_list_url(url):
            raise RuntimeError("当前 91porna 页面类型暂不支持下载。")
        response = self._http_get(
            url,
            headers={"User-Agent": _USER_AGENT, "Accept": "text/html,*/*"},
            timeout=(10, 30),
        )
        response.raise_for_status()
        text = str(getattr(response, "text", "") or "")
        if len(text) > 8 * 1024 * 1024:
            raise RuntimeError("搜索列表响应过大，已停止解析。")
        return parse_public_list(url, text)

    def download(
        self,
        url: str,
        *,
        download_dir: Path,
        playlist_mode: str,
        cancel_event: Any = None,
        on_line: LineCallback | None = None,
        on_progress: ProgressCallback | None = None,
        on_playlist_progress: PlaylistProgressCallback | None = None,
    ) -> PornaDownloadResult:
        mode = str(playlist_mode or "").strip().lower()
        if mode not in {"single", "all"}:
            raise RuntimeError("下载范围必须是 single 或 all。")
        inspection = self.inspect(url, cancel_event=cancel_event)
        entries = inspection.entries[:1] if mode == "single" else inspection.entries
        if not entries:
            raise RuntimeError("没有找到可下载的视频条目。")
        download_dir = Path(download_dir)
        download_dir.mkdir(parents=True, exist_ok=True)
        results: list[Path] = []
        warnings: list[str] = []
        total = len(entries)
        for index, entry in enumerate(entries, start=1):
            if cancel_event and cancel_event.is_set():
                raise RuntimeError("下载已取消。")
            if on_playlist_progress and mode == "all":
                on_playlist_progress(index, total, entry.title)
            if on_line:
                on_line(
                    f"正在下载列表第 {index}/{total} 个视频。"
                    if mode == "all"
                    else "正在下载第一个视频。"
                )
            capture: SensitiveHlsCapture | None = None
            partial: Path | None = None
            try:
                capture = self._capture_hls(entry.url, cancel_event=cancel_event, on_line=on_line)
                title = sanitize_filename(capture.title or entry.title, f"91porna_{index}")
                target = self._next_available(download_dir / f"{title}.mp4")
                partial = target.with_name(target.name + ".part")
                self._hls_downloader(capture.url, partial, capture.headers, cancel_event)
                self._media_validator(partial)
                os.replace(partial, target)
                results.append(target)
                if on_progress:
                    on_progress(index * 100.0 / total)
            except Exception as exc:
                if partial is not None:
                    self._safe_unlink(partial)
                if cancel_event and cancel_event.is_set():
                    raise RuntimeError("下载已取消。") from exc
                if mode == "single" or not results:
                    raise
                warnings.append(f"列表第 {index} 个视频下载失败。")
            finally:
                if capture is not None:
                    capture.clear_sensitive()
        if not results:
            raise RuntimeError("下载结束，但没有生成有效媒体文件。")
        return PornaDownloadResult(
            path=results[-1],
            paths=tuple(results),
            partial_success=bool(warnings),
            warnings=tuple(warnings),
        )

    def _capture_hls(
        self,
        url: str,
        *,
        cancel_event: Any = None,
        on_line: LineCallback | None = None,
    ) -> SensitiveHlsCapture:
        if not _is_detail_url(url):
            raise RuntimeError("作品地址无效。")
        session = self._session_factory()
        try:
            if on_line:
                on_line("正在通过临时浏览器解析首个视频媒体流……")
            session.start(cancel_event=cancel_event)
            client = session.open_page("about:blank")
            client.command("Network.enable", timeout=5)
            client.command("Page.enable", timeout=5)
            client.command("Runtime.enable", timeout=5)
            client.command("Page.navigate", {"url": url}, timeout=10)
            deadline = time.monotonic() + self.capture_timeout
            requests_by_id: dict[str, dict[str, Any]] = {}
            successful: set[str] = set()
            fallback: tuple[str, dict[str, str]] | None = None
            selected: tuple[str, dict[str, str]] | None = None
            while time.monotonic() < deadline:
                if cancel_event and cancel_event.is_set():
                    raise RuntimeError("下载已取消。")
                event = client.next_event(timeout=1.0) or {}
                method = str(event.get("method") or "")
                params = event.get("params") or {}
                if not isinstance(params, Mapping):
                    continue
                request_id = str(params.get("requestId") or "")
                if method == "Network.requestWillBeSent":
                    request = params.get("request") or {}
                    if not isinstance(request, Mapping):
                        continue
                    media_url = str(request.get("url") or "")
                    if not _is_http_hls(media_url):
                        continue
                    headers = self._safe_headers(request.get("headers"), url)
                    requests_by_id[request_id] = {"url": media_url, "headers": headers}
                elif method == "Network.requestWillBeSentExtraInfo" and request_id in requests_by_id:
                    extra = self._safe_headers(params.get("headers"), url)
                    requests_by_id[request_id]["headers"].update(extra)
                elif method == "Network.responseReceived":
                    response = params.get("response") or {}
                    if not isinstance(response, Mapping):
                        continue
                    media_url = str(response.get("url") or "")
                    try:
                        status = int(float(response.get("status") or 0))
                    except (TypeError, ValueError):
                        status = 0
                    if _is_http_hls(media_url) and 200 <= status < 400:
                        successful.add(request_id)
                for candidate_id in tuple(successful):
                    candidate = requests_by_id.get(candidate_id)
                    if not candidate:
                        continue
                    candidate_value = (str(candidate["url"]), dict(candidate["headers"]))
                    fallback = candidate_value
                    if "x-cdn-auth" in {key.lower() for key in candidate_value[1]}:
                        selected = candidate_value
                        break
                if selected:
                    break
            selected = selected or fallback
            if selected is None:
                raise RuntimeError("临时浏览器没有捕获到可下载的 HLS 媒体流。")
            title = ""
            try:
                value = client.command(
                    "Runtime.evaluate",
                    {
                        "expression": (
                            "document.querySelector('meta[property=\"og:title\"]')?.content || "
                            "document.title || ''"
                        ),
                        "returnByValue": True,
                    },
                    timeout=3,
                ).get("result", {}).get("value")
                if isinstance(value, str):
                    title = re.sub(r"\s+(?:A片\s*)?[-|].*$", "", value).strip()
            except Exception:
                pass
            return SensitiveHlsCapture(selected[0], selected[1], title)
        finally:
            session.close()

    @staticmethod
    def _safe_headers(value: object, referer: str) -> dict[str, str]:
        source = value if isinstance(value, Mapping) else {}
        result: dict[str, str] = {}
        for key, raw in source.items():
            normalized = str(key or "").strip().lower()
            if normalized in _SAFE_REQUEST_HEADERS and str(raw or "").strip():
                result[_SAFE_REQUEST_HEADERS[normalized]] = str(raw).strip()
        result.setdefault("User-Agent", _USER_AGENT)
        result.setdefault("Referer", referer)
        result.setdefault("Accept", "*/*")
        return result

    @staticmethod
    def _download_hls(
        url: str,
        partial: Path,
        headers: Mapping[str, str],
        cancel_event: Any = None,
    ) -> None:
        if not FFMPEG_PATH.exists():
            raise RuntimeError("发现 HLS 媒体流，但 tools 中没有 ffmpeg.exe。")
        header_text = "".join(f"{key}: {value}\r\n" for key, value in headers.items())
        process = subprocess.Popen(
            [
                str(FFMPEG_PATH),
                "-y",
                "-loglevel",
                "error",
                "-headers",
                header_text,
                "-i",
                url,
                "-c",
                "copy",
                "-f",
                "mp4",
                str(partial),
            ],
            stdin=subprocess.DEVNULL,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        )
        try:
            while process.poll() is None:
                if cancel_event and cancel_event.is_set():
                    process.terminate()
                    try:
                        process.wait(timeout=3)
                    except subprocess.TimeoutExpired:
                        process.kill()
                    raise RuntimeError("下载已取消。")
                try:
                    process.wait(timeout=0.25)
                except subprocess.TimeoutExpired:
                    continue
            if process.returncode:
                raise RuntimeError("FFmpeg 下载 HLS 媒体流失败。")
        finally:
            if process.poll() is None:
                process.kill()

    @staticmethod
    def _validate_media(path: Path) -> None:
        if not path.exists() or path.stat().st_size <= 0:
            raise RuntimeError("下载结果为空。")
        if not FFPROBE_PATH.exists():
            with path.open("rb") as source:
                if b"ftyp" not in source.read(1024):
                    raise RuntimeError("下载结果不是可识别的视频文件。")
            return
        completed = subprocess.run(
            [
                str(FFPROBE_PATH),
                "-v",
                "error",
                "-select_streams",
                "v:0",
                "-show_entries",
                "stream=codec_type",
                "-of",
                "csv=p=0",
                str(path),
            ],
            capture_output=True,
            timeout=45,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        )
        if completed.returncode or b"video" not in (completed.stdout or b"").lower():
            raise RuntimeError("下载结果没有有效视频轨。")

    @staticmethod
    def _next_available(path: Path) -> Path:
        if not path.exists() and not path.with_name(path.name + ".part").exists():
            return path
        for index in range(1, 10_000):
            candidate = path.with_name(f"{path.stem} ({index}){path.suffix}")
            if not candidate.exists() and not candidate.with_name(candidate.name + ".part").exists():
                return candidate
        raise RuntimeError("同名下载文件过多，无法安全生成新文件名。")

    @staticmethod
    def _safe_unlink(path: Path) -> None:
        try:
            path.unlink(missing_ok=True)
        except OSError:
            pass
