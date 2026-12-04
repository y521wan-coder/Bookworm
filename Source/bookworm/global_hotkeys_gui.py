# coding: utf-8
"""Shared accessible editor for GlobalHotkeys managers."""
import wx
from bookworm.global_hotkeys import KEY_CHOICES, KEY_LABELS, MODIFIER_CHOICES, hotkey_name


class GlobalHotkeySettingsDialog(wx.Dialog):
    """One selected main key per action; commit all edited actions together."""

    def __init__(self, parent, manager):
        super().__init__(parent, title="设置" + manager.title + "全局快捷键", size=(470, 540))
        self.actions = manager.actions
        self.action_labels = manager.action_labels
        self.manager = manager
        self.pending = manager.current.copy()
        self._editing_action = None
        self._key_selection_pending = None
        panel = wx.Panel(self)
        layout = wx.BoxSizer(wx.VERTICAL)
        layout.Add(wx.StaticText(panel, label="选择要设置的操作"), 0, wx.ALL, 8)
        self.action = wx.Choice(panel, choices=[
            f"{self.action_labels[action]}，已保存：{hotkey_name(manager.current[action])}"
            for action in self.actions
        ])
        self.action.SetSelection(0)
        layout.Add(self.action, 0, wx.EXPAND | wx.LEFT | wx.RIGHT, 8)
        layout.Add(wx.StaticText(panel, label="用 Tab 选择组合键，按空格勾选"), 0, wx.ALL, 8)
        self.modifiers = []
        for label, bit in MODIFIER_CHOICES:
            checkbox = wx.CheckBox(panel, label=label)
            layout.Add(checkbox, 0, wx.LEFT | wx.BOTTOM, 8)
            self.modifiers.append((checkbox, bit))
        layout.Add(wx.StaticText(panel, label="用上下方向键选择主键；选择不使用可禁用该操作的快捷键"), 0, wx.ALL, 8)
        self.keys = wx.ListBox(panel, choices=KEY_LABELS, style=wx.LB_SINGLE)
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
        confirm.Bind(wx.EVT_BUTTON, self._confirm)
        self._load_action(None)
        self.action.SetFocus()

    def _load_action(self, _event):
        if self._editing_action is not None:
            self._store_action()
        action = self.actions[self.action.GetSelection()]
        self._editing_action = action
        combo = self.pending[action]
        mods, key = combo if combo else (wx.MOD_CONTROL | wx.MOD_ALT, "不使用")
        for checkbox, bit in self.modifiers:
            checkbox.SetValue(bool(mods & bit))
        selected = KEY_CHOICES.index(key) if key in KEY_CHOICES else 0
        if _event is None:
            self.keys.SetSelection(selected)
        else:
            # A ListBox selection change is announced by screen readers even
            # while the Choice owns focus. Wait until the user enters the list.
            self._key_selection_pending = selected

    def _focus_keys(self, event):
        if self._key_selection_pending is not None:
            self.keys.SetSelection(self._key_selection_pending)
            self._key_selection_pending = None
        event.Skip()

    def _store_action(self):
        selected = (self._key_selection_pending if self._key_selection_pending is not None
                    else self.keys.GetSelection())
        if selected == wx.NOT_FOUND:
            raise ValueError("请选择一个主键。")
        key = KEY_CHOICES[selected]
        mods = sum(bit for checkbox, bit in self.modifiers if checkbox.GetValue())
        self.pending[self._editing_action] = None if key == "不使用" else (mods, key)

    def _confirm(self, _event):
        try:
            self._store_action()
            self.manager.apply_all(self.pending)
        except Exception as exc:
            wx.MessageBox(str(exc), "无法设置快捷键", wx.OK | wx.ICON_ERROR, self)
            return
        summary = "\n".join(f"{self.action_labels[action]}：{hotkey_name(self.pending[action])}" for action in self.actions)
        wx.MessageBox("热键设置成功，已立即生效，下次启动自动恢复。\n" + summary,
                      self.manager.title + "全局快捷键", wx.OK | wx.ICON_INFORMATION, self)
        self.EndModal(wx.ID_OK)
