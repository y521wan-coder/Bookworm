import hashlib
from types import SimpleNamespace

import pytest

from bookworm import app, update_client


class Response:
    def __init__(self, payload=None, content=b"", url="https://example.org/飞船阅读-Setup-2026.2.8.exe"):
        self.payload, self.content, self.url = payload, content, url

    def raise_for_status(self):
        pass

    def json(self):
        return self.payload

    def iter_content(self, chunk_size):
        yield self.content

    def __enter__(self):
        return self

    def __exit__(self, *_args):
        pass


class Session:
    def __init__(self, response):
        self.response = response
        self.calls = []

    def get(self, url, **kwargs):
        self.calls.append((url, kwargs))
        return self.response


def test_check_update_sends_contract_fields_and_uses_server_url():
    digest = "a" * 64
    version_parts = app.version.split(".")
    newer_version = ".".join([*version_parts[:-1], str(int(version_parts[-1]) + 1)])
    url = f"https://cdn.example.org/releases/飞船阅读-Setup-{newer_version}.exe"
    session = Session(Response({"update_available": True, "version": newer_version,
                                "download_url": url, "sha256": digest}))
    update = update_client.check_for_update(session)
    assert update.download_url == url
    assert update.sha256 == digest
    assert session.calls[0][1]["params"] == {
        "product_key": update_client.PRODUCT_KEY, "platform": "windows",
        "channel": "stable", "current_version": app.version,
    }


def test_check_update_does_not_offer_same_version():
    session = Session(Response({"update_available": False}))
    assert update_client.check_for_update(session) is None


def test_download_requires_matching_sha256(tmp_path):
    data = b"installer payload"
    url = "https://example.org/飞船阅读-Setup-2026.2.9.exe"
    session = Session(Response(content=data, url=url))
    update = update_client.AvailableUpdate("2026.2.9", url, hashlib.sha256(data).hexdigest())
    target = update_client.download_verified_installer(update, session, tmp_path)
    assert target.name == "飞船工具箱-Setup-2026.2.9.exe"
    assert target.read_bytes() == data
    assert session.calls[0][0] == url

    bad = update_client.AvailableUpdate("2026.2.10", url, "0" * 64)
    with pytest.raises(update_client.UpdateError, match="SHA-256"):
        update_client.download_verified_installer(bad, session, tmp_path)
    assert not (tmp_path / "飞船工具箱-Setup-2026.2.10.exe").exists()
    assert not list(tmp_path.glob("*.part"))
