from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from bookworm import audio_music


def test_artist_browse_uses_real_unclassified_catalog(monkeypatch):
    requests_seen = []

    def catalog(path, params=None):
        requests_seen.append((path, params))
        return {"artists": [{"id": 3684, "name": "林俊杰", "musicSize": 605}]}

    monkeypatch.setattr(audio_music, "_catalog_get", catalog)
    listing = audio_music.BrowseEntry("歌手列表", "artist_list", "")
    kind, artists = audio_music.browse_entry(listing, offset=30)
    assert requests_seen == [("artist/list", {"limit": 30, "offset": 30})]
    assert kind == "artists"
    assert artists == [audio_music.BrowseEntry("林俊杰", "artist", "3684", "605 首")]


def test_artist_button_opens_catalog_list_without_gender_groups(monkeypatch):
    shown = Mock()
    dialog = SimpleNamespace(status=SimpleNamespace(SetLabel=Mock()), _show_entries=shown)
    dialog._run = lambda work, done: done(work())
    monkeypatch.setattr(audio_music, "browse_entry", lambda entry: (
        "artists", [audio_music.BrowseEntry("歌手", "artist", "1")],
    ))
    audio_music.AudioMusicDialog._open_artists(dialog, None)
    entries, label = shown.call_args.args
    assert label == "歌手列表"
    assert entries[0].kind == "artist"
    assert shown.call_args.kwargs["parent"].kind == "artist_list"
    assert shown.call_args.kwargs["reset"] is True


@pytest.mark.parametrize("selection,download_enabled", [(0, True), (-1, False)])
def test_music_context_menu_keeps_import_and_download(monkeypatch, selection, download_enabled):
    items = {}
    handlers = {}

    class Menu:
        def Append(self, _id, label):
            item = Mock()
            items[label] = item
            return item

        def AppendSeparator(self):
            pass

        def Bind(self, _event, callback, item):
            handlers[next(label for label, value in items.items() if value is item)] = callback

        def GetMenuItemCount(self):
            return len(items)

        def Destroy(self):
            pass

    monkeypatch.setattr(audio_music.wx, "Menu", Menu)
    results = Mock()
    results.GetFirstSelected.return_value = selection
    dialog = SimpleNamespace(
        results=results, entries=[], songs=[object()], _parent_entry=None,
        _import=Mock(), _audio=Mock(), _open_library=Mock(),
        _add_to_library=Mock(), _remove_from_library=Mock(),
    )
    audio_music.AudioMusicDialog._show_song_menu(dialog, None)

    assert "导入音源..." in items
    assert "下载到本地..." in items
    items["下载到本地..."].Enable.assert_called_once_with(download_enabled)
    handlers["导入音源..."](None)
    dialog._import.assert_called_once_with(None)
    if download_enabled:
        handlers["下载到本地..."](None)
        dialog._audio.assert_called_once_with(False)
    results.PopupMenu.assert_called_once()


def test_music_context_menu_key_works_outside_song_list():
    dialog = SimpleNamespace(_show_song_menu=Mock())
    event = SimpleNamespace(GetKeyCode=lambda: audio_music.wx.WXK_MENU, ShiftDown=lambda: False)
    audio_music.AudioMusicDialog._on_dialog_key(dialog, event)
    dialog._show_song_menu.assert_called_once_with(event)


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
