# coding: utf-8
"""Read chapter text returned by 七猫's official chapter endpoint."""

import base64
import hashlib
import re

from cryptography.hazmat.primitives import padding
from cryptography.hazmat.primitives.ciphers import Cipher, algorithms, modes

_CHAPTER_URL = re.compile(r"https://www\.qimao\.com/shuku/(\d+)-(\d+)/?$", re.I)
_API_URL = "https://api-ks.wtzw.com/api/v1/chapter/content"
_SIGN_KEY = "d3dGiJc651gSQ8w1"
_AES_KEY = b"242ccb8230d709e1"


def _sign(values: dict[str, str]) -> str:
    message = "".join(f"{key}={values[key]}" for key in sorted(values)) + _SIGN_KEY
    return hashlib.md5(message.encode("utf-8")).hexdigest()


def fetch_qimao_content(session, chapter_url: str, timeout) -> str:
    """Return the requested chapter's UTF-8 text, or raise ValueError."""

    match = _CHAPTER_URL.fullmatch(chapter_url)
    if not match:
        raise ValueError("七猫章节网址无效。")
    book_id, chapter_id = match.groups()
    headers = {
        "app-version": "80400",
        "platform": "android",
        "reg": "0",
        "AUTHORIZATION": "",
        "application-id": "com.kmxs.reader",
        "net-env": "1",
        "channel": "unknown",
        "qm-params": "",
    }
    headers["sign"] = _sign(headers)
    params = {"id": book_id, "chapterId": chapter_id}
    params["sign"] = _sign(params)
    response = session.get(_API_URL, params=params, headers=headers, timeout=timeout)
    response.raise_for_status()
    payload = response.json()
    data = payload.get("data") or {}
    if str(data.get("id") or "") != chapter_id or not data.get("content"):
        raise ValueError("七猫未返回所选章节的正文。")
    raw = base64.b64decode(data["content"], validate=True)
    if len(raw) < 32 or len(raw[16:]) % 16:
        raise ValueError("七猫章节数据格式无效。")
    decryptor = Cipher(algorithms.AES(_AES_KEY), modes.CBC(raw[:16])).decryptor()
    padded = decryptor.update(raw[16:]) + decryptor.finalize()
    unpadder = padding.PKCS7(128).unpadder()
    content = unpadder.update(padded) + unpadder.finalize()
    return content.decode("utf-8").strip()
