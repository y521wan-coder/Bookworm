"""Offline contracts for public 91porna list and in-memory HLS capture."""

from __future__ import annotations

import sys
import tempfile
from pathlib import Path


ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

from feichuan_downloader.porna_capture import (  # noqa: E402
    PornaDownloader,
    SensitiveHlsCapture,
    is_porna_url,
    parse_public_list,
)


LIST_URL = "https://91porna.com/comic/index/search?keyword=offline"
FIRST_URL = "https://91porna.com/comic/index/detail?video_key=101"
SECOND_URL = "https://91porna.com/comic/index/avdetail?video_key=abc"
HLS_URL = "https://media.example.test/path/playlist.m3u8?token=HLS_SECRET"


LIST_HTML = """
<html><head><title>离线搜索 - 91porna</title></head><body>
<a data-click_item_type_key="video" data-click_position="2"
   href="/comic/index/avdetail?video_key=abc"><img alt="第二个视频"></a>
<a data-click_item_type_key="video" data-click_position="1"
   href="/comic/index/detail?video_key=101"><img alt="第一个视频"></a>
<a data-click_item_type_key="article" data-click_position="3"
   href="/comic/index/detail?video_key=ignore"><img alt="忽略图文"></a>
</body></html>
"""


class FakeResponse:
    text = LIST_HTML

    def raise_for_status(self) -> None:
        return None


class FakeClient:
    def __init__(self) -> None:
        self.events = [
            {
                "method": "Network.requestWillBeSent",
                "params": {
                    "requestId": "hls-1",
                    "request": {
                        "url": HLS_URL,
                        "headers": {
                            "User-Agent": "offline-browser",
                            "Referer": FIRST_URL,
                            "Cookie": "MUST_NOT_BE_CAPTURED",
                            "Authorization": "MUST_NOT_BE_CAPTURED",
                            "x-cdn-auth": "TEMPORARY_HEADER_SECRET",
                        },
                    },
                },
            },
            {
                "method": "Network.responseReceived",
                "params": {
                    "requestId": "hls-1",
                    "response": {"url": HLS_URL, "status": 200, "mimeType": "text/plain"},
                },
            },
        ]

    def command(self, method: str, _params: object = None, **_kwargs: object):
        if method == "Runtime.evaluate":
            return {"result": {"value": "离线首个视频 A片 - 91视频"}}
        return {}

    def next_event(self, timeout: float | None = None):
        del timeout
        return self.events.pop(0) if self.events else None


class FakeSession:
    def __init__(self) -> None:
        self.client = FakeClient()
        self.closed = False

    def start(self, cancel_event=None):
        del cancel_event
        return self

    def open_page(self, _url: str) -> FakeClient:
        return self.client

    def close(self) -> None:
        self.closed = True


def check_url_allowlist_and_list_order() -> None:
    assert is_porna_url(LIST_URL)
    assert is_porna_url(FIRST_URL)
    assert not is_porna_url("https://91porna.com.evil.test/comic/index/detail?video_key=101")
    result = parse_public_list(LIST_URL, LIST_HTML)
    assert result.title == "离线搜索"
    assert [entry.url for entry in result.entries] == [FIRST_URL, SECOND_URL]
    assert [entry.title for entry in result.entries] == ["第一个视频", "第二个视频"]


def check_sensitive_capture_and_atomic_first_download() -> None:
    sessions: list[FakeSession] = []
    captured_headers: list[dict[str, str]] = []

    def session_factory() -> FakeSession:
        value = FakeSession()
        sessions.append(value)
        return value

    def fake_hls(_url: str, partial: Path, headers, _cancel_event) -> None:
        captured_headers.append(dict(headers))
        partial.write_bytes(b"offline mp4 media")

    downloader = PornaDownloader(
        session_factory=session_factory,
        http_get=lambda *_args, **_kwargs: FakeResponse(),
        hls_downloader=fake_hls,
        media_validator=lambda path: path.stat().st_size > 0,
        capture_timeout=5,
    )
    with tempfile.TemporaryDirectory(prefix="feichuan-porna-offline-") as temporary:
        root = Path(temporary)
        result = downloader.download(
            LIST_URL,
            download_dir=root,
            playlist_mode="single",
        )
        assert len(result.paths) == 1
        assert result.path.exists() and result.path.suffix == ".mp4"
        assert "离线首个视频" in result.path.name
        assert not list(root.glob("*.part"))
        assert sessions and all(session.closed for session in sessions)
    assert captured_headers
    lowered = {key.lower() for key in captured_headers[0]}
    assert "x-cdn-auth" in lowered
    assert "cookie" not in lowered and "authorization" not in lowered
    public = repr(SensitiveHlsCapture(HLS_URL, captured_headers[0], "offline"))
    assert "HLS_SECRET" not in public
    assert "TEMPORARY_HEADER_SECRET" not in public


def check_failure_cleans_owned_partial() -> None:
    downloader = PornaDownloader(
        session_factory=FakeSession,
        http_get=lambda *_args, **_kwargs: FakeResponse(),
        hls_downloader=lambda _url, partial, _headers, _cancel: (
            partial.write_bytes(b"partial"),
            (_ for _ in ()).throw(RuntimeError("offline failure")),
        ),
        media_validator=lambda _path: None,
        capture_timeout=5,
    )
    with tempfile.TemporaryDirectory(prefix="feichuan-porna-failure-") as temporary:
        root = Path(temporary)
        try:
            downloader.download(LIST_URL, download_dir=root, playlist_mode="single")
        except RuntimeError:
            pass
        else:
            raise AssertionError("failed HLS unexpectedly reported success")
        assert not list(root.glob("*.part"))
        assert not list(root.glob("*.mp4"))


def main() -> None:
    check_url_allowlist_and_list_order()
    check_sensitive_capture_and_atomic_first_download()
    check_failure_cleans_owned_partial()
    print("porna capture smoke passed")


if __name__ == "__main__":
    main()
