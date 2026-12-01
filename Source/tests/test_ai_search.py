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
    monkeypatch.setattr(ai_search, "load_deepseek_profile", lambda: {"id": "test"})
    monkeypatch.setattr(ai_search, "load_key", lambda _: key)
    monkeypatch.setattr(ai_search_gui.feedback_sounds, "play_cue", events.append)
    monkeypatch.setattr(ai_search_gui.wx, "MessageBox", Mock())
    dialog = Mock(busy=False)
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
        _refresh_balance=Mock(), _show_result=Mock(),
    )
    ai_search_gui.AiSearchDialog._finish(dialog, "回答", None)
    ai_search_gui.AiSearchDialog._finish(dialog, "", "请求超时", True)
    assert played == ["ai_answer", "ai_timeout"]
