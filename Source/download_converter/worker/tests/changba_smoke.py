"""Offline contract checks for Changba shared-work audio support."""

from __future__ import annotations

import json
import sys
import tempfile
from pathlib import Path
from types import SimpleNamespace


ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

from feichuan_downloader.changba_capture import (  # noqa: E402
    ChangbaCapture,
    ChangbaDownloader,
    ChangbaMedia,
    _validated_audio_url,
    is_changba_url,
)
from feichuan_downloader.coordinator import DownloadCoordinator  # noqa: E402
from feichuan_downloader.downloader import DirectLinkResult  # noqa: E402
from feichuan_downloader.models import SourceKind  # noqa: E402
from feichuan_downloader.worker import WorkerService  # noqa: E402


PAGE_URL = "https://changba.com/s/ExampleShareToken?code=redacted"
AUDIO_URL = "https://media.example.changba.com/work.mp3?sign=secret"


class FakeClient:
    def __init__(self) -> None:
        self.events = [
            {
                "method": "Network.requestWillBeSent",
                "params": {
                    "requestId": "request-1",
                    "request": {
                        "url": "https://changba.com/redirect_song_main.php?code=redacted"
                    },
                },
            }
        ]
        self.closed = False

    def command(self, method: str, _params: object = None, **_kwargs: object):
        if method == "Network.getResponseBody":
            return {
                "body": json.dumps(
                    {
                        "code": 0,
                        "data_type": "pc",
                        "data": {
                            "userwork": {
                                "title": "Offline title",
                                "song": {"name": ""},
                                "user": {"nickname": "Offline artist"},
                            }
                        },
                    }
                )
            }
        if method == "Runtime.evaluate":
            return {
                "result": {
                    "value": json.dumps(
                        {
                            "title": "Offline title - Offline artist",
                            "audio": [AUDIO_URL],
                        }
                    )
                }
            }
        return {}

    def next_event(self, timeout: float | None = None):
        _ = timeout
        return self.events.pop(0) if self.events else None

    def close(self) -> None:
        self.closed = True


class FakeSession:
    def __init__(self) -> None:
        self.client = FakeClient()
        self.closed = False

    def start(self):
        return self

    def open_page(self, _url: str) -> FakeClient:
        return self.client

    def close(self) -> None:
        self.closed = True


class FakeCapture:
    def __init__(self, *, fail_resolve: bool = False) -> None:
        self.fail_resolve = fail_resolve
        self.media: ChangbaMedia | None = None

    def resolve(self, url: str, **_kwargs: object) -> ChangbaMedia:
        if self.fail_resolve:
            raise RuntimeError("offline resolve failure")
        self.media = ChangbaMedia(
            title="Offline title",
            author="Offline artist",
            source_url=url,
            _media_url=AUDIO_URL,
        )
        return self.media


class FakeResponse:
    def __init__(
        self,
        *,
        fail_after_first_chunk: bool = False,
        status_code: int = 200,
        content_range: str = "",
        chunks: tuple[bytes, ...] = (b"a" * 32, b"b" * 32),
    ) -> None:
        self.headers = {
            "Content-Type": "audio/mpeg",
            "Content-Length": str(sum(len(chunk) for chunk in chunks)),
        }
        if content_range:
            self.headers["Content-Range"] = content_range
        self.status_code = status_code
        self.fail_after_first_chunk = fail_after_first_chunk
        self.chunks = chunks

    def __enter__(self):
        return self

    def __exit__(self, *_args: object) -> None:
        return None

    def raise_for_status(self) -> None:
        return None

    def iter_content(self, chunk_size: int):
        _ = chunk_size
        for index, chunk in enumerate(self.chunks):
            yield chunk
            if index == 0 and self.fail_after_first_chunk:
                raise RuntimeError(f"stream failed for {AUDIO_URL}")


def check_url_routing() -> None:
    assert is_changba_url(PAGE_URL)
    assert is_changba_url("https://www.changba.com/s/123456")
    assert is_changba_url("https://m.changba.com/s/ExampleShareToken/")
    assert not is_changba_url("https://changba.com.evil.test/s/ExampleShareToken")
    assert not is_changba_url("https://changba.com/songnotfound.html")
    source, url = DownloadCoordinator.classify("share text " + PAGE_URL)
    assert source is SourceKind.SINGLE_LINK
    assert url == PAGE_URL


def check_browser_capture_and_redaction() -> None:
    session = FakeSession()
    media = ChangbaCapture(session_factory=lambda: session).resolve(PAGE_URL)
    try:
        assert media.title == "Offline title"
        assert media.author == "Offline artist"
        assert media.media_url == AUDIO_URL
        assert AUDIO_URL not in repr(media)
        assert AUDIO_URL not in str(media)
        assert session.closed and session.client.closed
        try:
            media.__getstate__()
        except TypeError:
            pass
        else:
            raise AssertionError("Changba media allowed serialization")
    finally:
        media.clear_sensitive()


