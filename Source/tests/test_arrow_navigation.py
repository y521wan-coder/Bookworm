from unittest.mock import Mock

import wx

from bookworm.gui.arrow_navigation import ArrowFocusApp, filter_action_arrow


def test_main_app_uses_the_shared_arrow_filter():
    from bookworm.bootstrap import BookwormApp

    assert issubclass(BookwormApp, ArrowFocusApp)


def key_event(code, *, modifiers=False):
    event = Mock()
    event.GetEventType.return_value = wx.EVT_CHAR_HOOK.typeId
    event.GetKeyCode.return_value = code
    event.HasAnyModifiers.return_value = modifiers
    event.GetRawKeyFlags.return_value = 0
    return event


def test_arrows_on_buttons_and_checkboxes_do_not_move_focus(monkeypatch):
    app = wx.GetApp() or wx.App(False)
    with wx.Dialog(None) as dialog:
        button = wx.Button(dialog, label="定时播放")
        checkbox = wx.CheckBox(dialog, label="启用")
        for control in (button, checkbox):
            monkeypatch.setattr(wx.Window, "FindFocus", lambda: control)
            for code in (wx.WXK_UP, wx.WXK_DOWN, wx.WXK_LEFT, wx.WXK_RIGHT):
                assert filter_action_arrow(key_event(code)) == wx.EventFilter.Event_Processed
            assert filter_action_arrow(key_event(wx.WXK_TAB)) == wx.EventFilter.Event_Skip
            assert filter_action_arrow(key_event(wx.WXK_UP, modifiers=True)) == wx.EventFilter.Event_Skip
    app.ProcessPendingEvents()


def test_list_and_choice_keep_their_arrow_keys(monkeypatch):
    app = wx.GetApp() or wx.App(False)
    with wx.Dialog(None) as dialog:
        for control in (wx.ListBox(dialog), wx.Choice(dialog, choices=["A", "B"])):
            monkeypatch.setattr(wx.Window, "FindFocus", lambda: control)
            assert filter_action_arrow(key_event(wx.WXK_UP)) == wx.EventFilter.Event_Skip
            assert filter_action_arrow(key_event(wx.WXK_DOWN)) == wx.EventFilter.Event_Skip
    app.ProcessPendingEvents()


def test_player_button_keeps_arrow_shortcuts(monkeypatch):
    app = wx.GetApp() or wx.App(False)
    with wx.Dialog(None) as dialog:
        dialog._uses_button_arrows = True
        button = wx.Button(dialog, label="关闭播放器")
        monkeypatch.setattr(wx.Window, "FindFocus", lambda: button)
        assert filter_action_arrow(key_event(wx.WXK_UP)) == wx.EventFilter.Event_Skip
    app.ProcessPendingEvents()


def test_physical_keypad_eight_still_reports_task_progress(monkeypatch):
    app = wx.GetApp() or wx.App(False)
    with wx.Dialog(None) as dialog:
        button = wx.Button(dialog, label="取消当前任务")
        monkeypatch.setattr(wx.Window, "FindFocus", lambda: button)
        event = key_event(wx.WXK_UP)
        event.GetRawKeyFlags.return_value = 0x00480001
        assert filter_action_arrow(event) == wx.EventFilter.Event_Skip
        event.GetRawKeyFlags.return_value = 0x01480001
        assert filter_action_arrow(event) == wx.EventFilter.Event_Processed
    app.ProcessPendingEvents()
