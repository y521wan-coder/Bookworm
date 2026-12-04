# coding: utf-8
"""Reusable wx-owned global hotkeys. Call on the GUI thread.

Create GlobalHotkeys(view, config_section=..., actions={name: label},
handlers={name: zero_argument_callback}, title=...). Use GlobalHotkeySettingsDialog
to edit them. Keep the manager alive while hidden; call close only at real exit.
Config section names must be unique per feature; existing choices are restored
automatically. Native Windows registration detects conflicts across features/apps.
"""
from __future__ import annotations

import wx

from bookworm import config
from bookworm.logger import logger

log = logger.getChild(__name__)

# IDs are allocated centrally, never from wx's negative window-ID allocator.
# Application RegisterHotKey IDs must be in 0x0000..0xBFFF.
_IDS_IN_USE = set()


def _allocate_ids(actions):
    available = [value for value in range(0x6A00, 0xC000) if value not in _IDS_IN_USE]
    if len(available) < len(actions):
        raise RuntimeError("可用的全局快捷键标识不足。")
    result = dict(zip(actions, available))
    _IDS_IN_USE.update(result.values())
    return result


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
MOD_NOREPEAT = 0x4000

_NAMED_KEY_LABELS = {
    "Space": "空格键", "Enter": "回车键", "Tab": "制表键",
    "Backspace": "退格键", "Esc": "退出键", "Insert": "插入键",
    "Delete": "删除键", "Home": "行首键", "End": "行尾键",
    "PageUp": "上翻页键", "PageDown": "下翻页键",
    "Left": "左方向键", "Right": "右方向键",
    "Up": "上方向键", "Down": "下方向键",
    "Num+": "小键盘加号", "Num-": "小键盘减号",
    "Num*": "小键盘乘号", "Num/": "小键盘除号",
    "Num.": "小键盘小数点",
    "-": "减号键", "=": "等号键", "[": "左方括号键",
    "]": "右方括号键", "\\": "反斜杠键", ";": "分号键",
    "'": "单引号键", ",": "逗号键", ".": "句号键",
    "/": "斜杠键", "`": "反引号键",
}


def key_label(name):
    """Localized display name; stored hotkey identifiers stay unchanged."""
    if name == "不使用":
        return name
    if len(name) == 1 and name.isascii() and name.isalpha():
        return name
    if len(name) == 1 and name.isascii() and name.isdigit():
        return name
    if name.startswith("F") and name[1:].isdigit():
        return name
    if name.startswith("Num") and len(name) == 4 and name[-1].isdigit():
        return f"小键盘 {name[-1]}"
    return _NAMED_KEY_LABELS.get(name, name)


KEY_LABELS = tuple(key_label(name) for name in KEY_CHOICES)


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
    return "+".join([label for label, bit in MODIFIER_CHOICES if mods & bit] + [key_label(key)])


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


def validate_hotkey(action, combo, current, *, reserved=None):
    if action not in current:
        raise ValueError("未知的快捷键操作。")
    if combo is None:
        return
    mods, key = combo
    allowed = wx.MOD_CONTROL | wx.MOD_ALT | wx.MOD_SHIFT | wx.MOD_WIN
    if not mods or mods & ~allowed:
        raise ValueError("至少选中一个组合键：Ctrl、Alt、Shift 或 Win。")
    if key not in KEY_CHOICES[1:]:
        raise ValueError("请选择一个有效的主键。")
    if (mods, key_code(key)) in (reserved_shortcuts() if reserved is None else reserved):
        raise ValueError("这组快捷键已用于飞船工具箱的其他功能，请换一组。")
    if any(other != action and value == combo for other, value in current.items()):
        raise ValueError("这组快捷键已用于另一个操作，请换一组。")


