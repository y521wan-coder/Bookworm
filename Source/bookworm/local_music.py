# coding: utf-8
"""Local audio browsing and timed playback for the music window."""

from __future__ import annotations

import random
import re
from pathlib import Path

import wx

from bookworm import paths
from bookworm.media_player import LibVlcPlayer


AUDIO_EXTENSIONS = {".wav", ".mp3", ".flac", ".m4a", ".wma", ".ogg", ".aac", ".ape", ".alac", ".opus", ".aiff", ".midi"}


def list_local_tracks(folder: Path) -> list[Path]:
    """List supported files in this folder only, in natural filename order."""
    if not folder.is_dir():
        raise ValueError("请选择存在的音乐文件夹。")

    def natural_key(path: Path):
        return tuple((0, int(part)) if part.isdigit() else (1, part.casefold())
                     for part in re.split(r"(\d+)", path.name))

    return sorted((path for path in folder.iterdir()
                   if path.is_file() and path.suffix.lower() in AUDIO_EXTENSIONS),
                  key=natural_key)


def play_order(count: int, selected: int, mode: str, rng=None) -> list[int]:
    if not 0 <= selected < count:
        raise ValueError("请先选择一首歌曲。")
    if mode == "single":
        return [selected]
    if mode == "sequential":
        return list(range(selected, count))
    if mode == "random":
        remaining = [index for index in range(count) if index != selected]
        (rng or random).shuffle(remaining)
        return [selected, *remaining]
    raise ValueError("未知的播放方式。")


def schedule_minutes(start_text: str, duration_text: str) -> tuple[int, int | None]:
    start_text, duration_text = start_text.strip(), duration_text.strip()
    if not start_text:
        start_text = "0"
    if not start_text.isdecimal() or not 0 <= int(start_text) <= 1440:
        raise ValueError("开始播放前等待时间请输入 0 到 1440 分钟。")
    if duration_text and (not duration_text.isdecimal() or not 1 <= int(duration_text) <= 1440):
        raise ValueError("播放时长请输入 1 到 1440 分钟，留空表示不定时暂停。")
    return int(start_text), int(duration_text) if duration_text else None


