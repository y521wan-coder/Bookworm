import json
from dataclasses import asdict
from types import SimpleNamespace
from unittest.mock import Mock

import pytest
import requests
import wx

from bookworm import radio, radio_gui
from bookworm.audio_music import AudioMusicDialog
from bookworm.media_player import LibVlcPlayer


def test_music_and_radio_initial_keyboard_order(monkeypatch, tmp_path):
    app = wx.GetApp() or wx.App(False)
    monkeypatch.setattr(radio.paths, "data_path", lambda name: tmp_path / name)
    monkeypatch.setattr(wx, "CallLater", Mock())
    monkeypatch.setattr(radio_gui.threading, "Thread", lambda **kwargs: SimpleNamespace(start=lambda: None))
    with AudioMusicDialog(None) as music:
        assert list(music.hub_list.GetStrings()) == ["在线音乐", "本地音乐", "收音机"]
        assert music.hub_list.HasFocus()
        music._show_online()
        controls = [c for c in music.keyword.GetParent().GetChildren()
                    if isinstance(c, (wx.TextCtrl, wx.Choice, wx.Button, wx.ListCtrl)) and c.IsEnabled()]
        assert controls[:2] == [music.keyword, music.source_choice]
        assert music.source_choice.GetStringSelection() == "全部来源（按顺序尝试）"
        assert [c.GetLabel() for c in controls[2:] if isinstance(c, wx.Button)] == ["按分类浏览", "按歌手浏览"]
        with radio_gui.RadioDialog(music) as dialog:
            controls = [c for c in dialog.keyword.GetParent().GetChildren() if not isinstance(c, wx.StaticText)]
            assert controls[:3] == [dialog.keyword, dialog.scope, dialog.results]
            assert [c.GetLabel() for c in controls[3:] if isinstance(c, wx.Button)] == ["收听所选电台", "关闭"]
            assert dialog.scope.GetStrings() == ["国内电台", "国际电台", "最近收听"]
            assert dialog.results.GetCount() == 5
            assert dialog.results.GetSelection() == wx.NOT_FOUND
            dialog.shutdown()
    app.ProcessPendingEvents()


def test_music_opens_modeless_radio_without_blocking_other_features(monkeypatch):
    from unittest.mock import MagicMock
    owner = SimpleNamespace(GetParent=lambda: None)
    window = MagicMock()
    factory = Mock(return_value=window)
    monkeypatch.setattr(radio_gui, "RadioDialog", factory)
    AudioMusicDialog._open_radio(owner, None)
    factory.assert_called_once_with(owner)
    window.Show.assert_called_once()
    window.Raise.assert_called_once()
    window.shutdown.assert_not_called()


def test_global_search_filters_paginates_and_tries_another_mirror(monkeypatch):
    sid = "af2e2ac0-8df7-4072-a111-773509fee0e9"
    first = {"name": "  Radio One ", "countrycode": "fr", "state": "Paris",
             "stationuuid": sid, "url_resolved": "https://radio.test/one", "url": "file:///skip"}
    second = dict(first, url_resolved="https://backup.test/two")
    rows = [first, second, dict(first, name="  "), dict(first, url_resolved="vlc://quit")]
    rows += [{}] * (radio.PAGE_SIZE + 1 - len(rows))
    monkeypatch.setattr(radio, "directory_servers", lambda: ["bad.example", "good.example"])
    get = Mock(side_effect=[requests.Timeout(), Mock(json=lambda: rows)])
    monkeypatch.setattr(radio.requests, "get", get)
    stations, more, server = radio.search_stations("Radio", "FR", "french", 50)
    assert more and server == "good.example"
    assert stations == [radio.Station("Radio One", "FR", ("https://radio.test/one", "https://backup.test/two"), "Paris", sid)]
    assert get.call_args.kwargs["params"] == dict(name="Radio", countrycode="FR", language="french",
                                                  offset=50, hidebroken="true", order="clickcount",
                                                  reverse="true", limit=51)


def test_all_mirrors_down_reports_error(monkeypatch):
    monkeypatch.setattr(radio, "directory_servers", lambda: ["one.example"])
    monkeypatch.setattr(radio.requests, "get", Mock(side_effect=requests.Timeout()))
    with pytest.raises(RuntimeError, match="最近收听"):
        radio.search_stations()


