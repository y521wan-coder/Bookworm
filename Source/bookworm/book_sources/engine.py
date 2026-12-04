# coding: utf-8

from __future__ import annotations

import ast
import html
import json
import os
import re
import tempfile
import time
from concurrent.futures import ThreadPoolExecutor, as_completed
from dataclasses import dataclass, field
from pathlib import Path
from threading import Event, Lock, local
from typing import Callable, Iterable
from urllib.parse import quote, urljoin, urlparse

import requests
from bs4 import BeautifulSoup, Tag
from jsonpath_ng.ext import parse as parse_jsonpath
from lxml import etree


class BookSourceError(RuntimeError):
    """A book source could not complete the requested operation."""


class UnsupportedBookSourceError(BookSourceError):
    """The source needs an executable rule that this safe parser rejects."""


class BookDownloadCancelled(BookSourceError):
    """The user cancelled a book download."""


@dataclass
class SearchResult:
    name: str
    book_url: str
    author: str = ""
    intro: str = ""
    kind: str = ""
    last_chapter: str = ""
    cover_url: str = ""
    source_name: str = ""
    source: dict = field(default_factory=dict, repr=False)


@dataclass
class Chapter:
    name: str
    url: str


@dataclass(frozen=True)
class ExploreCategory:
    title: str
    url: str


@dataclass
class RequestSpec:
    url: str
    method: str = "GET"
    headers: dict[str, str] = field(default_factory=dict)
    body: object = None
    charset: str | None = None


_JS_MARKERS = ("@js:", "<js>")
_OUTPUT_NAMES = {
    "text",
    "textnodes",
    "owntext",
    "html",
    "all",
    "href",
    "src",
    "content",
    "value",
    "alt",
    "title",
    "poster",
    "data-src",
    "data-url",
    "data-original",
}
_SPACE_RE = re.compile(r"[\t\f\v ]+")
_BLANK_LINES_RE = re.compile(r"\n{3,}")
_LATEST_SITE_URL = r"最新网址\s*[:：]\s*(?:https?://)?(?:www\.)?[a-z0-9][a-z0-9.-]*\.[a-z]{2,}(?::\d+)?(?:/[a-z0-9._~%!$&'()*+,;=:@/?#-]*)?"
_CHAPTER_START_SITE_RE = re.compile(r"^\s*" + _LATEST_SITE_URL + r"\s*", re.IGNORECASE)
_CHAPTER_END_SITE_RE = re.compile(r"\s*" + _LATEST_SITE_URL + r"\s*$", re.IGNORECASE)
_TEMPLATE_RE = re.compile(r"\{\{(.*?)\}\}", re.DOTALL)
_TRAILING_INDEX_RE = re.compile(r"^(.*)\.(-?\d+)$")
_EXCLUDED_INDICES_RE = re.compile(r"(?<!\\)!(-?\d+(?::-?\d+)*)$")


def _ensure_static(value: object):
    text = str(value or "")
    lowered = text.lower()
    if any(marker in lowered for marker in _JS_MARKERS) or lowered.lstrip().startswith("js:"):
        raise UnsupportedBookSourceError("该书源需要执行 JavaScript，安全模式不支持。")


def _safe_page_expression(expression: str, page: int) -> str:
    try:
        tree = ast.parse(expression, mode="eval")
    except SyntaxError:
        return ""
    allowed = (
        ast.Expression,
        ast.BinOp,
        ast.UnaryOp,
        ast.Add,
        ast.Sub,
        ast.Mult,
        ast.Div,
        ast.FloorDiv,
        ast.Mod,
        ast.Pow,
        ast.USub,
        ast.UAdd,
        ast.Name,
        ast.Load,
        ast.Constant,
    )
    if any(not isinstance(node, allowed) for node in ast.walk(tree)):
        return ""
    if any(isinstance(node, ast.Name) and node.id != "page" for node in ast.walk(tree)):
        return ""
    try:
        value = eval(
            compile(tree, "<book-source-page>", "eval"),
            {"__builtins__": {}},
            {"page": page},
        )
    except (ArithmeticError, NameError, TypeError, ValueError):
        return ""
    if not isinstance(value, (int, float)):
        return ""
    return str(int(value) if float(value).is_integer() else value)


def _jsonpath_values(data, expression: str) -> list:
    expression = expression.strip()
    if expression.startswith("@json:"):
        expression = expression[6:]
    if expression.startswith("@") and not expression.startswith("@."):
        expression = "$" + expression[1:]
    try:
        return [match.value for match in parse_jsonpath(expression).find(data)]
    except Exception as exc:
        raise BookSourceError(f"JSONPath 规则无效：{expression}") from exc