class LocalMusicDialog(wx.Dialog):
    def __init__(self, parent):
        super().__init__(parent, title="本地音乐", size=(820, 620),
                         style=wx.DEFAULT_DIALOG_STYLE | wx.RESIZE_BORDER)
        self.folder = None
        self.tracks: list[Path] = []
        self._queue: list[int] = []
        self._start_timer = None
        self._duration_timer = None
        self._playback_generation = 0
        self.jump_seconds = 10

        panel = wx.Panel(self)
        layout = wx.BoxSizer(wx.VERTICAL)
        row = wx.BoxSizer(wx.HORIZONTAL)
        self.folder_text = wx.TextCtrl(panel, style=wx.TE_READONLY)
        self.folder_text.SetName("本地音乐文件夹")
        choose = wx.Button(panel, label="选择文件夹...")
        load = wx.Button(panel, label="加载列表")
        row.Add(self.folder_text, 1, wx.RIGHT, 8)
        row.Add(choose, 0, wx.RIGHT, 8)
        row.Add(load)
        layout.Add(row, 0, wx.EXPAND | wx.ALL, 10)
        self.track_list = wx.ListBox(panel, style=wx.LB_SINGLE)
        self.track_list.SetName("本地歌曲列表")
        layout.Add(self.track_list, 1, wx.EXPAND | wx.LEFT | wx.RIGHT, 10)
        self.status = wx.StaticText(panel, label="选择文件夹并加载列表；回车播放，菜单键选择播放方式。")
        self.status.SetName("本地音乐状态")
        layout.Add(self.status, 0, wx.ALL, 10)
        controls = wx.BoxSizer(wx.HORIZONTAL)
        self.pause_button = wx.Button(panel, label="暂停或继续")
        self.playback_control = wx.Button(panel, label="播放控制")
        self.playback_control.SetName("播放控制：上下调音量，左右跳播，空格暂停或继续，菜单键打开选项")
        stop = wx.Button(panel, label="停止播放")
        timer = wx.Button(panel, label="定时播放...")
        close = wx.Button(panel, wx.ID_CLOSE, "关闭")
        for button in (self.playback_control, self.pause_button, stop, timer):
            controls.Add(button, 0, wx.RIGHT, 8)
        controls.AddStretchSpacer()
        controls.Add(close)
        layout.Add(controls, 0, wx.EXPAND | wx.LEFT | wx.RIGHT | wx.BOTTOM, 10)
        panel.SetSizer(layout)
        outer = wx.BoxSizer(wx.VERTICAL)
        outer.Add(panel, 1, wx.EXPAND)
        self.SetSizer(outer)

        self.player = None
        choose.Bind(wx.EVT_BUTTON, self._choose_folder)
        load.Bind(wx.EVT_BUTTON, self._load_list)
        self.track_list.Bind(wx.EVT_CHAR_HOOK, self._on_list_key)
        self.track_list.Bind(wx.EVT_CONTEXT_MENU, self._show_context_menu)
        self.track_list.Bind(wx.EVT_LISTBOX_DCLICK, lambda event: self._begin("single"))
        self.pause_button.Bind(wx.EVT_BUTTON, self._toggle_pause)
        self.playback_control.Bind(wx.EVT_CONTEXT_MENU, self._show_playback_menu)
        stop.Bind(wx.EVT_BUTTON, lambda event: self._stop())
        timer.Bind(wx.EVT_BUTTON, self._schedule)
        close.Bind(wx.EVT_BUTTON, lambda event: self.Close())
        self.Bind(wx.EVT_CLOSE, self._on_close)
        self.Bind(wx.EVT_CHAR_HOOK, self._on_dialog_key)
        self._restore_folder()
        self.CentreOnParent()

    def _restore_folder(self):
        try:
            saved = paths.data_path("local_music_folder.txt").read_text(encoding="utf-8").strip()
        except OSError:
            return
        if not saved:
            return
        folder = Path(saved)
        self.folder = folder
        self.folder_text.SetValue(str(folder))
        self._load_list(None)

    def _choose_folder(self, event):
        with wx.DirDialog(self, "选择本地音乐文件夹",
                          defaultPath=str(self.folder or Path.home())) as dialog:
            if dialog.ShowModal() != wx.ID_OK:
                return
            self.folder = Path(dialog.GetPath())
        self.folder_text.SetValue(str(self.folder))
        self._load_list(event)

    def _load_list(self, event):
        if self.folder is None:
            self.status.SetLabel("请先选择音乐文件夹。")
            return
        self._stop()
        try:
            self.tracks = list_local_tracks(self.folder)
        except (OSError, ValueError) as exc:
            self.tracks = []
            self.track_list.Clear()
            self.status.SetLabel("文件夹空。请重新选择本地音乐文件夹。")
            return
        self.track_list.Set([track.stem for track in self.tracks])
        if self.tracks:
            self.track_list.SetSelection(0)
            self.track_list.SetFocus()
        self.status.SetLabel(f"已加载 {len(self.tracks)} 首本地歌曲。" if self.tracks else "文件夹空。请重新选择本地音乐文件夹。")
        try:
            paths.data_path("local_music_folder.txt").write_text(str(self.folder), encoding="utf-8")
        except OSError:
            pass

    def _on_list_key(self, event):
        key = event.GetKeyCode()
        if key in (wx.WXK_RETURN, wx.WXK_NUMPAD_ENTER) and not event.HasAnyModifiers():
            self._begin("single")
            return
        if key == wx.WXK_MENU or (key == wx.WXK_F10 and event.ShiftDown()):
            self._show_context_menu(event)
            return
        event.Skip()

    def _on_dialog_key(self, event):
        key = event.GetKeyCode()
        if key == wx.WXK_BACK and not event.HasAnyModifiers():
            focused = wx.Window.FindFocus()
            if isinstance(focused, wx.TextCtrl) and focused.IsEditable():
                event.Skip()
                return
            self.Close()
            return
        if self.player is not None and wx.Window.FindFocus() == self.playback_control and not event.HasAnyModifiers():
            if key == wx.WXK_UP:
                self.status.SetLabel(f"音量 {self.player.volume_change(5)}%")
                return
            if key == wx.WXK_DOWN:
                self.status.SetLabel(f"音量 {self.player.volume_change(-5)}%")
                return
            if key in (wx.WXK_LEFT, wx.WXK_RIGHT):
                position = self.player.seek(-self.jump_seconds if key == wx.WXK_LEFT else self.jump_seconds)
                self.status.SetLabel("正在缓冲。" if position is None else f"播放位置 {position // 60} 分 {position % 60} 秒")
                return
            if key == wx.WXK_SPACE:
                self._toggle_pause(event)
                return
            if key == wx.WXK_MENU:
                self._show_playback_menu(event)
                return
        event.Skip()

    def _show_playback_menu(self, event):
        if self.player is None:
            return
        menu = wx.Menu()
        for label, rate in (("0.75 倍速", .75), ("正常速度", 1.0), ("1.25 倍速", 1.25), ("1.5 倍速", 1.5), ("2 倍速", 2.0)):
            item = menu.Append(wx.ID_ANY, label)
            menu.Bind(wx.EVT_MENU, lambda evt, value=rate: self._set_rate(value), item)
        menu.AppendSeparator()
        for seconds in (5, 10, 30, 60):
            item = menu.Append(wx.ID_ANY, f"左右键跳播 {seconds} 秒")
            menu.Bind(wx.EVT_MENU, lambda evt, value=seconds: self._set_jump(value), item)
        next_item = menu.Append(wx.ID_ANY, "下一首")
        menu.Bind(wx.EVT_MENU, lambda evt: self._play_next(), next_item)
        self.playback_control.PopupMenu(menu)
        menu.Destroy()

    def _set_rate(self, value):
        self.status.SetLabel(f"播放速度 {value} 倍。" if self.player.set_rate(value) else "无法调整播放速度。")

    def _set_jump(self, value):
        self.jump_seconds = value
        self.status.SetLabel(f"左右键跳播 {value} 秒。")

    def _show_context_menu(self, event):
        if self.track_list.GetSelection() == wx.NOT_FOUND:
            return
        menu = wx.Menu()
        for label, mode in (("从当前歌曲顺序播放", "sequential"),
                            ("从当前歌曲随机播放", "random")):
            item = menu.Append(wx.ID_ANY, label)
            menu.Bind(wx.EVT_MENU, lambda evt, selected_mode=mode: self._begin(selected_mode), item)
        menu.AppendSeparator()
        timed = menu.Append(wx.ID_ANY, "定时播放...")
        menu.Bind(wx.EVT_MENU, self._schedule, timed)
        self.track_list.PopupMenu(menu)
        menu.Destroy()

    def _cancel_timers(self):
        for timer in (self._start_timer, self._duration_timer):
            if timer is not None:
                timer.Stop()
        self._start_timer = self._duration_timer = None

    def _stop(self):
        self._playback_generation += 1
        self._cancel_timers()
        self._queue.clear()
        if self.player is not None:
            self.player.close()
            self.player = None
        self.status.SetLabel("播放已停止。")

    def _begin(self, mode: str, start_delay=0, duration=None):
        selected = self.track_list.GetSelection()
        try:
            order = play_order(len(self.tracks), selected, mode)
        except ValueError as exc:
            self.status.SetLabel(str(exc))
            return
        self._stop()
        try:
            self.player = LibVlcPlayer(self._on_finished, self._on_playback_error)
        except (OSError, RuntimeError) as exc:
            wx.MessageBox(str(exc), "内置播放器", wx.OK | wx.ICON_ERROR, self)
            return
        self._queue = order
        generation = self._playback_generation
        if start_delay:
            self.status.SetLabel(f"将在 {start_delay} 分钟后开始播放。")
            self._start_timer = wx.CallLater(start_delay * 60_000, self._start_scheduled, generation, duration)
        else:
            self._start_scheduled(generation, duration)

    def _start_scheduled(self, generation, duration):
        if generation != self._playback_generation:
            return
        started = self._play_next()
        if started and duration is not None:
            self._duration_timer = wx.CallLater(duration * 60_000, self._pause_at_limit, generation)

    def _play_next(self):
        while self._queue:
            index = self._queue.pop(0)
            track = self.tracks[index]
            if self.player.Load(str(track)) and self.player.Play():
                self.track_list.SetSelection(index)
                self.track_list.EnsureVisible(index)
                self.status.SetLabel(f"正在播放：{track.name}")
                self.playback_control.SetFocus()
                return True
            self.status.SetLabel(f"无法播放：{track.name}，尝试下一首。")
        self.status.SetLabel("当前播放列表已结束。")
        return False

    def _on_finished(self):
        if self._queue:
            wx.CallAfter(self._play_next)
        else:
            if self._duration_timer is not None:
                self._duration_timer.Stop()
                self._duration_timer = None
            self.status.SetLabel("当前播放列表已结束。")

    def _on_playback_error(self):
        self.status.SetLabel("当前歌曲播放失败，正在尝试下一首。")
        self._play_next()

    def _pause_at_limit(self, generation):
        if generation != self._playback_generation:
            return
        self._queue.clear()
        if self.player is not None:
            self.player.Pause()
        self.status.SetLabel("定时播放时长已到，已暂停。")

    def _toggle_pause(self, event):
        if self.player is None:
            return
        state = self.player.GetState()
        if state == self.player.vlc.State.Playing:
            self.player.Pause()
            self.status.SetLabel("播放已暂停。")
        elif state == self.player.vlc.State.Paused:
            self.player.Resume()
            self.status.SetLabel("继续播放。")

    def _schedule(self, event):
        if self.track_list.GetSelection() == wx.NOT_FOUND:
            self.status.SetLabel("请先选择一首歌曲。")
            return
        with wx.Dialog(self, title="定时播放", size=(460, 310)) as dialog:
            layout = wx.BoxSizer(wx.VERTICAL)
            layout.Add(wx.StaticText(dialog, label="开始播放前等待多少分钟（立即播放填 0）："), 0, wx.ALL, 10)
            start_input = wx.TextCtrl(dialog, value="0")
            start_input.SetName("开始播放前等待分钟数")
            layout.Add(start_input, 0, wx.EXPAND | wx.LEFT | wx.RIGHT, 10)
            layout.Add(wx.StaticText(dialog, label="开始播放后持续多少分钟（留空不定时暂停）："), 0, wx.ALL, 10)
            duration_input = wx.TextCtrl(dialog)
            duration_input.SetName("播放时长分钟数")
            layout.Add(duration_input, 0, wx.EXPAND | wx.LEFT | wx.RIGHT, 10)
            layout.Add(wx.StaticText(dialog, label="播放方式："), 0, wx.ALL, 10)
            mode_choice = wx.Choice(dialog, choices=["从当前歌曲顺序播放", "从当前歌曲随机播放"])
            mode_choice.SetName("定时播放方式")
            mode_choice.SetSelection(0)
            layout.Add(mode_choice, 0, wx.EXPAND | wx.LEFT | wx.RIGHT, 10)
            layout.Add(dialog.CreateSeparatedButtonSizer(wx.OK | wx.CANCEL), 0, wx.EXPAND | wx.ALL, 10)
            dialog.SetSizer(layout)
            start_input.SetFocus()
            if dialog.ShowModal() != wx.ID_OK:
                return
            try:
                start_delay, duration = schedule_minutes(start_input.GetValue(), duration_input.GetValue())
            except ValueError as exc:
                wx.MessageBox(str(exc), "定时播放", wx.OK | wx.ICON_ERROR, self)
                return
            mode = "sequential" if mode_choice.GetSelection() == 0 else "random"
        self._begin(mode, start_delay, duration)

    def _on_close(self, event):
        self._stop()
        event.Skip()
