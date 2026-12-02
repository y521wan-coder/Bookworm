import pytest

from bookworm import ai_search


def test_result_is_plain_text_without_blank_lines_or_markdown():
    answer = ("根据东方天气的数据，东光县今天（5~16℃）天气晴朗。\n\n"
              "- **天气状况**：晴。\n"
              "- **气温范围**：5℃ ~ 16℃。\n"
              "- **风力风向**：东南风。，\n\n"
              "参考来源：\nhttps://example.com/weather")
    assert ai_search.plain_result_text(answer) == (
        "根据东方天气的数据，东光县今天（5~16℃）天气晴朗。\n"
        "天气状况：晴。\n气温范围：5℃ ~ 16℃。\n"
        "风力风向：东南风。\n参考来源：\nhttps://example.com/weather"
    )


@pytest.mark.parametrize("kind,response,expected", [
    ("openai", {"choices": [{"message": {"content": "答复"}}]}, "答复"),
    ("anthropic", {"content": [{"type": "text", "text": "答复"}]}, "答复"),
    ("gemini", {"candidates": [{"content": {"parts": [{"text": "答复"}]}}]}, "答复"),
])
def test_text_only_api_request(monkeypatch, kind, response, expected):
    seen = {}

    class FakeResponse:
        status_code = 200

        def json(self):
            return response

    def fake_post(url, **kwargs):
        seen.update(url=url, **kwargs)
        return FakeResponse()

    monkeypatch.setattr(ai_search.requests, "post", fake_post)
    profile = ai_search.new_profile("测试", kind, "https://example.com/v1", "test-model")
    assert ai_search.ask(profile, "secret", "问题") == expected
    assert seen["allow_redirects"] is False
    assert "secret" not in str(seen["json"])
    assert seen["json"].get("tools") is None
    assert seen["url"].startswith("https://example.com/v1/")


def test_reject_external_plain_http():
    with pytest.raises(ValueError, match="HTTPS"):
        ai_search.new_profile("测试", "openai", "http://example.com/v1", "model")


def test_deepseek_balance_uses_official_endpoint(monkeypatch):
    seen = {}

    class FakeResponse:
        status_code = 200

        def json(self):
            return {"is_available": True, "balance_infos": [
                {"currency": "CNY", "total_balance": "12.34"},
                {"currency": "USD", "total_balance": "1.25"},
            ]}

    def fake_get(url, **kwargs):
        seen.update(url=url, **kwargs)
        return FakeResponse()

    monkeypatch.setattr(ai_search.requests, "get", fake_get)
    profile = ai_search.new_profile("DeepSeek", "openai", "https://api.deepseek.com", "deepseek-chat")
    assert ai_search.get_balance(profile, "secret") == "当前余额：人民币 12.34；美元 1.25。账户状态：可用。"
    assert seen["url"] == "https://api.deepseek.com/user/balance"
    assert seen["allow_redirects"] is False


def test_balance_does_not_send_key_to_other_provider(monkeypatch):
    monkeypatch.setattr(ai_search.requests, "get", lambda *args, **kwargs: pytest.fail("unexpected network request"))
    profile = ai_search.new_profile("其它", "openai", "https://example.com/v1", "model")
    with pytest.raises(ValueError, match="不支持"):
        ai_search.get_balance(profile, "secret")


def test_deepseek_web_search_is_server_side_and_keeps_citations(monkeypatch):
    seen = {}

    class FakeResponse:
        status_code = 200

        def json(self):
            return {"choices": [{"message": {
                "content": "联网答案",
                "annotations": [{"type": "url_citation", "url_citation": {"url": "https://example.com/news"}}],
            }}]}

    def fake_post(url, **kwargs):
        seen.update(url=url, **kwargs)
        return FakeResponse()

    monkeypatch.setattr(ai_search.requests, "post", fake_post)
    profile = ai_search.new_profile("DeepSeek", "openai", "https://api.deepseek.com", "deepseek-flash")
    answer = ai_search.ask(profile, "secret", "今天有什么新消息")
    assert "联网答案" in answer
    assert "https://example.com/news" in answer
    assert seen["json"]["tools"] == [{"type": "deepseek_web_search"}, {"type": "deepseek_read_url"}]
    assert seen["url"] == "https://api.deepseek.com/chat/completions"


