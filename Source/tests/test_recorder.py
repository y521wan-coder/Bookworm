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


def test_recorder_key_labels_are_chinese_and_keep_saved_key_ids():
    labels = recorder_hotkeys.KEY_LABELS
    assert len(labels) == len(set(labels)) == len(recorder_hotkeys.KEY_CHOICES)
    assert labels[recorder_hotkeys.KEY_CHOICES.index("R")] == "R"
    assert labels[recorder_hotkeys.KEY_CHOICES.index("F1")] == "F1"
    assert labels[recorder_hotkeys.KEY_CHOICES.index("F2")] == "F2"
    assert labels[recorder_hotkeys.KEY_CHOICES.index("1")] == "1"
    assert labels[recorder_hotkeys.KEY_CHOICES.index("PageUp")] == "上翻页键"
    assert labels[recorder_hotkeys.KEY_CHOICES.index("Num5")] == "小键盘 5"
    assert labels[recorder_hotkeys.KEY_CHOICES.index(";")] == "分号键"
    assert recorder_hotkeys.hotkey_name((0, "Space")) == "空格键"


def test_recorder_save_cue_waits_for_recording_to_finish(monkeypatch):
    from types import SimpleNamespace
    from unittest.mock import Mock

    from bookworm import recorder_gui

    played = []
    monkeypatch.setattr(recorder_gui, "play_cue", played.append)
    window = SimpleNamespace(
        IsBeingDeleted=lambda: False,
        status=Mock(), pause_button=Mock(), resume_button=Mock(),
        mode=Mock(), duration=Mock(), path=Mock(), start_button=Mock(),
        stop_button=Mock(), _mode_changed=Mock(),
    )
    for state, message in (
        ("waiting", "等待标签页"),
        ("recording", "正在录制选中的浏览器标签页"),
        ("recording", "正在录制选中的浏览器标签页"),
        ("paused", "录音已暂停"),
        ("recording", "录音已继续"),
        ("done", "saved.mp3"),
    ):
        recorder_gui.RecorderWindow._update(window, state, message)
    assert played == ["recording_saved"]


def test_recorder_cues_finish_before_capture_starts_or_resumes(monkeypatch):
    from types import SimpleNamespace
    from unittest.mock import Mock

    from bookworm import recorder_gui

    events = []
    monkeypatch.setattr(recorder_gui, "play_cue", lambda name, **kwargs: events.append((name, kwargs)))
    monkeypatch.setattr(recorder_gui.time, "sleep", lambda seconds: events.append(("settle", seconds)))

    class Session:
        def __init__(self, *_args, **_kwargs):
            self.paused = False
            self.stop_event = SimpleNamespace(is_set=lambda: False)
            self.done_event = SimpleNamespace(is_set=lambda: False)

        def start(self):
            events.append(("capture_start", None))

        def pause(self):
            self.paused = True
            events.append(("capture_paused", None))
            return True

        def resume(self):
            self.paused = False
            events.append(("capture_resumed", None))
            return True

    monkeypatch.setattr(recorder_gui, "RecorderSession", Session)
    control = Mock()
    mode = Mock()
    mode.GetSelection.return_value = 2
    window = SimpleNamespace(
        session=None, mode=mode,
        device=control, duration=control, path=control, devices=[],
        _save_settings=Mock(), CUE_SETTLE_SECONDS=0.3,
        start_button=control, pause_button=control, resume_button=control,
        stop_button=control, status=control,
    )
    recorder_gui.RecorderWindow._start(window, None)
    recorder_gui.RecorderWindow._pause(window, None)
    recorder_gui.RecorderWindow._resume(window, None)
    assert events == [
        ("recording_start", {"wait": True}), ("settle", 0.3),
        ("capture_start", None), ("capture_paused", None),
        ("recording_pause", {"wait": True}),
        ("recording_resume", {"wait": True}), ("settle", 0.3),
        ("capture_resumed", None),
    ]