def _expand_template(
    text: str,
    *,
    context=None,
    key: str = "",
    page: int = 1,
    base_url: str = "",
) -> str:
    def replace(match: re.Match) -> str:
        expression = match.group(1).strip()
        if expression == "key":
            return quote(key, safe="")
        if expression == "page":
            return str(page)
        if "page" in expression and re.fullmatch(r"[\d\s()+\-*/%.page]+", expression):
            return _safe_page_expression(expression, page)
        if context is not None and (expression.startswith(("$.", "$[", "@json:"))):
            values = _jsonpath_values(context, expression)
            return "" if not values else str(values[0])
        base_match = re.fullmatch(
            r"(?:String\()?baseUrl\)?\.match\(/(.+?)/[gimsyu]*\)\[(\d+)\]",
            expression,
        )
        if base_match and base_url:
            pattern, index_text = base_match.groups()
            try:
                matched = re.search(pattern, base_url)
            except re.error:
                return ""
            if not matched:
                return ""
            index = int(index_text)
            try:
                return matched.group(index)
            except IndexError:
                return ""
        return ""

    return _TEMPLATE_RE.sub(replace, text)


def _parse_json_object(value) -> dict:
    if isinstance(value, dict):
        return {str(key): str(item) for key, item in value.items()}
    if not value:
        return {}
    _ensure_static(value)
    try:
        parsed = json.loads(str(value))
    except json.JSONDecodeError:
        return {}
    if not isinstance(parsed, dict):
        return {}
    return {str(key): str(item) for key, item in parsed.items()}


def _split_request_options(value: str) -> tuple[str, dict]:
    for match in reversed(list(re.finditer(r",\s*\{", value))):
        url_part = value[: match.start()].strip()
        options_part = value[match.start() + 1 :].strip()
        try:
            options = json.loads(options_part)
        except json.JSONDecodeError:
            try:
                options = ast.literal_eval(options_part)
            except (SyntaxError, ValueError):
                continue
        if isinstance(options, dict):
            return url_part, options
    return value.strip(), {}


def _split_regex_operations(rule: str) -> tuple[str, list[tuple[str, str]]]:
    if "##" not in rule:
        return rule, []
    base, pattern, remainder = (rule.split("##", 2) + [""])[:3]
    operations = []
    chunks = remainder.split("###")
    operations.append((pattern, chunks[0]))
    for chunk in chunks[1:]:
        if not chunk:
            continue
        if "##" in chunk:
            next_pattern, replacement = chunk.split("##", 1)
        else:
            next_pattern, replacement = chunk, ""
        operations.append((next_pattern, replacement))
    return base, operations


def _java_replacement_to_python(replacement: str) -> str:
    return re.sub(r"\$(\d+)", r"\\g<\1>", replacement)


def _apply_regex_operations(value: str, operations: Iterable[tuple[str, str]]) -> str:
    for pattern, replacement in operations:
        if not pattern:
            continue
        try:
            value = re.sub(
                pattern,
                _java_replacement_to_python(replacement),
                value,
                flags=re.DOTALL,
            )
        except re.error as exc:
            raise BookSourceError(f"正则表达式无效：{pattern}") from exc
    return value


def _clean_text(value: object) -> str:
    text = html.unescape(str(value or "")).replace("\r\n", "\n").replace("\r", "\n")
    text = "\n".join(_SPACE_RE.sub(" ", line).strip() for line in text.split("\n"))
    return _BLANK_LINES_RE.sub("\n\n", text).strip()


def _strip_chapter_edge_site_urls(content: str) -> str:
    """Remove a site's update-address notice only at a chapter's edges."""
    content = _CHAPTER_START_SITE_RE.sub("", content, count=1)
    content = _CHAPTER_END_SITE_RE.sub("", content, count=1)
    return content.strip()


def _html_to_text(value: str) -> str:
    soup = BeautifulSoup(value or "", "lxml")
    for element in soup.select("script, style, noscript"):
        element.decompose()
    return _clean_text(soup.get_text("\n"))


def _pick_index(values: list, index: int | None) -> list:
    if index is None:
        return values
    try:
        return [values[index]]
    except IndexError:
        return []


def _legacy_segment_to_selector(segment: str) -> tuple[str, int | None, str | None]:
    segment = segment.strip()
    index = None
    if segment.lower() in _OUTPUT_NAMES:
        return "", None, segment.lower()
    match = _TRAILING_INDEX_RE.match(segment)
    if match:
        segment, index_text = match.groups()
        index = int(index_text)
    if segment.startswith("class."):
        return "." + segment[6:].replace(" ", "."), index, None
    if segment.startswith("id."):
        return "#" + segment[3:], index, None
    if segment.startswith("tag."):
        return segment[4:] or "*", index, None
    if segment.startswith("text."):
        return "__text__:" + segment[5:], index, None
    if segment == "children":
        return "__children__", index, None
    return segment, index, None


