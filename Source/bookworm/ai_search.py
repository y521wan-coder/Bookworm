"""Model requests, official DeepSeek attachments, and account settings."""

import json
import os
import re
import time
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
            profile.setdefault("effort", "low")
            return profile
    profile = new_profile("DeepSeek", "openai", "https://api.deepseek.com", "deepseek-flash")
    profile["effort"] = "low"
    return profile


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
    if data.get("status") not in ("completed", "incomplete"):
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
    if not answer and data.get("status") != "incomplete":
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


_model_limits = {}
_limits_checked_at = 0
_FILES_URL = "https://api.deepseek.com/files"


def output_limit(model, key):
    """Refresh official model metadata at most once a day per running client."""
    global _limits_checked_at
    now = time.monotonic()
    if not _limits_checked_at or now - _limits_checked_at >= 86400:
        try:
            response = requests.get("https://api.deepseek.com/models",
                                    headers={"Authorization": "Bearer " + key},
                                    timeout=(5, 10), allow_redirects=False)
            if response.status_code == 200:
                for item in response.json()["data"]:
                    limit = item.get("max_output_tokens")
                    if isinstance(limit, int) and limit > 0:
                        _model_limits[item["id"]] = limit
        except (requests.RequestException, ValueError, KeyError, TypeError):
            pass
        _limits_checked_at = now
    return _model_limits.get(model, 393216)


def _check_response(response, operation):
    if 200 <= response.status_code < 300:
        return
    try:
        message = str(response.json()["error"]["message"]).lower()
    except (ValueError, KeyError, TypeError):
        message = ""
    if "context" in message or "too many tokens" in message:
        raise ValueError("这次问题、历史或附件超过模型的上下文容量。请新建会话或分开发送。")
    raise RuntimeError(f"{operation}失败（HTTP {response.status_code}）。")


def upload_file(key, name, purpose, data):
    response = requests.post(_FILES_URL, headers={"Authorization": "Bearer " + key},
                             data={"purpose": purpose}, files={"file": (name, data)},
                             timeout=(10, 610), allow_redirects=False)
    _check_response(response, f"上传 {name}")
    file_id = response.json().get("id")
    if not file_id:
        raise RuntimeError("上传接口没有返回文件编号。")
    return file_id


def delete_file(key, file_id):
    response = requests.delete(_FILES_URL + "/" + quote(file_id, safe=""),
                               headers={"Authorization": "Bearer " + key},
                               timeout=(10, 30), allow_redirects=False)
    if response.status_code != 404:
        _check_response(response, "删除云端附件")


def _user_message(question, files, referenced):
    content = []
    for item in files:
        if item["id"] in referenced:
            content.append({"type": "text", "text": "再次引用之前的附件：" + item["name"]})
        else:
            content.append({"type": "file", "file_id": item["id"]})
            referenced.add(item["id"])
    if content:
        content.append({"type": "text", "text": question})
    return {"role": "user", "content": content or question}


