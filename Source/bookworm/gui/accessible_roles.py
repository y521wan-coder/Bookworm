"""Small Windows accessibility overrides for reading controls."""

from __future__ import annotations

import sys

import wx


if sys.platform == "win32":
    class ReadingAccessible(wx.Accessible):
        def __init__(self, window, role, *, suppress_readonly=False):
            super().__init__(window)
            self.role = role
            self.suppress_readonly = suppress_readonly

        def GetRole(self, child_id):
            if child_id == 0:
                return wx.ACC_OK, self.role() if callable(self.role) else self.role
            return wx.ACC_NOT_IMPLEMENTED, wx.ROLE_NONE

        def GetState(self, child_id):
            if child_id != 0 or not self.suppress_readonly:
                return wx.ACC_NOT_IMPLEMENTED, 0
            window = self.GetWindow()
            if window is None:
                return wx.ACC_NOT_IMPLEMENTED, 0
            try:
                state = wx.ACC_STATE_SYSTEM_FOCUSABLE
                if window.HasFocus():
                    state |= wx.ACC_STATE_SYSTEM_FOCUSED
                if not window.IsEnabled():
                    state |= wx.ACC_STATE_SYSTEM_UNAVAILABLE
            except RuntimeError:
                return wx.ACC_NOT_IMPLEMENTED, 0
            return wx.ACC_OK, state


def set_reading_role(window, role, *, suppress_readonly=False):
    if sys.platform == "win32":
        window.SetAccessible(ReadingAccessible(
            window, role, suppress_readonly=suppress_readonly,
        ))
