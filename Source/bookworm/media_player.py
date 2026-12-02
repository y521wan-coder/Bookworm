# coding: utf-8
"""Shared, keyboard accessible libVLC audio playback."""

from __future__ import annotations

import os
import sys
import threading
from pathlib import Path

import wx


def engine_directory() -> Path:
    if getattr(sys, "frozen", False):
        root = Path(sys._MEIPASS) / "vlc"
    else:
        root = Path(__file__).resolve().parents[2] / "Build_Tools" / "vlc-3.0.23"
    if not (root / "libvlc.dll").is_file() or not (root / "plugins").is_dir():
        raise RuntimeError("缺少内置播放器引擎，请使用完整绿色版文件夹运行。")
    return root


def load_vlc():
    root = engine_directory()
    os.environ["PYTHON_VLC_LIB_PATH"] = str(root / "libvlc.dll")
    os.environ["PYTHON_VLC_MODULE_PATH"] = str(root / "plugins")
    os.environ["VLC_PLUGIN_PATH"] = str(root / "plugins")
    if hasattr(os, "add_dll_directory"):
        # Keep the handle alive while libVLC and its plugins are in use.
        global _dll_directory
        _dll_directory = os.add_dll_directory(str(root))
    import vlc
    return vlc


class LibVlcPlayer:
    def __init__(self, on_finished=None, on_error=None):
        self.vlc = load_vlc()
        self.instance = self.vlc.Instance("--no-video", "--quiet")
        if self.instance is None:
            raise RuntimeError("无法初始化内置播放器引擎。")
        self.player = self.instance.media_player_new()
        self.media = None
        self.on_finished = on_finished
        self.on_error = on_error
        self.closed = False
        manager = self.player.event_manager()
        manager.event_attach(self.vlc.EventType.MediaPlayerEndReached, self._finished)
        manager.event_attach(self.vlc.EventType.MediaPlayerEncounteredError, self._error)

    def _finished(self, _event):
        if not self.closed and self.on_finished:
            wx.CallAfter(self._dispatch_finished)

    def _dispatch_finished(self):
        if not self.closed and self.on_finished:
            self.on_finished()

    def _error(self, _event):
        if not self.closed and self.on_error:
            wx.CallAfter(self._dispatch_error)

    def _dispatch_error(self):
        if not self.closed and self.on_error:
            self.on_error()

    def Load(self, path):
        path = Path(path)
        if not path.is_file():
            return False
        return self._set_media(self.instance.media_new_path(str(path)))

    def LoadStream(self, url):
        from bookworm.radio import stream_url

        url = stream_url(url)
        if not url:
            return False
        media = self.instance.media_new_location(url)
        if media is not None and url.lower().startswith(("https://", "http://")):
            media.add_option(":http-user-agent=FeichuanToolbox-Radio/1.0")
        return self._set_media(media)

    def _set_media(self, media):
        if media is None:
            return False
        self.player.set_media(media)
        if self.media is not None:
            self.media.release()
        self.media = media
        return True

    def decoded_audio(self):
        stats = self.vlc.MediaStats()
        if self.media and self.media.get_stats(stats):
            return stats.decoded_audio
        return 0

    def Play(self):
        return self.player.play() == 0

    def Stop(self):
        self.player.stop()

    def Pause(self):
        self.player.set_pause(1)

    def Resume(self):
        self.player.set_pause(0)

    def GetState(self):
        return self.player.get_state()

    def volume_change(self, amount):
        current = max(0, self.player.audio_get_volume())
        volume = max(0, min(100, current + amount))
        self.player.audio_set_volume(volume)
        return volume

    def seek(self, seconds):
        current = self.player.get_time()
        length = self.player.get_length()
        if current < 0:
            return None
        target = max(0, current + seconds * 1000)
        if length > 0:
            target = min(target, length)
        self.player.set_time(target)
        return target // 1000

    def set_rate(self, rate):
        return self.player.set_rate(rate) == 0

    def close(self):
        if self.closed:
            return
        self.closed = True
        self.player.stop()
        self.player.release()
        if self.media is not None:
            self.media.release()
            self.media = None
        self.instance.release()


