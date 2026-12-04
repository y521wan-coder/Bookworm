"""Keep arrow keys from moving focus between action controls."""

import wx


ARROW_KEYS = frozenset((wx.WXK_UP, wx.WXK_DOWN, wx.WXK_LEFT, wx.WXK_RIGHT))
ACTION_CONTROLS = (wx.Button, wx.CheckBox, wx.ToggleButton)


def filter_action_arrow(event):
    """Leave arrows to lists and selectors; keep them on ordinary action controls."""
    if event.GetEventType() != wx.EVT_CHAR_HOOK.typeId:
        return wx.EventFilter.Event_Skip
    if event.GetKeyCode() not in ARROW_KEYS or event.HasAnyModifiers():
        return wx.EventFilter.Event_Skip
    if event.GetKeyCode() == wx.WXK_UP:
        raw_flags = getattr(event, "GetRawKeyFlags", lambda: 0)()
        if raw_flags and not raw_flags & 0x01000000:
            # Num Lock off: physical keypad 8 still reports Up to Windows.
            return wx.EventFilter.Event_Skip
    focused = wx.Window.FindFocus()
    if not isinstance(focused, ACTION_CONTROLS):
        return wx.EventFilter.Event_Skip
    owner = focused.GetTopLevelParent()
    if getattr(owner, "_uses_button_arrows", False):
        return wx.EventFilter.Event_Skip
    if isinstance(owner, (wx.FileDialog, wx.DirDialog, wx.MessageDialog)):
        return wx.EventFilter.Event_Skip
    return wx.EventFilter.Event_Processed


class ArrowFocusApp(wx.App):
    """Apply the same keyboard boundary to main and standalone windows."""

    def FilterEvent(self, event):
        return filter_action_arrow(event)