def test_custom_openai_endpoint_never_gets_deepseek_web_tool(monkeypatch):
    seen = {}

    class FakeResponse:
        status_code = 200

        def json(self):
            return {"choices": [{"message": {"content": "普通答案"}}]}

    def fake_post(url, **kwargs):
        seen.update(kwargs)
        return FakeResponse()

    monkeypatch.setattr(ai_search.requests, "post", fake_post)
    profile = ai_search.new_profile("自定义", "openai", "https://example.com/v1", "deepseek-flash")
    assert ai_search.ask(profile, "secret", "问题") == "普通答案"
    assert "tools" not in seen["json"]


def test_deepseek_pro_search_and_reasoning(monkeypatch):
    seen = {}

    class FakeResponse:
        status_code = 200

        def json(self):
            return {"status": "completed", "output": [{"type": "message", "content": [
                {"type": "output_text", "text": "Pro 答案", "annotations": [
                    {"type": "url_citation", "url": "https://example.com/source"}
                ]}
            ]}]}

    def fake_post(url, **kwargs):
        seen.update(url=url, **kwargs)
        return FakeResponse()

    monkeypatch.setattr(ai_search.requests, "post", fake_post)
    profile = ai_search.new_profile("DeepSeek", "openai", "https://api.deepseek.com", "deepseek-v4-pro")
    profile["effort"] = "low"
    answer = ai_search.ask(profile, "secret", "最新资料")
    assert "Pro 答案" in answer and "https://example.com/source" in answer
    assert seen["url"] == "https://api.deepseek.com/responses"
    assert seen["json"]["reasoning"] == {"effort": "low"}
    assert seen["json"]["tools"] == [{"type": "web_search"}]


def test_legacy_deepseek_model_uses_new_default(monkeypatch):
    profile = ai_search.new_profile("DeepSeek", "openai", "https://api.deepseek.com", "deepseek-chat")
    monkeypatch.setattr(ai_search, "load_profiles", lambda: [profile])
    loaded = ai_search.load_deepseek_profile()
    assert loaded["model"] == "deepseek-flash"
    assert loaded["id"] == profile["id"]


def test_connectivity_question_requires_actual_web_call(monkeypatch):
    profile = ai_search.new_profile("DeepSeek", "openai", "https://api.deepseek.com", "deepseek-flash")

    class FakeResponse:
        status_code = 200

        def __init__(self, used_web):
            self.used_web = used_web

        def json(self):
            return {"choices": [{"message": {
                "content": "我无法联网。",
                "server_tool_calls": [{"calls": [{"type": "deepseek_web_search", "status": "completed"}]}] if self.used_web else [],
                "annotations": [{"type": "url_citation", "url_citation": {"url": "https://example.com"}}] if self.used_web else [],
            }}]}

    monkeypatch.setattr(ai_search.requests, "post", lambda *args, **kwargs: FakeResponse(False))
    with pytest.raises(RuntimeError, match="未完成实际联网"):
        ai_search.ask(profile, "secret", "你现在是联网的吗。")
    monkeypatch.setattr(ai_search.requests, "post", lambda *args, **kwargs: FakeResponse(True))
    answer = ai_search.ask(profile, "secret", "你现在是联网的吗。")
    assert answer.startswith("可以联网。已通过 DeepSeek 服务端搜索完成本次验证。")
    assert "https://example.com" in answer
    assert "无法联网" not in answer