class MediaPlayerDialog(wx.Dialog):
    """Single-file player for online music and forum attachments."""

    def __init__(self, parent, path, title="内置播放器", next_track=None):
        super().__init__(parent, title=title, size=(530, 125))
        self.path = Path(path)
        self.next_track = next_track
        self.player = LibVlcPlayer(self._finished, self._failed)
        self.jump_seconds = 10
        panel = wx.Panel(self)
        layout = wx.BoxSizer(wx.VERTICAL)
        self.status = wx.StaticText(panel, label=f"正在播放：{self.path.name}")
        layout.Add(self.status, 0, wx.EXPAND | wx.ALL, 12)
        close = wx.Button(panel, wx.ID_CLOSE, "关闭播放器")
        layout.Add(close, 0, wx.ALIGN_RIGHT | wx.ALL, 12)
        panel.SetSizer(layout)
        outer = wx.BoxSizer(wx.VERTICAL)
        outer.Add(panel, 1, wx.EXPAND)
        self.SetSizer(outer)
        self.Bind(wx.EVT_CHAR_HOOK, self._key)
        close.Bind(wx.EVT_CONTEXT_MENU, self._menu)
        close.Bind(wx.EVT_BUTTON, lambda event: self.Close())
        self.Bind(wx.EVT_CLOSE, self._close)
        if not self.player.Load(self.path) or not self.player.Play():
            self.status.SetLabel("无法播放此文件。")
        close.SetFocus()

    def _key(self, event):
        if event.HasAnyModifiers():
            event.Skip()
            return
        key = event.GetKeyCode()
        if key == wx.WXK_BACK:
            focused = wx.Window.FindFocus()
            if isinstance(focused, wx.TextCtrl) and focused.IsEditable():
                event.Skip()
                return
            self.Close()
        elif key == wx.WXK_UP:
            self.status.SetLabel(f"音量 {self.player.volume_change(5)}%")
        elif key == wx.WXK_DOWN:
            self.status.SetLabel(f"音量 {self.player.volume_change(-5)}%")
        elif key in (wx.WXK_LEFT, wx.WXK_RIGHT):
            seconds = self.player.seek(-self.jump_seconds if key == wx.WXK_LEFT else self.jump_seconds)
            self.status.SetLabel("正在缓冲。" if seconds is None else f"播放位置 {seconds // 60} 分 {seconds % 60} 秒")
        elif key == wx.WXK_SPACE:
            if self.player.GetState() == self.player.vlc.State.Paused:
                self.player.Resume()
                self.status.SetLabel("继续播放。")
            else:
                self.player.Pause()
                self.status.SetLabel("播放已暂停。")
        elif key == wx.WXK_MENU or (key == wx.WXK_F10 and event.ShiftDown()):
            self._menu(event)
        else:
            event.Skip()

    def _menu(self, _event):
        menu = wx.Menu()
        for label, rate in (("0.75 倍速", .75), ("正常速度", 1.0), ("1.25 倍速", 1.25), ("1.5 倍速", 1.5), ("2 倍速", 2.0)):
            item = menu.Append(wx.ID_ANY, label)
            menu.Bind(wx.EVT_MENU, lambda event, value=rate: self._rate(value), item)
        menu.AppendSeparator()
        for seconds in (5, 10, 30, 60):
            item = menu.Append(wx.ID_ANY, f"左右键跳播 {seconds} 秒")
            menu.Bind(wx.EVT_MENU, lambda event, value=seconds: self._jump(value), item)
        self.PopupMenu(menu)
        menu.Destroy()

    def _rate(self, value):
        self.status.SetLabel(f"播放速度 {value} 倍。" if self.player.set_rate(value) else "无法调整播放速度。")

    def _jump(self, value):
        self.jump_seconds = value
        self.status.SetLabel(f"左右键跳播 {value} 秒。")

    def _finished(self):
        if self.next_track is None:
            self.status.SetLabel("播放结束。")
            return
        self.status.SetLabel("正在加载下一首...")
        def load_next():
            try:
                path = self.next_track()
                error = None
            except Exception as exc:
                path, error = None, str(exc)
            wx.CallAfter(self._play_next, path, error)
        threading.Thread(target=load_next, daemon=True).start()

    def _play_next(self, path, error):
        if self.player.closed:
            return
        if error:
            self.status.SetLabel(f"下一首加载失败：{error}")
        elif path is None:
            self.status.SetLabel("歌单播放结束。")
        elif self.player.Load(path) and self.player.Play():
            self.path = Path(path)
            self.status.SetLabel(f"正在播放：{self.path.name}")
        else:
            self.status.SetLabel("下一首播放失败。")

    def _failed(self):
        self.status.SetLabel("播放失败，请检查文件格式。")

    def _close(self, event):
        self.player.close()
        event.Skip()


def open_media_player(parent, path, title="内置播放器", next_track=None):
    try:
        with MediaPlayerDialog(parent, path, title, next_track=next_track) as dialog:
            dialog.ShowModal()
    except (OSError, RuntimeError) as exc:
        wx.MessageBox(str(exc), title, wx.OK | wx.ICON_ERROR, parent)