def test_pls_backup_resolves_only_http_streams_once(monkeypatch):
    from unittest.mock import MagicMock
    response = MagicMock(url="https://radio.example/list/station.pls")
    response.__enter__.return_value = response
    response.iter_content.return_value = [
        b"[playlist]\r\nFile1=../live.mp3\r\nFile2=https://second.example/aac\r\n",
        b"File3=file:///local.mp3\r\nFile4=station.pls\r\nFile5=../live.mp3\r\n"]
    monkeypatch.setattr(radio.requests, "get", Mock(return_value=response))
    assert radio.pls_streams(response.url) == [
        "https://radio.example/live.mp3", "https://second.example/aac"]


def test_stopping_or_switching_station_discards_late_playlist():
    dialog = SimpleNamespace(closed=False, play_id=2, routes=["https://current.example/live"],
                             _try_route=Mock())
    radio_gui.RadioDialog._playlist_ready(dialog, 1, ["https://old.example/live"])
    dialog._try_route.assert_not_called()
    radio_gui.RadioDialog._playlist_ready(dialog, 2, ["https://new.example/live"])
    assert list(dialog.routes) == ["https://new.example/live", "https://current.example/live"]
    dialog._try_route.assert_called_once()


def test_presets_and_history_available_without_directory(tmp_path):
    assert len({s.key for s in radio.DOMESTIC}) == len(radio.DOMESTIC)
    assert all(s.urls and all(radio.stream_url(u) for u in s.urls) for s in radio.DOMESTIC)
    path = tmp_path / "radio.json"
    path.write_text("broken", encoding="utf-8")
    h = radio.RadioHistory(path)
    first = radio.DOMESTIC[0]
    other = radio.Station("Radio One", "US", ("https://radio.example/stream",))
    h.remember(other, other.urls[0])
    h.remember(first, first.urls[1])
    reopened = radio.RadioHistory(path)
    assert reopened.routes(first)[0] == first.urls[1]
    assert reopened.stations[0].key == first.key
    assert reopened.stations[1] == other
    reopened.remember(first, first.urls[0])
    assert len(reopened.stations) == 2


def test_open_stream_uses_location_and_preserves_local_playback(tmp_path):
    player = LibVlcPlayer.__new__(LibVlcPlayer)
    player.player, player.instance, player.media = Mock(), Mock(), None
    local = tmp_path / "music.mp3"
    local.touch()
    assert player.Load(local)
    player.instance.media_new_path.assert_called_once_with(str(local))
    assert not player.LoadStream("file:///unexpected.mp3")
    assert player.LoadStream("https://radio.example/live")
    player.instance.media_new_location.assert_called_once_with("https://radio.example/live")
    player.instance.media_new_path.return_value.release.assert_called_once()
    assert player.LoadStream("rtp://239.3.1.129:8008")
    player.instance.media_new_location.assert_called_with("rtp://@239.3.1.129:8008")
    assert player.LoadStream("udp://239.3.1.129:8008")
    player.instance.media_new_location.assert_called_with("udp://@239.3.1.129:8008")
    assert player.LoadStream("rtsp://radio.example/live")
    assert player.LoadStream("rtmp://radio.example/live")
    assert not player.LoadStream("vlc://quit")
    assert not player.LoadStream("file:///private.mp3")


def test_reviewed_tv_audio_refreshes_routes_and_keeps_multicast_fallback(monkeypatch):
    stations = radio.tv_audio_stations()
    assert len(stations) >= 100
    assert len({radio.station_identity(station) for station in stations}) == len(stations)
    cctv = next(station for station in stations if station.name == "CCTV-1（电视伴音）")
    assert radio.station_identity(cctv) == radio.station_identity(
        radio.Station("CCTV-1综合伴音", "CN", ()))
    lists = [
        '#EXTM3U\n#EXTINF:-1 group-title="央视",CCTV-1\nhttps://current.test/live.m3u8\n',
        "#EXTM3U\n",
        '#EXTM3U\n#EXTINF:-1,CCTV-1 综合\nrtp://239.3.1.129:8008\n',
    ]
    responses = [Mock(content=item.encode("utf-8")) for item in lists]
    monkeypatch.setattr(radio.requests, "get", Mock(side_effect=responses))
    routes = radio.refresh_tv_audio_routes((cctv,))
    assert routes[radio.station_identity(cctv)] == (
        "https://current.test/live.m3u8", *cctv.urls, "rtp://@239.3.1.129:8008")


