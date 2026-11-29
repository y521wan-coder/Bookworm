# coding: utf-8
"""Keyboard accessible recording controls."""
from __future__ import annotations

from pathlib import Path

import wx

from bookworm import config
from bookworm.recorder import RecorderSession, input_devices, suggested_path
from bookworm.recorder_hotkeys import (ACTIONS, ACTION_LABELS, DEFAULT_KEYS,
                                       KEY_CHOICES, MODIFIER_CHOICES, hotkey_name)


class RecorderWindow(wx.Frame):
    MODES = ("麦克风录音", "电脑全部声音内录", "指定浏览器标签页内录")

    def __init__(self, parent):
        super().__init__(parent, title="飞船阅读录音机", size=(650, 530))
        self.session = None
        self.devices = []
        self.settings = config.conf["recorder"]
        panel = wx.Panel(self)
        layout = wx.BoxSizer(wx.VERTICAL)
        self.mode = wx.RadioBox(panel, label="录音来源", choices=self.MODES)
        self.mode.SetSelection(("mic", "system", "tab").index(self.settings["mode"]))
        layout.Add(self.mode, 0, wx.EXPAND | wx.ALL, 8)
        layout.Add(wx.StaticText(panel, label="录音设备"), 0, wx.LEFT, 8)
        self.device = wx.Choice(panel)
        layout.Add(self.device, 0, wx.EXPAND | wx.LEFT | wx.RIGHT | wx.BOTTOM, 8)
        duration_row = wx.BoxSizer(wx.HORIZONTAL)
        duration_row.Add(wx.StaticText(panel, label="录制时长（分钟）"), 0, wx.ALIGN_CENTER_VERTICAL | wx.RIGHT, 8)
        self.duration = wx.SpinCtrl(panel, min=1, max=1440, initial=int(self.settings["duration_minutes"]))
        duration_row.Add(self.duration)
        layout.Add(duration_row, 0, wx.ALL, 8)
        layout.Add(wx.StaticText(panel, label="保存为 MP3"), 0, wx.LEFT, 8)
        path_row = wx.BoxSizer(wx.HORIZONTAL)
        self.path = wx.TextCtrl(panel, value=str(suggested_path(self.settings["folder"])))
        path_row.Add(self.path, 1, wx.RIGHT, 6)
        browse = wx.Button(panel, label="选择保存位置...")
        path_row.Add(browse)
        layout.Add(path_row, 0, wx.EXPAND | wx.ALL, 8)
        buttons = wx.BoxSizer(wx.HORIZONTAL)
        self.start_button = wx.Button(panel, label="开始录音")
        self.pause_button = wx.Button(panel, label="暂停录音")
        self.resume_button = wx.Button(panel, label="继续录音")
        self.stop_button = wx.Button(panel, label="停止并保存")
        self.pause_button.Disable()
        self.resume_button.Disable()
        self.stop_button.Disable()
        buttons.Add(self.start_button, 0, wx.RIGHT, 8)
        buttons.Add(self.pause_button, 0, wx.RIGHT, 8)
        buttons.Add(self.resume_button, 0, wx.RIGHT, 8)
        buttons.Add(self.stop_button)
        layout.Add(buttons, 0, wx.ALL, 8)
        settings_button = wx.Button(panel, label="设置全局快捷键...")
        layout.Add(settings_button, 0, wx.ALL, 8)
        self.shortcut_summary = wx.StaticText(panel, label="")
        layout.Add(self.shortcut_summary, 0, wx.EXPAND | wx.LEFT | wx.RIGHT, 8)
        self.status = wx.StaticText(panel, label="未开始录音")
        self.status.SetName("录音状态")
        layout.Add(self.status, 0, wx.EXPAND | wx.ALL, 8)
        panel.SetSizer(layout)
        self.mode.Bind(wx.EVT_RADIOBOX, self._mode_changed)
        self.device.Bind(wx.EVT_CHOICE, self._save_settings)
        self.duration.Bind(wx.EVT_SPINCTRL, self._save_settings)
        browse.Bind(wx.EVT_BUTTON, self._browse)
        self.start_button.Bind(wx.EVT_BUTTON, self._start)
        self.pause_button.Bind(wx.EVT_BUTTON, self._pause)
        self.resume_button.Bind(wx.EVT_BUTTON, self._resume)
        self.stop_button.Bind(wx.EVT_BUTTON, self._stop)
        settings_button.Bind(wx.EVT_BUTTON, self._shortcut_settings)
        self.Bind(wx.EVT_CLOSE, self._close)
        self.Bind(wx.EVT_CHAR_HOOK, self._key)
        self.timer = wx.Timer(self)
        self.Bind(wx.EVT_TIMER, self._tick, self.timer)
        self.timer.Start(1000)
        self._mode_changed(None)
        self._refresh_shortcut_summary()

    def _key(self, event):
        if event.GetKeyCode() == wx.WXK_BACK and not isinstance(wx.Window.FindFocus(), wx.TextCtrl):
            self.Hide()
        else:
            event.Skip()

    def _mode_changed(self, _event):
        mode = ("mic", "system", "tab")[self.mode.GetSelection()]
        try:
            self.devices = [] if mode == "tab" else input_devices(mode)
        except Exception as exc:
            self.devices = []
            self.status.SetLabel("读取录音设备失败：" + str(exc))
        self.device.SetItems([d.name for d in self.devices])
        self.device.Enable(mode != "tab")
        if self.devices:
            selected = next((i for i, device in enumerate(self.devices)
                             if device.id == self.settings["device_id"]), 0)
            self.device.SetSelection(selected)
        if mode == "tab":
            self.status.SetLabel("开始后请在 Chrome 中选择标签页并分享音频。")
        elif not self.devices:
            self.status.SetLabel("没有可用的录音设备。")
        else:
            self.status.SetLabel("未开始录音")
        if _event is not None:
            self._save_settings(None)

    def _save_settings(self, _event):
        self.settings["mode"] = ("mic", "system", "tab")[self.mode.GetSelection()]
        index = self.device.GetSelection()
        self.settings["device_id"] = self.devices[index].id if index != wx.NOT_FOUND else ""
        self.settings["duration_minutes"] = self.duration.GetValue()
        self.settings["folder"] = str(Path(self.path.GetValue()).parent)
        config.save()

    def _refresh_shortcut_summary(self):
        manager = self.GetParent()._recorder_hotkeys
        self.shortcut_summary.SetLabel("全局快捷键：\n" + "\n".join(
            f"{ACTION_LABELS[action]} {hotkey_name(manager.current[action])}" for action in ACTIONS
        ))
        if manager.startup_errors:
            self.status.SetLabel("快捷键注册失败，请重新设置：" + "；".join(manager.startup_errors))

    def _shortcut_settings(self, _event):
        with ShortcutSettingsDialog(self, self.GetParent()._recorder_hotkeys) as dialog:
            if dialog.ShowModal() == wx.ID_OK:
                self._refresh_shortcut_summary()

    def _browse(self, _event):
        current = Path(self.path.GetValue())
        with wx.FileDialog(self, "保存录音", defaultDir=str(current.parent), defaultFile=current.name,
                           wildcard="MP3 音频 (*.mp3)|*.mp3", style=wx.FD_SAVE | wx.FD_OVERWRITE_PROMPT) as dialog:
            if dialog.ShowModal() == wx.ID_OK:
                self.path.SetValue(dialog.GetPath())
                self._save_settings(None)

    def _start(self, _event):
        if self.session and not self.session.done_event.is_set():
            return
        mode = ("mic", "system", "tab")[self.mode.GetSelection()]
        index = self.device.GetSelection()
        if mode != "tab" and index == wx.NOT_FOUND:
            wx.MessageBox("没有选中可用的录音设备。", "飞船阅读录音机", wx.OK | wx.ICON_ERROR, self)
            return
        try:
            self._save_settings(None)
            self.session = RecorderSession(
                mode, self.path.GetValue(), self.duration.GetValue(),
                self.devices[index].id if mode != "tab" else None,
                on_update=lambda state, message: wx.CallAfter(self._update, state, message),
            )
            self.session.start()
        except Exception as exc:
            self.session = None
            wx.MessageBox(str(exc), "无法开始录音", wx.OK | wx.ICON_ERROR, self)
            return
        self.mode.Disable()
        self.device.Disable()
        self.duration.Disable()
        self.path.Disable()
        self.start_button.Disable()
        self.pause_button.Disable()
        self.resume_button.Disable()
        self.stop_button.Enable()
        self.status.SetLabel("正在启动录音...")

    def _pause(self, _event):
        if self.session and self.session.pause():
            self.pause_button.Disable()
            self.resume_button.Enable()

    def _resume(self, _event):
        if self.session and self.session.resume():
            self.resume_button.Disable()
            self.pause_button.Enable()

    def _stop(self, _event):
        if self.session and not self.session.done_event.is_set():
            self.session.stop()
            self.status.SetLabel("正在停止并保存录音...")
            self.stop_button.Disable()
            self.pause_button.Disable()
            self.resume_button.Disable()

    def _tick(self, _event):
        if self.session and self.session.started is not None and not self.session.done_event.is_set() and not self.session.stop_event.is_set():
            seconds = int(self.session.active_elapsed())
            if self.session.mode != "tab" or self.session._browser_ready:
                if not self.session.paused:
                    self.status.SetLabel(f"录音中，已录制 {seconds // 60} 分 {seconds % 60} 秒")

    def _update(self, state, message):
        if self.IsBeingDeleted():
            return
        if state in ("waiting", "recording", "paused"):
            self.status.SetLabel(message)
            self.pause_button.Enable(state == "recording")
            self.resume_button.Enable(state == "paused")
            return
        result_label = "录音已保存：" + message if state == "done" else "录音失败：" + message
        self.mode.Enable()
        self.duration.Enable()
        self.path.Enable()
        self.start_button.Enable()
        self.stop_button.Disable()
        self.pause_button.Disable()
        self.resume_button.Disable()
        self._mode_changed(None)
        self.status.SetLabel(result_label)

    def _close(self, event):
        if event.CanVeto():
            self.Hide()
            event.Veto()
        else:
            self.timer.Stop()
            event.Skip()