def _css_select(context, rule: str, *, want_nodes: bool) -> list:
    if not isinstance(context, (BeautifulSoup, Tag)):
        return []
    css_mode = rule.startswith("@css:")
    if css_mode:
        rule = rule[5:]
        segments = [rule]
        output = None
        if "@" in rule:
            possible_rule, possible_output = rule.rsplit("@", 1)
            if possible_output.lower() in _OUTPUT_NAMES:
                segments = [possible_rule]
                output = possible_output.lower()
    else:
        segments = rule.split("@")
        output = None
        if segments and segments[-1].lower() in _OUTPUT_NAMES:
            output = segments.pop().lower()
    current = [context]
    for raw_segment in segments:
        raw_segment = raw_segment.strip()
        excluded = set()
        if not css_mode and not raw_segment.startswith("text."):
            match = _EXCLUDED_INDICES_RE.search(raw_segment)
            if match:
                excluded = {int(value) for value in match[1].split(":")}
                raw_segment = raw_segment[:match.start()]
        selector, index, embedded_output = _legacy_segment_to_selector(raw_segment)
        if embedded_output:
            output = embedded_output
            continue
        selected = []
        for node in current:
            if selector == "__children__":
                values = [child for child in node.children if isinstance(child, Tag)]
            elif selector.startswith("__text__:"):
                needle = selector[9:]
                values = []
                for string in node.find_all(
                    string=lambda text, expected=needle: text and expected in text
                ):
                    if string.parent and string.parent not in values:
                        values.append(string.parent)
            else:
                try:
                    values = list(node.select(selector or "*"))
                except Exception as exc:
                    raise BookSourceError(f"CSS 规则无效：{selector}") from exc
            if excluded:
                count = len(values)
                values = [
                    value for pos, value in enumerate(values)
                    if pos not in excluded and pos - count not in excluded
                ]
            selected.extend(_pick_index(values, index))
        current = selected
        if not current:
            break
    if want_nodes or not output:
        return current
    values = []
    for node in current:
        if output in ("text", "textnodes", "owntext"):
            values.append(node.get_text("\n", strip=True))
        elif output == "html":
            values.append(node.decode_contents())
        elif output == "all":
            values.append(str(node))
        else:
            values.append(node.get(output, ""))
    return values


def _xpath_select(context, rule: str, *, want_nodes: bool) -> list:
    fragment_context = isinstance(context, Tag)
    if isinstance(context, (BeautifulSoup, Tag)):
        try:
            context = etree.HTML(str(context))
        except Exception as exc:
            raise BookSourceError("网页无法转换为 XPath 文档。") from exc
    if not isinstance(context, etree._Element):
        return []
    expression = rule[7:] if rule.lower().startswith("@xpath:") else rule
    if fragment_context and expression.startswith("/") and not expression.startswith("//"):
        expression = ".//" + expression.lstrip("/")
    if expression.startswith("//") and context.getparent() is not None:
        expression = "." + expression
    try:
        values = context.xpath(expression)
    except etree.XPathError as exc:
        raise BookSourceError(f"XPath 规则无效：{expression}") from exc
    if want_nodes:
        return values
    result = []
    for value in values:
        if isinstance(value, etree._Element):
            result.append("".join(value.itertext()))
        else:
            result.append(str(value))
    return result


def _looks_like_literal(rule: str) -> bool:
    stripped = rule.strip()
    if stripped.startswith(("http://", "https://")):
        return True
    if not stripped.startswith("/") or stripped.startswith("//"):
        return False
    return not _looks_like_xpath(stripped)


def _looks_like_xpath(rule: str) -> bool:
    stripped = rule.strip()
    if stripped.startswith(("//", ".//", "@XPath:", "@xpath:")):
        return True
    return stripped.startswith("/") and (
        "[" in stripped
        or "/text()" in stripped
        or "/@" in stripped
        or "contains(" in stripped
    )


def _extract_values(context, rule: str, *, want_nodes: bool = False) -> list:
    rule = str(rule or "").strip()
    if not rule:
        return []
    _ensure_static(rule)
    base_rule, regex_operations = _split_regex_operations(rule)
    base_rule = base_rule.strip()
    if "||" in base_rule:
        for alternative in base_rule.split("||"):
            values = _extract_values(context, alternative, want_nodes=want_nodes)
            if values:
                return values
        return []
    if "&&" in base_rule and not want_nodes:
        pieces = []
        for component in base_rule.split("&&"):
            component_values = _extract_values(context, component)
            pieces.append("\n".join(str(value) for value in component_values))
        values = ["".join(pieces)]
    elif _looks_like_literal(base_rule) or (
        "{{" in base_rule and not base_rule.startswith(("$", "@json:"))
    ):
        values = [_expand_template(base_rule, context=context)]
    elif isinstance(context, (dict, list)) or base_rule.startswith(("$.", "$[", "$..", "@json:")):
        values = _jsonpath_values(context, base_rule)
    elif _looks_like_xpath(base_rule):
        values = _xpath_select(context, base_rule, want_nodes=want_nodes)
    elif base_rule.startswith(":"):
        raise UnsupportedBookSourceError("正则 AllInOne 列表规则暂不支持。")
    else:
        values = _css_select(context, base_rule, want_nodes=want_nodes)
    if regex_operations and not want_nodes:
        values = [
            _apply_regex_operations(str(value), regex_operations) for value in values
        ]
    values = [value for value in values if value not in (None, "")]
    if want_nodes:
        flattened = []
        for value in values:
            flattened.extend(value if isinstance(value, list) else [value])
        return flattened
    return values