def test_tv_route_refresh_keeps_channels_waiting_for_next_batch():
    dialog = radio_gui.RadioDialog.__new__(radio_gui.RadioDialog)
    dialog.closed = False
    dialog.search_id = 1
    dialog.IsBeingDeleted = lambda: False
    dialog.results = Mock()
    dialog.results.HasFocus.return_value = False
    dialog.list_status = Mock()
    dialog.territories = {}
    dialog.stations = [radio.DOMESTIC[0]]
    dialog.seen_keys = {radio.DOMESTIC[0].key}
    dialog.seen_names = {radio.station_identity(radio.DOMESTIC[0])}
    dialog.seen_urls = set(radio.DOMESTIC[0].urls)
    waiting = radio.tv_audio_stations()[:2]
    routes = {radio.station_identity(station): ("https://updated.test/" + str(index), *station.urls)
              for index, station in enumerate(waiting)}
    dialog._tv_refreshed(1, routes)
    dialog._append_batch(1, list(waiting), None)
    assert [station.name for station in dialog.stations[-2:]] == [station.name for station in waiting]
    assert dialog.stations[-2].urls == routes[radio.station_identity(waiting[0])]


def test_player_waits_for_audio_and_fails_over_then_stops(tmp_path, monkeypatch):
    clock = [40.]
    monkeypatch.setattr(radio_gui.time, "monotonic", lambda: clock[0])
    dialog = radio_gui.RadioDialog.__new__(radio_gui.RadioDialog)
    dialog.history = radio.RadioHistory(tmp_path / "recent.json")
    dialog.closed = False
    dialog.play_id = 0
    dialog.player = Mock()
    dialog.player.vlc.State = SimpleNamespace(Ended="end", Error="error")
    dialog.player.GetState.return_value = "buffering"
    dialog.player.decoded_audio.return_value = 0
    dialog._report = Mock()
    dialog.timer = Mock()
    dialog.results = Mock()
    dialog.scope = Mock()
    dialog.results.GetSelection.return_value = 0
    station = radio.DOMESTIC[0]
    dialog.stations, dialog.server = [station], ""
    dialog._play(None)
    assert dialog.url == station.urls[0] and not dialog.connected
    clock[0] += 16
    dialog._poll(None)
    assert dialog.url == station.urls[1] and not dialog.history.stations
    dialog.player.decoded_audio.return_value = 24
    dialog._poll(None)
    assert dialog.connected and dialog.history.stations[0].urls[0] == station.urls[1]
    dialog._report.assert_called_with("正在收听：" + station.name)
    dialog._stop()
    dialog._poll(None)
    assert dialog.current is None and dialog.player.LoadStream.call_count == 2
    dialog.shutdown()
    dialog.player.close.assert_called_once()


def test_recent_limit_reads_old_history_and_promotes_last_listen(tmp_path):
    path = tmp_path / "radio.json"
    stations = [radio.Station(str(i), "CN", (f"https://radio.test/{i}",)) for i in range(25)]
    path.write_text(json.dumps([asdict(s) for s in [stations[0], *stations]]), encoding="utf-8")
    history = radio.RadioHistory(path)
    assert history.stations == stations[:20]
    history.remember(stations[19], stations[19].urls[0])
    history.remember(stations[21], stations[21].urls[0])
    assert radio.RadioHistory(path).stations == [stations[21], stations[19], *stations[:18]]