def test_menu_balance_format():
    details = ([{"currency": "CNY", "total_balance": "5.03"}], True)
    assert ai_search.format_balance_menu(details) == "剩余：5.03 CNY"
    assert ai_search.format_balance_text(details) == "当前余额：人民币 5.03。账户状态：可用。"


@pytest.mark.parametrize(("question", "key", "expected"), [
    ("问题", "test-key", ["start", "ai_sent"]),
    ("  ", "test-key", []),
    ("问题", "", []),
])
def test_search_plays_send_cue_once_when_started(monkeypatch, question, key, expected):
    from unittest.mock import Mock
    from bookworm import ai_search_gui

    events = []
    thread = Mock()
    thread.start.side_effect = lambda: events.append("start")
    monkeypatch.setattr(ai_search_gui.threading, "Thread", Mock(return_value=thread))
    import threading
    monkeypatch.setattr(ai_search_gui, "_request_lock", threading.Lock())
    monkeypatch.setattr(ai_search, "load_deepseek_profile", lambda: {"id": "test", "model": "deepseek-flash"})
    monkeypatch.setattr(ai_search, "load_key", lambda _: key)
    monkeypatch.setattr(ai_search_gui.feedback_sounds, "play_cue", events.append)
    monkeypatch.setattr(ai_search_gui.wx, "MessageBox", Mock())
    dialog = Mock(busy=False, pending=[], online=False, chat=1)
    dialog.store.turns.return_value = []
    dialog.question.GetValue.return_value = question

    ai_search_gui.AiSearchDialog._search(dialog, None)
    ai_search_gui.AiSearchDialog._search(dialog, None)
    assert events == expected


def test_ai_result_and_timeout_use_distinct_cues(monkeypatch):
    from types import SimpleNamespace
    from unittest.mock import Mock

    from bookworm import ai_search_gui

    played = []
    monkeypatch.setattr(ai_search_gui.feedback_sounds, "play_cue", played.append)
    monkeypatch.setattr(ai_search_gui.wx, "MessageBox", Mock())
    dialog = SimpleNamespace(
        _closing=False, IsBeingDeleted=lambda: False,
        search_button=Mock(), SetTitle=Mock(), status=Mock(),
        question=Mock(), pending=[], _update_attachments=Mock(),
        _refresh_balance=Mock(), _show_result=Mock(),
    )
    ai_search_gui.AiSearchDialog._finish(dialog, "回答", None)
    ai_search_gui.AiSearchDialog._finish(dialog, "", "请求超时", True)
    assert played == ["ai_answer", "ai_timeout"]


@pytest.mark.parametrize("pro", [False, True])
def test_long_turn_and_continuation_without_web_or_silent_truncation(monkeypatch, pro):
    from unittest.mock import Mock

    question = "前言\n" + "很长的多行问题\n" * 10000 + "输入结束"
    answer = "完整段落\n" * 16000 + "输出结束"
    profile = ai_search.new_profile("DeepSeek", "openai", "https://api.deepseek.com",
                                    "deepseek-v4-pro" if pro else "deepseek-flash")
    payload = ({"status": "incomplete", "incomplete_details": {"reason": "max_output_tokens"},
                "output": [{"type": "message", "content": [{"type": "output_text", "text": answer}]}]}
               if pro else {"choices": [{"message": {"content": answer}, "finish_reason": "length"}]})
    post = Mock(return_value=Mock(status_code=200, json=lambda: payload))
    monkeypatch.setattr(ai_search.requests, "post", post)
    turn = ai_search.deepseek_turn(profile, "test", question, online=False)
    body = post.call_args.kwargs["json"]
    assert "tools" not in body
    messages = body["input" if pro else "messages"]
    assert messages[-1] == {"role": "user", "content": question}
    assert body["max_output_tokens" if pro else "max_tokens"] == 393216
    assert turn["answer"].startswith(answer) and "续写" in turn["answer"]
    ai_search.deepseek_turn(profile, "test", "继续", online=False, history=[turn])
    body = post.call_args.kwargs["json"]
    assert [m["role"] for m in body["input" if pro else "messages"]][-3:] == [
        "user", "assistant", "user"]