def test_changing_recording_action_does_not_announce_key_list():
    from types import SimpleNamespace
    from unittest.mock import Mock

    from bookworm.recorder_gui import ShortcutSettingsDialog

    keys = SimpleNamespace(SetSelection=Mock(), SetFocus=Mock())
    dialog = SimpleNamespace(
        actions=recorder_hotkeys.ACTIONS,
        action=SimpleNamespace(GetSelection=lambda: 0, SetFocus=Mock()),
        pending={"start": None}, _editing_action=None,
        _key_selection_pending=None,
        modifiers=[(SimpleNamespace(SetValue=Mock()), bit)
                   for _, bit in recorder_hotkeys.MODIFIER_CHOICES],
        keys=keys,
    )
    ShortcutSettingsDialog._load_action(dialog, object())
    keys.SetFocus.assert_not_called()
    dialog.action.SetFocus.assert_not_called()
    keys.SetSelection.assert_not_called()
    assert dialog._key_selection_pending == recorder_hotkeys.KEY_CHOICES.index("不使用")


def test_hotkey_dialog_keeps_arrow_selected_keys_when_switching_actions():
    from types import SimpleNamespace
    from unittest.mock import Mock
    import wx
    from bookworm.recorder_gui import ShortcutSettingsDialog

    selected = [recorder_hotkeys.KEY_CHOICES.index("F1")]
    action_index = [1]
    dialog = SimpleNamespace(
        actions=recorder_hotkeys.ACTIONS,
        action=SimpleNamespace(GetSelection=lambda: action_index[0], SetFocus=Mock()),
        pending=dict.fromkeys(recorder_hotkeys.ACTIONS), _editing_action="start",
        _key_selection_pending=None,
        modifiers=[(SimpleNamespace(GetValue=lambda: True, SetValue=Mock()), bit)
                   for bit in (wx.MOD_CONTROL, wx.MOD_ALT, wx.MOD_WIN)],
        keys=SimpleNamespace(GetSelection=lambda: selected[0],
                             SetSelection=lambda index: selected.__setitem__(0, index)),
    )
    dialog._store_action = lambda: ShortcutSettingsDialog._store_action(dialog)
    for i in range(1, 4):
        action_index[0] = i
        ShortcutSettingsDialog._load_action(dialog, object())
        ShortcutSettingsDialog._focus_keys(dialog, SimpleNamespace(Skip=lambda: None))
        selected[0] = recorder_hotkeys.KEY_CHOICES.index(f"F{i + 1}")
    dialog._store_action()
    assert dialog.pending == {a: (11, f"F{i + 1}") for i, a in enumerate(recorder_hotkeys.ACTIONS)}
    action_index[0] = 0
    ShortcutSettingsDialog._load_action(dialog, object())
    assert dialog._key_selection_pending == recorder_hotkeys.KEY_CHOICES.index("F1")
    ShortcutSettingsDialog._focus_keys(dialog, SimpleNamespace(Skip=lambda: None))
    assert selected[0] == recorder_hotkeys.KEY_CHOICES.index("F1")


def test_hotkey_dialog_preserves_each_key_without_tabbing_into_list():
    from types import SimpleNamespace
    from unittest.mock import Mock
    import wx
    from bookworm.recorder_gui import ShortcutSettingsDialog

    action_index = [0]
    selected = recorder_hotkeys.KEY_CHOICES.index("F1")
    dialog = SimpleNamespace(
        actions=recorder_hotkeys.ACTIONS,
        action=SimpleNamespace(GetSelection=lambda: action_index[0]),
        pending={"start": (wx.MOD_CONTROL, "F1"), "pause": (wx.MOD_ALT, "F2"),
                 "resume": None, "stop": None},
        _editing_action="start", _key_selection_pending=None,
        modifiers=[(SimpleNamespace(GetValue=lambda: True, SetValue=Mock()), wx.MOD_CONTROL)],
        keys=SimpleNamespace(GetSelection=lambda: selected, SetSelection=Mock()),
    )
    dialog._store_action = lambda: ShortcutSettingsDialog._store_action(dialog)
    action_index[0] = 1
    ShortcutSettingsDialog._load_action(dialog, object())
    assert dialog._key_selection_pending == recorder_hotkeys.KEY_CHOICES.index("F2")
    action_index[0] = 2
    ShortcutSettingsDialog._load_action(dialog, object())
    assert dialog.pending["pause"] == (wx.MOD_CONTROL, "F2")
    assert dialog._key_selection_pending == recorder_hotkeys.KEY_CHOICES.index("不使用")
    dialog.keys.SetSelection.assert_not_called()


