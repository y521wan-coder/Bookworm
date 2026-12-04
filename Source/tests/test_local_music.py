from pathlib import Path
from random import Random
import sys
import threading
import time
from types import SimpleNamespace
from unittest.mock import Mock

import pytest
import wx

from bookworm import local_music, media_player
from bookworm.local_music import LocalMusicDialog, list_local_tracks, play_order, schedule_minutes
from bookworm.media_player import MediaPlayerDialog
from bookworm.gui.book_viewer.menubar import MenubarProvider


def wait_for_player(app, dialog):
    deadline = time.monotonic() + 3
    while dialog.player is None and time.monotonic() < deadline:
        app.ProcessPendingEvents()
        time.sleep(.01)
    assert dialog.player is not None


def test_local_tracks_use_first_level_and_natural_order(tmp_path):
    for name in ("第10首.wav", "第2首.WAV", "第1首.mp3", "第3集.MP4", "备注.txt"):
        (tmp_path / name).write_bytes(b"sample")
    (tmp_path / "子目录").mkdir()
    (tmp_path / "子目录" / "第3首.wav").write_bytes(b"sample")
    assert [path.name for path in list_local_tracks(tmp_path)] == [
        "第1首.mp3", "第2首.WAV", "第3集.MP4", "第10首.wav",
    ]


def test_local_tracks_can_find_media_in_selected_nested_folder(tmp_path):
    folder = tmp_path / "淨空師父說故事"
    folder.mkdir()
    (folder / "第一集.mp4").write_bytes(b"sample")
    (folder / "第二集.mp3").write_bytes(b"sample")
    assert [path.name for path in list_local_tracks(folder)] == ["第一集.mp4", "第二集.mp3"]


def test_choose_file_loads_its_folder_and_selects_the_file(tmp_path, monkeypatch):
    selected = tmp_path / "淨空師父說故事" / "第一集.mp4"
    selected.parent.mkdir()
    selected.write_bytes(b"sample")
    loaded = []
    shown_folder = []

    class FileDialog:
        def __init__(self, _parent, _title, **options):
            assert "*.mp3" in options["wildcard"]
            assert "*.mp4" in options["wildcard"]
            assert options["style"] & wx.FD_FILE_MUST_EXIST

        def __enter__(self):
            return self

        def __exit__(self, *_args):
            pass

        def ShowModal(self):
            return wx.ID_OK

        def GetPath(self):
            return str(selected)

    monkeypatch.setattr("bookworm.local_music.wx.FileDialog", FileDialog)
    dialog = SimpleNamespace(
        folder=None,
        folder_text=SimpleNamespace(SetValue=shown_folder.append),
        _load_list=lambda event, selected_track: loaded.append(selected_track),
    )
    LocalMusicDialog._choose_file(dialog, None)
    assert dialog.folder == selected.parent
    assert shown_folder == [str(selected.parent)]
    assert loaded == [selected]


def test_local_music_keeps_only_file_picker_timer_and_close_buttons(tmp_path, monkeypatch):
    app = wx.GetApp() or wx.App(False)
    monkeypatch.setattr(local_music.paths, "data_path", lambda name: tmp_path / name)
    with LocalMusicDialog(None) as dialog:
        labels = [control.GetLabel() for control in dialog.folder_text.GetParent().GetChildren()
                  if isinstance(control, wx.Button)]
        assert labels == ["选择播放文件...", "定时播放...", "关闭"]
    app.ProcessPendingEvents()


def test_local_music_reopens_last_folder_and_selected_file(tmp_path, monkeypatch):
    app = wx.GetApp() or wx.App(False)
    monkeypatch.setattr(local_music.paths, "data_path", lambda name: tmp_path / name)
    folder = tmp_path / "淨空師父說故事"
    folder.mkdir()
    tracks = [folder / "第一集.mp3", folder / "第二集.mp4"]
    for track in tracks:
        track.write_bytes(b"sample")
    with LocalMusicDialog(None) as dialog:
        dialog.folder = folder
        dialog.folder_text.SetValue(str(folder))
        dialog._load_list(None, selected_track=tracks[1])
    with LocalMusicDialog(None) as reopened:
        assert reopened.folder == folder
        assert reopened.tracks[reopened.track_list.GetSelection()] == tracks[1]
        reopened.track_list.SetSelection(0)
        reopened._remember_selection(None)
    with LocalMusicDialog(None) as reopened:
        assert reopened.tracks[reopened.track_list.GetSelection()] == tracks[0]
    app.ProcessPendingEvents()


