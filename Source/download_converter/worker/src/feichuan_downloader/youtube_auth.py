"""YouTube age/login handling through an app-owned Chromium profile."""

from __future__ import annotations

import http.cookiejar
import threading
import time
from collections.abc import Callable, Iterable
from urllib.parse import quote, urlsplit

from .chromium_session import (
    ChromiumSession,
    clear_youtube_chromium_profile,
)


LineCallback = Callable[[str], None]

_AUTH_COOKIE_NAMES = frozenset(
    {
        "SAPISID",
        "APISID",
        "__Secure-1PSID",
        "__Secure-3PSID",
    }
)
_LOGIN_REQUIRED_MARKERS = (
    "sign in to confirm your age",
    "sign in to confirm you",
    "this video may be inappropriate for some users",
)


def is_youtube_url(url: str) -> bool:
    try:
        host = (urlsplit(str(url or "").strip()).hostname or "").lower()
    except Exception:
        return False
    return (
        host == "youtu.be"
        or host == "youtube.com"
        or host.endswith(".youtube.com")
        or host == "youtube-nocookie.com"
        or host.endswith(".youtube-nocookie.com")
    )


def youtube_login_required(lines: Iterable[str]) -> bool:
    """Recognize the stable yt-dlp messages that require an authenticated session."""

    text = "\n".join(str(line or "") for line in lines).lower()
    return any(marker in text for marker in _LOGIN_REQUIRED_MARKERS)


def _has_auth_cookie(cookies: object) -> bool:
    if not isinstance(cookies, list):
        return False
    return any(
        isinstance(cookie, dict)
        and str(cookie.get("name") or "") in _AUTH_COOKIE_NAMES
        and str(cookie.get("value") or "")
        for cookie in cookies
    )


class YouTubeCookieSession:
    """Sensitive, in-memory cookie state for one authenticated YouTube download."""

    __slots__ = ("_cookies", "_cleared")

    def __init__(self, cookies: Iterable[object]) -> None:
        normalized: list[tuple[str, str, str, str, bool, bool, int | None]] = []
        for cookie in cookies:
            if not isinstance(cookie, dict):
                continue
            name = str(cookie.get("name") or "")
            value = str(cookie.get("value") or "")
            if not name:
                continue
            domain = str(cookie.get("domain") or ".youtube.com")
            path = str(cookie.get("path") or "/")
            raw_expires = cookie.get("expires")
            try:
                expires = (
                    int(float(raw_expires))
                    if raw_expires is not None and float(raw_expires) > 0
                    else None
                )
            except (TypeError, ValueError, OverflowError):
                expires = None
            normalized.append(
                (
                    name,
                    value,
                    domain,
                    path,
                    bool(cookie.get("secure")),
                    bool(cookie.get("httpOnly")),
                    expires,
                )
            )
        self._cookies = tuple(normalized)
        self._cleared = False

    @property
    def has_auth_cookie(self) -> bool:
        return any(name in _AUTH_COOKIE_NAMES for name, *_rest in self._cookies)

    @property
    def cookie_header(self) -> str:
        return "; ".join(
            f"{name}={value}"
            for name, value, *_rest in self._cookies
        )

    def apply_to(self, jar: http.cookiejar.CookieJar) -> None:
        if self._cleared:
            raise RuntimeError("YouTube 登录会话已经清理。")
        for name, value, domain, path, secure, http_only, expires in self._cookies:
            jar.set_cookie(
                http.cookiejar.Cookie(
                    0,
                    name,
                    value,
                    None,
                    False,
                    domain,
                    bool(domain),
                    domain.startswith("."),
                    path,
                    True,
                    secure,
                    expires,
                    False,
                    None,
                    None,
                    {"HttpOnly": http_only},
                    False,
                )
            )

    def clear_sensitive(self) -> None:
        self._cookies = ()
        self._cleared = True

    def __repr__(self) -> str:
        return (
            "YouTubeCookieSession("
            f"count={len(self._cookies)}, sensitive=<in-memory-redacted>)"
        )

    __str__ = __repr__

    def __getstate__(self) -> object:
        raise TypeError("YouTube 登录会话含敏感 Cookie，禁止序列化。")

    def __reduce_ex__(self, _protocol: int) -> object:
        raise TypeError("YouTube 登录会话含敏感 Cookie，禁止序列化。")


class YouTubeLoginSession:
    """Open one visible official login page and return only the current Cookie header."""

    def __init__(
        self,
        chromium_factory: Callable[[], ChromiumSession] | None = None,
        *,
        timeout: float = 900.0,
        poll_interval: float = 1.0,
    ) -> None:
        if timeout <= 0:
            raise ValueError("YouTube 登录等待时间必须大于零。")
        if poll_interval <= 0:
            raise ValueError("YouTube 登录轮询间隔必须大于零。")
        self._chromium_factory = chromium_factory or (
            lambda: ChromiumSession(
                headless=False,
                incognito=False,
                persistent_youtube_profile=True,
            )
        )
        self.timeout = float(timeout)
        self.poll_interval = float(poll_interval)

    @staticmethod
    def clear_saved_login_profile() -> bool:
        """Clear only the app-owned YouTube profile."""

        return clear_youtube_chromium_profile()

    def login(
        self,
        video_url: str,
        *,
        cancel_event: threading.Event | None = None,
        on_line: LineCallback | None = None,
    ) -> YouTubeCookieSession:
        url = str(video_url or "").strip()
        if not is_youtube_url(url):
            raise ValueError("YouTube 登录只接受 YouTube 视频链接。")
        if cancel_event and cancel_event.is_set():
            raise RuntimeError("YouTube 登录等待已取消。")

        chromium = self._chromium_factory()
        try:
            chromium.start(cancel_event)
            client = chromium.open_page("about:blank")
            client.command("Network.enable", timeout=10)
            client.command("Page.enable", timeout=10)
            login_url = (
                "https://accounts.google.com/ServiceLogin?service=youtube&continue="
                + quote(url, safe="")
            )
            navigation = client.command(
                "Page.navigate",
                {"url": login_url},
                timeout=15,
            )
            error_text = str(navigation.get("errorText") or "").strip()
            if error_text:
                raise RuntimeError(f"打开 YouTube 登录页失败：{error_text}")
            try:
                client.command("Page.bringToFront", timeout=5)
            except Exception:
                pass
            if on_line:
                on_line(
                    "该 YouTube 视频需要登录。请在软件专用浏览器窗口完成官方登录；"
                    "登录成功后会自动继续下载。"
                )

            deadline = time.monotonic() + self.timeout
            while time.monotonic() < deadline:
                if cancel_event and cancel_event.is_set():
                    raise RuntimeError("YouTube 登录等待已取消。")
                result = client.command(
                    "Network.getCookies",
                    {"urls": ["https://www.youtube.com"]},
                    timeout=10,
                )
                if _has_auth_cookie(result.get("cookies")):
                    cookie_session = YouTubeCookieSession(
                        result.get("cookies") or ()
                    )
                    header = cookie_session.cookie_header
                    if header and not any(character in header for character in ("\r", "\n", "\x00")):
                        if on_line:
                            on_line("YouTube 登录完成，正在使用本次内存会话重试下载。")
                        return cookie_session
                    cookie_session.clear_sensitive()
                time.sleep(self.poll_interval)
            raise RuntimeError(
                "等待 YouTube 官方登录超时。请重新开始任务并在专用浏览器中完成登录。"
            )
        finally:
            chromium.close()


__all__ = [
    "YouTubeCookieSession",
    "YouTubeLoginSession",
    "is_youtube_url",
    "youtube_login_required",
]
