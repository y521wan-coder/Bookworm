# coding: utf-8
"""Global recorder hotkeys owned by the Bookworm main window."""
from __future__ import annotations

import wx

from bookworm import config
from bookworm.logger import logger

log = logger.getChild(__name__)

ACTIONS = ("start", "pause", "resume", "stop")
ACTION_LABELS = {"start": "开始录音", "pause": "暂停录音", "resume": "继续录音", "stop": "停止并保存"}
MODIFIER_CHOICES = (("Ctrl", wx.MOD_CONTROL), ("Alt", wx.MOD_ALT),
                    ("Shift", wx.MOD_SHIFT), ("Win", wx.MOD_WIN))
KEY_CHOICES = (
    ("不使用",)
    + tuple(chr(code) for code in range(ord("A"), ord("Z") + 1))
    + tuple(str(n) for n in range(10))
    + tuple(f"F{n}" for n in range(1, 25))
    + ("Space", "Enter", "Tab", "Backspace", "Esc", "Insert", "Delete",
       "Home", "End", "PageUp", "PageDown", "Left", "Right", "Up", "Down")
    + tuple(f"Num{n}" for n in range(10))
    + ("Num+", "Num-", "Num*", "Num/", "Num.")
    + ("-", "=", "[", "]", "\\", ";", "'", ",", ".", "/", "`")
)
DEFAULT_KEYS = {"start": "R", "pause": "P", "resume": "C", "stop": "S"}
MOD_NOREPEAT = 0x4000


def key_code(name):
    if len(name) == 1 and name.isascii() and name.isalnum():
        return ord(name)
    if name.startswith("F") and name[1:].isdigit() and 1 <= int(name[1:]) <= 24:
        return wx.WXK_F1 + int(name[1:]) - 1
    codes = {
        "Space": wx.WXK_SPACE, "Enter": wx.WXK_RETURN, "Tab": wx.WXK_TAB,
        "Backspace": wx.WXK_BACK, "Esc": wx.WXK_ESCAPE,
        "Insert": wx.WXK_INSERT, "Delete": wx.WXK_DELETE,
        "Home": wx.WXK_HOME, "End": wx.WXK_END,
        "PageUp": wx.WXK_PAGEUP, "PageDown": wx.WXK_PAGEDOWN,
        "Left": wx.WXK_LEFT, "Right": wx.WXK_RIGHT,
        "Up": wx.WXK_UP, "Down": wx.WXK_DOWN,
        "Num+": wx.WXK_NUMPAD_ADD, "Num-": wx.WXK_NUMPAD_SUBTRACT,
        "Num*": wx.WXK_NUMPAD_MULTIPLY, "Num/": wx.WXK_NUMPAD_DIVIDE,
        "Num.": wx.WXK_NUMPAD_DECIMAL,
        "-": 0xBD, "=": 0xBB, "[": 0xDB, "]": 0xDD, "\\": 0xDC,
        ";": 0xBA, "'": 0xDE, ",": 0xBC, ".": 0xBE,
        "/": 0xBF, "`": 0xC0,
    }
    if name.startswith("Num") and len(name) == 4 and name[-1].isdigit():
        return wx.WXK_NUMPAD0 + int(name[-1])
    if name in codes:
        return codes[name]
    raise ValueError("请选择一个有效的主键。")


def hotkey_name(combo):
    if combo is None:
        return "未设置"
    mods, key = combo
    return "+".join([label for label, bit in MODIFIER_CHOICES if mods & bit] + [key])


def reserved_shortcuts():
    from bookworm.annotation.annotation_gui import ANNOTATIONS_KEYBOARD_SHORTCUTS
    from bookworm.gui.book_viewer.menu_constants import KEYBOARD_SHORTCUTS
    from bookworm.text_to_speech.tts_gui import SPEECH_KEYBOARD_SHORTCUTS

    reserved = set()
    for value in (*KEYBOARD_SHORTCUTS.values(), *SPEECH_KEYBOARD_SHORTCUTS.values(),
                  *ANNOTATIONS_KEYBOARD_SHORTCUTS.values()):
        entry = wx.AcceleratorEntry()
        if entry.FromString(value):
            reserved.add((entry.GetFlags(), entry.GetKeyCode()))
    reserved.add((wx.MOD_CONTROL | wx.MOD_ALT | wx.MOD_WIN, wx.WXK_SPACE))
    # The bundled WeChat assistant uses a low-level keyboard hook, so Windows
    # RegisterHotKey cannot detect its configurable combinations as occupied.
    reserved.update({
        (wx.MOD_CONTROL | wx.MOD_SHIFT, ord("M")),
        (wx.MOD_ALT | wx.MOD_SHIFT, ord("M")),
        (wx.MOD_CONTROL | wx.MOD_ALT, ord("W")),
        (wx.MOD_CONTROL | wx.MOD_ALT, ord("M")),
    })
    return reserved