def _extract_text(context, rule: str, *, html_content: bool = False) -> str:
    values = _extract_values(context, rule)
    joined = "\n".join(str(value) for value in values if value is not None)
    return _html_to_text(joined) if html_content else _clean_text(joined)


def _extract_optional_text(context, rule: str, *, html_content: bool = False) -> str:
    if not rule:
        return ""
    try:
        return _extract_text(context, rule, html_content=html_content)
    except BookSourceError:
        return ""


def _parse_document(text: str):
    stripped = text.lstrip()
    if stripped.startswith(("{", "[")):
        try:
            return json.loads(text)
        except json.JSONDecodeError:
            pass
    return BeautifulSoup(text, "lxml")


class BookSourceEngine:
    """Safe static-rule subset of the Legado search/download pipeline."""

    def __init__(
        self,
        source: dict,
        session=None,
        *,
        timeout: tuple[int, int] = (10, 25),
        request_attempts: int = 3,
    ):
        self.source = source
        self._owns_session = session is None
        self.session = session or requests.Session()
        if self._owns_session:
            self.session.trust_env = False
        self.timeout = timeout
        self.request_attempts = max(1, request_attempts)
        self.base_url = str(source.get("bookSourceUrl") or "").strip()
        if urlparse(self.base_url).scheme not in ("http", "https"):
            raise BookSourceError("书源基础网址无效。")
        self.default_headers = {
            "User-Agent": (
                "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
                "AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131 Safari/537.36"
            ),
            "Accept": "text/html,application/xhtml+xml,application/json;q=0.9,*/*;q=0.8",
        }
        self.default_headers.update(_parse_json_object(source.get("header")))

    def _request_spec(self, value: str, *, base_url: str, context=None, key="", page=1):
        _ensure_static(value)
        value, options = _split_request_options(value)
        expanded_url = _expand_template(
            value,
            context=context,
            key=key,
            page=page,
            base_url=base_url,
        )
        absolute_url = urljoin(base_url or self.base_url, expanded_url)
        if urlparse(absolute_url).scheme not in ("http", "https"):
            raise BookSourceError("书源请求网址无效。")
        headers = dict(self.default_headers)
        headers.update(_parse_json_object(options.get("headers")))
        method = str(options.get("method") or "GET").upper()
        body = options.get("body")
        if isinstance(body, str):
            body = _expand_template(
                body,
                context=context,
                key=key,
                page=page,
                base_url=base_url,
            )
        return RequestSpec(
            url=absolute_url,
            method=method,
            headers=headers,
            body=body,
            charset=options.get("charset"),
        )

    def _fetch(self, spec: RequestSpec) -> str:
        kwargs = {"headers": spec.headers, "timeout": self.timeout}
        if spec.body is not None:
            if isinstance(spec.body, (dict, list)):
                kwargs["json"] = spec.body
            else:
                kwargs["data"] = spec.body
        last_error = None
        for attempt in range(1, self.request_attempts + 1):
            try:
                response = self.session.request(spec.method, spec.url, **kwargs)
                response.raise_for_status()
                break
            except requests.RequestException as exc:
                last_error = exc
                status_code = getattr(getattr(exc, "response", None), "status_code", None)
                retryable = (
                    isinstance(exc, (requests.ConnectionError, requests.Timeout))
                    or status_code == 429
                    or (status_code is not None and status_code >= 500)
                )
                if not retryable or attempt >= self.request_attempts:
                    raise BookSourceError(
                        f"网络请求失败（已尝试 {attempt} 次）：{exc}"
                    ) from exc
                time.sleep(min(0.5 * attempt, 1.5))
        else:  # pragma: no cover - defensive; the loop always returns or raises.
            raise BookSourceError(f"网络请求失败：{last_error}")
        if spec.charset:
            try:
                return response.content.decode(str(spec.charset), errors="replace")
            except LookupError as exc:
                raise BookSourceError(f"书源字符集无效：{spec.charset}") from exc
        encoding = response.encoding
        if not encoding or encoding.lower() in ("iso-8859-1", "ascii"):
            encoding = getattr(response, "apparent_encoding", None) or "utf-8"
        return response.content.decode(encoding, errors="replace")

    def _fetch_rule_document(self, value: str, *, base_url: str, context=None, key="", page=1):
        spec = self._request_spec(value, base_url=base_url, context=context, key=key, page=page)
        return spec, _parse_document(self._fetch(spec))

    @staticmethod
    def _absolute_url(value: str, base_url: str) -> str:
        url = urljoin(base_url, value.strip())
        return url if urlparse(url).scheme in ("http", "https") else ""

    def search(self, keyword: str, *, page: int = 1) -> list[SearchResult]:
        keyword = keyword.strip()
        if not keyword:
            raise BookSourceError("请输入要搜索的书名。")
        search_url = str(self.source.get("searchUrl") or "")
        rules = self.source.get("ruleSearch") or {}
        spec, document = self._fetch_rule_document(
            search_url,
            base_url=self.base_url,
            key=keyword,
            page=page,
        )
        books = _extract_values(document, rules.get("bookList", ""), want_nodes=True)
        results = []
        for book in books:
            name = _extract_text(book, rules.get("name", ""))
            book_url = _extract_text(book, rules.get("bookUrl", ""))
            book_url = self._absolute_url(book_url, spec.url)
            if not name or not book_url:
                continue
            result = SearchResult(
                name=name,
                book_url=book_url,
                author=_extract_optional_text(book, rules.get("author", "")),
                intro=_extract_optional_text(book, rules.get("intro", "")),
                kind=_extract_optional_text(book, rules.get("kind", "")),
                last_chapter=_extract_optional_text(book, rules.get("lastChapter", "")),
                cover_url=self._absolute_url(
                    _extract_optional_text(book, rules.get("coverUrl", "")), spec.url
                ),
                source_name=str(self.source.get("bookSourceName") or ""),
                source=self.source,
            )
            results.append(result)
        return results

    def explore(self, category: ExploreCategory, *, page: int = 1) -> list[SearchResult]:
        rules = self.source.get("ruleExplore") or {}
        for field in ("bookList", "name", "bookUrl"):
            if not str(rules.get(field) or "").strip():
                raise BookSourceError("该书源没有可用的分类书目规则。")
            _ensure_static(str(rules[field]))
        spec, document = self._fetch_rule_document(
            category.url, base_url=self.base_url, page=page
        )
        books = _extract_values(document, rules["bookList"], want_nodes=True)
        results = []
        for book in books:
            name = _extract_text(book, rules["name"])
            book_url = self._absolute_url(_extract_text(book, rules["bookUrl"]), spec.url)
            if name and book_url:
                results.append(SearchResult(
                    name=name, book_url=book_url,
                    author=_extract_optional_text(book, rules.get("author", "")),
                    kind=_extract_optional_text(book, rules.get("kind", "")) or category.title,
                    last_chapter=_extract_optional_text(book, rules.get("lastChapter", "")),
                    source_name=str(self.source.get("bookSourceName") or ""),
                    source=self.source,
                ))
        return results


    def get_book_info(self, result: SearchResult) -> tuple[SearchResult, str]:
        spec = self._request_spec(result.book_url, base_url=self.base_url)
        document = _parse_document(self._fetch(spec))
        rules = self.source.get("ruleBookInfo") or {}
        for attr, field_name in (
            ("name", "name"),
            ("author", "author"),
            ("intro", "intro"),
            ("kind", "kind"),
            ("last_chapter", "lastChapter"),
            ("cover_url", "coverUrl"),
        ):
            rule = rules.get(field_name, "")
            if not rule:
                continue
            value = _extract_optional_text(document, rule)
            if value:
                if attr == "cover_url":
                    value = self._absolute_url(value, spec.url)
                setattr(result, attr, value)
        toc_url = result.book_url
        toc_rule = rules.get("tocUrl", "")
        if toc_rule:
            expanded_toc_rule = _expand_template(
                str(toc_rule), context=document, base_url=spec.url
            )
            if expanded_toc_rule != toc_rule and _looks_like_literal(expanded_toc_rule):
                extracted = expanded_toc_rule
            else:
                extracted = _extract_optional_text(document, toc_rule)
            if extracted:
                toc_url = self._absolute_url(extracted, spec.url)
        return result, toc_url

    def get_chapters(self, toc_url: str, *, cancel_event: Event | None = None) -> list[Chapter]:
        rules = self.source.get("ruleToc") or {}
        chapters = []
        seen_urls = set()
        seen_pages = set()
        next_url = toc_url
        pages = 0
        while next_url and pages < 500:
            if cancel_event and cancel_event.is_set():
                raise BookDownloadCancelled("下载已取消。")
            pages += 1
            spec = self._request_spec(next_url, base_url=toc_url)
            if spec.url in seen_pages:
                break
            seen_pages.add(spec.url)
            document = _parse_document(self._fetch(spec))
            nodes = _extract_values(document, rules.get("chapterList", ""), want_nodes=True)
            for node in nodes:
                name = _extract_text(node, rules.get("chapterName", ""))
                url_rule = str(rules.get("chapterUrl", ""))
                raw_url = (
                    _expand_template(url_rule, context=node, base_url=spec.url)
                    if "{{" in url_rule
                    else _extract_text(node, url_rule)
                )
                chapter_url = self._absolute_url(raw_url, spec.url)
                if name and chapter_url and chapter_url not in seen_urls:
                    chapters.append(Chapter(name=name, url=chapter_url))
                    seen_urls.add(chapter_url)
            raw_next = ""
            if rules.get("nextTocUrl"):
                raw_next = _extract_optional_text(document, rules["nextTocUrl"])
            candidate = self._absolute_url(raw_next.splitlines()[0], spec.url) if raw_next else ""
            next_url = candidate if candidate and candidate not in seen_pages else ""
        if not chapters:
            raise BookSourceError("没有解析到章节目录；该书源可能已失效。")
        return chapters

    def get_chapter_content(self, chapter: Chapter, *, cancel_event: Event | None = None) -> str:
        rules = self.source.get("ruleContent") or {}
        pages = []
        seen_urls = set()
        next_url = chapter.url
        for _ in range(50):
            if cancel_event and cancel_event.is_set():
                raise BookDownloadCancelled("下载已取消。")
            if not next_url or next_url in seen_urls:
                break
            seen_urls.add(next_url)
            spec = self._request_spec(next_url, base_url=chapter.url)
            document = _parse_document(self._fetch(spec))
            if self.base_url.rstrip("/") == "https://www.qimao.com":
                reader = document.select_one(".reader-box")
                article = reader.select_one(".article") if reader else None
                if article is None:
                    from .qimao_content import fetch_qimao_content

                    try:
                        content = fetch_qimao_content(self.session, spec.url, self.timeout)
                    except Exception as exc:
                        raise BookSourceError("七猫章节正文获取失败，请稍后重试。") from exc
                    pages.append(_html_to_text(content) if content.lstrip().startswith("<") else content)
                else:
                    pages.append(_html_to_text(str(article)))
                break
            content = _extract_text(document, rules.get("content", ""), html_content=True)
            replace_rule = str(rules.get("replaceRegex") or "")
            if replace_rule:
                _, operations = _split_regex_operations(replace_rule)
                if operations:
                    content = _apply_regex_operations(content, operations)
            if content:
                pages.append(content)
            raw_next = ""
            if rules.get("nextContentUrl"):
                raw_next = _extract_optional_text(document, rules["nextContentUrl"])
            next_url = self._absolute_url(raw_next.splitlines()[0], spec.url) if raw_next else ""
        return _strip_chapter_edge_site_urls(_clean_text("\n\n".join(pages)))

    def download(
        self,
        result: SearchResult,
        target_path: str | os.PathLike,
        *,
        cancel_event: Event | None = None,
        progress: Callable[[int, int, str], None] | None = None,
        status: Callable[[str], None] | None = None,
        max_workers: int = 4,
        split_chapters: bool = False,
    ) -> Path:
        if status:
            status("正在获取书籍信息...")
        result, toc_url = self.get_book_info(result)
        if status:
            status("正在获取章节目录...")
        chapters = self.get_chapters(toc_url, cancel_event=cancel_event)
        if status:
            status(f"目录获取完成，共 {len(chapters)} 章；正在准备下载正文...")
        target = Path(target_path)
        target.parent.mkdir(parents=True, exist_ok=True)
        if split_chapters and target.exists():
            raise BookSourceError(f"章节文件夹已存在：{target}。请更换名称或保存位置。")
        temporary_path = None
        staging_folder = (
            Path(tempfile.mkdtemp(prefix=target.name + ".", suffix=".part", dir=target.parent))
            if split_chapters
            else None
        )
        try:
            with tempfile.NamedTemporaryFile(
                mode="w",
                encoding="utf-8-sig",
                newline="\n",
                prefix=target.name + ".",
                suffix=".part",
                dir=target.parent,
                delete=False,
            ) as output:
                temporary_path = Path(output.name)
                output.write(result.name + "\n")
                if result.author:
                    output.write(f"作者：{result.author}\n")
                output.write(f"书源：{result.source_name}\n")
                if result.intro:
                    output.write(f"\n简介\n{result.intro}\n")
                output.write("\n")
                total = len(chapters)
                contents: list[str | None] = [None] * total
                worker_state = local()

                def fetch_chapter(index_and_chapter):
                    index, chapter = index_and_chapter
                    if cancel_event and cancel_event.is_set():
                        raise BookDownloadCancelled("下载已取消。")
                    engine = self if not self._owns_session else getattr(
                        worker_state, "engine", None
                    )
                    if engine is None:
                        engine = BookSourceEngine(
                            self.source,
                            timeout=self.timeout,
                            request_attempts=self.request_attempts,
                        )
                        worker_state.engine = engine
                    content = engine.get_chapter_content(
                        chapter, cancel_event=cancel_event
                    )
                    if not content.strip():
                        raise BookSourceError(f"章节“{chapter.name}”没有解析到正文。")
                    return index, chapter, content

                completed = 0
                with ThreadPoolExecutor(
                    max_workers=max(1, min(max_workers, total)),
                    thread_name_prefix="book-chapter-download",
                ) as pool:
                    futures = {
                        pool.submit(fetch_chapter, item): item
                        for item in enumerate(chapters)
                    }
                    try:
                        for future in as_completed(futures):
                            if cancel_event and cancel_event.is_set():
                                raise BookDownloadCancelled("下载已取消。")
                            index, chapter, content = future.result()
                            contents[index] = content
                            completed += 1
                            if progress:
                                progress(completed, total, chapter.name)
                    except Exception:
                        for future in futures:
                            future.cancel()
                        raise

                number_width = max(4, len(str(total)))
                for index, (chapter, content) in enumerate(zip(chapters, contents, strict=True), 1):
                    if content is None:
                        raise BookSourceError(f"章节“{chapter.name}”下载不完整。")
                    if staging_folder is not None:
                        chapter_path = staging_folder / make_chapter_filename(
                            index, chapter.name, number_width
                        )
                        with chapter_path.open("w", encoding="utf-8-sig", newline="\n") as chapter_file:
                            chapter_file.write(f"{chapter.name}\n\n{content}\n")
                    else:
                        output.write(f"\n{chapter.name}\n\n")
                        output.write(content)
                        output.write("\n")
                output.flush()
                os.fsync(output.fileno())
            if staging_folder is not None:
                if target.exists():
                    raise BookSourceError(f"章节文件夹已存在：{target}。请更换名称或保存位置。")
                os.rename(staging_folder, target)
                staging_folder = None
                temporary_path.unlink()
            else:
                os.replace(temporary_path, target)
            temporary_path = None
            return target
        finally:
            if temporary_path and temporary_path.exists():
                temporary_path.unlink()
            if staging_folder and staging_folder.exists():
                for chapter_path in staging_folder.iterdir():
                    chapter_path.unlink()
                staging_folder.rmdir()


