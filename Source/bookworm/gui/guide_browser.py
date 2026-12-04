"""Keyboard-first browser for the toolbox's per-feature TXT guides."""

from __future__ import annotations

import wx

from bookworm import app
from bookworm.background_window import forget, hide_to_tray, is_alive
from bookworm.paths import resources_path


GUIDE_TOPICS = (
    ("软件概览与键盘导航", "overview.txt"),
    ("首页、退出与全局快捷键", "home.txt"),
    ("电子书", "ebooks.txt"),
    ("争渡论坛", "forum.txt"),
    ("有声音乐", "audio_music.txt"),
    ("本地音乐", "local_music.txt"),
    ("内置播放器", "media_player.txt"),
    ("收音机", "radio.txt"),
    ("录音与录屏", "recorder.txt"),
    ("微信消息朗读", "wechat_reader.txt"),
    ("下载工具", "download_tool.txt"),
    ("蓝奏云", "lanzou_cloud.txt"),
    ("DeepSeek 搜索", "deepseek.txt"),
    ("音效文件", "sounds.txt"),
    ("设置", "settings.txt"),
)


def guide_path(filename: str):
    return resources_path("feichuan_guides", filename)


class GuideBrowserWindow(wx.Frame):
    """Select a feature with arrows, then read its own document."""

    def __init__(self, parent):
        super().__init__(parent, title=f"{app.display_name}使用说明", size=(800, 620))
        self._reading = False
        panel = wx.Panel(self)
        self.panel = panel
        layout = wx.BoxSizer(wx.VERTICAL)
        self.topics = wx.ListBox(panel, choices=[label for label, _ in GUIDE_TOPICS])
        self.topics.SetName("使用说明功能列表")
        layout.Add(self.topics, 1, wx.EXPAND | wx.ALL, 10)
        self.content = wx.TextCtrl(
            panel, style=wx.TE_MULTILINE | wx.TE_READONLY | wx.TE_RICH2,
        )
        self.content.SetName("功能使用说明正文")
        layout.Add(self.content, 1, wx.EXPAND | wx.ALL, 10)
        self.content.Hide()
        buttons = wx.BoxSizer(wx.HORIZONTAL)
        self.back_button = wx.Button(panel, label="返回功能列表")
        self.back_button.Hide()
        buttons.Add(self.back_button, 0, wx.RIGHT, 8)
        close_button = wx.Button(panel, wx.ID_CLOSE, "关闭使用说明")
        buttons.Add(close_button)
        layout.Add(buttons, 0, wx.ALIGN_RIGHT | wx.RIGHT | wx.BOTTOM, 10)
        panel.SetSizer(layout)
        self.topics.Bind(wx.EVT_LISTBOX_DCLICK, self._open_selected)
        self.back_button.Bind(wx.EVT_BUTTON, self._show_topics)
        close_button.Bind(wx.EVT_BUTTON, self._really_close)
        self.Bind(wx.EVT_CHAR_HOOK, self._on_key)
        self.Bind(wx.EVT_CLOSE, self._on_close)
        self.topics.SetSelection(0)
        self.topics.SetFocus()

    def _open_selected(self, _event):
        index = self.topics.GetSelection()
        if index < 0:
            return
        label, filename = GUIDE_TOPICS[index]
        try:
            guide = guide_path(filename).read_text(encoding="utf-8-sig")
        except OSError as exc:
            wx.MessageBox(f"无法读取“{label}”的使用说明：{exc}", "使用说明", wx.OK | wx.ICON_ERROR, self)
            return
        self.content.SetValue(guide)
        self.content.SetName(f"{label}使用说明正文")
        self.SetTitle(f"{app.display_name}使用说明：{label}")
        self._reading = True
        self.topics.Hide()
        self.content.Show()
        self.back_button.Show()
        self.panel.Layout()
        self.content.SetInsertionPoint(0)
        self.content.SetFocus()

    def _show_topics(self, _event=None):
        self._reading = False
        self.content.Hide()
        self.back_button.Hide()
        self.topics.Show()
        self.SetTitle(f"{app.display_name}使用说明")
        self.panel.Layout()
        self.topics.SetFocus()

    def _on_key(self, event):
        if event.HasAnyModifiers():
            event.Skip()
            return
        key = event.GetKeyCode()
        if key in (wx.WXK_RETURN, wx.WXK_NUMPAD_ENTER) and not self._reading:
            self._open_selected(event)
        elif key in (wx.WXK_BACK, wx.WXK_ESCAPE):
            if self._reading:
                self._show_topics()
            elif key == wx.WXK_BACK:
                self.Close()
            else:
                self._really_close()
        else:
            event.Skip()

    def focus_background_controls(self):
        (self.content if self._reading else self.topics).SetFocus()

    def navigate_back(self):
        if self._reading:
            self._show_topics()
        else:
            self.Close()

    def _on_close(self, event):
        if event.CanVeto() and hide_to_tray(self, event):
            return
        forget(self)
        event.Skip()

    def _really_close(self, _event=None):
        forget(self)
        self.Destroy()


def open_user_guide(parent):
    window = getattr(parent, "_user_guide_window", None)
    if not is_alive(window):
        window = parent._user_guide_window = GuideBrowserWindow(parent)
    window.Show()
    window.Raise()
    window.focus_background_controls()
