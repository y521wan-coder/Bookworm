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