def get_explore_categories(source: dict) -> tuple[ExploreCategory, ...]:
    """Accept only static Legado category URLs and static extraction rules."""
    rules = source.get("ruleExplore") or {}
    if not all(str(rules.get(key) or "").strip() for key in ("bookList", "name", "bookUrl")):
        return ()
    try:
        for value in rules.values():
            if value:
                _ensure_static(str(value))
        raw = json.loads(str(source.get("exploreUrl") or ""))
    except (BookSourceError, ValueError, TypeError):
        return ()
    if isinstance(raw, dict):
        raw = [raw]
    if not isinstance(raw, list):
        return ()
    categories = []
    for item in raw:
        if not isinstance(item, dict):
            continue
        title, url = str(item.get("title") or "").strip(), str(item.get("url") or "").strip()
        if not title or not url:
            continue
        try:
            _ensure_static(url)
        except BookSourceError:
            continue
        categories.append(ExploreCategory(title, url))
    return tuple(categories)


def make_default_filename(result: SearchResult) -> str:
    stem = result.name.strip() or "电子书"
    if result.author:
        stem = f"{stem} - {result.author.strip()}"
    stem = re.sub(r"[<>:\"/\\|?*\x00-\x1f]", "_", stem).strip(" .")
    return (stem[:120] or "电子书") + ".txt"


