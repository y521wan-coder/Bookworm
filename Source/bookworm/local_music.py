# coding: utf-8
"""Local media browsing and timed playback for the music window."""

from __future__ import annotations

import random
import re
from pathlib import Path

import wx

from bookworm import paths
from bookworm.media_player import open_media_player
from bookworm.background_window import forget, hide_to_tray


AUDIO_EXTENSIONS = {".wav", ".mp3", ".flac", ".m4a", ".wma", ".ogg", ".aac", ".ape", ".alac", ".opus", ".aiff", ".midi"}
VIDEO_EXTENSIONS = {".mp4", ".m4v", ".mkv", ".mov", ".avi", ".wmv", ".webm", ".flv", ".ts", ".mpeg", ".mpg", ".3gp"}
MEDIA_EXTENSIONS = AUDIO_EXTENSIONS | VIDEO_EXTENSIONS
MEDIA_WILDCARD = "可播放的音频和视频文件|" + ";".join(f"*{ext}" for ext in sorted(MEDIA_EXTENSIONS))


def list_local_tracks(folder: Path) -> list[Path]:
    """List supported files in this folder only, in natural filename order."""
    if not folder.is_dir():
        raise ValueError("请选择存在的音乐文件夹。")

    def natural_key(path: Path):
        return tuple((0, int(part)) if part.isdigit() else (1, part.casefold())
                     for part in re.split(r"(\d+)", path.name))

    return sorted((path for path in folder.iterdir()
                   if path.is_file() and path.suffix.lower() in MEDIA_EXTENSIONS),
                  key=natural_key)


