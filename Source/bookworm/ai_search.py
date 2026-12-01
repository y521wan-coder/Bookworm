"""Text-only model questions. No tools, file access, or agent actions."""

import json
import os
import re
import uuid
from pathlib import Path
from urllib.parse import quote, urlsplit

import requests


PROVIDERS = {
    "DeepSeek": ("openai", "https://api.deepseek.com", "deepseek-flash"),
    "OpenAI": ("openai", "https://api.openai.com/v1", "gpt-4.1-mini"),
    "通义千问": ("openai", "https://dashscope.aliyuncs.com/compatible-mode/v1", "qwen-plus"),
    "智谱 GLM": ("openai", "https://open.bigmodel.cn/api/paas/v4", "glm-4.5"),
    "月之暗面": ("openai", "https://api.moonshot.cn/v1", "moonshot-v1-8k"),
    "Anthropic": ("anthropic", "https://api.anthropic.com/v1", "claude-sonnet-4-5"),
    "Gemini": ("gemini", "https://generativelanguage.googleapis.com/v1beta", "gemini-2.5-flash"),
    "自定义兼容接口": ("openai", "", ""),
}

DEEPSEEK_MODELS = {
    "DeepSeek V4.1 Flash（默认）": "deepseek-flash",
    "DeepSeek V4 Pro": "deepseek-v4-pro",
}
DEEPSEEK_EFFORTS = {
    "默认（高）": "default",
    "不思考": "none",
    "低": "low",
    "高": "high",
    "最高": "max",
}


def load_deepseek_profile():
    for profile in load_profiles():
        if supports_balance(profile):
            profile = dict(profile)
            if profile.get("model") not in DEEPSEEK_MODELS.values():
                profile["model"] = "deepseek-flash"
            return profile
    return new_profile("DeepSeek", "openai", "https://api.deepseek.com", "deepseek-flash")


def settings_path():
    base = Path(os.environ.get("LOCALAPPDATA") or Path.home() / "AppData" / "Local")
    return base / "Bookworm" / "ai_search_providers.json"


def load_profiles():
    path = settings_path()
    if not path.exists():
        return []
    data = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(data, list):
        raise ValueError("AI 提供商配置格式无效。")
    return data


def save_profiles(profiles):
    path = settings_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    temp = path.with_name(path.name + ".tmp")
    temp.write_text(json.dumps(profiles, ensure_ascii=False, indent=2), encoding="utf-8")
    os.replace(temp, path)


def _cred_target(profile_id):
    return "FeichuanReader:AISearch:" + profile_id


def load_key(profile_id):
    import win32cred

    try:
        item = win32cred.CredRead(_cred_target(profile_id), win32cred.CRED_TYPE_GENERIC, 0)
    except Exception as exc:
        if getattr(exc, "winerror", None) == 1168:
            return ""
        raise RuntimeError("无法读取 Windows 凭据管理器中的 API 密钥。") from exc
    blob = item.get("CredentialBlob", b"")
    return blob.decode("utf-16-le") if isinstance(blob, bytes) else str(blob)


def save_key(profile_id, key):
    import win32cred

    win32cred.CredWrite({
        "Type": win32cred.CRED_TYPE_GENERIC,
        "TargetName": _cred_target(profile_id),
        "UserName": "API key",
        "CredentialBlob": key,
        "Persist": win32cred.CRED_PERSIST_LOCAL_MACHINE,
        "Comment": "飞船工具箱 AI 大模型搜索",
    }, 0)


def delete_key(profile_id):
    import win32cred

    try:
        win32cred.CredDelete(_cred_target(profile_id), win32cred.CRED_TYPE_GENERIC, 0)
    except Exception as exc:
        if getattr(exc, "winerror", None) != 1168:
            raise RuntimeError("无法删除 API 密钥。") from exc


def validate_profile(profile):
    kind = profile["kind"]
    if kind not in ("openai", "anthropic", "gemini"):
        raise ValueError("不支持的接口类型。")
    url = profile["base_url"].strip().rstrip("/")
    parsed = urlsplit(url)
    if parsed.username or parsed.password or parsed.query or parsed.fragment:
        raise ValueError("接口地址不能包含账号、密码、查询参数或片段。")
    if parsed.scheme != "https" and not (parsed.scheme == "http" and parsed.hostname in ("localhost", "127.0.0.1", "::1")):
        raise ValueError("接口地址必须使用 HTTPS；仅本机接口允许 HTTP。")
    if not parsed.hostname or not profile["model"].strip():
        raise ValueError("请填写接口地址和模型 ID。")
    return url


