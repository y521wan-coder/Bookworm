from types import SimpleNamespace
from unittest.mock import Mock
from pathlib import Path

import wx

from bookworm.gui.book_viewer import BookViewerWindow
from bookworm.gui.book_viewer.menubar import MenubarProvider
from bookworm import wechat_reader


def test_window_close_hides_to_tray_without_exiting():
    window = SimpleNamespace(_really_exiting=False, hide_to_tray=Mock())
    event = wx.CloseEvent(wx.wxEVT_CLOSE_WINDOW)
    MenubarProvider.onClose(window, event)
    window.hide_to_tray.assert_called_once_with()
    assert event.GetVeto()


def test_home_exit_uses_explicit_exit():
    window = SimpleNamespace(_really_exiting=False, Close=Mock())
    BookViewerWindow.request_exit(window)
    assert window._really_exiting is True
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