def test_local_playlist_opens_shared_player_from_selected_file(monkeypatch, tmp_path):
    played = []

    def open_player(parent, path, title, *, next_track, pause_after_minutes):
        played.append((path, title, pause_after_minutes,
                       [next_track(), next_track()] if next_track else []))

    monkeypatch.setattr(local_music, "open_media_player", open_player)
    tracks = [tmp_path / name for name in ("一.mp3", "二.mp4", "三.mp3")]
    dialog = SimpleNamespace(
        tracks=tracks, track_list=SimpleNamespace(GetSelection=lambda: 1),
        status=Mock(), _start_timer=None, _playback_generation=0,
    )
    dialog._cancel_scheduled = lambda: LocalMusicDialog._cancel_scheduled(dialog)
    dialog._start_scheduled = lambda *args: LocalMusicDialog._start_scheduled(dialog, *args)
    LocalMusicDialog._begin(dialog, "sequential", duration=15)
    assert played == [(tracks[1], "本地音乐播放器", 15, [tracks[2], None])]


def test_delayed_local_playback_is_cancelled_when_window_closes(monkeypatch, tmp_path):
    scheduled = []

    class Timer:
        def __init__(self):
            self.stopped = False

        def Stop(self):
            self.stopped = True

    timer = Timer()
    monkeypatch.setattr(local_music.wx, "CallLater", lambda delay, callback, *args: scheduled.append((delay, callback, args)) or timer)
    open_player = Mock()
    monkeypatch.setattr(local_music, "open_media_player", open_player)
    dialog = SimpleNamespace(
        tracks=[tmp_path / "第一集.mp4"],
        track_list=SimpleNamespace(GetSelection=lambda: 0),
        status=Mock(), _start_timer=None, _playback_generation=0,
    )
    dialog._cancel_scheduled = lambda: LocalMusicDialog._cancel_scheduled(dialog)
    dialog._start_scheduled = lambda *args: LocalMusicDialog._start_scheduled(dialog, *args)
    LocalMusicDialog._begin(dialog, "single", start_delay=3, duration=7)
    assert scheduled[0][0] == 180_000
    event = Mock()
    LocalMusicDialog._on_close(dialog, event)
    assert timer.stopped
    scheduled[0][1](*scheduled[0][2])
    open_player.assert_not_called()
    event.Skip.assert_called_once()


def test_local_context_menu_offers_order_random_and_timer(monkeypatch):
    handlers = {}

    class Menu:
        def Append(self, _id, label):
            return label

        def Bind(self, _event, handler, item):
            handlers[item] = handler

        def AppendSeparator(self):
            pass

        def Destroy(self):
            pass

    monkeypatch.setattr(local_music.wx, "Menu", Menu)
    dialog = SimpleNamespace(
        track_list=Mock(GetSelection=lambda: 1), _begin=Mock(), _schedule=Mock(),
    )
    LocalMusicDialog._show_context_menu(dialog, None)
    assert list(handlers) == ["从当前文件顺序播放", "从当前文件随机播放", "定时播放..."]
    handlers["从当前文件顺序播放"](None)
    handlers["从当前文件随机播放"](None)
    handlers["定时播放..."](None)
    assert [call.args for call in dialog._begin.call_args_list] == [("sequential",), ("random",)]
    dialog._schedule.assert_called_once_with(None)


def test_player_timer_pauses_and_cancels_remaining_playlist():
    dialog = SimpleNamespace(player=Mock(closed=False), status=Mock(),
                             _pause_timer=object(), _timed_out=False,
                             next_track=lambda: "下一首.mp3")
    MediaPlayerDialog._pause_at_limit(dialog)
    dialog.player.Pause.assert_called_once()
    dialog.status.SetLabel.assert_called_with("定时播放时长已到，已暂停。")
    assert dialog._pause_timer is None and dialog._timed_out and dialog.next_track is None


