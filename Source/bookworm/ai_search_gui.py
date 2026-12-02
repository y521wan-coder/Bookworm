"""Accessible DeepSeek text search, balance, and model settings."""

import io
import threading
from pathlib import Path

import requests
import wx

from bookworm import ai_search, feedback_sounds, speech
from bookworm.ai_conversations import Attachment, Conversations


_request_lock = threading.Lock()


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
        super().__init__(parent, title="AI 大模型搜索", size=(720, 380),
                         style=wx.DEFAULT_DIALOG_STYLE | wx.RESIZE_BORDER)
        self.store = Conversations()
        self.chat = self.store.current()
        self.online = bool(self.store.setting("online", 1))
        self.pending = []
        self.busy = False
        self._closing = False
        self._balance_request_id = 0
        self._balance_menu_label = "剩余：正在查询"
        self._menu_balance_item = None
        panel = wx.Panel(self)
        outer = wx.BoxSizer(wx.VERTICAL)
        search_row = wx.BoxSizer(wx.HORIZONTAL)
        search_row.Add(wx.StaticText(panel, label="搜索内容："), 0, wx.ALIGN_CENTER_VERTICAL | wx.RIGHT, 8)
        self.question = wx.TextCtrl(panel, style=wx.TE_MULTILINE | wx.TE_RICH2)
        self.question.SetMaxLength(0x7ffffffe)
        self.question.SetName("向 DeepSeek 搜索的问题")
        search_row.Add(self.question, 1, wx.RIGHT, 8)
        self.search_button = wx.Button(panel, label="搜索")
        search_row.Add(self.search_button)
        outer.Add(search_row, 1, wx.EXPAND | wx.ALL, 10)
        self.mode = wx.StaticText(panel)
        outer.Add(self.mode, 0, wx.EXPAND | wx.LEFT, 10)
        self._update_mode()
        self.attachments = wx.StaticText(panel, label="待发送附件：无")
        outer.Add(self.attachments, 0, wx.EXPAND | wx.LEFT, 10)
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
        self.question.Bind(wx.EVT_TEXT_PASTE, self._on_paste)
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
        menu.AppendSeparator()
        for label, enabled in (("联网模式", True), ("不联网模式", False)):
            item = menu.AppendRadioItem(wx.ID_ANY, label)
            if self.online == enabled:
                item.Check()
            menu.Bind(wx.EVT_MENU, lambda event, value=enabled: self._set_mode(value), item)
        menu.AppendSeparator()
        entries = [
            ("粘贴", self._paste, True),
            ("移除待发送附件", self._remove_attachment, bool(self.pending)),
            ("新建会话", self._new_chat, True),
            ("历史会话", self._history, True),
            ("清除当前会话", lambda: self._clear(self.chat), True),
            ("清除全部会话", lambda: self._clear(None), True),
        ]
        if self.store.pending_deletions():
            entries.append(("重试清理云端附件", self._delete_cloud, True))
        for label, action, enabled in entries:
            item = menu.Append(wx.ID_ANY, label)
            item.Enable(enabled and not _request_lock.locked())
            menu.Bind(wx.EVT_MENU, lambda event, callback=action: callback(), item)
        usage = self.store.last_usage(self.chat)
        if usage:
            inputs = usage.get("prompt_tokens", usage.get("input_tokens", 0))
            outputs = usage.get("completion_tokens", usage.get("output_tokens", 0))
            cached = usage.get("prompt_cache_hit_tokens", (usage.get("input_tokens_details") or {}).get("cached_tokens", 0))
            label = f"上次用量：输入 {inputs}，其中缓存命中 {cached}，输出 {outputs} token"
            item = menu.Append(wx.ID_ANY, label)
            menu.Bind(wx.EVT_MENU, lambda event: speech.announce(label, urgent=True), item)
        self._refresh_balance()
        try:
            self.PopupMenu(menu)
        finally:
            self._menu_balance_item = None
            menu.Destroy()

    def _update_mode(self):
        label = "联网模式" if self.online else "不联网模式"
        self.mode.SetLabel(f"当前会话 {self.chat}，{label}")
        self.question.SetName(f"向 DeepSeek 提问，{label}，回车发送，Shift+回车换行")

    def _set_mode(self, value):
        self.store.set_setting("online", int(value))
        self.online = value
        self._update_mode()
        speech.announce(self.mode.GetLabel(), urgent=True)

    def _update_attachments(self):
        names = "、".join(item.name for item in self.pending)
        self.attachments.SetLabel("待发送附件：" + (names or "无"))
        speech.announce(self.attachments.GetLabel(), urgent=True)

    def _on_paste(self, event):
        if not self._paste():
            event.Skip()

    def _paste(self):
        if self.busy or not wx.TheClipboard.Open():
            return False
        added = []
        try:
            files = wx.FileDataObject()
            png = wx.CustomDataObject("PNG")
            bitmap = wx.BitmapDataObject()
            if wx.TheClipboard.GetData(files) and files.GetFilenames():
                for name in files.GetFilenames():
                    path = Path(name)
                    if not path.is_file():
                        raise ValueError("请选择文件，不能发送文件夹。")
                    added.append(Attachment(path.name, path=path))
            elif wx.TheClipboard.GetData(png) and png.GetSize():
                added.append(Attachment("剪贴板图片.png", image=bytes(png.GetData())))
            elif wx.TheClipboard.GetData(bitmap) and bitmap.GetBitmap().IsOk():
                stream = io.BytesIO()
                if not bitmap.GetBitmap().ConvertToImage().SaveFile(stream, wx.BITMAP_TYPE_PNG):
                    raise ValueError("无法读取剪贴板图片。")
                added.append(Attachment("剪贴板图片.png", image=stream.getvalue()))
            else:
                text = wx.TextDataObject()
                if wx.TheClipboard.GetData(text):
                    self.question.WriteText(text.GetText())
                    return True
        except Exception as exc:
            wx.CallAfter(wx.MessageBox, str(exc), "粘贴失败", wx.OK | wx.ICON_ERROR, self)
            return True
        finally:
            wx.TheClipboard.Close()
        if not added:
            return False
        for item in added:
            if item not in self.pending:
                self.pending.append(item)
        self._update_attachments()
        return True

    def _remove_attachment(self):
        with wx.SingleChoiceDialog(self, "选择要移除的附件", "待发送附件",
                                   [item.name for item in self.pending]) as dialog:
            if dialog.ShowModal() == wx.ID_OK:
                self.pending.pop(dialog.GetSelection())
                self._update_attachments()

    def _change_chat(self, chat):
        self.chat = chat
        self.store.set_setting("active", chat)
        self.question.Clear()
        self.pending.clear()
        self._update_attachments()
        self._update_mode()
        self.question.SetFocus()

    def _discard_draft(self):
        return not (self.question.GetValue() or self.pending) or wx.MessageBox(
            "放弃当前尚未发送的草稿？", "切换会话", wx.YES_NO | wx.NO_DEFAULT, self) == wx.YES

    def _new_chat(self):
        if self._discard_draft():
            self._change_chat(self.store.new())

    def _history(self):
        chats = self.store.list()
        if not chats:
            wx.MessageBox("还没有会话记录。", "历史会话", parent=self)
            return
        with wx.SingleChoiceDialog(self, "选择要查看和继续的会话", "历史会话",
                                   [f"{i}　{title}" for i, title in chats]) as dialog:
            if dialog.ShowModal() != wx.ID_OK:
                return
            chat = chats[dialog.GetSelection()][0]
        if chat != self.chat:
            if not self._discard_draft():
                return
            self._change_chat(chat)
        rows = []
        for turn in self.store.turns(chat):
            names = "、".join(item["name"] for item in turn["files"])
            rows.append("我：" + turn["question"] + ("\n附件：" + names if names else "")
                        + "\nDeepSeek：" + ai_search.plain_result_text(turn["answer"]))
        self._show_result("\n\n".join(rows) or "本会话还没有完成的问答。")

    def _clear(self, chat):
        title = "清除全部会话" if chat is None else "清除当前会话"
        with wx.MessageDialog(self, "确定删除所选范围内的本机会话记录和草稿？", title,
                              wx.YES_NO | wx.NO_DEFAULT | wx.ICON_QUESTION) as dialog:
            has_files = self.store.has_uploads(chat)
            if has_files:
                dialog.SetExtendedMessage("可以同时删除这些会话上传到 DeepSeek 的附件。")
            if dialog.ShowModal() != wx.ID_YES:
                return
        delete_files = False
        if has_files:
            answer = wx.MessageBox("也从 DeepSeek 删除这些会话上传的附件？选“否”只清除本机记录。",
                                   title, wx.YES_NO | wx.CANCEL | wx.NO_DEFAULT, self)
            if answer == wx.CANCEL:
                return
            delete_files = answer == wx.YES
        self.store.clear(chat, delete_files=delete_files)
        self._change_chat(self.store.current())
        if delete_files:
            self._delete_cloud()

    def _delete_cloud(self):
        profile = ai_search.load_deepseek_profile()
        try:
            key = ai_search.load_key(profile["id"])
            if not key:
                raise ValueError("请先保存原账号的 API 密钥，再从菜单重试清理云端附件。")
        except Exception as exc:
            wx.MessageBox(str(exc), "云端附件清理", parent=self)
            return
        if not _request_lock.acquire(blocking=False):
            return
        self.busy = True
        self.search_button.Disable()
        self.status.SetLabel("正在清理云端附件")

        def worker():
            message = "云端附件已清理。"
            try:
                for file_id in self.store.pending_deletions():
                    ai_search.delete_file(key, file_id)
                    self.store.deleted(file_id)
            except Exception:
                message = "云端附件尚未全部清理。请核对网络和账号后，从菜单重试清理。"
            finally:
                _request_lock.release()
            wx.CallAfter(self._cleanup_done, message)

        threading.Thread(target=worker, daemon=True).start()

    def _cleanup_done(self, message):
        if self._closing:
            return
        self.busy = False
        self.search_button.Enable()
        self.status.SetLabel(message)
        speech.announce(message, urgent=True)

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
        pending = list(self.pending)
        if not question and pending:
            question = "请描述图片或概括附件的主要内容。"
        if not key or not question:
            wx.MessageBox("请按菜单键保存 API 密钥，并填写搜索内容。", "无法搜索", wx.OK | wx.ICON_ERROR, self)
            return
        if _request_lock.locked():
            wx.MessageBox("上一次请求仍在处理中。", "DeepSeek", parent=self)
            return
        chat, online = self.chat, self.online
        history = self.store.turns(chat)
        if profile["model"] == "deepseek-v4-pro" and (pending or any(t["files"] for t in history)):
            if wx.MessageBox("这次对话含附件，需要使用 Flash。仅本次切换并发送？",
                             "附件模型", wx.YES_NO | wx.NO_DEFAULT, self) != wx.YES:
                return
            profile = dict(profile, model="deepseek-flash")
        if not _request_lock.acquire(blocking=False):
            return
        self.busy = True
        self.question.SetEditable(False)
        self.search_button.Enable(False)
        self.SetTitle("AI 大模型搜索 - 任务正在处理")
        self.status.SetLabel("任务正在处理")

        def worker():
            try:
                files = []
                known = set()
                for item in pending:
                    file_id = self.store.attach(chat, item, lambda name, purpose, data:
                                                ai_search.upload_file(key, name, purpose, data))
                    if file_id not in known:
                        files.append({"id": file_id, "name": item.name})
                        known.add(file_id)
                turn = ai_search.deepseek_turn(profile, key, question, history=history, files=files,
                                               online=online, limit=ai_search.output_limit(profile["model"], key))
                self.store.add_turn(chat, turn)
                result = turn["answer"]
                error = None
                timed_out = False
            except Exception as exc:
                result, error = "", str(exc)
                timed_out = isinstance(exc, TimeoutError) or isinstance(
                    exc.__cause__, requests.exceptions.Timeout
                )
            finally:
                _request_lock.release()
            wx.CallAfter(self._finish, result, error, timed_out)

        threading.Thread(target=worker, daemon=True).start()
        feedback_sounds.play_cue("ai_sent")

    def _finish(self, result, error, timed_out=False):
        try:
            if self._closing or self.IsBeingDeleted():
                return
            self.busy = False
            self.question.SetEditable(True)
            self.search_button.Enable(True)
            self.SetTitle("AI 大模型搜索")
            if error:
                feedback_sounds.play_cue("ai_timeout" if timed_out else "task_failure")
                self.status.SetLabel("搜索失败：" + error)
                wx.MessageBox(error, "AI 搜索失败", wx.OK | wx.ICON_ERROR, self)
            else:
                feedback_sounds.play_cue("ai_answer")
                self.question.Clear()
                self.pending.clear()
                self._update_attachments()
                self.status.SetLabel("搜索完成。")
                self._refresh_balance()
                self._show_result(ai_search.plain_result_text(result))
        except RuntimeError:
            pass

    def _show_result(self, result):
        dialog = wx.Dialog(self, title="AI 搜索文字结果", size=(800, 600),
                           style=wx.DEFAULT_DIALOG_STYLE | wx.RESIZE_BORDER)
        try:
            outer = wx.BoxSizer(wx.VERTICAL)
            content = wx.TextCtrl(dialog, style=wx.TE_MULTILINE | wx.TE_READONLY | wx.TE_RICH2)
            content.SetMaxLength(0x7ffffffe)
            content.ChangeValue(result)
            content.SetInsertionPoint(0)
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
        if code in (wx.WXK_MENU, wx.WXK_WINDOWS_MENU) or (code == wx.WXK_F10 and event.ShiftDown()):
            self._show_menu(event)
            return
        if wx.Window.FindFocus() == self.question and not self.busy:
            if code in (wx.WXK_RETURN, wx.WXK_NUMPAD_ENTER):
                if event.ShiftDown():
                    self.question.WriteText("\n")
                else:
                    self._search(event)
                return
            if ((event.ControlDown() and code in (ord("V"), ord("v")))
                    or (event.ShiftDown() and code == wx.WXK_INSERT)):
                if self._paste():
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