def open_recorder(parent):
    window = getattr(parent, "_recorder_window", None)
    if window is None or window.IsBeingDeleted():
        window = parent._recorder_window = RecorderWindow(parent)
    window.Show()
    window.Raise()
    window.mode.SetFocus()


class ShortcutSettingsDialog(wx.Dialog):
    """Tab through modifiers, arrow through keys, Space checks one key."""

    def __init__(self, parent, manager):
        super().__init__(parent, title="设置录音机全局快捷键", size=(470, 540))
        self.manager = manager
        panel = wx.Panel(self)
        layout = wx.BoxSizer(wx.VERTICAL)
        layout.Add(wx.StaticText(panel, label="选择要设置的录音操作"), 0, wx.ALL, 8)
        self.action = wx.Choice(panel, choices=[ACTION_LABELS[action] for action in ACTIONS])
        self.action.SetSelection(0)
        layout.Add(self.action, 0, wx.EXPAND | wx.LEFT | wx.RIGHT, 8)
        layout.Add(wx.StaticText(panel, label="用 Tab 选择组合键，按空格勾选"), 0, wx.ALL, 8)
        self.modifiers = []
        for label, bit in MODIFIER_CHOICES:
            checkbox = wx.CheckBox(panel, label=label)
            layout.Add(checkbox, 0, wx.LEFT | wx.BOTTOM, 8)
            self.modifiers.append((checkbox, bit))
        layout.Add(wx.StaticText(panel, label="用上下光标找主键，按空格选中；不使用可禁用该操作的快捷键"), 0, wx.ALL, 8)
        self.keys = wx.CheckListBox(panel, choices=KEY_CHOICES)
        layout.Add(self.keys, 1, wx.EXPAND | wx.LEFT | wx.RIGHT, 8)
        row = wx.BoxSizer(wx.HORIZONTAL)
        confirm = wx.Button(panel, wx.ID_OK, "确认")
        cancel = wx.Button(panel, wx.ID_CANCEL, "取消")
        row.Add(confirm, 0, wx.RIGHT, 8)
        row.Add(cancel)
        layout.Add(row, 0, wx.ALL, 8)
        panel.SetSizer(layout)
        outer = wx.BoxSizer(wx.VERTICAL)
        outer.Add(panel, 1, wx.EXPAND)
        self.SetSizer(outer)
        self.action.Bind(wx.EVT_CHOICE, self._load_action)
        self.keys.Bind(wx.EVT_SET_FOCUS, self._focus_keys)
        self.keys.Bind(wx.EVT_CHECKLISTBOX, self._check_one)
        confirm.Bind(wx.EVT_BUTTON, self._confirm)
        self._load_action(None)
        self.action.SetFocus()

    def _load_action(self, _event):
        action = ACTIONS[self.action.GetSelection()]
        combo = self.manager.current[action]
        mods, key = combo if combo else (wx.MOD_CONTROL | wx.MOD_ALT, DEFAULT_KEYS[action])
        for checkbox, bit in self.modifiers:
            checkbox.SetValue(bool(mods & bit))
        for index in range(len(KEY_CHOICES)):
            self.keys.Check(index, KEY_CHOICES[index] == key)
        self._selected_key_index = KEY_CHOICES.index(key)
        if _event is None:
            self.keys.SetSelection(self._selected_key_index)

    def _focus_keys(self, event):
        self.keys.SetSelection(self._selected_key_index)
        event.Skip()

    def _check_one(self, event):
        selected = event.GetInt()
        if self.keys.IsChecked(selected):
            for index in range(len(KEY_CHOICES)):
                if index != selected:
                    self.keys.Check(index, False)

    def _confirm(self, _event):
        checked = self.keys.GetCheckedItems()
        if len(checked) != 1:
            wx.MessageBox("请选择一个主键并按空格选中。", "快捷键设置", wx.OK | wx.ICON_ERROR, self)
            return
        key = KEY_CHOICES[checked[0]]
        mods = sum(bit for checkbox, bit in self.modifiers if checkbox.GetValue())
        combo = None if key == "不使用" else (mods, key)
        try:
            self.manager.apply(ACTIONS[self.action.GetSelection()], combo)
        except Exception as exc:
            wx.MessageBox(str(exc), "无法设置快捷键", wx.OK | wx.ICON_ERROR, self)
            return
        self.EndModal(wx.ID_OK)