def validate_hotkey(action, combo, current):
    if action not in ACTIONS:
        raise ValueError("未知的录音操作。")
    if combo is None:
        return
    mods, key = combo
    allowed = wx.MOD_CONTROL | wx.MOD_ALT | wx.MOD_SHIFT | wx.MOD_WIN
    if not mods or mods & ~allowed:
        raise ValueError("至少选中一个组合键：Ctrl、Alt、Shift 或 Win。")
    if key not in KEY_CHOICES[1:]:
        raise ValueError("请选择一个有效的主键。")
    if (mods, key_code(key)) in reserved_shortcuts():
        raise ValueError("这组快捷键已用于飞船阅读的其他功能，请换一组。")
    if any(other != action and value == combo for other, value in current.items()):
        raise ValueError("这组快捷键已用于另一个录音操作，请换一组。")


class RecorderHotkeys:
    def __init__(self, view):
        self.view = view
        self.ids = {action: int(wx.NewIdRef()) for action in ACTIONS}
        self.current = {action: None for action in ACTIONS}
        self.registered = set()
        self.startup_errors = []
        for action in ACTIONS:
            view.Bind(wx.EVT_HOTKEY, self._on_hotkey, id=self.ids[action])
        saved = config.conf["recorder_hotkeys"]
        for action in ACTIONS:
            key = saved[f"{action}_key"]
            if not key:
                continue
            combo = (int(saved[f"{action}_mods"]), key)
            try:
                validate_hotkey(action, combo, self.current)
                if not self._register(action, combo):
                    raise ValueError("Windows 已占用这组快捷键。")
                self.current[action] = combo
            except Exception as exc:
                self.startup_errors.append(f"{ACTION_LABELS[action]}：{exc}")
                log.warning("Recorder hotkey unavailable: %s: %s", action, exc)

    def _register(self, action, combo):
        if self.view.RegisterHotKey(self.ids[action], combo[0] | MOD_NOREPEAT, key_code(combo[1])):
            self.registered.add(action)
            return True
        return False

    def _unregister(self):
        for action in tuple(self.registered):
            self.view.UnregisterHotKey(self.ids[action])
            self.registered.remove(action)

    def apply(self, action, combo):
        validate_hotkey(action, combo, self.current)
        old = self.current.copy()
        proposed = old.copy()
        proposed[action] = combo
        self._unregister()
        try:
            for name, value in proposed.items():
                if value is not None and not self._register(name, value):
                    raise ValueError(f"{hotkey_name(value)} 已被 Windows 或其他程序占用，请换一组。")
            section = config.conf["recorder_hotkeys"]
            old_mods, old_key = section[f"{action}_mods"], section[f"{action}_key"]
            section[f"{action}_mods"] = combo[0] if combo else 0
            section[f"{action}_key"] = combo[1] if combo else ""
            try:
                config.save()
            except Exception:
                section[f"{action}_mods"], section[f"{action}_key"] = old_mods, old_key
                raise
            self.current = proposed
            self.startup_errors.clear()
        except Exception:
            self._unregister()
            for name, value in old.items():
                if value is not None and not self._register(name, value):
                    log.error("Could not restore previous recorder hotkey: %s", name)
            raise

    def _on_hotkey(self, event):
        action = next((name for name, hotkey_id in self.ids.items() if hotkey_id == event.GetId()), None)
        if action is None:
            return
        try:
            self._dispatch_action(action)
        except Exception as exc:
            log.exception("Recorder hotkey failed: %s", action)
            wx.MessageBox(str(exc), "录音机快捷键操作失败", wx.OK | wx.ICON_ERROR, self.view)

    def _dispatch_action(self, action):
        window = getattr(self.view, "_recorder_window", None)
        if action == "start":
            if window is None or window.IsBeingDeleted():
                from bookworm.recorder_gui import RecorderWindow
                window = self.view._recorder_window = RecorderWindow(self.view)
            if window.session is None or window.session.done_event.is_set():
                from bookworm.recorder import suggested_path
                folder = config.conf["recorder"]["folder"]
                window.path.SetValue(str(suggested_path(folder)))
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

    def close(self):
        self._unregister()
        for action in ACTIONS:
            self.view.Unbind(wx.EVT_HOTKEY, handler=self._on_hotkey, id=self.ids[action])
