from types import SimpleNamespace
from unittest.mock import Mock
from pathlib import Path

import wx

from bookworm.gui.book_viewer import BookViewerWindow
from bookworm.gui.book_viewer.menubar import MenubarProvider
from bookworm import wechat_reader


def test_window_close_returns_from_feature_to_home_before_hiding_to_tray():
    window = SimpleNamespace(
        _really_exiting=False, homeList=Mock(), _home_section="home",
        return_to_home=Mock(), hide_to_tray=Mock(),
    )
    window.homeList.IsShown.return_value = False
    event = wx.CloseEvent(wx.wxEVT_CLOSE_WINDOW)
    MenubarProvider.onClose(window, event)
    window.return_to_home.assert_called_once_with()
    window.hide_to_tray.assert_not_called()
    assert event.GetVeto()

    window.homeList.IsShown.return_value = True
    window._home_section = "ebooks"
    event = wx.CloseEvent(wx.wxEVT_CLOSE_WINDOW)
    MenubarProvider.onClose(window, event)
    assert window.return_to_home.call_count == 2
    window.hide_to_tray.assert_not_called()
    assert event.GetVeto()

    window._home_section = "home"
    event = wx.CloseEvent(wx.wxEVT_CLOSE_WINDOW)
    MenubarProvider.onClose(window, event)
    window.hide_to_tray.assert_called_once_with()
    assert event.GetVeto()


def test_feature_close_hides_only_itself_and_returns_to_home():
    feature = Mock()
    other_feature = Mock()
    tray = Mock()
    tray.IsIconInstalled.return_value = True
    owner = SimpleNamespace(_tray_icon=tray, _background_windows=[other_feature], return_to_home=Mock())
    owner.background_windows = lambda: owner._background_windows

    assert MenubarProvider.background_window(owner, feature)
    assert owner._background_windows == [other_feature, feature]
    feature.Hide.assert_called_once_with()
    other_feature.Hide.assert_not_called()
    owner.return_to_home.assert_called_once_with()


def test_home_exit_uses_explicit_exit(monkeypatch):
    played = Mock()
    monkeypatch.setattr("bookworm.gui.book_viewer.menubar.feedback_sounds.play_cue", played)
    window = SimpleNamespace(_really_exiting=False, Close=Mock())
    BookViewerWindow.request_exit(window)
    assert window._really_exiting is True
    played.assert_called_once_with("application_exit", wait=True)
    window.Close.assert_called_once_with()

    BookViewerWindow.request_exit(window)
    played.assert_called_once_with("application_exit", wait=True)
    window.Close.assert_called_once_with()


def test_wechat_reader_launches_in_background_with_bookworm_parent(monkeypatch):
    monkeypatch.setattr(wechat_reader.ctypes.windll.user32, "FindWindowW", lambda *args: 0)
    monkeypatch.setattr(wechat_reader, "reader_executable", lambda: Path(__file__))
    monkeypatch.setattr(wechat_reader.os, "getpid", lambda: 4321)
    launch = Mock()
    monkeypatch.setattr(wechat_reader.subprocess, "Popen", launch)
    wechat_reader.open_wechat_reader(SimpleNamespace(GetHandle=lambda: 9876))
    args = launch.call_args.args[0]
    assert args[1:] == [
        "--bookworm-parent-pid=4321",
        "--bookworm-window=9876",
        "--bookworm-background",
    ]


def test_wechat_reader_already_running_stays_in_background(monkeypatch):
    monkeypatch.setattr(wechat_reader.ctypes.windll.user32, "FindWindowW", lambda *args: 123)
    launch = Mock()
    monkeypatch.setattr(wechat_reader.subprocess, "Popen", launch)
    wechat_reader.open_wechat_reader(SimpleNamespace())
    launch.assert_not_called()


def test_repeat_latest_message_posts_to_running_assistant_without_opening_window(monkeypatch):
    user32 = wechat_reader.ctypes.windll.user32
    monkeypatch.setattr(user32, "FindWindowW", Mock(return_value=123))
    monkeypatch.setattr(user32, "RegisterWindowMessageW", Mock(return_value=0xC123))
    post = Mock(return_value=True)
    monkeypatch.setattr(user32, "PostMessageW", post)
    announce = Mock()
    monkeypatch.setattr(wechat_reader.speech, "announce", announce)

    assert wechat_reader.repeat_latest_message()
    user32.RegisterWindowMessageW.assert_called_once_with(wechat_reader.REPEAT_LATEST_MESSAGE_NAME)
    post.assert_called_once_with(123, 0xC123, 0, 0)
    announce.assert_not_called()


def test_repeat_latest_message_reports_assistant_not_running(monkeypatch):
    user32 = wechat_reader.ctypes.windll.user32
    monkeypatch.setattr(user32, "FindWindowW", Mock(return_value=0))
    post = Mock()
    monkeypatch.setattr(user32, "PostMessageW", post)
    announce = Mock()
    monkeypatch.setattr(wechat_reader.speech, "announce", announce)

    assert not wechat_reader.repeat_latest_message()
    post.assert_not_called()
    announce.assert_called_once_with("微信消息朗读助手尚未启动。")