def _extract_text(kind, data):
    if kind == "openai":
        content = data["choices"][0]["message"]["content"]
        if isinstance(content, str):
            return content.strip()
        return "\n".join(item.get("text", "") for item in content if item.get("type") == "text").strip()
    if kind == "anthropic":
        return "\n".join(item.get("text", "") for item in data["content"] if item.get("type") == "text").strip()
    return "\n".join(part.get("text", "") for part in data["candidates"][0]["content"]["parts"] if "text" in part).strip()


def plain_result_text(answer):
    """Present model output as compact text for the read-only result control."""
    lines = []
    for source in answer.splitlines():
        line = source.strip()
        if not line:
            continue
        line = re.sub(r"^#{1,6}\s+|^>\s*|^[-*+]\s+|^\d+[.)、]\s+", "", line)
        line = re.sub(r"\*\*(.+?)\*\*|__(.+?)__|\*(.+?)\*|`([^`]+)`",
                      lambda match: next(part for part in match.groups() if part is not None), line)
        line = re.sub(r"([。！？；，、：,.!?;])(?:[。！？；，、：,.!?;])+", r"\1", line)
        if line:
            lines.append(line)
    return "\n".join(lines)


def supports_web_search(profile):
    return supports_balance(profile) and profile["model"].strip() in DEEPSEEK_MODELS.values()


def _cited_sources(data):
    annotations = data["choices"][0]["message"].get("annotations") or []
    sources = []
    for annotation in annotations:
        if annotation.get("type") != "url_citation":
            continue
        citation = annotation.get("url_citation") or {}
        url = citation.get("url")
        if url and url not in sources:
            sources.append(url)
    return sources


def _extract_responses_text(data):
    if data.get("status") != "completed":
        raise RuntimeError("模型未能完成回答，请稍后重试。")
    texts, sources = [], []
    for item in data.get("output") or []:
        if item.get("type") != "message":
            continue
        for part in item.get("content") or []:
            if part.get("type") != "output_text":
                continue
            if part.get("text"):
                texts.append(part["text"])
            for annotation in part.get("annotations") or []:
                if annotation.get("type") == "url_citation":
                    url = annotation.get("url") or (annotation.get("url_citation") or {}).get("url")
                    if url and url not in sources:
                        sources.append(url)
    answer = "\n".join(texts).strip()
    if not answer:
        raise RuntimeError("模型没有返回文字内容。")
    return answer + ("\n\n参考来源：\n" + "\n".join(sources) if sources else "")


def _asks_about_connection(question):
    return bool(re.search(
        r"(联网|上网).{0,3}(吗|么|能力)|(?:你|当前|现在).{0,8}(?:能|可以|是否|是).{0,4}(?:联网|上网)",
        question,
    ))


def _used_web_search(model, data):
    if model == "deepseek-v4-pro":
        return any(item.get("type") == "web_search_call" and item.get("status") == "completed"
                   for item in data.get("output") or [])
    return any(call.get("type") == "deepseek_web_search" and call.get("status") == "completed"
               for step in (data["choices"][0]["message"].get("server_tool_calls") or [])
               for call in step.get("calls") or [])


