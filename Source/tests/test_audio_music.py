from pathlib import Path

import pytest

from bookworm import audio_music


def test_lossless_retries_sources_until_flac(monkeypatch, tmp_path):
    song = audio_music.Song("歌曲", "歌手", "专辑", "123")
    sources = [tmp_path / "first.js", tmp_path / "second.js"]
    tried = []

    def resolve(source, _song, lossless=False):
        assert lossless
        tried.append(source)
        return source.stem

    def download(url, target, lossless=False):
        assert lossless and target.suffix == ".flac"
        if url == "first":
            raise RuntimeError("不是 FLAC")
        return target

    monkeypatch.setattr(audio_music, "resolve_url", resolve)
    monkeypatch.setattr(audio_music, "download_audio", download)
    target = tmp_path / "song.flac"
    assert audio_music.download_from_sources(song, sources, target, lossless=True) == (target, "second")
    assert tried == sources


def test_all_sources_retries_when_first_cannot_resolve(monkeypatch, tmp_path):
    song = audio_music.Song("歌曲", "歌手", "专辑", "123")
    first, second = Path("first.js"), Path("second.js")
    attempts = []

    def resolve(source, selected_song):
        attempts.append(source)
        if source == first:
            raise RuntimeError("该源没有资源")
        return "https://example.test/audio.mp3"

    monkeypatch.setattr(audio_music, "resolve_url", resolve)
    monkeypatch.setattr(audio_music, "download_audio", lambda url, target: target)
    target = tmp_path / "song.mp3"
    assert audio_music.download_from_sources(song, [first, second], target) == (target, "second")
    assert attempts == [first, second]


def test_manual_source_does_not_use_other_sources(monkeypatch, tmp_path):
    song = audio_music.Song("歌曲", "歌手", "专辑", "123")
    attempts = []

    def resolve(source, selected_song):
        attempts.append(source)
        raise RuntimeError("没有资源")

    monkeypatch.setattr(audio_music, "resolve_url", resolve)
    with pytest.raises(RuntimeError, match="所有音源"):
        audio_music.download_from_sources(song, [Path("chosen.js")], tmp_path / "song.mp3")
    assert attempts == [Path("chosen.js")]


def test_playlist_loads_all_track_ids_in_order(monkeypatch):
    ids = list(range(1, 206))
    calls = []

    def get(path, params=None):
        if path == "v6/playlist/detail":
            return {"playlist": {"trackIds": [{"id": i} for i in ids]}}
        calls.append(params["ids"])
        import json
        return {"songs": [{"id": i, "name": str(i), "ar": [], "al": {}} for i in json.loads(params["ids"])]}

    monkeypatch.setattr(audio_music, "_catalog_get", get)
    kind, songs = audio_music.browse_entry(audio_music.BrowseEntry("列表", "playlist", "abc"))
    assert kind == "songs"
    assert [song.song_id for song in songs] == [str(i) for i in ids]
    assert len(calls) == 3
