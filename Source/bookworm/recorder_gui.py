# coding: utf-8
"""Keyboard accessible recording controls."""
from __future__ import annotations

import time
from pathlib import Path

import wx

from bookworm import config
from bookworm.feedback_sounds import play_cue
from bookworm.recorder import RecorderSession, SCREEN_MODES, input_devices, suggested_path
from bookworm.recorder_hotkeys import ACTIONS, ACTION_LABELS, hotkey_name
from bookworm.background_window import hide_to_tray


MODE_VALUES = ("mic", "system", "screen_system", "screen_mic")


def normalize_mode(value):
    """Keep old configs loadable after browser-tab recording was removed."""
    return value if value in MODE_VALUES else "mic"


class RecorderWindow(wx.Frame):
    MODES = ("麦克风录音", "电脑全部声音内录", "电脑全部声音录屏", "麦克风声音录屏")
    CUE_SETTLE_SECONDS = 0.3

    def __init__(self, parent):
        super().__init__(parent, title="飞船工具箱录音机", size=(650, 530))
        self.session = None
        self.devices = []
        self.settings = config.conf["recorder"]
        saved_mode = normalize_mode(self.settings["mode"])
        if self.settings["mode"] != saved_mode:
            self.settings["mode"] = saved_mode
            config.save()
        panel = wx.Panel(self)
        layout = wx.BoxSizer(wx.VERTICAL)
        self.mode = wx.RadioBox(panel, label="录音或录屏来源", choices=self.MODES)
        self.mode.SetSelection(MODE_VALUES.index(saved_mode))
        layout.Add(self.mode, 0, wx.EXPAND | wx.ALL, 8)
        layout.Add(wx.StaticText(panel, label="录音设备"), 0, wx.LEFT, 8)
        self.device = wx.Choice(panel)
        layout.Add(self.device, 0, wx.EXPAND | wx.LEFT | wx.RIGHT | wx.BOTTOM, 8)
        duration_row = wx.BoxSizer(wx.HORIZONTAL)
        duration_row.Add(wx.StaticText(panel, label="录制时长（分钟）"), 0, wx.ALIGN_CENTER_VERTICAL | wx.RIGHT, 8)
        self.duration = wx.SpinCtrl(panel, min=1, max=1440, initial=int(self.settings["duration_minutes"]))
        duration_row.Add(self.duration)
        layout.Add(duration_row, 0, wx.ALL, 8)
        self.format_label = wx.StaticText(panel, label="保存为 MP3")
        layout.Add(self.format_label, 0, wx.LEFT, 8)
        path_row = wx.BoxSizer(wx.HORIZONTAL)
        self.path = wx.TextCtrl(panel, value=str(suggested_path(self.settings["folder"], saved_mode)))
        path_row.Add(self.path, 1, wx.RIGHT, 6)
        browse = wx.Button(panel, label="选择保存位置...")
        path_row.Add(browse)
        layout.Add(path_row, 0, wx.EXPAND | wx.ALL, 8)
        buttons = wx.BoxSizer(wx.HORIZONTAL)
        self.start_button = wx.Button(panel, label="开始录音")
        self.start_button.Hide()
        self.pause_button = wx.Button(panel, label="暂停录音")
        self.resume_button = wx.Button(panel, label="继续录音")
        self.stop_button = wx.Button(panel, label="停止并保存")
        self.pause_button.Disable()
        self.resume_button.Disable()
        self.stop_button.Disable()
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
            hide_to_tray(self)
        else:
            event.Skip()

    def _mode_changed(self, _event):
        mode = MODE_VALUES[self.mode.GetSelection()]
        suffix = ".mp4" if mode in SCREEN_MODES else ".mp3"
        self.format_label.SetLabel("保存为 MP4" if mode in SCREEN_MODES else "保存为 MP3")
        if _event is not None:
            current = Path(self.path.GetValue())
            if self.path.GetValue().strip():
                self.path.SetValue(str(current.with_suffix(suffix)))
        try:
            self.devices = input_devices(mode)
        except Exception as exc:
            self.devices = []
            self.status.SetLabel("读取录音设备失败：" + str(exc))
        self.device.SetItems([d.name for d in self.devices])
        self.device.Enable()
        if self.devices:
            selected = next((i for i, device in enumerate(self.devices)
                             if device.id == self.settings["device_id"]), 0)
            self.device.SetSelection(selected)
        if not self.devices:
            self.status.SetLabel("没有可用的录音设备。")
        else:
            self.status.SetLabel("未开始录屏" if mode in SCREEN_MODES else "未开始录音")
        if _event is not None:
            self._save_settings(None)

    def _save_settings(self, _event):
        self.settings["mode"] = MODE_VALUES[self.mode.GetSelection()]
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
        screen = MODE_VALUES[self.mode.GetSelection()] in SCREEN_MODES
        title = "保存录屏" if screen else "保存录音"
        wildcard = "MP4 视频 (*.mp4)|*.mp4" if screen else "MP3 音频 (*.mp3)|*.mp3"
        with wx.FileDialog(self, title, defaultDir=str(current.parent), defaultFile=current.name,
                           wildcard=wildcard, style=wx.FD_SAVE | wx.FD_OVERWRITE_PROMPT) as dialog:
            if dialog.ShowModal() == wx.ID_OK:
                self.path.SetValue(dialog.GetPath())
                self._save_settings(None)

    def _start(self, _event):
        if self.session and not self.session.done_event.is_set():
            return
        mode = MODE_VALUES[self.mode.GetSelection()]
        index = self.device.GetSelection()
        if index == wx.NOT_FOUND:
            play_cue("task_failure")
            wx.MessageBox("没有选中可用的录音设备。", "飞船工具箱录音机", wx.OK | wx.ICON_ERROR, self)
            return
        try:
            self._save_settings(None)
            self.session = RecorderSession(
                mode, self.path.GetValue(), self.duration.GetValue(),
                self.devices[index].id,
                on_update=lambda state, message: wx.CallAfter(self._update, state, message),
            )
            play_cue("recording_start", wait=True)
            time.sleep(self.CUE_SETTLE_SECONDS)
            self.session.start()
        except Exception as exc:
            self.session = None
            play_cue("task_failure")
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
        self.status.SetLabel("正在启动录屏..." if mode in SCREEN_MODES else "正在启动录音...")

    def _pause(self, _event):
        if self.session and self.session.pause():
            play_cue("recording_pause", wait=True)
            self.pause_button.Disable()
            self.resume_button.Enable()

    def _resume(self, _event):
        if (self.session and self.session.paused and
                not self.session.stop_event.is_set() and
                not self.session.done_event.is_set()):
            play_cue("recording_resume", wait=True)
            time.sleep(self.CUE_SETTLE_SECONDS)
        if self.session and self.session.resume():
            self.resume_button.Disable()
            self.pause_button.Enable()

    def _stop(self, _event):
        if self.session and not self.session.done_event.is_set():
            self.session.stop()
            screen = self.session.mode in SCREEN_MODES
            self.status.SetLabel("正在停止并保存录屏..." if screen else "正在停止并保存录音...")
            self.stop_button.Disable()
            self.pause_button.Disable()
            self.resume_button.Disable()

    def _tick(self, _event):
        if self.session and self.session.started is not None and not self.session.done_event.is_set() and not self.session.stop_event.is_set():
            seconds = int(self.session.active_elapsed())
            if not self.session.paused:
                label = "录屏中" if self.session.mode in SCREEN_MODES else "录音中"
                self.status.SetLabel(f"{label}，已录制 {seconds // 60} 分 {seconds % 60} 秒")

    def _update(self, state, message):
        if self.IsBeingDeleted():
            return
        if state == "done":
            play_cue("recording_saved")
        elif state == "error":
            play_cue("task_failure")
        if state in ("waiting", "recording", "paused"):
            self.status.SetLabel(message)
            self.pause_button.Enable(state == "recording")
            self.resume_button.Enable(state == "paused")
            return
        session = getattr(self, "session", None)
        screen = session is not None and session.mode in SCREEN_MODES
        kind = "录屏" if screen else "录音"
        result_label = kind + "已保存：" + message if state == "done" else kind + "失败：" + message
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
            if not hide_to_tray(self, event):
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


# Preserve the recorder dialog import while sharing the implementation.
from bookworm.global_hotkeys_gui import GlobalHotkeySettingsDialog as ShortcutSettingsDialog