def safe_folder_name(name: str) -> str:
    stem = re.sub(r'[<>:"/\\|?*\x00-\x1f]', "_", str(name)).strip(" .")[:100]
    if stem.upper().split(".")[0] in {"CON", "PRN", "AUX", "NUL", *(f"COM{i}" for i in range(1, 10)), *(f"LPT{i}" for i in range(1, 10))}:
        stem = "_" + stem
    return stem or "电子书"


def make_chapter_filename(index: int, title: str, width: int) -> str:
    return f"{index:0{width}d}_{safe_folder_name(title)}.txt"


def has_readable_chapters(result: SearchResult, *, cancel_event: Event | None = None,
                          engine: BookSourceEngine | None = None) -> bool:
    """Check the first, middle and latest chapters before listing a book."""
    if cancel_event and cancel_event.is_set():
        raise BookDownloadCancelled("搜索已取消。")
    created_engine = engine is None
    try:
        engine = engine or BookSourceEngine(result.source, timeout=(4, 6), request_attempts=1)
        _, toc_url = engine.get_book_info(result)
        chapters = engine.get_chapters(toc_url, cancel_event=cancel_event)
        middle = len(chapters) // 2
        latest = next(
            (index for index, chapter in enumerate(chapters)
             if result.last_chapter and chapter.name.strip() == result.last_chapter.strip()),
            len(chapters) - 1,
        )
        if latest in (0, middle):
            latest = len(chapters) - 1
        sample_indexes = dict.fromkeys((0, middle, latest))
        samples = (chapters[index] for index in sample_indexes)
        for chapter in samples:
            if not engine.get_chapter_content(chapter, cancel_event=cancel_event).strip():
                return False
        return True
    except BookDownloadCancelled:
        raise
    except (BookSourceError, ValueError, KeyError, TypeError):
        return False
    finally:
        if created_engine and engine is not None:
            engine.session.close()