def test_scope_navigation_keeps_focus_while_batches_and_pages_arrive(tmp_path, monkeypatch):
    dialog = radio_gui.RadioDialog.__new__(radio_gui.RadioDialog)
    dialog.IsBeingDeleted = lambda: False
    dialog.closed, dialog.search_id = False, 0
    dialog.stations = []
    dialog.scope, dialog.keyword, dialog.results, dialog.list_status = Mock(), Mock(), Mock(), Mock()
    dialog.territories = {}
    dialog.history = radio.RadioHistory(tmp_path / "radio.json")
    dialog.scope.GetSelection.return_value = 0
    dialog.keyword.GetValue.return_value = ""
    dialog.results.HasFocus.return_value = False
    dialog.results.GetSelection.return_value = wx.NOT_FOUND
    pending = []
    monkeypatch.setattr(wx, "CallLater", lambda ms, function, *args: pending.append((function, args)))
    monkeypatch.setattr(radio, "tv_audio_stations", lambda: ())
    monkeypatch.setattr(radio, "refresh_tv_audio_routes", lambda stations: {})
    monkeypatch.setattr(radio_gui.threading, "Thread",
                        lambda target, daemon, args=(): SimpleNamespace(
                            start=lambda: None if target == dialog._refresh_tv else target(*args)))

    def advance():
        callback, args = pending.pop(0)
        callback(*args)

    dialog._scope_changed(None)
    assert dialog.stations == list(radio.DOMESTIC[:5])
    advance()
    assert dialog.stations == list(radio.DOMESTIC)
    dialog.scope.GetSelection.return_value = 1
    dialog._scope_changed(None)
    dialog._found(1, 0, list(radio.DOMESTIC), False, "old", "")
    assert dialog.stations == []
    page = [radio.Station(str(i), "FR", (f"https://radio.test/{i}",)) for i in range(8)]
    calls = Mock(side_effect=[([radio.DOMESTIC[0], *page], True, "server"),
                              ([page[-1]], False, "server")])
    monkeypatch.setattr(radio, "search_stations", calls)
    monkeypatch.setattr(wx, "CallAfter", lambda func, *args: func(*args))
    advance()  # Superseded domestic directory request.
    calls.assert_not_called()
    advance()
    assert dialog.stations == page[:5]
    dialog.results.SetFocus.assert_not_called()
    dialog.results.SetSelection.assert_not_called()
    dialog.results.HasFocus.return_value = True
    dialog._list_focused(Mock())
    dialog.results.SetSelection.assert_called_once_with(0)
    dialog.results.GetSelection.return_value = 3
    advance()
    advance()
    assert dialog.stations == page
    calls.assert_called_with("", "", offset=radio.PAGE_SIZE)
    dialog.results.SetSelection.assert_called_once()
    dialog.results.SetFocus.assert_not_called()
    assert not pending

    dialog.scope.GetSelection.return_value = 0
    dialog.keyword.GetValue.return_value = "交通"
    dialog.results.HasFocus.return_value = False
    dialog._search(None)
    assert dialog.stations and all("交通" in s.name for s in dialog.stations)
    dialog.results.SetFocus.assert_called_once()
    calls.side_effect = [([], False, "server")]
    advance()
    calls.assert_called_with("交通", "CN", offset=0)
    dialog.scope.GetSelection.return_value = 2
    dialog.history.remember(page[3], page[3].urls[0])
    dialog.results.GetSelection.return_value = wx.NOT_FOUND
    dialog._scope_changed(None)
    assert dialog.stations == [page[3]] and not pending
    dialog.closed = True
    dialog._found(dialog.search_id, 0, [], False, "", "stale error")
    assert dialog.stations == [page[3]]


def test_enter_in_list_starts_selected_station(monkeypatch):
    dialog = SimpleNamespace(results=Mock(), _play=Mock())
    monkeypatch.setattr(wx.Window, "FindFocus", lambda: dialog.results)
    event = Mock()
    event.HasAnyModifiers.return_value = False
    event.GetKeyCode.return_value = wx.WXK_RETURN
    radio_gui.RadioDialog._key(dialog, event)
    dialog._play.assert_called_once_with(event)


def test_space_stops_and_reconnects_same_live_station(tmp_path, monkeypatch):
    dialog = radio_gui.RadioDialog.__new__(radio_gui.RadioDialog)
    dialog.timer = Mock()
    dialog.player = Mock()
    dialog.player.LoadStream.return_value = True
    dialog.player.Play.return_value = True
    dialog.history = radio.RadioHistory(tmp_path / "recent.json")
    dialog.results = Mock()
    dialog.results.GetSelection.return_value = 0
    dialog.stations = [radio.DOMESTIC[0], radio.DOMESTIC[1]]
    dialog.server = ""
    dialog.current = None
    dialog.suspended_station = None
    dialog.play_id = 0
    dialog._report = Mock()
    dialog.play_status = Mock()
    monkeypatch.setattr(wx.Window, "FindFocus", lambda: dialog.results)
    event = Mock()
    event.HasAnyModifiers.return_value = False
    event.GetKeyCode.return_value = wx.WXK_SPACE

    dialog._play(None)
    assert dialog.current == radio.DOMESTIC[0]
    dialog._report.reset_mock()
    dialog._key(event)
    assert dialog.current is None
    assert dialog.suspended_station == radio.DOMESTIC[0]
    dialog._report.assert_not_called()
    dialog.play_status.SetLabel.assert_called_with("")
    dialog.results.GetSelection.return_value = 1
    dialog._key(event)
    assert dialog.current == radio.DOMESTIC[0]
    assert dialog.suspended_station is None
    assert dialog.player.LoadStream.call_count == 2
    assert dialog.click_server == ""