def check_changba_audio_url_allowlist() -> None:
    for value in (
        "file:///private/work.mp3",
        "https://example.test/work.mp3",
        "https://changba.com.evil.test/work.mp3",
        "https://media.example.changba.com/",
    ):
        try:
            _validated_audio_url(value)
        except RuntimeError:
            pass
        else:
            raise AssertionError(f"unsafe Changba audio URL was accepted: {value}")


def check_download_is_atomic_and_never_overwrites() -> None:
    with tempfile.TemporaryDirectory() as temporary:
        root = Path(temporary)
        captures: list[FakeCapture] = []

        def capture_factory() -> FakeCapture:
            capture = FakeCapture()
            captures.append(capture)
            return capture

        downloader = ChangbaDownloader(
            capture_factory=capture_factory,
            http_get=lambda *_args, **_kwargs: FakeResponse(),
            probe_has_audio=lambda _path: True,
        )
        first = downloader.download(PAGE_URL, download_dir=root)
        second = downloader.download(PAGE_URL, download_dir=root)
        assert first.path.exists() and second.path.exists()
        assert first.path != second.path
        assert first.path.suffix == ".mp3" and second.path.suffix == ".mp3"
        assert "唱吧_Offline title_Offline artist" in first.path.name
        assert not list(root.glob("*.part"))
        assert captures[0].media is not None and captures[0].media.cleared
        assert captures[1].media is not None and captures[1].media.cleared


def check_failure_cleans_partial_file_and_redacts_url() -> None:
    with tempfile.TemporaryDirectory() as temporary:
        root = Path(temporary)
        downloader = ChangbaDownloader(
            capture_factory=lambda: FakeCapture(),
            http_get=lambda *_args, **_kwargs: FakeResponse(
                fail_after_first_chunk=True
            ),
            probe_has_audio=lambda _path: True,
        )
        try:
            downloader.download(PAGE_URL, download_dir=root)
        except RuntimeError as exc:
            assert AUDIO_URL not in str(exc)
        else:
            raise AssertionError("stream failure did not fail the Changba download")
        assert not list(root.glob("*.part"))
        assert not list(root.glob("*.mp3"))


def check_interrupted_partial_is_resumed_with_range() -> None:
    with tempfile.TemporaryDirectory() as temporary:
        root = Path(temporary)
        partial = root / "唱吧_Offline title_Offline artist.mp3.part"
        partial.write_bytes(b"a" * 32)
        requests_seen: list[dict[str, str]] = []

        def http_get(*_args: object, **kwargs: object) -> FakeResponse:
            requests_seen.append(dict(kwargs.get("headers", {})))
            return FakeResponse(
                status_code=206,
                content_range="bytes 32-63/64",
                chunks=(b"b" * 32,),
            )

        downloader = ChangbaDownloader(
            capture_factory=lambda: FakeCapture(),
            http_get=http_get,
            probe_has_audio=lambda _path: True,
        )
        result = downloader.download(PAGE_URL, download_dir=root)
        assert result.path.read_bytes() == b"a" * 32 + b"b" * 32
        assert requests_seen[0]["Range"] == "bytes=32-"
        assert not partial.exists()


def check_coordinator_forces_changba_audio_direct_link() -> None:
    class FakeDownloader:
        def __init__(self) -> None:
            self.require_audio_only: list[bool] = []

        def resolve_direct_link(self, _url: str, **kwargs: object) -> DirectLinkResult:
            self.require_audio_only.append(bool(kwargs.get("require_audio_only")))
            return DirectLinkResult(AUDIO_URL, "audio")

        def cancel(self) -> None:
            return None

    downloader = FakeDownloader()
    coordinator = DownloadCoordinator(downloader_factory=lambda: downloader)
    result = coordinator.resolve_direct_link(PAGE_URL)
    try:
        assert result.media_kind == "audio"
        assert downloader.require_audio_only == [True]
    finally:
        result.clear_sensitive()


def check_worker_capability() -> None:
    hello = WorkerService._hello({})
    assert "changba.single.audio" in hello["capabilities"]


def main() -> None:
    check_url_routing()
    check_browser_capture_and_redaction()
    check_changba_audio_url_allowlist()
    check_download_is_atomic_and_never_overwrites()
    check_failure_cleans_partial_file_and_redacts_url()
    check_interrupted_partial_is_resumed_with_range()
    check_coordinator_forces_changba_audio_direct_link()
    check_worker_capability()
    print("changba smoke passed")


if __name__ == "__main__":
    main()
