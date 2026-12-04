from types import SimpleNamespace
from unittest.mock import Mock

import wx

from bookworm.audio_music import AudioMusicDialog
from bookworm.back_navigation import BackNavigationFilter
from bookworm.book_sources.gui import BookChapterDialog, BookSearchDialog
from bookworm.gui.components import Dialog
from bookworm.gui.book_viewer import BookViewerWindow
from bookworm.gui.book_viewer.render_view import ViewPageAsImageDialog
from bookworm.zdsr_forum import ZdsrForumDialog


def back_event():
    event = Mock()
    event.GetKeyCode.return_value = wx.WXK_BACK
    event.HasAnyModifiers.return_value = False
    return event


def test_search_results_back_to_editable_keyword(monkeypatch):
    listing, keyword, close = object(), Mock(), Mock()
    browser = SimpleNamespace(
        results_list=listing,
        results=[object()],
        keyword=keyword,
        cancel_button=SimpleNamespace(IsEnabled=lambda: False),
        status=Mock(),
        _announce_progress_for_key=Mock(return_value=False),
        _on_close=close,
    )
    monkeypatch.setattr(wx.Window, "FindFocus", lambda: listing)
    BookSearchDialog._on_char_hook(browser, back_event())
    keyword.SetFocus.assert_called_once()
    close.assert_not_called()
    monkeypatch.setattr(wx.Window, "FindFocus", lambda: keyword)
    event = back_event()
    BookSearchDialog._on_char_hook(browser, event)
    event.Skip.assert_called_once()
    close.assert_not_called()


def test_online_chapter_back_preserves_its_running_work(monkeypatch):
    from bookworm import background_window

    focus, previous = Mock(), Mock()
    dialog = SimpleNamespace(_return_focus=focus, _really_close=Mock())
    hide = Mock(return_value=True)
    monkeypatch.setattr(background_window, "hide_to_tray", hide)
    monkeypatch.setattr(background_window, "is_alive", lambda window: window is not None)
    monkeypatch.setattr(background_window, "forget", Mock())
    monkeypatch.setattr(wx, "GetTopLevelParent", lambda window: previous)
    monkeypatch.setattr(wx, "CallAfter", lambda callback: callback())

    BookChapterDialog.navigate_back(dialog)

    hide.assert_called_once_with(dialog)
    dialog._really_close.assert_not_called()
    previous.Show.assert_called_once_with()
    previous.Raise.assert_called_once_with()
    focus.SetFocus.assert_called_once_with()


def test_empty_book_search_editor_backspace_stays_in_editor(monkeypatch):
    keyword, close = Mock(), Mock()
    keyword.GetValue.return_value = ""
    browser = SimpleNamespace(
        keyword=keyword, _announce_progress_for_key=Mock(return_value=False),
        _on_close=close, cancel_button=SimpleNamespace(IsEnabled=lambda: False),
    )
    monkeypatch.setattr(wx.Window, "FindFocus", lambda: keyword)
    event = back_event()
    BookSearchDialog._on_char_hook(browser, event)
    event.Skip.assert_called_once()
    close.assert_not_called()


def test_music_back_restores_online_root_then_hub_then_toolbox():
    dialog = SimpleNamespace(
        _section="online",
        _history=[([], [], None, "", -1)],
        entries=[object()], songs=[object()], _parent_entry=object(), _view_label="分类",
        results=Mock(), status=Mock(), keyword=Mock(), _show_hub=Mock(), Close=Mock(),
    )
    AudioMusicDialog._back(dialog)
    assert dialog.entries == dialog.songs == []
    dialog.Close.assert_not_called()
    AudioMusicDialog._back(dialog)
    dialog._show_hub.assert_called_once_with()
    dialog.Close.assert_not_called()
    dialog._section = "hub"
    AudioMusicDialog._back(dialog)
    dialog.Close.assert_called_once()


def test_forum_home_back_closes_one_dialog():
    dialog = SimpleNamespace(_reading_full_post=False, _history=[], Close=Mock())
    event = back_event()
    ZdsrForumDialog._on_back(dialog, event)
    dialog.Close.assert_called_once_with()


def test_plain_dialog_back_preserves_editing(monkeypatch):
    dialog = SimpleNamespace(IsModal=lambda: True, EndModal=Mock())
    editable = SimpleNamespace(IsEditable=lambda: True)
    monkeypatch.setattr(wx.Window, "FindFocus", lambda: editable)
    event = back_event()
    Dialog._on_backspace(dialog, event)
    event.Skip.assert_called_once()
    dialog.EndModal.assert_not_called()
    monkeypatch.setattr(wx.Window, "FindFocus", lambda: None)
    Dialog._on_backspace(dialog, back_event())
    dialog.EndModal.assert_called_once_with(wx.ID_CANCEL)


