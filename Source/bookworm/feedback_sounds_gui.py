"""Keyboard-accessible editor for the current user's sound effects."""

import threading

import wx

from bookworm import feedback_sounds


class SoundEffectsDialog(wx.Dialog):
    def __init__(self, parent):
        super().__init__(parent, title="音效文件导入修改", size=(570, 440),
                         style=wx.DEFAULT_DIALOG_STYLE | wx.RESIZE_BORDER)
        self.names = tuple(feedback_sounds.CUE_LABELS)
        self.importing = False
        layout = wx.BoxSizer(wx.VERTICAL)
        self.listbox = wx.ListBox(self, choices=[self._label(name) for name in self.names])
        self.listbox.SetName("软件音效")
        self.listbox.SetSelection(0)
        layout.Add(self.listbox, 1, wx.EXPAND | wx.ALL, 10)
        row = wx.BoxSizer(wx.HORIZONTAL)
        self.enabled = wx.CheckBox(self, label="启用所选音效")
        self.preview = wx.Button(self, label="试听")
        replace = wx.Button(self, label="导入替换...")
        self.restore = wx.Button(self, label="恢复默认")
        close = wx.Button(self, wx.ID_CANCEL, "关闭")
        for button in (self.enabled, self.preview, replace, self.restore, close):
            row.Add(button, 0, wx.RIGHT, 6)
        layout.Add(row, 0, wx.ALL, 10)
        self.SetSizer(layout)
        self.SetMinSize(self.GetBestSize())
        self.CentreOnParent()
        self.preview.Bind(wx.EVT_BUTTON, self._preview)
        self.enabled.Bind(wx.EVT_CHECKBOX, self._toggle)
        replace.Bind(wx.EVT_BUTTON, self._import)
        self.restore.Bind(wx.EVT_BUTTON, self._restore)
        self.listbox.Bind(wx.EVT_LISTBOX, self._selection_changed)
        self.listbox.Bind(wx.EVT_LISTBOX_DCLICK, self._preview)
        self.Bind(wx.EVT_CLOSE, self._close)
        self._selection_changed()
        self.listbox.SetFocus()

    def _label(self, name):
        if feedback_sounds.custom_path(name).is_file():
            source = "自定义"
        elif feedback_sounds.default_path(name) is None:
            source = "未设置"
        else:
            source = "默认"
        state = "已开启" if feedback_sounds.is_enabled(name) else "已关闭"
        return f"{feedback_sounds.CUE_LABELS[name]}，{source}，{state}"

    def _selected(self):
        return self.names[self.listbox.GetSelection()]

    def _selection_changed(self, _event=None):
        self.enabled.SetValue(feedback_sounds.is_enabled(self._selected()))
        self.restore.Enable(feedback_sounds.custom_path(self._selected()).is_file())
        self.preview.Enable(feedback_sounds.cue_path(self._selected()) is not None)

    def _preview(self, _event):
        feedback_sounds.play_cue(self._selected(), force=True)

    def _toggle(self, _event):
        index = self.listbox.GetSelection()
        name = self._selected()
        try:
            feedback_sounds.set_enabled(name, self.enabled.GetValue())
        except (OSError, ValueError) as error:
            self.enabled.SetValue(feedback_sounds.is_enabled(name))
            wx.MessageBox(str(error), "音效设置失败", wx.OK | wx.ICON_ERROR, self)
            return
        self.listbox.SetString(index, self._label(name))
        self.listbox.SetSelection(index)

    def _import(self, _event):
        name = self._selected()
        with wx.FileDialog(self, f"为“{feedback_sounds.CUE_LABELS[name]}”选择音频",
                           wildcard="音频文件|*.wav;*.ogg;*.mp3;*.flac;*.m4a;*.aac;*.opus;*.wma;*.aif;*.aiff",
                           style=wx.FD_OPEN | wx.FD_FILE_MUST_EXIST) as picker:
            if picker.ShowModal() != wx.ID_OK:
                return
            source = picker.GetPath()
        self.importing = True
        self.SetTitle("正在导入音效")
        self.Enable(False)

        def worker():
            try:
                feedback_sounds.import_cue(name, source)
            except Exception as exc:
                message = str(exc)
            else:
                message = None
            wx.CallAfter(self._import_finished, message)

        threading.Thread(target=worker, daemon=True).start()

    def _import_finished(self, error):
        if not self or self.IsBeingDeleted():
            return
        self.importing = False
        self.Enable(True)
        self.SetTitle("音效文件导入修改")
        self._report(error, "已替换")

    def _restore(self, _event):
        try:
            feedback_sounds.custom_path(self._selected()).unlink(missing_ok=True)
        except OSError as exc:
            self._report(str(exc), "")
        else:
            self._report(None, "已恢复默认")

    def _report(self, error, action):
        index = self.listbox.GetSelection()
        name = self._selected()
        self.listbox.SetString(index, self._label(name))
        self.listbox.SetSelection(index)
        self._selection_changed()
        if error:
            wx.MessageBox(error, "音效修改失败", wx.OK | wx.ICON_ERROR, self)
        else:
            wx.MessageBox(f"“{feedback_sounds.CUE_LABELS[name]}”{action}。", "音效文件导入修改",
                          wx.OK | wx.ICON_INFORMATION, self)
        self.listbox.SetFocus()

    def _close(self, event):
        if self.importing and event.CanVeto():
            event.Veto()
        else:
            event.Skip()
