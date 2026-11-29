from __future__ import annotations

import math
import sys
import threading
import types
import urllib.request
from pathlib import Path

import numpy as np

from bookworm import recorder
from bookworm import recorder_hotkeys


def test_recorder_main_keys_cover_navigation_numpad_and_function_keys():
    import wx

    assert recorder_hotkeys.key_code("F24") == wx.WXK_F24
    assert recorder_hotkeys.key_code("Num8") == wx.WXK_NUMPAD8
    assert recorder_hotkeys.key_code("PageDown") == wx.WXK_PAGEDOWN
    assert recorder_hotkeys.key_code(";") == 0xBA
    assert len(recorder_hotkeys.KEY_CHOICES) == len(set(recorder_hotkeys.KEY_CHOICES))


def test_changing_recording_action_keeps_focus_on_action_choice():
    from types import SimpleNamespace
    from unittest.mock import Mock

    from bookworm.recorder_gui import ShortcutSettingsDialog

    keys = SimpleNamespace(Check=Mock(), SetSelection=Mock())
    dialog = SimpleNamespace(
        action=SimpleNamespace(GetSelection=lambda: 0),
        manager=SimpleNamespace(current={"start": None}),
        modifiers=[(SimpleNamespace(SetValue=Mock()), bit)
                   for _, bit in recorder_hotkeys.MODIFIER_CHOICES],
        keys=keys,
    )
    ShortcutSettingsDialog._load_action(dialog, object())
    keys.SetSelection.assert_not_called()
    assert dialog._selected_key_index == recorder_hotkeys.KEY_CHOICES.index("R")


def test_suggested_path_avoids_locale_encoding_of_chinese(tmp_path, monkeypatch):
    class StrictClock:
        @staticmethod
        def now():
            return StrictClock()

        def strftime(self, format_string):
            format_string.encode("ascii")
            assert format_string == "%Y%m%d-%H%M%S"
            return "20261129-093000"

    monkeypatch.setattr(recorder, "datetime", StrictClock)
    monkeypatch.setattr(recorder, "default_download_folder", lambda: tmp_path)
    assert recorder.suggested_path() == tmp_path / "飞船录音" / "录音-20261129-093000.mp3"


def test_microphone_recording_saves_valid_mp3(tmp_path, monkeypatch):
    class Device:
        isloopback = False
        channels = 1

        def recorder(self, **_kwargs):
            return self

        def __enter__(self):
            return self

        def __exit__(self, *_args):
            return None

        def record(self, numframes):
            samples = np.arange(numframes, dtype=np.float32)
            return (0.2 * np.sin(2 * math.pi * 440 * samples / recorder.SAMPLE_RATE)).reshape(-1, 1)

    fake = types.SimpleNamespace(get_microphone=lambda *_args, **_kwargs: Device())
    monkeypatch.setitem(sys.modules, "soundcard", fake)
    output = tmp_path / "microphone.mp3"
    session = recorder.RecorderSession("mic", output, 1, device_id="fake")
    session.start()
    threading.Timer(0.4, session.stop).start()
    assert session.wait(15)
    assert session.error is None
    assert output.read_bytes()[:3] == b"ID3"
    assert not session.part.exists()


def test_pause_excludes_idle_time_and_resume_preserves_remaining_duration(tmp_path, monkeypatch):
    now = [100.0]
    monkeypatch.setattr(recorder.time, "monotonic", lambda: now[0])

    class FakeTimer:
        created = []

        def __init__(self, seconds, callback, args=()):
            self.seconds, self.callback, self.args = seconds, callback, args
            self.daemon = False
            self.created.append(self)

        def start(self):
            pass

        def cancel(self):
            pass

    monkeypatch.setattr(recorder.threading, "Timer", FakeTimer)
    session = recorder.RecorderSession("mic", tmp_path / "pause.mp3", 2)
    session.started = session._segment_started = now[0]
    session._start_timer(120)
    now[0] = 110.0
    assert session.pause()
    assert session.active_elapsed() == 10.0
    now[0] = 210.0
    assert session.active_elapsed() == 10.0
    session._timer_expired(1)  # A cancelled timer cannot end a paused recording.
    assert not session.stop_event.is_set()
    assert session.resume()
    assert FakeTimer.created[-1].seconds == 110.0
    now[0] = 215.0
    assert session.active_elapsed() == 15.0
    session.stop()
    assert session.active_elapsed() == 15.0