def test_image_page_back_closes_the_image_layer():
    dialog = SimpleNamespace(reader=SimpleNamespace(go_to_prev=Mock()), Close=Mock(), Destroy=Mock())
    ViewPageAsImageDialog.onKeyUp(dialog, back_event())
    dialog.Close.assert_called_once()
    dialog.Destroy.assert_called_once()
    dialog.reader.go_to_prev.assert_not_called()


def test_back_filter_routes_buttons_and_preserves_editable_input(monkeypatch):
    app = wx.GetApp() or wx.App(False)
    frame = wx.Frame(None)
    frame.navigate_back = Mock()
    button = wx.Button(frame, label="返回")
    editor = wx.TextCtrl(frame, value="待修改")
    readonly = wx.TextCtrl(frame, value="阅读正文", style=wx.TE_READONLY)
    back_filter = BackNavigationFilter(frame)
    event = wx.KeyEvent(wx.wxEVT_CHAR_HOOK)
    event.SetKeyCode(wx.WXK_BACK)
    try:
        monkeypatch.setattr(wx.Window, "FindFocus", lambda: button)
        assert back_filter.FilterEvent(event) == wx.EventFilter.Event_Processed
        frame.navigate_back.assert_called_once_with()
        monkeypatch.setattr(wx.Window, "FindFocus", lambda: editor)
        assert back_filter.FilterEvent(event) == wx.EventFilter.Event_Skip
        frame.navigate_back.assert_called_once_with()
        monkeypatch.setattr(wx.Window, "FindFocus", lambda: readonly)
        assert back_filter.FilterEvent(event) == wx.EventFilter.Event_Processed
        assert frame.navigate_back.call_count == 2
    finally:
        frame.Destroy()
        app.ProcessPendingEvents()


def test_installed_back_filter_intercepts_window_key_event(monkeypatch):
    app = wx.GetApp() or wx.App(False)
    frame = wx.Frame(None)
    frame.navigate_back = Mock()
    button = wx.Button(frame, label="返回")
    monkeypatch.setattr(wx.Window, "FindFocus", lambda: button)
    back_filter = BackNavigationFilter(frame)
    wx.EvtHandler.AddFilter(back_filter)
    try:
        event = wx.KeyEvent(wx.wxEVT_CHAR_HOOK)
        event.SetKeyCode(wx.WXK_BACK)
        button.GetEventHandler().ProcessEvent(event)
        frame.navigate_back.assert_called_once_with()
    finally:
        wx.EvtHandler.RemoveFilter(back_filter)
        frame.Destroy()
        app.ProcessPendingEvents()


def test_main_window_does_not_bubble_backspace_out_of_an_editor(monkeypatch):
    app = wx.GetApp() or wx.App(False)
    frame = wx.Frame(None)
    editor = wx.TextCtrl(frame, value="正在输入")
    monkeypatch.setattr(wx.Window, "FindFocus", lambda: editor)
    viewer = SimpleNamespace(navigate_back=Mock())
    event = back_event()
    try:
        BookViewerWindow.on_key_press_local(viewer, event)
        viewer.navigate_back.assert_not_called()
        event.Skip.assert_called_once_with()
    finally:
        frame.Destroy()
        app.ProcessPendingEvents()


def test_reader_back_visits_chapter_list_then_home_then_tray(monkeypatch):
    viewer = SimpleNamespace(
        homeList=Mock(), _home_section="home", readingProgressSlider=object(),
        contentTextCtrl=Mock(), tocTreeCtrl=Mock(),
        is_chapter_folder_document=Mock(return_value=True),
        show_chapter_folder_list=Mock(), return_to_home=Mock(),
        hide_to_tray=Mock(),
    )
    viewer.homeList.IsShown.return_value = False
    viewer.tocTreeCtrl.GetCount.return_value = 3
    monkeypatch.setattr(wx.Window, "FindFocus", lambda: viewer.contentTextCtrl)

    BookViewerWindow.navigate_back(viewer)
    viewer.show_chapter_folder_list.assert_called_once_with()
    viewer.return_to_home.assert_not_called()

    monkeypatch.setattr(wx.Window, "FindFocus", lambda: viewer.tocTreeCtrl)
    BookViewerWindow.navigate_back(viewer)
    viewer.return_to_home.assert_called_once_with()

    viewer.homeList.IsShown.return_value = True
    BookViewerWindow.navigate_back(viewer)
    viewer.hide_to_tray.assert_called_once_with()