def test_shared_player_starts_duration_timer_after_play_and_stops_it_on_close(tmp_path, monkeypatch):
    app = wx.GetApp() or wx.App(False)
    player = Mock(closed=False)
    player.Load.return_value = player.Play.return_value = True
    monkeypatch.setattr(media_player, "LibVlcPlayer", lambda *_args: player)
    timer = Mock()
    call_later = Mock(return_value=timer)
    monkeypatch.setattr(media_player.wx, "CallLater", call_later)
    with MediaPlayerDialog(None, tmp_path / "第一集.mp4", pause_after_minutes=7) as dialog:
        wait_for_player(app, dialog)
        call_later.assert_called_once_with(420_000, dialog._pause_at_limit)
        event = Mock()
        dialog._close(event)
        timer.Stop.assert_called_once()
        player.close.assert_called_once()
    app.ProcessPendingEvents()


def test_player_alt_f4_keeps_playback_and_timer_until_explicit_close(tmp_path, monkeypatch):
    app = wx.GetApp() or wx.App(False)
    player = Mock(closed=False)
    player.Load.return_value = player.Play.return_value = True
    monkeypatch.setattr(media_player, "LibVlcPlayer", lambda *_args: player)
    timer = Mock()
    monkeypatch.setattr(media_player.wx, "CallLater", Mock(return_value=timer))
    owner = wx.Frame(None)
    owner.background_window = Mock(return_value=True)
    owner.hide_to_tray = Mock()
    dialog = MediaPlayerDialog(owner, tmp_path / "第一集.mp4", pause_after_minutes=7)
    wait_for_player(app, dialog)
    close_event = Mock()
    close_event.CanVeto.return_value = True
    dialog._close(close_event)
    owner.background_window.assert_called_once_with(dialog)
    close_event.Veto.assert_called_once()
    player.close.assert_not_called()
    timer.Stop.assert_not_called()
    dialog._stop_and_close()
    player.close.assert_called_once()
    timer.Stop.assert_called_once()
    owner.Destroy()
    app.ProcessPendingEvents()


def test_player_status_owns_keyboard_controls_without_close_button(tmp_path, monkeypatch):
    app = wx.GetApp() or wx.App(False)
    player = Mock(closed=False)
    player.Load.return_value = player.Play.return_value = True
    player.volume_change.return_value = 55
    monkeypatch.setattr(media_player, "LibVlcPlayer", lambda *_args: player)
    with MediaPlayerDialog(None, tmp_path / "第一集.mp4") as dialog:
        wait_for_player(app, dialog)
        if sys.platform == "win32":
            accessible = dialog.status.GetAccessible()
            assert accessible.GetRole(0) == (wx.ACC_OK, wx.ROLE_SYSTEM_CLIENT)
            assert not accessible.GetState(0)[1] & wx.ACC_STATE_SYSTEM_READONLY
        controls = dialog.status.GetParent().GetChildren()
        assert not any(isinstance(control, wx.Button) for control in controls)
        dialog.Show()
        dialog.focus_background_controls()
        assert wx.Window.FindFocus() is dialog.status
        assert dialog.status.HasFocus()
        key = SimpleNamespace(HasAnyModifiers=lambda: False, GetKeyCode=lambda: wx.WXK_SPACE)
        dialog._key(key)
        player.Pause.assert_called_once()
        key.GetKeyCode = lambda: wx.WXK_UP
        dialog._key(key)
        player.volume_change.assert_called_once_with(5)
        offered = []
        monkeypatch.setattr(dialog, "PopupMenu", lambda menu: offered.extend(item.GetItemLabelText() for item in menu.GetMenuItems()))
        dialog._menu(None)
        assert "继续播放" not in offered
        assert "暂停播放" in offered
        assert "音量增加" in offered
        assert "停止并关闭播放器" in offered
    app.ProcessPendingEvents()