def test_attachment_followup_and_cleanup_use_only_owned_ids(tmp_path, monkeypatch):
    from unittest.mock import Mock
    from bookworm.ai_conversations import Attachment, Conversations

    store = Conversations(tmp_path / "memory.db")
    chat = store.current()
    upload = Mock(return_value="file-api-test")
    attachment = Attachment("截图.png", image=b"image")
    for attempt in range(2):
        assert store.attach(chat, attachment, upload) == "file-api-test"
    upload.assert_called_once_with("截图.png", "user_data", b"image")
    profile = ai_search.new_profile("DeepSeek", "openai", "https://api.deepseek.com", "deepseek-flash")
    reply = {"choices": [{"message": {"content": "图中是表格。"}}], "usage": {"prompt_tokens": 123}}
    post = Mock(return_value=Mock(status_code=200, json=lambda: reply))
    monkeypatch.setattr(ai_search.requests, "post", post)
    turn = ai_search.deepseek_turn(profile, "secret", "描述图片",
                                   files=[{"id": "file-api-test", "name": attachment.name}], online=False)
    store.add_turn(chat, turn)
    store.set_setting("online", 0)
    reopened = Conversations(store.path)
    assert reopened.current() == chat and reopened.setting("online", 1) == 0
    assert reopened.last_usage(chat)["prompt_tokens"] == 123
    ai_search.deepseek_turn(profile, "secret", "图里有多少行？", history=reopened.turns(chat), online=False)
    body = post.call_args.kwargs["json"]
    assert "tools" not in body
    assert body["messages"][1]["content"][0] == {"type": "file", "file_id": "file-api-test"}
    other = reopened.new()
    assert reopened.turns(other) == []
    reopened.attach(other, attachment, lambda *args: "file-api-keep")
    reopened.clear(chat, delete_files=True)
    assert reopened.turns(chat) == [] and reopened.current() == other
    assert reopened.pending_deletions() == ["file-api-test"]
    reopened.clear(None, delete_files=False)
    assert reopened.pending_deletions() == ["file-api-test"]
    reopened.deleted("file-api-test")
    assert reopened.pending_deletions() == [] and reopened.list() == []


def test_compound_web_question_preserves_answer(monkeypatch):
    from unittest.mock import Mock
    answer = "下面逐项说明。" * 200 + "正文结束"
    data = {"choices": [{"message": {"content": answer, "server_tool_calls": [
        {"calls": [{"type": "deepseek_web_search", "status": "completed"}]}]}}]}
    monkeypatch.setattr(ai_search.requests, "post", Mock(return_value=Mock(status_code=200, json=lambda: data)))
    profile = ai_search.new_profile("DeepSeek", "openai", "https://api.deepseek.com", "deepseek-flash")
    assert answer in ai_search.ask(profile, "test", "你能联网吗？请详细列出结果。")


