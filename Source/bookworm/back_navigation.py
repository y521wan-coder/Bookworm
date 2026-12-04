"""Use Backspace to leave the smallest visible toolbox layer."""

import wx


def is_editable_input(focused):
    """Keep Backspace available for correcting typed text before submission."""
    current = focused
    while current is not None:
        if isinstance(current, (wx.TextCtrl, wx.ComboBox)) and current.IsEditable():
            return True
        current = current.GetParent() if hasattr(current, "GetParent") else None
    return False


class BackNavigationFilter(wx.EventFilter):
    def __init__(self, owner):
        super().__init__()
        self.owner = owner

    def FilterEvent(self, event):
        if (event.GetEventType() != wx.wxEVT_CHAR_HOOK
                or event.GetKeyCode() != wx.WXK_BACK
                or event.HasAnyModifiers()):
            return wx.EventFilter.Event_Skip

        focused = wx.Window.FindFocus()
        if focused is None:
            return wx.EventFilter.Event_Skip
        window = wx.GetTopLevelParent(focused)
        if window is None:
            return wx.EventFilter.Event_Skip

        current = window
        while current is not None and current is not self.owner:
            current = current.GetParent()
        if current is not self.owner or is_editable_input(focused):
            return wx.EventFilter.Event_Skip

        navigate = getattr(window, "navigate_back", None)
        if callable(navigate):
            navigate()
        else:
            window.Close()
        return wx.EventFilter.Event_Processed
