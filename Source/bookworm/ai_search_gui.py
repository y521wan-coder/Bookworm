"""Accessible DeepSeek text search, balance, and model settings."""

import threading

import requests
import wx

from bookworm import ai_search, feedback_sounds, speech


class DeepSeekSettingsDialog(wx.Dialog):
    def __init__(self, parent):
        super().__init__(parent, title="DeepSeek 设置", size=(560, 300),
                         style=wx.DEFAULT_DIALOG_STYLE | wx.RESIZE_BORDER)
        self.profile = ai_search.load_deepseek_profile()
        panel = wx.Panel(self)
        outer = wx.BoxSizer(wx.VERTICAL)
        grid = wx.FlexGridSizer(3, 2, 10, 10)
        grid.AddGrowableCol(1)
        self.model = wx.Choice(panel, choices=list(ai_search.DEEPSEEK_MODELS))
        self.model.SetName("DeepSeek 模型")
        self.effort = wx.Choice(panel, choices=list(ai_search.DEEPSEEK_EFFORTS))
        self.effort.SetName("思考档位")
        self.key = wx.TextCtrl(panel, style=wx.TE_PASSWORD)
        self.key.SetName("DeepSeek API 密钥，保存在 Windows 凭据管理器")
        for label, control in (
            ("模型：", self.model),
            ("思考档位：", self.effort),
            ("API 密钥：", self.key),
        ):
            grid.Add(wx.StaticText(panel, label=label), 0, wx.ALIGN_CENTER_VERTICAL)
            grid.Add(control, 1, wx.EXPAND)
        outer.Add(grid, 1, wx.EXPAND | wx.ALL, 12)
        note = wx.StaticText(panel, label="接口地址：https://api.deepseek.com。密钥仅保存在 Windows 凭据管理器。")
        outer.Add(note, 0, wx.LEFT | wx.RIGHT | wx.BOTTOM, 12)
        row = wx.BoxSizer(wx.HORIZONTAL)
        save = wx.Button(panel, label="保存设置和密钥")
        close = wx.Button(panel, wx.ID_CLOSE, "关闭设置")
        row.Add(save, 0, wx.RIGHT, 8)
        row.Add(close, 0)
        outer.Add(row, 0, wx.ALIGN_RIGHT | wx.RIGHT | wx.BOTTOM, 12)
        panel.SetSizer(outer)
        model_values = list(ai_search.DEEPSEEK_MODELS.values())
        effort_values = list(ai_search.DEEPSEEK_EFFORTS.values())
        self.model.SetSelection(model_values.index(self.profile["model"]) if self.profile["model"] in model_values else 0)
        saved_effort = self.profile.get("effort", "default")
        self.effort.SetSelection(effort_values.index(saved_effort) if saved_effort in effort_values else 0)
        self.Bind(wx.EVT_BUTTON, self._save, save)
        self.Bind(wx.EVT_BUTTON, lambda event: self.EndModal(wx.ID_CLOSE), close)
        self.model.SetFocus()
        self.CentreOnParent()

    def _save(self, _event):
        try:
            profile = dict(self.profile)
            profile["name"] = "DeepSeek"
            profile["kind"] = "openai"
            profile["base_url"] = "https://api.deepseek.com"
            profile["model"] = ai_search.DEEPSEEK_MODELS[self.model.GetStringSelection()]
            profile["effort"] = ai_search.DEEPSEEK_EFFORTS[self.effort.GetStringSelection()]
            key = self.key.GetValue().strip()
            if key:
                ai_search.save_key(profile["id"], key)
            elif not ai_search.load_key(profile["id"]):
                raise ValueError("请填写 DeepSeek API 密钥。")
            profiles = ai_search.load_profiles()
            for index, item in enumerate(profiles):
                if item["id"] == profile["id"]:
                    profiles[index] = profile
                    break
            else:
                profiles.append(profile)
            ai_search.save_profiles(profiles)
            self.profile = profile
            self.key.SetValue("")
            wx.MessageBox("DeepSeek 设置已保存。", "DeepSeek 设置", wx.OK | wx.ICON_INFORMATION, self)
        except Exception as exc:
            wx.MessageBox(str(exc), "保存设置失败", wx.OK | wx.ICON_ERROR, self)