class HotkeyFrame:
    def __init__(self):
        self.registered = {}
        self.blocked = set()

    def Bind(self, *args, **kwargs):
        pass

    def Unbind(self, *args, **kwargs):
        pass

    def RegisterHotKey(self, hotkey_id, mods, key):
        if key in self.blocked:
            return False
        self.registered[hotkey_id] = (mods, key)
        return True

    def UnregisterHotKey(self, hotkey_id):
        self.registered.pop(hotkey_id)


def test_all_hotkeys_survive_real_config_save_and_fresh_process(tmp_path, monkeypatch):
    import subprocess
    from io import StringIO
    from bookworm import config
    from bookworm.config.spec import config_spec

    monkeypatch.setattr(config, "config_path", lambda name: tmp_path / name)
    monkeypatch.setattr(config, "config_spec", StringIO(config_spec.getvalue()))
    monkeypatch.setattr(config, "conf", config.ConfigProvider())
    manager = recorder_hotkeys.RecorderHotkeys(HotkeyFrame())
    expected = {a: (11, f"F{i + 1}") for i, a in enumerate(recorder_hotkeys.ACTIONS)}
    manager.apply_all(expected)
    manager.close()
    # A fresh interpreter has an unread specification and no in-memory config.
    script = '''
import sys
from pathlib import Path
from bookworm import config
config.config_path = lambda name: Path(sys.argv[1]) / name
config.setup_config()
s = config.conf['recorder_hotkeys']
for i, a in enumerate(('start', 'pause', 'resume', 'stop')):
    assert s[a + '_mods'] == 11, (a, s)
    assert s[a + '_key'] == 'F' + str(i + 1), (a, s)
'''
    subprocess.run([sys.executable, "-c", script, str(tmp_path)], check=True)
    config.conf.validate_and_write()
    restored = recorder_hotkeys.RecorderHotkeys(HotkeyFrame())
    assert restored.current == expected
    assert restored.registered == set(recorder_hotkeys.ACTIONS)
    restored.close()


def test_recorder_hotkey_defaults_preserve_saved_user_choice(tmp_path, monkeypatch):
    from io import StringIO
    import wx
    from bookworm import config
    from bookworm.config.spec import config_spec

    monkeypatch.setattr(config, "config_path", lambda name: tmp_path / name)
    monkeypatch.setattr(config, "config_spec", StringIO(config_spec.getvalue()))
    monkeypatch.setattr(config, "conf", None)
    config.setup_config()
    section = config.conf["recorder_hotkeys"]
    assert {
        action: (section[f"{action}_mods"], section[f"{action}_key"])
        for action in recorder_hotkeys.ACTIONS
    } == {
        action: (wx.MOD_CONTROL | wx.MOD_ALT | wx.MOD_WIN, f"F{index}")
        for index, action in enumerate(recorder_hotkeys.ACTIONS, 1)
    }

    section["pause_mods"] = 0
    section["pause_key"] = ""
    config.save()
    config.setup_config()
    assert int(config.conf["recorder_hotkeys"]["pause_mods"]) == 0
    assert config.conf["recorder_hotkeys"]["pause_key"] == ""


