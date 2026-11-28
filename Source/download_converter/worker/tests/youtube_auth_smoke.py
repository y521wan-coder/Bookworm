"""Offline checks for the app-owned YouTube login retry path."""

from __future__ import annotations

import io
import tempfile
from pathlib import Path

from feichuan_downloader import downloader as downloader_module
from feichuan_downloader.downloader import Downloader
from feichuan_downloader.youtube_auth import (
    YouTubeCookieSession,
    YouTubeLoginSession,
    is_youtube_url,
    youtube_login_required,
)


def check_url_and_error_detection() -> None:
    assert is_youtube_url("https://youtu.be/ZEblGBotuUw")
    assert is_youtube_url("https://www.youtube.com/watch?v=ZEblGBotuUw")
    assert not is_youtube_url("https://example.invalid/watch?v=ZEblGBotuUw")
    assert youtube_login_required(
        ["ERROR: Sign in to confirm your age. This video may be inappropriate."]
    )
    assert youtube_login_required(
        ["ERROR: Sign in to confirm you're not a bot."]
    )
    assert not youtube_login_required(["ERROR: HTTP Error 403: Forbidden"])


class _FakeClient:
    def __init__(self) -> None:
        self.commands: list[tuple[str, object]] = []

    def command(
        self,
        method: str,
        params: object = None,
        *,
        timeout: float = 10,
    ) -> dict[str, object]:
        self.commands.append((method, params))
        if method == "Network.getCookies":
            return {
                "cookies": [
                    {"name": "SAPISID", "value": "offline-auth-cookie"},
                ]
            }
        return {}


class _FakeChromium:
    def __init__(self) -> None:
        self.client = _FakeClient()
        self.started = False
        self.closed = False

    def start(self, _cancel_event: object = None) -> "_FakeChromium":
        self.started = True
        return self

    def open_page(self, _url: str) -> _FakeClient:
        return self.client

    def cookie_header(self, _client: object, _url: str) -> str:
        return "SAPISID=offline-auth-cookie; __Secure-3PSID=offline-secure-cookie"

    def close(self) -> None:
        self.closed = True


def check_login_session() -> None:
    chromium = _FakeChromium()
    messages: list[str] = []
    session = YouTubeLoginSession(
        lambda: chromium,
        timeout=1,
        poll_interval=0.01,
    )
    cookie_session = session.login(
        "https://youtu.be/ZEblGBotuUw",
        on_line=messages.append,
    )
    assert isinstance(cookie_session, YouTubeCookieSession)
    assert cookie_session.has_auth_cookie
    assert "SAPISID=offline-auth-cookie" in cookie_session.cookie_header
    assert chromium.started and chromium.closed
    navigate = next(
        params
        for method, params in chromium.client.commands
        if method == "Page.navigate"
    )
    assert isinstance(navigate, dict)
    assert str(navigate.get("url") or "").startswith(
        "https://accounts.google.com/ServiceLogin?"
    )
    assert "ZEblGBotuUw" not in " ".join(messages)
    assert "offline-auth-cookie" not in " ".join(messages)


class _FakeProcess:
    stdout: io.BytesIO
    returncode = 1

    def __init__(
        self,
        command: list[str],
        calls: list[list[str]],
    ) -> None:
        calls.append(list(command))
        payload = (
            "ERROR: [youtube] ZEblGBotuUw: Sign in to confirm your age. "
            "Use --cookies for authentication.\n"
        )
        self.stdout = io.BytesIO(payload.encode("utf-8"))

    def wait(self, timeout: float | None = None) -> int:
        del timeout
        return self.returncode


class _FakeLogin:
    def __init__(self) -> None:
        self.calls = 0

    def login(
        self,
        _url: str,
        *,
        cancel_event: object = None,
        on_line: object = None,
    ) -> YouTubeCookieSession:
        del cancel_event, on_line
        self.calls += 1
        return YouTubeCookieSession(
            [
                {
                    "name": "SAPISID",
                    "value": "offline-auth-cookie",
                    "domain": ".youtube.com",
                    "path": "/",
                    "secure": True,
                    "httpOnly": False,
                },
                {
                    "name": "__Secure-3PSID",
                    "value": "offline-secure-cookie",
                    "domain": ".youtube.com",
                    "path": "/",
                    "secure": True,
                    "httpOnly": True,
                },
            ]
        )


def check_downloader_retries_with_memory_cookie() -> None:
    calls: list[list[str]] = []
    login = _FakeLogin()
    lines: list[str] = []
    captured: dict[str, object] = {}
    original_popen = downloader_module.subprocess.Popen
    with tempfile.TemporaryDirectory(prefix="feichuan-youtube-auth-") as temporary:
        output_path = Path(temporary) / "video.webm"

        def fake_popen(command: list[str], **_kwargs: object) -> _FakeProcess:
            return _FakeProcess(command, calls=calls)

        def fake_memory_download(**kwargs: object):
            cookie_session = kwargs["cookie_session"]
            assert isinstance(cookie_session, YouTubeCookieSession)
            captured["cookie_session"] = cookie_session
            captured["header"] = cookie_session.cookie_header
            output_path.write_bytes(b"offline-media")
            return downloader_module.DownloadResult(path=output_path)

        downloader_module.subprocess.Popen = fake_popen
        try:
            result = Downloader(
                log_callback=lines.append,
                youtube_login_factory=lambda: login,
                youtube_memory_downloader=fake_memory_download,
            ).download(
                "https://youtu.be/ZEblGBotuUw",
                download_dir=temporary,
            )
        finally:
            downloader_module.subprocess.Popen = original_popen

    assert result.path == output_path
    assert login.calls == 1
    assert len(calls) == 1
    assert "--continue" in calls[0]
    assert "--part" in calls[0]
    assert "--no-force-overwrites" in calls[0]
    assert not any("--add-headers" in item for item in calls[0])
    assert "offline-auth-cookie" in str(captured.get("header"))
    captured_session = captured.get("cookie_session")
    assert isinstance(captured_session, YouTubeCookieSession)
    assert not captured_session.has_auth_cookie
    assert "offline-auth-cookie" not in "\n".join(lines)
    assert "offline-secure-cookie" not in "\n".join(lines)


def check_matching_partial_detection() -> None:
    with tempfile.TemporaryDirectory(prefix="feichuan-youtube-partial-") as temporary:
        directory = Path(temporary)
        (directory / "YouTube_offline_title.webm.part").write_bytes(b"partial")
        assert Downloader._has_matching_partial(directory, "YouTube_offline_%(title)s.%(ext)s")
        assert not Downloader._has_matching_partial(directory, "Other_%(title)s.%(ext)s")


def main() -> None:
    check_url_and_error_detection()
    check_login_session()
    check_downloader_retries_with_memory_cookie()
    check_matching_partial_detection()
    print("youtube auth smoke passed")


if __name__ == "__main__":
    main()
