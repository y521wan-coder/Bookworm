# coding: utf-8
"""Recorder actions using the shared global-hotkey engine."""
from bookworm import config
# Re-export the existing public names for compatibility with integrations/tests.
from bookworm.global_hotkeys import (
    GlobalHotkeys, KEY_CHOICES, KEY_LABELS, MODIFIER_CHOICES, MOD_NOREPEAT,
    hotkey_name, key_code, key_label, reserved_shortcuts, validate_hotkey,
)

ACTIONS = ("start", "pause", "resume", "stop")
ACTION_LABELS = {"start": "开始录音", "pause": "暂停录音", "resume": "继续录音", "stop": "停止并保存"}


class RecorderHotkeys(GlobalHotkeys):
    def __init__(self, view):
        super().__init__(
            view, config_section="recorder_hotkeys", actions=ACTION_LABELS,
            handlers={name: lambda name=name: self._dispatch_action(name) for name in ACTIONS},
            title="录音机",
        )

    def _dispatch_action(self, action):
        window = getattr(self.view, "_recorder_window", None)
        if action == "start":
            if window is None or window.IsBeingDeleted():
                from bookworm.recorder_gui import RecorderWindow
                window = self.view._recorder_window = RecorderWindow(self.view)
            if window.session is None or window.session.done_event.is_set():
                from bookworm.recorder import suggested_path
                from bookworm.recorder_gui import MODE_VALUES
                folder = config.conf["recorder"]["folder"]
                mode = MODE_VALUES[window.mode.GetSelection()]
                window.path.SetValue(str(suggested_path(folder, mode)))
                window._start(None)
            return
        if window is None or window.IsBeingDeleted() or window.session is None:
            return
        if action == "pause":
            window._pause(None)
        elif action == "resume":
            window._resume(None)
        elif action == "stop":
            window._stop(None)