def test_all_hotkeys_roll_back_on_conflict_and_save_failure(monkeypatch):
    import pytest
    section = {f"{a}_{f}": 0 if f == "mods" else ""
               for a in recorder_hotkeys.ACTIONS for f in ("mods", "key")}
    monkeypatch.setattr(recorder_hotkeys.config, "conf", {"recorder_hotkeys": section})
    monkeypatch.setattr(recorder_hotkeys.config, "save", lambda: None)
    frame = HotkeyFrame()
    manager = recorder_hotkeys.RecorderHotkeys(frame)
    old = {a: (11, f"F{i + 1}") for i, a in enumerate(recorder_hotkeys.ACTIONS)}
    manager.apply_all(old)
    before = section.copy(), frame.registered.copy()
    proposed = {a: (11, f"F{i + 5}") for i, a in enumerate(recorder_hotkeys.ACTIONS)}
    frame.blocked.add(recorder_hotkeys.key_code("F8"))
    with pytest.raises(ValueError, match="占用"):
        manager.apply_all(proposed)
    assert (section, frame.registered) == before
    assert manager.current == old
    frame.blocked.clear()
    def fail_save():
        raise OSError("disk full")
    monkeypatch.setattr(recorder_hotkeys.config, "save", fail_save)
    with pytest.raises(OSError, match="disk full"):
        manager.apply_all(proposed)
    assert (section, frame.registered) == before
    assert manager.current == old
    manager.close()


def test_startup_conflict_keeps_saved_hotkey_visible(monkeypatch):
    section = {f"{a}_{f}": 0 if f == "mods" else ""
               for a in recorder_hotkeys.ACTIONS for f in ("mods", "key")}
    section.update(start_mods=11, start_key="F1")
    monkeypatch.setattr(recorder_hotkeys.config, "conf", {"recorder_hotkeys": section})
    frame = HotkeyFrame()
    frame.blocked.add(recorder_hotkeys.key_code("F1"))
    manager = recorder_hotkeys.RecorderHotkeys(frame)
    assert manager.current['start'] == (11, 'F1')
    assert manager.startup_errors
    assert not manager.registered
    manager.close()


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
    with pytest.raises(ValueError, match="另一个操作"):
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


def test_recorder_hotkey_ids_and_event_dispatch(monkeypatch):
    from types import SimpleNamespace

    import wx

    section = {f"{action}_{field}": 0 if field == "mods" else ""
               for action in recorder_hotkeys.ACTIONS for field in ("mods", "key")}
    monkeypatch.setattr(recorder_hotkeys.config, "conf", {"recorder_hotkeys": section})
    monkeypatch.setattr(recorder_hotkeys.config, "save", lambda: None)

    class Frame:
        def __init__(self):
            self.handlers = {}
            self.registered = {}

        def Bind(self, _event_type, handler, id):
            self.handlers[id] = handler

        def Unbind(self, _event_type, handler, id):
            self.handlers.pop(id)

        def RegisterHotKey(self, hotkey_id, mods, key):
            self.registered[hotkey_id] = (mods, key)
            return True

        def UnregisterHotKey(self, hotkey_id):
            self.registered.pop(hotkey_id)

    frame = Frame()
    manager = recorder_hotkeys.RecorderHotkeys(frame)
    assert len(set(manager.ids.values())) == len(recorder_hotkeys.ACTIONS)
    assert all(0 <= hotkey_id <= 0xBFFF for hotkey_id in manager.ids.values())
    dispatched = []
    monkeypatch.setattr(manager, "_dispatch_action", dispatched.append)
    for action, key in zip(recorder_hotkeys.ACTIONS, "RPCS"):
        manager.apply(action, (wx.MOD_CONTROL | wx.MOD_ALT, key))
        hotkey_id = manager.ids[action]
        assert frame.registered[hotkey_id][1] == ord(key)
        frame.handlers[hotkey_id](SimpleNamespace(GetId=lambda id=hotkey_id: id))
    assert dispatched == list(recorder_hotkeys.ACTIONS)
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