def test_global_hotkey_conflicts_roll_back_previous_binding(monkeypatch):
    import wx

    section = {f"{action}_{field}": 0 if field == "mods" else ""
               for action in recorder_hotkeys.ACTIONS for field in ("mods", "key")}
    monkeypatch.setattr(recorder_hotkeys.config, "conf", {"recorder_hotkeys": section})
    monkeypatch.setattr(recorder_hotkeys.config, "save", lambda: None)

    class Frame:
        def __init__(self):
            self.registered = {}
            self.blocked = set()

        def Bind(self, *_args, **_kwargs):
            pass

        def Unbind(self, *_args, **_kwargs):
            pass

        def RegisterHotKey(self, hotkey_id, mods, key):
            if (mods, key) in self.blocked:
                return False
            self.registered[hotkey_id] = (mods, key)
            return True

        def UnregisterHotKey(self, hotkey_id):
            self.registered.pop(hotkey_id)

    frame = Frame()
    manager = recorder_hotkeys.RecorderHotkeys(frame)
    manager.apply("start", (wx.MOD_CONTROL | wx.MOD_ALT, "R"))
    old = frame.registered.copy()
    import pytest
    with pytest.raises(ValueError, match="另一个录音操作"):
        manager.apply("pause", (wx.MOD_CONTROL | wx.MOD_ALT, "R"))
    with pytest.raises(ValueError, match="其他功能"):
        manager.apply("pause", (wx.MOD_CONTROL, "R"))
    with pytest.raises(ValueError, match="其他功能"):
        manager.apply("pause", (wx.MOD_CONTROL, "B"))  # Existing bookmark action.
    with pytest.raises(ValueError, match="其他功能"):
        manager.apply("pause", (wx.MOD_CONTROL | wx.MOD_ALT | wx.MOD_WIN, "Space"))
    with pytest.raises(ValueError, match="其他功能"):
        manager.apply("pause", (wx.MOD_CONTROL | wx.MOD_SHIFT, "M"))  # WeChat hook.
    with pytest.raises(ValueError, match="其他功能"):
        manager.apply("pause", (wx.MOD_CONTROL | wx.MOD_ALT, "W"))  # WeChat option.
    frame.blocked.add((wx.MOD_CONTROL | wx.MOD_ALT | recorder_hotkeys.MOD_NOREPEAT, ord("P")))
    with pytest.raises(ValueError, match="占用"):
        manager.apply("pause", (wx.MOD_CONTROL | wx.MOD_ALT, "P"))
    assert frame.registered == old
    assert section["pause_key"] == ""
    manager.close()


def test_browser_audio_upload_and_finish(tmp_path, monkeypatch):
    # Exercise the localhost receiver with WebM audio; no browser permissions are needed.
    import subprocess

    webm = tmp_path / "source.webm"
    subprocess.run(
        [str(recorder.ffmpeg_path()), "-hide_banner", "-loglevel", "error", "-f", "lavfi",
         "-i", "sine=frequency=440:duration=1", "-c:a", "libopus", str(webm)],
        check=True,
    )
    monkeypatch.setattr(recorder.RecorderSession, "_open_browser", lambda _self, _url: None)
    output = tmp_path / "browser.mp3"
    session = recorder.RecorderSession("tab", output, 1)
    session.start()
    base = f"http://127.0.0.1:{session.server.server_address[1]}"

    def post(path, data=b""):
        request = urllib.request.Request(
            base + path, data=data, headers={"X-Recorder-Token": session.token}, method="POST"
        )
        with urllib.request.urlopen(request, timeout=10) as response:
            assert response.status == 204

    post("/ready")
    def state():
        request = urllib.request.Request(base + "/state", headers={"X-Recorder-Token": session.token})
        with urllib.request.urlopen(request, timeout=10) as response:
            return response.read()

    assert session.pause()
    assert state() == b"pause"
    assert session.resume()
    assert state() == b"run"
    data = webm.read_bytes()
    for offset in range(0, len(data), 2048):
        post("/chunk", data[offset:offset + 2048])
    post("/finish")
    assert session.wait(20)
    assert session.error is None
    assert output.read_bytes()[:3] == b"ID3"
    assert not session.part.exists()