def ask(profile, key, question):
    base = validate_profile(profile)
    if not key.strip() or not question.strip():
        raise ValueError("请填写 API 密钥和搜索内容。")
    kind = profile["kind"]
    model = profile["model"].strip()
    effort = profile.get("effort", "default")
    if effort not in DEEPSEEK_EFFORTS.values():
        raise ValueError("不支持的思考档位。")
    instruction = "请只用文字回答用户的问题，不执行代码或其它操作。不确定的信息请明确说明。"
    if supports_web_search(profile):
        instruction += (
            "你已接入 DeepSeek 服务端联网搜索工具。用户询问是否联网、要求实时资料或最新信息时，"
            "先调用联网工具验证，再依据实际结果回答；不要套用‘无法联网’的通用答复。"
            "不要从搜索结果猜测当前日期。工具没有成功返回时须明确说明。"
        )
    if supports_web_search(profile) and model == "deepseek-v4-pro":
        url = "https://api.deepseek.com/responses"
        headers = {"Authorization": "Bearer " + key}
        body = {"model": model, "instructions": instruction, "input": question,
                "tools": [{"type": "web_search"}]}
        if effort != "default":
            body["reasoning"] = {"effort": effort}
    elif kind == "openai":
        url = base + "/chat/completions"
        headers = {"Authorization": "Bearer " + key}
        body = {"model": model, "messages": [{"role": "system", "content": instruction}, {"role": "user", "content": question}]}
        if supports_web_search(profile):
            body["tools"] = [{"type": "deepseek_web_search"}, {"type": "deepseek_read_url"}]
        if supports_balance(profile) and effort != "default":
            body["reasoning_effort"] = effort
    elif kind == "anthropic":
        url = base + "/messages"
        headers = {"x-api-key": key, "anthropic-version": "2023-06-01"}
        body = {"model": model, "max_tokens": 2048, "system": instruction, "messages": [{"role": "user", "content": question}]}
    else:
        url = base + "/models/" + quote(model, safe="") + ":generateContent"
        headers = {"x-goog-api-key": key}
        body = {"systemInstruction": {"parts": [{"text": instruction}]}, "contents": [{"parts": [{"text": question}]}]}
    try:
        response = requests.post(url, headers=headers, json=body, timeout=(10, 90), allow_redirects=False)
        if 300 <= response.status_code < 400:
            raise RuntimeError("接口返回重定向，请核对接口地址。")
        if response.status_code >= 400:
            raise RuntimeError(f"接口请求失败（HTTP {response.status_code}），请检查密钥、模型和接口地址。")
        data = response.json()
        if isinstance(data, dict) and data.get("error"):
            raise RuntimeError("模型未能完成回答，请稍后重试。")
        if supports_web_search(profile) and _asks_about_connection(question):
            if not _used_web_search(model, data):
                raise RuntimeError("本次未完成实际联网搜索，请重试。")
            answer = "可以联网。已通过 DeepSeek 服务端搜索完成本次验证。"
            if model == "deepseek-v4-pro":
                detailed = _extract_responses_text(data)
                if "参考来源：" in detailed:
                    return answer + detailed[detailed.index("\n\n参考来源："):]
                return answer
            sources = _cited_sources(data)
            return answer + ("\n\n参考来源：\n" + "\n".join(sources) if sources else "")
        if supports_web_search(profile) and model == "deepseek-v4-pro":
            return _extract_responses_text(data)
        answer = _extract_text(kind, data)
        if not answer:
            raise RuntimeError("模型没有返回文字内容。")
        if supports_web_search(profile):
            sources = _cited_sources(data)
            if sources:
                answer += "\n\n参考来源：\n" + "\n".join(sources)
        return answer
    except requests.RequestException as exc:
        raise RuntimeError("连接模型接口失败，请检查网络和接口地址。") from exc


def supports_balance(profile):
    """Only the documented DeepSeek origin has a supported balance endpoint."""
    return profile["kind"] == "openai" and profile["base_url"].strip().rstrip("/") in (
        "https://api.deepseek.com", "https://api.deepseek.com/v1"
    )


def get_balance_details(profile, key):
    if not supports_balance(profile):
        raise ValueError("当前提供商不支持余额查询。")
    if not key.strip():
        raise ValueError("请先填写或保存 API 密钥。")
    try:
        response = requests.get(
            "https://api.deepseek.com/user/balance",
            headers={"Authorization": "Bearer " + key},
            timeout=(10, 30),
            allow_redirects=False,
        )
        if 300 <= response.status_code < 400:
            raise RuntimeError("余额接口返回重定向。")
        if response.status_code >= 400:
            raise RuntimeError(f"余额查询失败（HTTP {response.status_code}）。")
        data = response.json()
        balances = data["balance_infos"]
        if not isinstance(balances, list) or not balances:
            raise RuntimeError("余额接口未返回余额信息。")
        return balances, bool(data["is_available"])
    except requests.RequestException as exc:
        raise RuntimeError("连接余额接口失败，请检查网络。") from exc
    except (KeyError, TypeError, ValueError) as exc:
        raise RuntimeError("余额接口返回格式异常。") from exc


def format_balance_text(details):
    balances, available = details
    items = []
    for item in balances:
        currency = {"CNY": "人民币", "USD": "美元"}.get(item["currency"], item["currency"])
        items.append(f"{currency} {item['total_balance']}")
    return "当前余额：" + "；".join(items) + f"。账户状态：{'可用' if available else '不可用'}。"


def format_balance_menu(details):
    balances, _ = details
    return "剩余：" + "；".join(f"{item['total_balance']} {item['currency']}" for item in balances)


def get_balance(profile, key):
    return format_balance_text(get_balance_details(profile, key))


def new_profile(name, kind, base_url, model):
    profile = {"id": uuid.uuid4().hex, "name": name.strip(), "kind": kind, "base_url": base_url.strip(), "model": model.strip()}
    if not profile["name"]:
        raise ValueError("请填写提供商名称。")
    validate_profile(profile)
    return profile
