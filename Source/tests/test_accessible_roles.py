import sys
from types import SimpleNamespace

import pytest
import wx


pytestmark = pytest.mark.skipif(sys.platform != "win32", reason="Windows screen-reader roles")


def test_reading_controls_expose_navigation_and_document_roles_without_edit_state():
    from bookworm.gui.accessible_roles import ReadingAccessible

    forum = SimpleNamespace(role=lambda: wx.ROLE_SYSTEM_CLIENT)
    assert ReadingAccessible.GetRole(forum, 0) == (wx.ACC_OK, wx.ROLE_SYSTEM_CLIENT)
    forum.role = lambda: wx.ROLE_SYSTEM_LIST
    assert ReadingAccessible.GetRole(forum, 0) == (wx.ACC_OK, wx.ROLE_SYSTEM_LIST)
    assert ReadingAccessible.GetRole(forum, 1)[0] == wx.ACC_NOT_IMPLEMENTED

    window = SimpleNamespace(HasFocus=lambda: True, IsEnabled=lambda: True)
    chapter = SimpleNamespace(
        role=wx.ROLE_SYSTEM_DOCUMENT,
        suppress_readonly=True,
        GetWindow=lambda: window,
    )
    assert ReadingAccessible.GetRole(chapter, 0) == (wx.ACC_OK, wx.ROLE_SYSTEM_DOCUMENT)
    status, state = ReadingAccessible.GetState(chapter, 0)
    assert status == wx.ACC_OK
    assert state & wx.ACC_STATE_SYSTEM_FOCUSED
    assert state & wx.ACC_STATE_SYSTEM_FOCUSABLE
    assert not state & wx.ACC_STATE_SYSTEM_READONLY
