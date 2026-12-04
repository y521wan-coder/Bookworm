from types import SimpleNamespace
from unittest.mock import Mock

import wx

from bookworm.audio_music import AudioMusicDialog
from bookworm.book_sources.gui import BookSearchDialog
from bookworm.gui.components import Dialog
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


def test_music_root_back_closes_but_child_back_restores_root():
    dialog = SimpleNamespace(
        _history=[([], [], None, "", -1)],
        entries=[object()], songs=[object()], _parent_entry=object(), _view_label="分类",
        results=Mock(), status=Mock(), source_choice=Mock(), _really_close=Mock(),
    )
    AudioMusicDialog._back(dialog)
    assert dialog.entries == dialog.songs == []
    dialog._really_close.assert_not_called()
    AudioMusicDialog._back(dialog)
    dialog._really_close.assert_called_once()


def test_forum_home_back_closes_one_dialog():
    dialog = SimpleNamespace(_reading_full_post=False, _history=[], _on_close=Mock())
    event = back_event()
    ZdsrForumDialog._on_back(dialog, event)
    dialog._on_close.assert_called_once_with(event)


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


def test_image_page_back_closes_only_at_first_page():
    dialog = SimpleNamespace(reader=SimpleNamespace(go_to_prev=Mock(side_effect=[True, False])), Close=Mock(), Destroy=Mock())
    ViewPageAsImageDialog.onKeyUp(dialog, back_event())
    dialog.Close.assert_not_called()
    ViewPageAsImageDialog.onKeyUp(dialog, back_event())
    dialog.Close.assert_called_once()
    dialog.Destroy.assert_called_once()