def filter_readable_results(results: Iterable[SearchResult], *,
                            cancel_event: Event | None = None,
                            on_result: Callable[[SearchResult], None] | None = None,
                            query: str = "") -> list[SearchResult]:
    readable = []
    normalized_query = query.strip().casefold()
    for result in results:
        if cancel_event and cancel_event.is_set():
            raise BookDownloadCancelled("搜索已取消。")
        if has_readable_chapters(result, cancel_event=cancel_event) and (
            not normalized_query or _matches_search_query(result, normalized_query)
        ):
            readable.append(result)
            if on_result:
                on_result(result)
    return readable


def _matches_search_query(result: SearchResult, normalized_query: str) -> bool:
    return (
        normalized_query in result.name.strip().casefold()
        or normalized_query in result.author.strip().casefold()
    )


def search_multiple_sources(
    sources: Iterable[dict],
    keyword: str,
    *,
    cancel_event: Event | None = None,
    progress: Callable[[int, int, int, str], None] | None = None,
    on_results: Callable[[list[SearchResult]], None] | None = None,
    max_sources: int | None = None,
    batch_size: int = 8,
    max_workers: int = 6,
    minimum_exact_sources: int = 3,
    minimum_results: int = 1,
    max_extra_batches: int = 3,
    verify_readable: bool = False,
) -> list[SearchResult]:
    """Search in batches and retain alternate sources for an exact title."""

    candidates = list(sources)
    if max_sources is not None:
        candidates = candidates[:max_sources]
    total = len(candidates)
    completed = 0
    found: list[SearchResult] = []
    seen = set()
    exact_sources = set()
    first_match_batch = None
    normalized_keyword = keyword.strip().casefold()
    seen_lock = Lock()

    def record_result(result: SearchResult) -> bool:
        identity = (
            result.name.replace("\n", "").strip().casefold(),
            result.author.strip().casefold(),
            result.source_name.strip().casefold(),
            result.book_url,
        )
        with seen_lock:
            if identity in seen:
                return False
            seen.add(identity)
            found.append(result)
            if identity[0] == normalized_keyword:
                exact_sources.add(identity[2])
        if on_results:
            on_results([result])
        return True

    def search_source(source: dict):
        if cancel_event and cancel_event.is_set():
            raise BookDownloadCancelled("搜索已取消。")
        try:
            results = BookSourceEngine(source, timeout=(4, 8)).search(keyword)
            exact = [
                result
                for result in results
                if result.name.replace("\n", "").strip().casefold()
                == normalized_keyword
            ]
            selected = [
                result for result in results
                if _matches_search_query(result, normalized_keyword)
            ] or results
            matched = (
                filter_readable_results(
                    selected, cancel_event=cancel_event, query=keyword,
                    on_result=record_result,
                )
                if verify_readable
                else [
                    result for result in selected
                    if _matches_search_query(result, normalized_keyword)
                ]
            )
            return matched, bool(matched) or bool(exact), bool(exact)
        except BookDownloadCancelled:
            raise
        except BookSourceError:
            return [], False, False

    if candidates and candidates[0].get("bookSourceUrl") == "https://www.qimao.com":
        preferred = candidates.pop(0)
        preferred_found, _, preferred_had_exact = search_source(preferred)
        preferred_results = preferred_found
        completed += 1
        if preferred_results:
            first_match_batch = 0
            if not verify_readable:
                for result in preferred_results:
                    record_result(result)
            if progress:
                progress(completed, total, len(preferred_results), preferred["bookSourceName"])
            if minimum_results == 1 and len(found) >= minimum_results:
                return preferred_results
        elif progress:
            progress(completed, total, 0, preferred["bookSourceName"])
        if preferred_had_exact:
            first_match_batch = 0

    for batch_index, offset in enumerate(range(0, total, batch_size)):
        if cancel_event and cancel_event.is_set():
            raise BookDownloadCancelled("搜索已取消。")
        batch = candidates[offset : offset + batch_size]
        matched_in_batch = False
        with ThreadPoolExecutor(
            max_workers=min(max_workers, len(batch)),
            thread_name_prefix="book-source-probe",
        ) as pool:
            future_sources = {pool.submit(search_source, source): source for source in batch}
            for future in as_completed(future_sources):
                source = future_sources[future]
                completed += 1
                try:
                    results, had_candidates, _ = future.result()
                except BookDownloadCancelled:
                    raise
                except Exception:
                    results, had_candidates = [], False
                matched_in_batch = matched_in_batch or had_candidates
                if not verify_readable:
                    for result in results:
                        record_result(result)
                if progress:
                    progress(
                        completed,
                        total,
                        len(found),
                        str(source.get("bookSourceName") or "未命名书源"),
                    )
        if matched_in_batch and first_match_batch is None:
            first_match_batch = batch_index
        if len(exact_sources) >= minimum_exact_sources and len(found) >= minimum_results:
            break
        if (
            first_match_batch is not None
            and batch_index - first_match_batch >= max_extra_batches
        ):
            break
    found.sort(
        key=lambda result: (
            result.source.get("bookSourceUrl") != "https://www.qimao.com",
            result.name.strip().casefold() != normalized_keyword,
            len(result.name),
            result.name,
            result.source_name,
        )
    )
    return found