class GlobalHotkeys:
    def __init__(self, view, *, config_section, actions, handlers, title,
                 reserved_provider=reserved_shortcuts):
        if not actions or set(actions) != set(handlers):
            raise ValueError("每个快捷键操作都必须有对应的处理函数。")
        if not all(callable(handler) for handler in handlers.values()):
            raise TypeError("快捷键处理函数必须可调用。")
        self.view = view
        self.config_section = config_section
        self.actions = tuple(actions)
        self.action_labels = dict(actions)
        self.handlers = dict(handlers)
        self.title = title
        self.reserved_provider = reserved_provider
        self._closed = False
        saved = self._settings_section()
        self.ids = _allocate_ids(self.actions)
        self.current = {action: None for action in self.actions}
        self.registered = set()
        self.startup_errors = []
        for action in self.actions:
            view.Bind(wx.EVT_HOTKEY, self._on_hotkey, id=self.ids[action])
        for action in self.actions:
            key = saved.get(f"{action}_key", "")
            if not key:
                continue
            try:
                combo = (int(saved.get(f"{action}_mods", 0)), key)
                # Keep saved choices visible even if another program owns a key.
                self.current[action] = combo
                validate_hotkey(action, combo, self.current, reserved=self.reserved_provider())
                if not self._register(action, combo):
                    raise ValueError("Windows 已占用这组快捷键。")
            except Exception as exc:
                self.startup_errors.append(f"{self.action_labels[action]}：{exc}")
                log.warning("Global hotkey unavailable: %s: %s", action, exc)

    def _settings_section(self):
        # A profile reload during service startup can replace the in-memory config.
        root = getattr(config.conf, "config", config.conf)
        return root.setdefault(self.config_section, {})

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
        validate_hotkey(action, combo, self.current, reserved=self.reserved_provider())
        proposed = self.current.copy()
        proposed[action] = combo
        self.apply_all(proposed)

    def apply_all(self, proposed):
        if self._closed:
            raise RuntimeError("全局快捷键管理器已关闭。")
        if set(proposed) != set(self.actions):
            raise ValueError("快捷键设置必须包含全部操作。")
        proposed = {action: proposed[action] for action in self.actions}
        for action, combo in proposed.items():
            validate_hotkey(action, combo, proposed, reserved=self.reserved_provider())
        old = self.current.copy()
        section = self._settings_section()
        old_values = dict(section)
        self._unregister()
        try:
            for name, value in proposed.items():
                if value is not None and not self._register(name, value):
                    raise ValueError(f"{hotkey_name(value)} 已被 Windows 或其他程序占用，请换一组。")
            for action, combo in proposed.items():
                section[f"{action}_mods"] = combo[0] if combo else 0
                section[f"{action}_key"] = combo[1] if combo else ""
            try:
                config.save()
            except Exception:
                for key in tuple(section):
                    if key not in old_values:
                        del section[key]
                section.update(old_values)
                raise
            self.current = proposed
            self.startup_errors.clear()
            log.info("Global hotkeys saved and registered: %s", {
                name: hotkey_name(value) for name, value in proposed.items()
            })
        except Exception:
            self._unregister()
            for name, value in old.items():
                if value is not None and not self._register(name, value):
                    log.error("Could not restore previous global hotkey: %s", name)
            raise

    def _on_hotkey(self, event):
        action = next((name for name, hotkey_id in self.ids.items() if hotkey_id == event.GetId()), None)
        if action is None or action not in self.registered:
            return
        try:
            log.info("Global hotkey received: %s", action)
            self.handlers[action]()
        except Exception as exc:
            log.exception("Global hotkey failed: %s", action)
            wx.MessageBox(str(exc), self.title + "快捷键操作失败", wx.OK | wx.ICON_ERROR, self.view)

    def close(self):
        if self._closed:
            return
        self._unregister()
        for action in self.actions:
            self.view.Unbind(wx.EVT_HOTKEY, handler=self._on_hotkey, id=self.ids[action])
        _IDS_IN_USE.difference_update(self.ids.values())
        self._closed = True