class AiSearchDialog(wx.Dialog):
    def __init__(self, parent):
        super().__init__(parent, title="AI 大模型搜索", size=(650, 260),
                         style=wx.DEFAULT_DIALOG_STYLE | wx.RESIZE_BORDER)
        self.busy = False
        self._closing = False
        self._balance_request_id = 0
        self._balance_menu_label = "剩余：正在查询"
        self._menu_balance_item = None
        panel = wx.Panel(self)
        outer = wx.BoxSizer(wx.VERTICAL)
        search_row = wx.BoxSizer(wx.HORIZONTAL)
        search_row.Add(wx.StaticText(panel, label="搜索内容："), 0, wx.ALIGN_CENTER_VERTICAL | wx.RIGHT, 8)
        self.question = wx.TextCtrl(panel, style=wx.TE_PROCESS_ENTER)
        self.question.SetName("向 DeepSeek 搜索的问题")
        search_row.Add(self.question, 1, wx.RIGHT, 8)
        self.search_button = wx.Button(panel, label="搜索")
        search_row.Add(self.search_button)
        outer.Add(search_row, 0, wx.EXPAND | wx.ALL, 10)
        balance_row = wx.BoxSizer(wx.HORIZONTAL)
        balance_row.Add(wx.StaticText(panel, label="当前余额："), 0, wx.ALIGN_CENTER_VERTICAL | wx.RIGHT, 8)
        self.balance = wx.TextCtrl(panel, value="切换到此项时查询当前余额", style=wx.TE_READONLY)
        self.balance.SetName("当前余额，按 Tab 切换到此项时自动查询")
        balance_row.Add(self.balance, 1)
        outer.Add(balance_row, 0, wx.EXPAND | wx.LEFT | wx.RIGHT | wx.BOTTOM, 10)
        self.status = wx.StaticText(panel, label="菜单键或 Shift+F10 可设置 DeepSeek 模型、思考档位和密钥。")
        outer.Add(self.status, 0, wx.EXPAND | wx.LEFT | wx.RIGHT | wx.BOTTOM, 10)
        close = wx.Button(panel, wx.ID_CLOSE, "关闭")
        outer.Add(close, 0, wx.ALIGN_RIGHT | wx.RIGHT | wx.BOTTOM, 10)
        panel.SetSizer(outer)
        self.Bind(wx.EVT_BUTTON, self._search, self.search_button)
        self.Bind(wx.EVT_TEXT_ENTER, self._search, self.question)
        self.Bind(wx.EVT_BUTTON, lambda event: self.Close(), close)
        self.Bind(wx.EVT_CLOSE, self._on_close)
        self.Bind(wx.EVT_CHAR_HOOK, self._on_key)
        for control in (self.question, self.search_button, self.balance):
            control.Bind(wx.EVT_CONTEXT_MENU, self._show_menu)
        self.Bind(wx.EVT_CONTEXT_MENU, self._show_menu)
        self.balance.Bind(wx.EVT_SET_FOCUS, self._on_balance_focus)
        self.question.SetFocus()
        self.CentreOnParent()
        wx.CallAfter(self._refresh_balance)

    def _settings(self, _event):
        dialog = DeepSeekSettingsDialog(self)
        try:
            dialog.ShowModal()
        finally:
            dialog.Destroy()
        self.question.SetFocus()
        self._refresh_balance()

    def _show_menu(self, _event):
        menu = wx.Menu()
        item = menu.Append(wx.ID_ANY, "DeepSeek 模型、思考档位与 API 密钥设置...")
        menu.Bind(wx.EVT_MENU, self._settings, item)
        self._menu_balance_item = menu.Append(wx.ID_ANY, self._balance_menu_label)
        menu.Bind(wx.EVT_MENU, lambda event: speech.announce(self._balance_menu_label, urgent=True), self._menu_balance_item)
        self._refresh_balance()
        try:
            self.PopupMenu(menu)
        finally:
            self._menu_balance_item = None
            menu.Destroy()

    def _on_balance_focus(self, event):
        event.Skip()
        self._refresh_balance(announce=True)

    def _refresh_balance(self, announce=False):
        self._balance_request_id += 1
        request_id = self._balance_request_id
        profile = ai_search.load_deepseek_profile()
        try:
            key = ai_search.load_key(profile["id"])
        except Exception as exc:
            self.balance.SetValue(str(exc))
            self._set_menu_balance_label("剩余：查询失败")
            if announce:
                speech.announce(str(exc), urgent=True)
            return
        if not key:
            message = "请按菜单键先保存 DeepSeek API 密钥"
            self.balance.SetValue(message)
            self._set_menu_balance_label("剩余：请先保存 API 密钥")
            if announce:
                speech.announce(message, urgent=True)
            return
        self.balance.SetValue("正在查询余额")
        if announce:
            speech.announce("正在查询余额", urgent=True)

        def worker():
            try:
                details = ai_search.get_balance_details(profile, key)
                result = ai_search.format_balance_text(details)
                menu_label = ai_search.format_balance_menu(details)
            except Exception as exc:
                result = "余额查询失败：" + str(exc)
                menu_label = "剩余：查询失败"
            wx.CallAfter(self._finish_balance, request_id, result, menu_label, announce)

        threading.Thread(target=worker, daemon=True).start()

    def _set_menu_balance_label(self, label):
        self._balance_menu_label = label
        if self._menu_balance_item is not None:
            self._menu_balance_item.SetItemLabel(label)

    def _finish_balance(self, request_id, result, menu_label, announce):
        try:
            if self._closing or self.IsBeingDeleted() or request_id != self._balance_request_id:
                return
            self.balance.SetValue(result)
            self._set_menu_balance_label(menu_label)
            if announce and wx.Window.FindFocus() == self.balance:
                speech.announce(result, urgent=True)
        except RuntimeError:
            pass

    def _search(self, _event):
        if self.busy:
            return
        profile = ai_search.load_deepseek_profile()
        try:
            key = ai_search.load_key(profile["id"])
        except Exception as exc:
            wx.MessageBox(str(exc), "无法搜索", wx.OK | wx.ICON_ERROR, self)
            return
        question = self.question.GetValue().strip()
        if not key or not question:
            wx.MessageBox("请按菜单键保存 API 密钥，并填写搜索内容。", "无法搜索", wx.OK | wx.ICON_ERROR, self)
            return
        self.busy = True
        self.search_button.Enable(False)
        self.SetTitle("AI 大模型搜索 - 任务正在处理")
        self.status.SetLabel("任务正在处理")

        def worker():
            try:
                result = ai_search.ask(profile, key, question)
                error = None
                timed_out = False
            except Exception as exc:
                result, error = "", str(exc)
                timed_out = isinstance(exc, TimeoutError) or isinstance(
                    exc.__cause__, requests.exceptions.Timeout
                )
            wx.CallAfter(self._finish, result, error, timed_out)

        threading.Thread(target=worker, daemon=True).start()
        feedback_sounds.play_cue("ai_sent")

    def _finish(self, result, error, timed_out=False):
        try:
            if self._closing or self.IsBeingDeleted():
                return
            self.busy = False
            self.search_button.Enable(True)
            self.SetTitle("AI 大模型搜索")
            if error:
                feedback_sounds.play_cue("ai_timeout" if timed_out else "task_failure")
                self.status.SetLabel("搜索失败：" + error)
                wx.MessageBox(error, "AI 搜索失败", wx.OK | wx.ICON_ERROR, self)
            else:
                feedback_sounds.play_cue("ai_answer")
                self.status.SetLabel("搜索完成。")
                self._refresh_balance()
                self._show_result(result)
        except RuntimeError:
            pass

    def _show_result(self, result):
        dialog = wx.Dialog(self, title="AI 搜索文字结果", size=(800, 600),
                           style=wx.DEFAULT_DIALOG_STYLE | wx.RESIZE_BORDER)
        try:
            outer = wx.BoxSizer(wx.VERTICAL)
            content = wx.TextCtrl(dialog, value=ai_search.plain_result_text(result),
                                  style=wx.TE_MULTILINE | wx.TE_READONLY | wx.TE_RICH2)
            content.SetName("AI 搜索文字结果")
            outer.Add(content, 1, wx.EXPAND | wx.ALL, 10)
            close = wx.Button(dialog, wx.ID_CLOSE, "关闭结果")
            outer.Add(close, 0, wx.ALIGN_RIGHT | wx.RIGHT | wx.BOTTOM, 10)
            close.Bind(wx.EVT_BUTTON, lambda event: dialog.EndModal(wx.ID_CLOSE))
            dialog.SetSizer(outer)
            content.SetFocus()
            dialog.ShowModal()
        finally:
            dialog.Destroy()
        self.question.SetFocus()

    def _on_key(self, event):
        code = event.GetKeyCode()
        if code == wx.WXK_MENU or (code == wx.WXK_F10 and event.ShiftDown()):
            self._show_menu(event)
            return
        if self.busy and not event.HasAnyModifiers():
            raw = getattr(event, "GetRawKeyCode", lambda: None)()
            flags = getattr(event, "GetRawKeyFlags", lambda: 0)()
            if raw == 0x68 or code in (wx.WXK_NUMPAD8, wx.WXK_NUMPAD_UP) or (code == wx.WXK_UP and raw == 0x26 and not flags & 0x01000000):
                speech.announce("任务正在处理", urgent=True)
                return
        event.Skip()

    def _on_close(self, _event):
        self._closing = True
        self._balance_request_id += 1
        if self.IsModal():
            self.EndModal(wx.ID_CLOSE)
        else:
            self.Destroy()


def open_ai_search(parent):
    dialog = AiSearchDialog(parent)
    try:
        dialog.ShowModal()
    finally:
        dialog.Destroy()