def deepseek_turn(profile, key, question, *, history=(), files=(), online=True, limit=393216):
    if not supports_web_search(profile) or not key.strip() or not question.strip():
        raise ValueError("请确认 DeepSeek 模型、密钥和问题。")
    model = profile["model"]
    pro = model == "deepseek-v4-pro"
    if pro and (files or any(turn["files"] for turn in history)):
        raise ValueError("带附件的会话需要使用 Flash。")
    instruction = "按问题所需的深度完整回答，简单问题直接作答。用文字回答，不执行代码。不确定时说明。"
    if online:
        instruction += "需要最新资料或验证联网时使用联网工具，以实际结果为准，保留来源。不要从搜索结果猜测当前日期。"
    else:
        instruction += "本次关闭了联网搜索和链接读取。"
    messages = []
    referenced = set()
    for turn in history:
        messages.append(_user_message(turn["question"], turn["files"], referenced))
        if online and turn["model"] == model and turn.get("web_history"):
            messages.extend(turn["web_history"])
        else:
            messages.append({"role": "assistant", "content": turn["answer"]})
    messages.append(_user_message(question, files, referenced))
    effort = profile.get("effort", "default")
    if effort not in DEEPSEEK_EFFORTS.values():
        raise ValueError("不支持的思考档位。")
    body = {"model": model}
    if pro:
        url = "https://api.deepseek.com/responses"
        body.update(input=messages, instructions=instruction, max_output_tokens=limit)
        if online:
            body["tools"] = [{"type": "web_search"}]
        if effort != "default":
            body["reasoning"] = {"effort": effort}
    else:
        url = validate_profile(profile) + "/chat/completions"
        body.update(messages=[{"role": "system", "content": instruction}, *messages], max_tokens=limit)
        if online:
            body["tools"] = [{"type": "deepseek_web_search"}, {"type": "deepseek_read_url"}]
        if effort != "default":
            body["reasoning_effort"] = effort
    try:
        response = requests.post(url, headers={"Authorization": "Bearer " + key},
                                 json=body, timeout=(10, 600), allow_redirects=False)
    except requests.RequestException as exc:
        raise RuntimeError("连接 DeepSeek 失败，请检查网络。") from exc
    _check_response(response, "DeepSeek 请求")
    data = response.json()
    if data.get("error"):
        raise RuntimeError("DeepSeek 未能完成回答。")
    replay = []
    if pro:
        truncated = data.get("status") == "incomplete" and (
            data.get("incomplete_details") or {}).get("reason") == "max_output_tokens"
        if data.get("status") == "incomplete" and not truncated:
            raise RuntimeError("DeepSeek 未能完成回答。")
        answer = _extract_responses_text(data)
        if online and any(item.get("type") == "web_search_call" for item in data["output"]):
            replay = data["output"]
    else:
        choice = data["choices"][0]
        truncated = choice.get("finish_reason") == "length"
        answer = _extract_text("openai", data)
        sources = _cited_sources(data)
        if sources:
            answer += "\n\n参考来源：\n" + "\n".join(sources)
        if online and choice["message"].get("server_tool_calls"):
            replay = [dict(choice["message"], role="assistant")]
    if truncated:
        answer += "\n\n已达到本次生成上限，可在当前会话输入“继续”续写。"
    if not answer:
        raise RuntimeError("模型没有返回文字内容。")
    if online and _asks_about_connection(question):
        verified = _used_web_search(model, data)
        if not verified and re.fullmatch(r"[你您]?(?:现在|当前)?(?:是|能|可以)?(?:联网|上网)(?:的)?[吗么]?[？?。！!\s]*", question):
            raise RuntimeError("本次未完成实际联网搜索，请重试。")
        # Correct the short stock denial, but retain substantive answers to compound questions.
        if verified and answer.split("\n", 1)[0].strip() in ("我无法联网。", "无法联网。"):
            answer = answer.removeprefix(answer.split("\n", 1)[0]).lstrip()
        status = "可以联网。已通过 DeepSeek 服务端搜索完成本次验证。" if verified else "本次未完成实际联网验证。"
        answer = status + "\n" + answer
    return {"question": question, "files": list(files), "model": model, "answer": answer,
            "web_history": replay, "usage": data.get("usage") or {}}


def ask(profile, key, question):
    if supports_web_search(profile):
        return deepseek_turn(profile, key, question)["answer"]
    base = validate_profile(profile)
    if not key.strip() or not question.strip():
        raise ValueError("请填写 API 密钥和搜索内容。")
    kind = profile["kind"]
    model = profile["model"].strip()
    effort = profile.get("effort", "default")
    if effort not in DEEPSEEK_EFFORTS.values():
        raise ValueError("不支持的思考档位。")
    instruction = "请只用文字回答用户的问题，不执行代码或其它操作。不确定的信息请明确说明。"
    if kind == "openai":
        url = base + "/chat/completions"
        headers = {"Authorization": "Bearer " + key}
        body = {"model": model, "messages": [{"role": "system", "content": instruction}, {"role": "user", "content": question}]}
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
        answer = _extract_text(kind, data)
        if not answer:
            raise RuntimeError("模型没有返回文字内容。")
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