def test_player_window_remains_responsive_while_vlc_starts(tmp_path, monkeypatch):
    app = wx.GetApp() or wx.App(False)
    release = threading.Event()
    started = threading.Event()
    player = Mock(closed=False)
    player.Load.return_value = player.Play.return_value = True
    call_later = Mock(return_value=Mock())
    monkeypatch.setattr(media_player.wx, "CallLater", call_later)

    def slow_player(*_args):
        started.set()
        assert release.wait(3)
        return player

    monkeypatch.setattr(media_player, "LibVlcPlayer", slow_player)
    with MediaPlayerDialog(None, tmp_path / "001.mp3", pause_after_minutes=7) as dialog:
        assert started.wait(1)
        assert dialog.player is None
        assert dialog.status.GetLabel() == "正在加载：001.mp3"
        call_later.assert_not_called()
        dialog.Show()
        dialog.focus_background_controls()
        assert dialog.status.HasFocus()
        release.set()
        wait_for_player(app, dialog)
        assert dialog.status.GetLabel() == "正在播放：001.mp3"
        call_later.assert_called_once_with(420_000, dialog._pause_at_limit)
    app.ProcessPendingEvents()


def test_closing_player_during_startup_discards_late_engine(tmp_path, monkeypatch):
    app = wx.GetApp() or wx.App(False)
    release = threading.Event()
    started = threading.Event()
    player = Mock(closed=False)
    player.Load.return_value = player.Play.return_value = True

    def slow_player(*_args):
        started.set()
        assert release.wait(3)
        return player

    monkeypatch.setattr(media_player, "LibVlcPlayer", slow_player)
    dialog = MediaPlayerDialog(None, tmp_path / "001.mp3")
    assert started.wait(1)
    dialog._stop_and_close()
    release.set()
    deadline = time.monotonic() + 3
    while not player.close.called and time.monotonic() < deadline:
        app.ProcessPendingEvents()
        time.sleep(.01)
    player.close.assert_called_once()
    player.Load.assert_not_called()
    player.Play.assert_not_called()


def test_hiding_player_during_startup_keeps_pending_playback(tmp_path, monkeypatch):
    app = wx.GetApp() or wx.App(False)
    release = threading.Event()
    started = threading.Event()
    player = Mock(closed=False)
    player.Load.return_value = player.Play.return_value = True

    def slow_player(*_args):
        started.set()
        assert release.wait(3)
        return player

    monkeypatch.setattr(media_player, "LibVlcPlayer", slow_player)
    owner = wx.Frame(None)
    owner.background_window = Mock(return_value=True)
    owner.hide_to_tray = Mock()
    dialog = MediaPlayerDialog(owner, tmp_path / "001.mp3")
    assert started.wait(1)
    close_event = Mock()
    close_event.CanVeto.return_value = True
    dialog._close(close_event)
    close_event.Veto.assert_called_once()
    assert not dialog._closing
    release.set()
    wait_for_player(app, dialog)
    player.Play.assert_called_once()
    player.close.assert_not_called()
    dialog._stop_and_close()
    owner.Destroy()
    app.ProcessPendingEvents()


def test_tray_restore_returns_focus_to_player_controls(monkeypatch):
    monkeypatch.setattr(wx, "CallAfter", lambda callback: callback())
    player_window = Mock()
    player_window.IsBeingDeleted.return_value = False
    player_window.IsShownOnScreen.return_value = True
    owner = SimpleNamespace(_tray_icon=Mock(), _background_windows=[player_window],
                            show_main_window=Mock())
    owner.background_windows = lambda: owner._background_windows
    MenubarProvider.restore_background_window(owner, player_window)
    owner.show_main_window.assert_called_once()
    player_window.Show.assert_called_once_with(True)
    player_window.Raise.assert_called_once()
    player_window.focus_background_controls.assert_called_once()


def test_sequential_and_random_start_with_selected_track():
    assert play_order(5, 2, "sequential") == [2, 3, 4]
    assert play_order(5, 2, "single") == [2]
    random_order = play_order(5, 2, "random", Random(7))
    assert random_order[0] == 2
    assert sorted(random_order) == list(range(5))


def test_scheduled_playback_minutes_are_relative_to_start():
    assert schedule_minutes("100", "120") == (100, 120)
    assert schedule_minutes("", "12") == (0, 12)
    assert schedule_minutes("0", "") == (0, None)
    with pytest.raises(ValueError):
        schedule_minutes("-1", "12")
    with pytest.raises(ValueError):
        schedule_minutes("100", "0")