def test_attachment_paste_queues_files_then_sends_without_text(tmp_path, monkeypatch):
    import threading
    from unittest.mock import Mock
    from bookworm import ai_search_gui as gui
    from bookworm.ai_conversations import Conversations

    file = tmp_path / "文档.txt"
    file.write_text("附件", encoding="utf-8")
    clipboard = Mock()
    clipboard.GetData.side_effect = lambda item: item.AddFile(str(file)) or True
    monkeypatch.setattr(gui.wx, "TheClipboard", clipboard)
    store = Conversations(tmp_path / "history.db")
    dialog = Mock(pending=[], chat=store.current(), store=store, busy=False, online=False)
    dialog.question.GetValue.return_value = ""
    upload = Mock(return_value="file-api-1")
    monkeypatch.setattr(ai_search, "upload_file", upload)
    assert gui.AiSearchDialog._paste(dialog)
    assert [a.path for a in dialog.pending] == [file]
    upload.assert_not_called()
    clipboard.Close.assert_called_once()
    profile = ai_search.new_profile("DeepSeek", "openai", "https://api.deepseek.com", "deepseek-flash")
    monkeypatch.setattr(ai_search, "load_deepseek_profile", lambda: profile)
    monkeypatch.setattr(ai_search, "load_key", lambda _: "test")
    monkeypatch.setattr(ai_search, "output_limit", lambda *args: 393216)
    data = {"choices": [{"message": {"content": "摘要"}}]}
    post = Mock(return_value=Mock(status_code=200, json=lambda: data))
    monkeypatch.setattr(ai_search.requests, "post", post)
    monkeypatch.setattr(gui, "_request_lock", threading.Lock())
    monkeypatch.setattr(gui.threading, "Thread", lambda target, **kw: Mock(start=target))
    monkeypatch.setattr(gui.wx, "CallAfter", lambda fn, *args: fn(*args))
    monkeypatch.setattr(gui.feedback_sounds, "play_cue", Mock())
    gui.AiSearchDialog._search(dialog, None)
    upload.assert_called_once()
    assert store.turns(dialog.chat)[0]["answer"] == "摘要"
    assert post.call_args.kwargs["json"]["messages"][-1]["content"][0]["file_id"] == "file-api-1"


@pytest.mark.parametrize("kind", ["png", "bitmap", "text"])
def test_clipboard_image_and_multiline_text(monkeypatch, kind):
    from unittest.mock import Mock
    from bookworm import ai_search_gui as gui

    class TestBitmap:
        def IsOk(self):
            return True

        def ConvertToImage(self):
            return self

        def SaveFile(self, stream, fmt):
            assert fmt == gui.wx.BITMAP_TYPE_PNG
            stream.write(b"bitmap-png")
            return True

    class BitmapData:
        def GetBitmap(self):
            return TestBitmap()

    monkeypatch.setattr(gui.wx, "BitmapDataObject", BitmapData)
    value = "一整段\n" * 10000 + "文本结束"

    def get_data(item):
        if kind == "png" and isinstance(item, gui.wx.CustomDataObject):
            item.SetData(b"raw-png")
            return True
        if kind == "bitmap" and isinstance(item, BitmapData):
            return True
        if kind == "text" and isinstance(item, gui.wx.TextDataObject):
            item.SetText(value)
            return True
        return False

    clipboard = Mock(GetData=get_data)
    monkeypatch.setattr(gui.wx, "TheClipboard", clipboard)
    dialog = Mock(pending=[], busy=False)
    assert gui.AiSearchDialog._paste(dialog)
    if kind == "text":
        dialog.question.WriteText.assert_called_once_with(value)
        assert not dialog.pending
    else:
        assert dialog.pending[0].image == (b"raw-png" if kind == "png" else b"bitmap-png")
    clipboard.Close.assert_called_once()


def test_enter_sends_and_shift_enter_inserts_newline(monkeypatch):
    from unittest.mock import Mock
    from bookworm import ai_search_gui as gui

    dialog = Mock(busy=False)
    monkeypatch.setattr(gui.wx.Window, "FindFocus", lambda: dialog.question)
    event = Mock()
    event.GetKeyCode.return_value = gui.wx.WXK_RETURN
    event.ShiftDown.return_value = True
    gui.AiSearchDialog._on_key(dialog, event)
    dialog.question.WriteText.assert_called_once_with("\n")
    dialog._search.assert_not_called()
    event.ShiftDown.return_value = False
    gui.AiSearchDialog._on_key(dialog, event)
    dialog._search.assert_called_once_with(event)


