# coding: utf-8

from __future__ import annotations

import json
import os
import shutil
import tempfile
from dataclasses import dataclass
from pathlib import Path

from bookworm import paths
from .qimao_source import QIMAO_SOURCE

BUILTIN_SOURCE_FILENAME = "book_sources.json"
USER_SOURCE_FILENAME = "book_sources.json"
MAX_SOURCE_FILE_SIZE = 64 * 1024 * 1024


class BookSourceValidationError(ValueError):
    """Raised when a book-source file is malformed or unusable."""


def _contains_javascript(value) -> bool:
    text = str(value or "").lower()
    return "@js:" in text or "<js>" in text or text.lstrip().startswith("js:")


def _required_rule(source: dict, group: str, field: str) -> str:
    rules = source.get(group)
    if not isinstance(rules, dict):
        return ""
    return str(rules.get(field) or "").strip()


def is_static_source_supported(source: dict) -> bool:
    """Return whether all rules needed for search and download are safe/static.

    Legado sources may embed arbitrary JavaScript.  Imported source files are data,
    not trusted programs, so this feature deliberately supports only static CSS,
    XPath, JSONPath and regular-expression rules.
    """

    if not isinstance(source, dict) or not source.get("enabled", True):
        return False
    base_url = str(source.get("bookSourceUrl") or "").strip().lower()
    if not base_url.startswith(("http://", "https://")):
        return False
    search_url = str(source.get("searchUrl") or "").strip()
    if not search_url or _contains_javascript(search_url):
        return False
    required = (
        ("ruleSearch", "bookList"),
        ("ruleSearch", "name"),
        ("ruleSearch", "bookUrl"),
        ("ruleToc", "chapterList"),
        ("ruleToc", "chapterName"),
        ("ruleToc", "chapterUrl"),
        ("ruleContent", "content"),
    )
    for group, field in required:
        rule = _required_rule(source, group, field)
        if not rule or _contains_javascript(rule):
            return False
        if rule.startswith(":") or "@put:" in rule or "@get:" in rule:
            return False
    options_text = search_url.split(",{", 1)[-1] if ",{" in search_url else ""
    if "webView" in options_text or "webview" in options_text:
        return False
    return True


@dataclass(frozen=True)
class SourceFileInfo:
    total: int
    enabled: int
    compatible: int
    path: Path
    is_custom: bool


class BookSourceStore:
    """Load the bundled source list and manage an optional user replacement."""

    def __init__(self, builtin_path: Path | None = None, user_path: Path | None = None):
        self.builtin_path = Path(
            builtin_path or paths.resources_path(BUILTIN_SOURCE_FILENAME)
        )
        self.user_path = Path(user_path or paths.config_path(USER_SOURCE_FILENAME))

    @property
    def active_path(self) -> Path:
        return self.user_path if self.user_path.is_file() else self.builtin_path

    @staticmethod
    def _validate_payload(payload) -> list[dict]:
        if isinstance(payload, dict):
            payload = [payload]
        if not isinstance(payload, list) or not payload:
            raise BookSourceValidationError("书源 JSON 顶层必须是非空数组或单个对象。")
        sources = []
        for index, item in enumerate(payload, start=1):
            if not isinstance(item, dict):
                raise BookSourceValidationError(f"第 {index} 个书源不是对象。")
            if not str(item.get("bookSourceName") or "").strip():
                raise BookSourceValidationError(f"第 {index} 个书源缺少名称。")
            sources.append(item)
        return sources

    def _read_and_validate(self, path: Path) -> list[dict]:
        embedded_data = None
        try:
            size = path.stat().st_size
        except OSError as exc:
            if path == self.builtin_path:
                from .embedded_sources import load_builtin_source_bytes

                embedded_data = load_builtin_source_bytes()
                size = len(embedded_data)
            else:
                raise BookSourceValidationError(f"无法读取书源文件：{exc}") from exc
        if size <= 0:
            raise BookSourceValidationError("书源文件为空。")
        if size > MAX_SOURCE_FILE_SIZE:
            raise BookSourceValidationError("书源文件超过 64 MiB，已拒绝导入。")
        try:
            if embedded_data is None:
                with path.open("r", encoding="utf-8-sig") as source_file:
                    payload = json.load(source_file)
            else:
                payload = json.loads(embedded_data.decode("utf-8-sig"))
        except (OSError, UnicodeError, json.JSONDecodeError) as exc:
            raise BookSourceValidationError(f"书源 JSON 无效：{exc}") from exc
        return self._validate_payload(payload)

    def load_sources(self, *, compatible_only: bool = True) -> list[dict]:
        sources = self._read_and_validate(self.active_path)
        if compatible_only:
            sources = [source for source in sources if is_static_source_supported(source)]
            sources = [QIMAO_SOURCE.copy()] + [
                source for source in sources
                if str(source.get("bookSourceUrl") or "").rstrip("/") != "https://www.qimao.com"
            ]
        return sources

    def inspect(self, path: Path | None = None) -> SourceFileInfo:
        selected_path = Path(path or self.active_path)
        sources = self._read_and_validate(selected_path)
        return SourceFileInfo(
            total=len(sources),
            enabled=sum(bool(source.get("enabled", True)) for source in sources),
            compatible=sum(is_static_source_supported(source) for source in sources),
            path=selected_path,
            is_custom=selected_path == self.user_path and self.user_path.is_file(),
        )

    def import_file(self, source_path: str | os.PathLike) -> SourceFileInfo:
        source_path = Path(source_path)
        sources = self._read_and_validate(source_path)
        compatible = sum(is_static_source_supported(source) for source in sources)
        if compatible == 0:
            raise BookSourceValidationError(
                "文件中没有可安全使用的静态书源（JavaScript 书源不会执行）。"
            )
        self.user_path.parent.mkdir(parents=True, exist_ok=True)
        temp_name = None
        try:
            with tempfile.NamedTemporaryFile(
                prefix="book_sources-",
                suffix=".json.tmp",
                dir=self.user_path.parent,
                delete=False,
            ) as target, source_path.open("rb") as source_file:
                temp_name = target.name
                shutil.copyfileobj(source_file, target)
                target.flush()
                os.fsync(target.fileno())
            os.replace(temp_name, self.user_path)
        finally:
            if temp_name and Path(temp_name).exists():
                Path(temp_name).unlink()
        return self.inspect(self.user_path)

    def restore_builtin(self) -> SourceFileInfo:
        if self.user_path.is_file():
            self.user_path.unlink()
        return self.inspect(self.builtin_path)