def play_order(count: int, selected: int, mode: str, rng=None) -> list[int]:
    if not 0 <= selected < count:
        raise ValueError("请先选择一个播放文件。")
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
        self._start_timer = None
        self._playback_generation = 0

        panel = wx.Panel(self)
        layout = wx.BoxSizer(wx.VERTICAL)
        row = wx.BoxSizer(wx.HORIZONTAL)
        self.folder_text = wx.TextCtrl(panel, style=wx.TE_READONLY)
        self.folder_text.SetName("本地音乐文件夹")
        choose_file = wx.Button(panel, label="选择播放文件...")
        row.Add(self.folder_text, 1, wx.RIGHT, 8)
        row.Add(choose_file, 0, wx.RIGHT, 8)
        layout.Add(row, 0, wx.EXPAND | wx.ALL, 10)
        self.track_list = wx.ListBox(panel, style=wx.LB_SINGLE)
        self.track_list.SetName("本地播放文件列表")
        layout.Add(self.track_list, 1, wx.EXPAND | wx.LEFT | wx.RIGHT, 10)
        self.status = wx.StaticText(panel, label="选择播放文件；列表回车打开内置播放器，菜单键选择播放方式。")
        self.status.SetName("本地音乐状态")
        layout.Add(self.status, 0, wx.ALL, 10)
        controls = wx.BoxSizer(wx.HORIZONTAL)
        timer = wx.Button(panel, label="定时播放...")
        close = wx.Button(panel, wx.ID_CLOSE, "关闭")
        controls.Add(timer, 0, wx.RIGHT, 8)
        controls.AddStretchSpacer()
        controls.Add(close)
        layout.Add(controls, 0, wx.EXPAND | wx.LEFT | wx.RIGHT | wx.BOTTOM, 10)
        panel.SetSizer(layout)
        outer = wx.BoxSizer(wx.VERTICAL)
        outer.Add(panel, 1, wx.EXPAND)
        self.SetSizer(outer)

        choose_file.Bind(wx.EVT_BUTTON, self._choose_file)
        self.track_list.Bind(wx.EVT_CHAR_HOOK, self._on_list_key)
        self.track_list.Bind(wx.EVT_LISTBOX, self._remember_selection)
        self.track_list.Bind(wx.EVT_CONTEXT_MENU, self._show_context_menu)
        self.track_list.Bind(wx.EVT_LISTBOX_DCLICK, lambda event: self._begin("single"))
        timer.Bind(wx.EVT_BUTTON, self._schedule)
        close.Bind(wx.EVT_BUTTON, self._really_close)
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
        try:
            last_file = paths.data_path("local_music_last_file.txt").read_text(encoding="utf-8").strip()
        except OSError:
            last_file = ""
        selected_track = Path(last_file) if last_file and Path(last_file).parent == folder else None
        self._load_list(None, selected_track=selected_track)

    def _choose_file(self, event):
        with wx.FileDialog(self, "选择要播放的本地文件",
                           defaultDir=str(self.folder or Path.home()),
                           wildcard=MEDIA_WILDCARD,
                           style=wx.FD_OPEN | wx.FD_FILE_MUST_EXIST) as dialog:
            if dialog.ShowModal() != wx.ID_OK:
                return
            selected_track = Path(dialog.GetPath())
        if selected_track.suffix.lower() not in MEDIA_EXTENSIONS:
            self.status.SetLabel("请选择支持的音频或视频文件。")
            return
        self.folder = selected_track.parent
        self.folder_text.SetValue(str(self.folder))
        self._load_list(event, selected_track=selected_track)

    def _load_list(self, event, selected_track=None):
        if self.folder is None:
            self.status.SetLabel("请先选择音乐文件夹。")
            return
        self._cancel_scheduled()
        try:
            self.tracks = list_local_tracks(self.folder)
        except (OSError, ValueError):
            self.tracks = []
            self.track_list.Clear()
            self.status.SetLabel("文件夹空。请重新选择本地音乐文件夹。")
            return
        self.track_list.Set([track.name for track in self.tracks])
        if self.tracks:
            self.track_list.SetSelection(self.tracks.index(selected_track) if selected_track in self.tracks else 0)
            self.track_list.SetFocus()
        self.status.SetLabel(f"已加载 {len(self.tracks)} 个本地播放文件。" if self.tracks else "没有可播放的音频或视频文件，请重新选择。")
        self._remember_selection(None)

    def _remember_selection(self, event):
        if self.folder is None:
            if event is not None:
                event.Skip()
            return
        try:
            paths.data_path("local_music_folder.txt").write_text(str(self.folder), encoding="utf-8")
            selected = self.track_list.GetSelection()
            if 0 <= selected < len(self.tracks):
                paths.data_path("local_music_last_file.txt").write_text(str(self.tracks[selected]), encoding="utf-8")
        except OSError:
            pass
        if event is not None:
            event.Skip()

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
        if event.GetKeyCode() == wx.WXK_BACK and not event.HasAnyModifiers():
            focused = wx.Window.FindFocus()
            if isinstance(focused, wx.TextCtrl) and focused.IsEditable():
                event.Skip()
                return
            self._really_close()
            return
        event.Skip()

    def _show_context_menu(self, event):
        if self.track_list.GetSelection() == wx.NOT_FOUND:
            return
        menu = wx.Menu()
        for label, mode in (("从当前文件顺序播放", "sequential"),
                            ("从当前文件随机播放", "random")):
            item = menu.Append(wx.ID_ANY, label)
            menu.Bind(wx.EVT_MENU, lambda evt, selected_mode=mode: self._begin(selected_mode), item)
        menu.AppendSeparator()
        timed = menu.Append(wx.ID_ANY, "定时播放...")
        menu.Bind(wx.EVT_MENU, self._schedule, timed)
        self.track_list.PopupMenu(menu)
        menu.Destroy()

    def _cancel_scheduled(self):
        self._playback_generation += 1
        if self._start_timer is not None:
            self._start_timer.Stop()
            self._start_timer = None

    def _begin(self, mode: str, start_delay=0, duration=None):
        selected = self.track_list.GetSelection()
        try:
            order = play_order(len(self.tracks), selected, mode)
        except ValueError as exc:
            self.status.SetLabel(str(exc))
            return
        self._cancel_scheduled()
        tracks = [self.tracks[index] for index in order]
        generation = self._playback_generation
        if start_delay:
            self.status.SetLabel(f"将在 {start_delay} 分钟后开始播放。")
            self._start_timer = wx.CallLater(start_delay * 60_000, self._start_scheduled, generation, tracks, duration)
        else:
            self._start_scheduled(generation, tracks, duration)

    def _start_scheduled(self, generation, tracks, duration):
        if generation != self._playback_generation:
            return
        self._start_timer = None
        remaining = iter(tracks[1:])
        self.status.SetLabel("即将使用内置播放器播放。")
        open_media_player(self, tracks[0], "本地音乐播放器",
                          next_track=(lambda: next(remaining, None)) if len(tracks) > 1 else None,
                          pause_after_minutes=duration)
        self.status.SetLabel("已返回本地播放文件列表。")

    def _schedule(self, event):
        if self.track_list.GetSelection() == wx.NOT_FOUND:
            self.status.SetLabel("请先选择一个播放文件。")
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
            mode_choice = wx.Choice(dialog, choices=["从当前文件顺序播放", "从当前文件随机播放"])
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
        if event.CanVeto() and hide_to_tray(self, event):
            return
        self._cancel_scheduled()
        forget(self)
        event.Skip()

    def _really_close(self, event=None):
        self._cancel_scheduled()
        forget(self)
        self.Destroy()