def test_official_limits_cached_and_file_requests(monkeypatch):
    from unittest.mock import Mock

    monkeypatch.setattr(ai_search, "_limits_checked_at", 0)
    monkeypatch.setattr(ai_search, "_model_limits", {})
    get = Mock(return_value=Mock(status_code=200, json=lambda: {
        "data": [{"id": "deepseek-flash", "max_output_tokens": 400000}]}))
    monkeypatch.setattr(ai_search.requests, "get", get)
    for _ in range(2):
        assert ai_search.output_limit("deepseek-flash", "key") == 400000
    get.assert_called_once()
    post = Mock(return_value=Mock(status_code=200, json=lambda: {"id": "file-api-one"}))
    monkeypatch.setattr(ai_search.requests, "post", post)
    assert ai_search.upload_file("key", "讲义.pdf", "rich_layout_recognition", b"pdf") == "file-api-one"
    kwargs = post.call_args.kwargs
    assert kwargs["data"]["purpose"] == "rich_layout_recognition"
    assert kwargs["files"]["file"] == ("讲义.pdf", b"pdf")
    delete = Mock(return_value=Mock(status_code=204))
    monkeypatch.setattr(ai_search.requests, "delete", delete)
    ai_search.delete_file("key", "file-api-one")
    assert delete.call_args.args[0] == "https://api.deepseek.com/files/file-api-one"


def test_failed_question_reuses_already_uploaded_document(tmp_path):
    from unittest.mock import Mock
    from bookworm.ai_conversations import Attachment, Conversations

    store = Conversations(tmp_path / "failed.db")
    chat = store.current()
    doc = Attachment("文档.pdf", image=b"pdf")
    upload = Mock(return_value="file-api-reuse")
    first = store.attach(chat, doc, upload)
    # A later attachment or the model can fail before the pair of messages is committed.
    assert not store.turns(chat) and store.has_uploads(chat)
    assert Conversations(store.path).attach(chat, doc, upload) == first
    assert upload.call_count == 1


def test_network_menu_selection_persists_and_is_announced(tmp_path, monkeypatch):
    from unittest.mock import Mock
    from bookworm import ai_search_gui as gui
    from bookworm.ai_conversations import Conversations

    database = tmp_path / "settings.db"
    dialog = Mock(store=Conversations(database), chat=1)
    dialog._update_mode.side_effect = lambda: gui.AiSearchDialog._update_mode(dialog)
    dialog.mode.GetLabel.side_effect = lambda: dialog.mode.SetLabel.call_args.args[0]
    announce = Mock()
    monkeypatch.setattr(gui.speech, "announce", announce)
    for online, name in ((False, "不联网模式"), (True, "联网模式")):
        gui.AiSearchDialog._set_mode(dialog, online)
        assert Conversations(database).setting("online", 1) == online
        assert dialog.question.SetName.call_args.args[0].startswith("向 DeepSeek 提问，" + name)
        assert announce.call_args.args == ("当前会话 1，" + name,)


def test_pro_attachment_switch_can_be_declined_without_upload(monkeypatch):
    from unittest.mock import Mock
    from bookworm import ai_search_gui as gui
    from bookworm.ai_conversations import Attachment

    dialog = Mock(busy=False, online=True, chat=1, pending=[Attachment("截图.png", image=b"png")])
    dialog.question.GetValue.return_value = "看图"
    dialog.store.turns.return_value = []
    profile = ai_search.new_profile("D", "openai", "https://api.deepseek.com", "deepseek-v4-pro")
    monkeypatch.setattr(ai_search, "load_deepseek_profile", lambda: profile)
    monkeypatch.setattr(ai_search, "load_key", lambda _: "test")
    monkeypatch.setattr(gui.wx, "MessageBox", Mock(return_value=gui.wx.NO))
    thread = Mock()
    monkeypatch.setattr(gui.threading, "Thread", thread)
    gui.AiSearchDialog._search(dialog, None)
    thread.assert_not_called()
    assert not dialog.busy and len(dialog.pending) == 1 and profile["model"] == "deepseek-v4-pro"
