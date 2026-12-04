from __future__ import annotations

import contextlib
import hashlib
import os
import tempfile
import threading
import time
import re
import json
import weakref
from pathlib import Path
from urllib.parse import urlencode
from dataclasses import dataclass
from urllib.parse import parse_qs, parse_qsl, urljoin, urlparse, urlunparse

import requests
import wx
from bs4 import BeautifulSoup

from bookworm.logger import logger
from bookworm import config
from bookworm.feedback_sounds import play_cue
from bookworm.gui.accessible_roles import set_reading_role

try:
    import win32cred
except ImportError:
    win32cred = None


log = logger.getChild(__name__)

FORUM_URL = "https://www.zd.hk/"
LOGIN_URL = urljoin(FORUM_URL, "user/login")
LOGIN_ENDPOINT = urljoin(FORUM_URL, "user-login.htm")
REGISTER_URL = urljoin(FORUM_URL, "user/create")
RESET_PASSWORD_URL = urljoin(FORUM_URL, "user/reset_password")
CREDENTIAL_TARGET = "Bookworm/ZdsrForum"
REQUEST_TIMEOUT = (10, 30)
FORUM_SECTIONS = {
    "分类排行": ("最新主题", "最新回复", "抢沙发", "热门回复", "精华主题"),
    "板块大厅": (
        "使用交流", "教程", "反馈", "资源分享", "聊吧", "信息发布", "视障热线"
    ),
}
FORUM_HOME_ITEMS = ("分类排行", "板块大厅", "个人中心", "争渡足迹", "争渡公告")
ANNOUNCEMENT_THREAD_TITLES = frozenset({"争渡大讲堂录音汇总"})
PERSONAL_ITEMS = ("我发表的主题", "我参与的主题", "我的关注", "我的粉丝", "消息")

class ForumError(RuntimeError):
    """Base error raised by the accessible forum client."""


class ForumLoginError(ForumError):
    """The forum rejected a user's credentials."""


class CredentialStorageError(ForumError):
    """Windows Credential Manager could not complete an operation."""


@dataclass(frozen=True)
class ForumLink:
    label: str
    url: str
    kind: str = "web"
    list_label: str = ""


@dataclass(frozen=True)
class ForumPage:
    title: str
    text: str
    url: str
    links: tuple[ForumLink, ...]
    posts: tuple["ForumPost", ...] = ()
    pinned_threads: tuple[str, ...] = ()


@dataclass(frozen=True)
class ForumPost:
    heading: str
    text: str
    links: tuple[ForumLink, ...]
    reply_url: str = ""
    edit_url: str = ""
    web_url: str = ""
    reading_text: str | None = None
    content_only_text: str | None = None


def _post_author(heading):
    return re.sub(r"^\s*\d+楼\s*", "", heading).strip() or heading


def _post_label(post, index, show_floor_labels):
    author = _post_author(post.heading)
    if not show_floor_labels:
        return author
    match = re.match(r"\s*(\d+)楼", post.heading)
    floor = int(match.group(1)) if match else index + 1
    title = {1: "楼主", 2: "沙发", 3: "地板"}.get(floor, "")
    if author in {"楼主", "二楼", "三楼", f"{floor}楼"}:
        return f"{floor}楼{title}"
    return f"{floor}楼{title} {author}"


def _show_floor_labels():
    return config.conf is None or config.conf["zdsr_forum"]["show_floor_labels"]


def _post_reading_text(post):
    if (config.conf is not None
            and config.conf["zdsr_forum"]["read_posts_without_quotes"]
            and post.reading_text is not None):
        return post.reading_text
    return post.text


def _clean_post_text(message):
    """Keep the author's own words, omitting quoted replies and app signatures."""
    clean = BeautifulSoup(str(message), "lxml")
    for quoted in clean.select("blockquote, .quote"):
        quoted.decompose()
    text = clean.get_text("\n", strip=True).strip()
    return re.sub(r"(?:^|\n)来自\s*[:：]?\s*[^\n]{1,40}\s*$", "", text).strip()


def _content_only_text(message):
    """Remove forum and client footers from the list's author-and-body view."""
    text = _clean_post_text(message)
    lines = text.splitlines()
    for index, line in enumerate(lines):
        line = line.strip()
        source_at = line.find("本楼来自")
        edit_at = re.search(r"本帖由.{1,80}在\d{4}-\d{2}-\d{2}.*编辑\s*$", line)
        if source_at >= 0 or edit_at is not None:
            return "\n".join(lines[:index] + [line[:source_at if source_at >= 0 else edit_at.start()]]).strip()
        if re.fullmatch(r"来自[^。！？?!，,;；]{0,30}", line):
            return "\n".join(lines[:index]).strip()
    return text


def _thread_list_label(row, title):
    """Add only metadata actually present in a forum thread row."""
    parts = [title]
    board = row.select_one(".subject > a.grey")
    if board is not None:
        board_name = board.get_text(" ", strip=True).strip("【】[] ")
        if board_name:
            parts.append(f"所属{board_name}")
    counts = row.select_one(".views")
    if counts is not None:
        match = re.search(r"([\d,]+)\s*/\s*([\d,]+)", counts.get_text(" ", strip=True))
        if match:
            replies, views = (value.replace(",", "") for value in match.groups())
            parts.extend((f"点击{views}", f"回复{replies}"))
    author = row.select_one(".username .grey")
    if author is not None and (name := author.get_text(" ", strip=True)):
        parts.append(f"作者{name}")
    posted = row.select_one(".username .small")
    if posted is not None and (time_label := posted.get_text(" ", strip=True)):
        parts.append(f"发表于{time_label}")
    return "，".join(parts)


def _find_named_link(label, *pages):
    for page in pages:
        if page is None:
            continue
        if label == "个人中心":
            for link in page.links:
                if urlparse(link.url).path == "/my.htm":
                    return ForumLink(label, link.url)
        for link in page.links:
            if link.label.strip() == label:
                return ForumLink(label, link.url)
        for link in page.links:
            if link.label.strip().startswith(label):
                return ForumLink(label, link.url)
    return ForumLink(label, "")


def make_forum_menu(page, kind, home=None):
    """Present stable, screen-reader friendly menu order over live site links."""
    if kind == "home":
        links = tuple(
            ForumLink(label, f"menu:{label}") if label in FORUM_SECTIONS or label == "争渡足迹"
            else _find_named_link(label, page)
            for label in FORUM_HOME_ITEMS
        )
        title = "争渡论坛"
    else:
        links = tuple(
            _find_named_link(label, page, home)
            for label in FORUM_SECTIONS[kind]
        )
        title = kind
    return ForumPage(title, "", page.url, links)


def make_personal_menu(page):
    return ForumPage(
        "个人中心", "", page.url,
        tuple(_find_named_link(label, page) for label in PERSONAL_ITEMS),
    )


def prioritize_forum_topics(page):
    """On board pages, put topics and pagination ahead of site navigation."""
    if is_thread_url(page.url):
        return page
    topics = tuple(
        link for link in page.links
        if is_thread_url(link.url)
        and (urlparse(page.url).path == "/forum/1" or (
            link.url not in page.pinned_threads
            and link.label.strip() not in ANNOUNCEMENT_THREAD_TITLES
        ))
        and not (
            link.label.strip().isdigit()
            and "page" in parse_qs(urlparse(link.url).query)
        )
    )
    if not topics and not page.pinned_threads:
        return page
    paging = make_page_navigation(page)
    return ForumPage(page.title, page.text, page.url, topics + paging, page.posts)


def is_thread_url(url):
    return bool(re.match(r"^/thread(?:/|-)\d", urlparse(url).path))


def make_page_navigation(page):
    parsed = urlparse(page.url)
    current = int(parse_qs(parsed.query).get("page", ["1"])[0])
    numbers = []
    for link in page.links:
        other = urlparse(link.url)
        if other.path == parsed.path:
            value = parse_qs(other.query).get("page", [""])[0]
            if value.isdigit():
                numbers.append(int(value))
    if not numbers:
        return tuple(link for link in page.links if link.label in ("上一页", "下一页", "首页", "末页"))
    last = max(numbers)

    def page_url(number):
        query = [(key, value) for key, value in parse_qsl(parsed.query) if key != "page"]
        query.append(("page", str(number)))
        return urlunparse(parsed._replace(query=urlencode(query)))

    if is_thread_url(page.url) and current == 1 and last > 1:
        return (
            ForumLink("下一页", page_url(2)),
            ForumLink("到尾页", page_url(last)),
            ForumLink(f"页数跳转 当前第{current}页 共{last}页", "menu:pagejump"),
        )

    links = [ForumLink("第一页", page_url(1)), ForumLink("到尾页", page_url(last))]
    if current > 1:
        links.append(ForumLink("上一页", page_url(current - 1)))
    if current < last:
        links.append(ForumLink("下一页", page_url(current + 1)))
    links.append(ForumLink(f"页数跳转 当前第{current}页 共{last}页", "menu:pagejump"))
    return tuple(links)


def _credential_module():
    if win32cred is None:
        raise CredentialStorageError("当前系统不支持 Windows 凭据管理器。")
    return win32cred


def load_saved_credentials():
    """Return ``(username, password)`` from Windows Credential Manager."""
    win32cred = _credential_module()
    try:
        credential = win32cred.CredRead(
            CREDENTIAL_TARGET,
            win32cred.CRED_TYPE_GENERIC,
            0,
        )
    except Exception as exc:
        if getattr(exc, "winerror", None) == 1168:  # ERROR_NOT_FOUND
            return None
        raise CredentialStorageError("无法读取已保存的争渡论坛登录信息。") from exc
    blob = credential.get("CredentialBlob", b"")
    password = blob.decode("utf-16-le") if isinstance(blob, bytes) else str(blob)
    username = str(credential.get("UserName") or "").strip()
    if not username or not password:
        return None
    return username, password


def save_credentials(username, password):
    """Store a forum login in Windows Credential Manager."""
    win32cred = _credential_module()
    try:
        win32cred.CredWrite(
            {
                "Type": win32cred.CRED_TYPE_GENERIC,
                "TargetName": CREDENTIAL_TARGET,
                "UserName": username,
                "CredentialBlob": password,
                "Persist": win32cred.CRED_PERSIST_LOCAL_MACHINE,
                "Comment": "飞船工具箱争渡论坛自动登录",
            },
            0,
        )
    except Exception as exc:
        raise CredentialStorageError("无法保存争渡论坛登录信息。") from exc
    if load_saved_credentials() != (username, password):
        raise CredentialStorageError("争渡论坛登录信息保存后无法读回。")


def delete_saved_credentials():
    """Remove the forum login from Windows Credential Manager, if present."""
    win32cred = _credential_module()
    try:
        win32cred.CredDelete(
            CREDENTIAL_TARGET,
            win32cred.CRED_TYPE_GENERIC,
            0,
        )
    except Exception as exc:
        if getattr(exc, "winerror", None) != 1168:  # ERROR_NOT_FOUND
            raise CredentialStorageError("无法删除已保存的争渡论坛登录信息。") from exc


class ZdsrForumClient:
    """Authenticated, same-origin reader for the official ZDSR forum."""

    def __init__(self, session=None):
        self.session = session or requests.Session()
        self.session.headers.update(
            {
                "User-Agent": "Bookworm/2026.2.7 ZdsrForum",
                "Accept-Language": "zh-CN,zh;q=0.9",
            }
        )
        self.authenticated = False

    @staticmethod
    def _soup(html):
        return BeautifulSoup(html or "", "lxml")

    @classmethod
    def _response_message(cls, response):
        soup = cls._soup(response.text)
        message = soup.select_one(".card-text")
        if message:
            text = message.get_text(" ", strip=True)
            if text:
                return text
        title = soup.title.get_text(" ", strip=True) if soup.title else ""
        title = title.removesuffix("- 争渡网").strip()
        return title or "登录失败，请检查账号和密码。"

    @classmethod
    def _looks_authenticated(cls, response):
        soup = cls._soup(response.text)
        if soup.select_one("#login_form"):
            return False
        title = soup.title.get_text(" ", strip=True) if soup.title else ""
        if "请先登录" in title:
            return False
        return any(
            "logout" in (link.get("href") or "").lower() or "退出" in link.get_text(" ", strip=True)
            for link in soup.find_all("a")
        )

    def login(self, username, password):
        username = str(username or "").strip()
        password = str(password or "")
        if not username or not password:
            raise ForumLoginError("请输入争渡论坛账号和密码。")
        try:
            self.session.get(LOGIN_URL, timeout=REQUEST_TIMEOUT).raise_for_status()
            response = self.session.post(
                LOGIN_ENDPOINT,
                data={
                    "clienttime": str(int(time.time())),
                    "referer": "/",
                    "email": username,
                    "password": password,
                },
                timeout=REQUEST_TIMEOUT,
            )
            response.raise_for_status()
            home = self.session.get(FORUM_URL, timeout=REQUEST_TIMEOUT)
            home.raise_for_status()
        except requests.RequestException as exc:
            raise ForumError("无法连接争渡论坛，请检查网络后重试。") from exc
        if not self._looks_authenticated(home):
            self.authenticated = False
            raise ForumLoginError(self._response_message(response))
        self.authenticated = True
        return self.parse_page(home)

    @staticmethod
    def _same_origin_url(url, current_url):
        absolute = urljoin(current_url, url)
        parsed = urlparse(absolute)
        if parsed.scheme not in ("http", "https"):
            return None
        if parsed.hostname not in ("www.zd.hk", "zd.hk"):
            return None
        return urlunparse(("https", "www.zd.hk", parsed.path or "/", "", parsed.query, ""))

    @classmethod
    def parse_page(cls, response):
        soup = cls._soup(response.text)
        title = soup.title.get_text(" ", strip=True) if soup.title else "争渡论坛"
        title = title.removesuffix("- 争渡网").strip() or "争渡论坛"
        main = soup.select_one("#body") or soup.body or soup
        pinned_threads = tuple(dict.fromkeys(
            url for subject in main.select(".subject:has(.icon-top-3) a.subject_link[href]")
            if (url := cls._same_origin_url(subject["href"], response.url))
        ))
        thread_labels = {}
        for row in main.select(".thread"):
            subject = row.select_one("a.subject_link[href]")
            if subject is None:
                continue
            url = cls._same_origin_url(subject["href"], response.url)
            if url:
                title_text = subject.get_text(" ", strip=True)
                thread_labels[url] = _thread_list_label(row, title_text)
        posts = []
        for post in main.select(".post"):
            heading = post.select_one(".post-meta")
            message = post.select_one(".message")
            if message is None:
                continue
            post_links = []
            reply_url = ""
            edit_url = ""
            for anchor in post.find_all("a", href=True):
                candidate = cls._same_origin_url(anchor["href"], response.url)
                if (anchor.get_text(" ", strip=True) == "编辑" and candidate
                        and urlparse(candidate).path == "/post-update.htm"):
                    edit_url = candidate
                if (anchor.get_text(" ", strip=True) == "引用" and candidate
                        and urlparse(candidate).path == "/post-post.htm"
                        and parse_qs(urlparse(candidate).query).get("pid")):
                    reply_url = candidate
                    break
            for anchor in message.find_all("a", href=True):
                absolute_url = urljoin(response.url, anchor["href"])
                if urlparse(absolute_url).scheme in ("http", "https"):
                    label = anchor.get_text(" ", strip=True) or absolute_url
                    post_links.append(ForumLink(label, absolute_url))
            for media in message.find_all(("audio", "source")):
                source = media.get("src")
                if not source:
                    continue
                media_url = cls._same_origin_url(source, response.url) if urlparse(urljoin(response.url, source)).hostname in ("zd.hk", "www.zd.hk") else urljoin(response.url, source)
                if urlparse(media_url).scheme in ("http", "https") and not any(
                    link.kind == "audio" and link.url == media_url for link in post_links
                ):
                    post_links.insert(0, ForumLink("播放本楼音乐", media_url, "audio"))
            if heading:
                author_link = heading.find("a", href=True)
                if author_link:
                    author_url = cls._same_origin_url(author_link["href"], response.url)
                    if author_url:
                        post_links.append(ForumLink("查看作者资料", author_url))
            anchor = heading.get("id", "") if heading else ""
            if not re.fullmatch(r"post_meta_\d+", anchor):
                anchor = message.get("id", "")
            if not re.fullmatch(r"message_\d+|post_meta_\d+", anchor):
                anchor = ""
            posts.append(ForumPost(
                heading=heading.get_text(" ", strip=True) if heading else f"{len(posts) + 1}楼",
                text=message.get_text("\n", strip=True),
                links=tuple(post_links),
                reply_url=reply_url,
                edit_url=edit_url,
                web_url=urlunparse(urlparse(response.url)._replace(fragment=anchor)),
                reading_text=_clean_post_text(message),
                content_only_text=_content_only_text(message),
            ))
        for element in main.select("script, style, noscript"):
            element.decompose()
        links = []
        seen = set()
        for anchor in soup.find_all("a", href=True):
            url = cls._same_origin_url(anchor["href"], response.url)
            if not url or url in seen or "logout" in urlparse(url).path.lower():
                continue
            label = anchor.get_text(" ", strip=True) or anchor.get("aria-label", "").strip()
            if not label:
                continue
            seen.add(url)
            links.append(ForumLink(label=label, url=url, list_label=thread_labels.get(url, "")))
        text = main.get_text("\n", strip=True)
        return ForumPage(
            title=title,
            text=text or "本页没有可显示的文字内容。",
            url=response.url,
            links=tuple(links),
            posts=tuple(posts),
            pinned_threads=pinned_threads,
        )

    def search(self, keyword):
        if not self.authenticated:
            raise ForumLoginError("请先登录争渡论坛。")
        keyword = keyword.strip()
        if not keyword:
            raise ForumError("请输入搜索关键词。")
        return self.fetch(urljoin(FORUM_URL, "search") + "?" + urlencode({"keyword": keyword}))

    def fetch(self, url):
        if not self.authenticated:
            raise ForumLoginError("请先登录争渡论坛。")
        safe_url = self._same_origin_url(url, FORUM_URL)
        if safe_url is None:
            raise ForumError("为保护账号安全，只能在飞船工具箱内打开争渡论坛页面。")
        try:
            response = self.session.get(safe_url, timeout=REQUEST_TIMEOUT)
            response.raise_for_status()
        except requests.RequestException as exc:
            raise ForumError("无法读取争渡论坛页面，请检查网络后重试。") from exc
        if not self._looks_authenticated(response):
            self.authenticated = False
            raise ForumLoginError("登录状态已失效，请重新登录。")
        return self.parse_page(response)

    def fetch_all_thread_posts(self, url, progress=None):
        """Read every current page of one thread in floor order."""
        if not is_thread_url(url):
            raise ForumError("只能展开主题的全部楼层。")
        parsed = urlparse(url)
        base_query = [(key, value) for key, value in parse_qsl(parsed.query) if key != "page"]
        first_url = urlunparse(parsed._replace(query=urlencode(base_query), fragment=""))
        first = self.fetch(first_url)
        last_page = max((
            int(value)
            for link in first.links
            if urlparse(link.url).path == urlparse(first.url).path
            for value in parse_qs(urlparse(link.url).query).get("page", [])
            if value.isdigit()
        ), default=1)
        posts = list(first.posts)
        seen = {urlparse(post.web_url).fragment for post in posts
                if urlparse(post.web_url).fragment}
        if progress:
            progress(1, last_page)
        for number in range(2, last_page + 1):
            query = urlencode([*base_query, ("page", str(number))])
            page = self.fetch(urlunparse(parsed._replace(query=query, fragment="")))
            if urlparse(page.url).path != urlparse(first.url).path or not page.posts:
                raise ForumError(f"主题第{number}页没有读到楼层，全部楼层尚未载入。")
            for post in page.posts:
                anchor = urlparse(post.web_url).fragment
                if anchor and anchor in seen:
                    continue
                posts.append(post)
                if anchor:
                    seen.add(anchor)
            if progress:
                progress(number, last_page)
        return ForumPage(first.title, first.text, first.url, (), tuple(posts))

    def reply_to_post(self, reply_url, message):
        """Submit a reply through the selected floor's own form action."""
        if not self.authenticated:
            raise ForumLoginError("请先登录争渡论坛。")
        safe_url = self._same_origin_url(reply_url, FORUM_URL)
        parsed = urlparse(safe_url or "")
        if (parsed.path != "/post-post.htm"
                or not parse_qs(parsed.query).get("pid")
                or not parse_qs(parsed.query).get("tid")):
            raise ForumError("无法确认要回复的楼层。")
        message = message.strip()
        if not message:
            raise ForumError("回复内容不能为空。")
        try:
            form_page = self.session.get(safe_url, timeout=REQUEST_TIMEOUT)
            form_page.raise_for_status()
            form = self._soup(form_page.text).find("form", method=re.compile("post", re.I), action=True)
            if form is None or form.find("textarea", attrs={"name": "message"}) is None:
                raise ForumError(self._response_message(form_page) or "当前账号无法回复此楼。")
            action = self._same_origin_url(form["action"], form_page.url)
            action_parts = urlparse(action or "")
            if (action_parts.path != "/post-post-fid-" + parse_qs(parsed.query).get("fid", [""])[0]
                    + "-tid-" + parse_qs(parsed.query)["tid"][0]
                    + "-pid-" + parse_qs(parsed.query)["pid"][0] + ".htm"):
                raise ForumError("回复表单与所选楼层不一致，已取消发送。")
            response = self.session.post(action, data={"message": message}, timeout=REQUEST_TIMEOUT)
            response.raise_for_status()
        except requests.RequestException as exc:
            raise ForumError("回复发送失败，请检查网络后再查看帖子，避免重复发送。") from exc
        thread_url = urljoin(FORUM_URL, f"thread/{parse_qs(parsed.query)['tid'][0]}")
        try:
            thread = self.fetch(thread_url)
            last_page = next((link.url for link in make_page_navigation(thread)
                              if link.label == "到尾页"), "")
            if last_page and last_page != thread.url:
                thread = self.fetch(last_page)
        except ForumError as exc:
            raise ForumError("回复已发送，但暂时无法核对新楼层；请刷新帖子查看，避免重复发送。") from exc
        if not any(message in post.text for post in thread.posts):
            raise ForumError("网站未显示新回复，请刷新帖子检查，避免重复发送。")
        return thread

    def _thread_form(self, board_url):
        if not self.authenticated:
            raise ForumLoginError("请先登录争渡论坛。")
        safe_board = self._same_origin_url(board_url, FORUM_URL)
        match = re.fullmatch(r"/forum/(\d+)", urlparse(safe_board or "").path)
        if not match:
            raise ForumError("请选择有效的论坛板块。")
        fid = match.group(1)
        try:
            board = self.session.get(safe_board, timeout=REQUEST_TIMEOUT)
            board.raise_for_status()
            form_url = next((
                url for anchor in self._soup(board.text).find_all("a", href=True)
                if (url := self._same_origin_url(anchor["href"], board.url))
                and urlparse(url).path == "/post-thread.htm"
                and parse_qs(urlparse(url).query).get("fid") == [fid]
            ), None)
            if form_url is None:
                raise ForumError("所选板块没有发新帖入口。")
            form_page = self.session.get(form_url, timeout=REQUEST_TIMEOUT)
            form_page.raise_for_status()
            form = self._soup(form_page.text).find("form", method=re.compile("post", re.I), action=True)
            if (form is None or form.find("input", attrs={"name": "subject"}) is None
                    or form.find("textarea", attrs={"name": "message"}) is None):
                raise ForumError(self._response_message(form_page))
            hidden_fid = form.find("input", attrs={"name": "fid"})
            action = self._same_origin_url(form["action"], form_page.url)
            if (hidden_fid is None or hidden_fid.get("value") != fid
                    or urlparse(action or "").path != "/post-thread.htm"):
                raise ForumError("发帖表单与所选板块不一致，已取消发送。")
        except requests.RequestException as exc:
            raise ForumError("无法读取所选板块的发帖表单，请检查网络后重试。") from exc
        category_select = form.find("select", attrs={"name": "typeid1"})
        categories = tuple(
            (option.get("value", ""), option.get_text(" ", strip=True))
            for option in category_select.find_all("option")
        ) if category_select else ()
        return action, fid, categories

    def thread_categories(self, board_url):
        """Return the live category choices for a board's new-topic form."""
        return self._thread_form(board_url)[2]

    def create_thread(self, board_url, subject, message, category="0"):
        """Publish a new topic using the selected board's live form."""
        subject, message = subject.strip(), message.strip()
        if not subject or not message:
            raise ForumError("标题和内容都不能为空。")
        action, fid, categories = self._thread_form(board_url)
        if categories and category not in {value for value, _ in categories}:
            raise ForumError("所选分类不属于这个板块，已取消发送。")
        data = {"subject": subject, "message": message, "fid": fid}
        if categories:
            data["typeid1"] = category
        try:
            response = self.session.post(action, data=data, timeout=REQUEST_TIMEOUT)
            response.raise_for_status()
        except requests.RequestException as exc:
            raise ForumError("发帖请求失败，请先到板块检查是否已发布，避免重复发帖。") from exc
        if not is_thread_url(response.url):
            raise ForumError("网站未确认发帖成功，请先到板块检查，避免重复发帖。" + self._response_message(response))
        return self.parse_page(response)

    def _edit_form(self, edit_url):
        if not self.authenticated:
            raise ForumLoginError("请先登录争渡论坛。")
        safe_url = self._same_origin_url(edit_url, FORUM_URL)
        parsed = urlparse(safe_url or "")
        query = parse_qs(parsed.query)
        if (parsed.path != "/post-update.htm" or not all(
                query.get(key, [""])[0].isdigit() for key in ("fid", "pid"))):
            raise ForumError("无效的帖子编辑入口。")
        try:
            response = self.session.get(safe_url, timeout=REQUEST_TIMEOUT)
            response.raise_for_status()
        except requests.RequestException as exc:
            raise ForumError("无法读取帖子编辑表单。") from exc
        form = self._soup(response.text).find("form", method=re.compile("post", re.I), action=True)
        if form is None or form.find("textarea", attrs={"name": "message"}) is None:
            raise ForumError(self._response_message(response))
        action = self._same_origin_url(form["action"], response.url)
        if urlparse(action or "").path != f"/post-update-fid-{query['fid'][0]}-pid-{query['pid'][0]}.htm":
            raise ForumError("编辑表单与所选帖子不一致，已取消发送。")
        subject = form.find("input", attrs={"name": "subject"})
        selected_categories = {}
        for selector in form.find_all("select", attrs={"name": re.compile(r"typeid[1-4]")}):
            option = selector.find("option", selected=True) or selector.find("option")
            if option is not None:
                selected_categories[selector["name"]] = option.get("value", "0")
        return (action, subject.get("value", "") if subject else None,
                form.find("textarea", attrs={"name": "message"}).get_text(), selected_categories)

    def get_edit_content(self, edit_url):
        _, subject, message, _ = self._edit_form(edit_url)
        return subject, message

    def edit_post(self, edit_url, subject, message):
        action, original_subject, _, categories = self._edit_form(edit_url)
        message = message.strip()
        if not message or (original_subject is not None and not str(subject or "").strip()):
            raise ForumError("标题和内容都不能为空。")
        data = {"message": message, **categories}
        if original_subject is not None:
            data["subject"] = subject.strip()
        try:
            response = self.session.post(action, data=data, timeout=REQUEST_TIMEOUT)
            response.raise_for_status()
        except requests.RequestException as exc:
            raise ForumError("编辑请求失败，请先刷新帖子检查结果，避免重复提交。") from exc
        if not is_thread_url(response.url):
            raise ForumError("网站未确认编辑成功，请刷新帖子检查结果。")
        return self.parse_page(response)

    def follow_user(self, action_url):
        if not self.authenticated:
            raise ForumLoginError("请先登录争渡论坛。")
        safe_url = self._same_origin_url(action_url, FORUM_URL)
        path = urlparse(safe_url or "").path
        if not re.fullmatch(r"/follow-(create|delete)-uid-\d+-ajax-1\.htm", path):
            raise ForumError("无效的关注操作地址。")
        try:
            response = self.session.get(safe_url, timeout=REQUEST_TIMEOUT)
            response.raise_for_status()
        except requests.RequestException as exc:
            raise ForumError("关注操作请求失败，请刷新资料页检查结果。") from exc
        try:
            result = json.loads(response.text)
        except ValueError:
            raise ForumError("网站未确认关注操作结果，请刷新资料页检查。")
        if result.get("status") != 1:
            raise ForumError(str(result.get("message") or "关注操作未成功。"))
        return "已关注该用户。" if "-create-" in path else "已取消关注。"

    def check_in(self):
        if not self.authenticated:
            raise ForumLoginError("请先登录争渡论坛。")
        try:
            form_page = self.session.get(urljoin(FORUM_URL, "attendance.htm"), timeout=REQUEST_TIMEOUT)
            form_page.raise_for_status()
            form = self._soup(form_page.text).find("form", method=re.compile("post", re.I), action=True)
            if form is None:
                raise ForumError(self._response_message(form_page))
            action = self._same_origin_url(form["action"], form_page.url)
            if not re.fullmatch(r"/attendance-post-uid-\d+-version-2\.0\.htm", urlparse(action or "").path):
                raise ForumError("签到表单地址异常，已取消提交。")
            # The site's attendance form uses fetch(GET ?format=json), not a
            # form POST. Match its request and result contract.
            response = self.session.get(
                action + "?format=json", timeout=REQUEST_TIMEOUT,
                headers={"X-Requested-With": "XMLHttpRequest"},
            )
            response.raise_for_status()
        except requests.RequestException as exc:
            raise ForumError("签到请求失败，请到签到页面检查结果，避免重复提交。") from exc
        try:
            result = json.loads(response.text)
        except ValueError:
            result = None
        if isinstance(result, dict):
            if str(result.get("code")) == "0":
                return "签到成功。"
            if result.get("code") is not None:
                message = str(result.get("msg") or "签到未成功。")
                if any(word in message for word in ("已经签到", "已签到", "签到过了")):
                    return "今天已签到。"
                raise ForumError(message)
            if result.get("status") == 1:
                return "签到成功。"
            raise ForumError(str(result.get("message") or "签到未成功。"))
        if "签到成功" in response.text or "今日已签到" in response.text:
            return "签到成功。"
        raise ForumError("网站未确认签到结果，请到签到页面检查。")

    def close(self):
        self.authenticated = False
        self.session.close()

    def download_post_audio(self, url, referer=FORUM_URL):
        """Download an embedded HTTP(S) audio stream for the shared player."""
        parsed = urlparse(url)
        if parsed.scheme not in ("http", "https") or not parsed.hostname or parsed.username or parsed.password:
            raise ForumError("音乐地址必须是有效的 HTTP 或 HTTPS 链接。")
        extension = Path(parsed.path).suffix.lower()
        if extension not in (".mp3", ".m4a", ".wav", ".ogg", ".flac", ".wma", ".aac"):
            extension = ".mp3"
        target = Path(tempfile.gettempdir()) / "BookwormForumAudio" / (
            hashlib.sha256(url.encode("utf-8")).hexdigest()[:20] + extension
        )
        target.parent.mkdir(parents=True, exist_ok=True)
        if target.is_file() and target.stat().st_size:
            return target
        partial = target.with_suffix(target.suffix + ".part")
        try:
            with self.session.get(
                url, timeout=(10, 45), stream=True,
                headers={"Referer": referer, "User-Agent": "Mozilla/5.0"},
            ) as response:
                try:
                    response.raise_for_status()
                except requests.HTTPError as exc:
                    if response.status_code in (404, 410):
                        raise ForumError(
                            f"帖子中的音乐链接已失效（HTTP {response.status_code}），请发帖者更新地址。"
                        ) from exc
                    raise ForumError(f"音乐地址请求失败（HTTP {response.status_code}）。") from exc
                if urlparse(response.url).scheme not in ("http", "https"):
                    raise ForumError("音乐地址重定向到了不支持的链接。")
                content_type = response.headers.get("Content-Type", "").lower()
                if not (content_type.startswith("audio/") or content_type.startswith("application/octet-stream")):
                    raise ForumError("该地址返回的不是音频文件。")
                with partial.open("wb") as output:
                    for chunk in response.iter_content(1024 * 256):
                        if chunk:
                            output.write(chunk)
            if not partial.stat().st_size:
                raise ForumError("音乐文件为空。")
            partial.replace(target)
        except Exception:
            partial.unlink(missing_ok=True)
            raise
        return target


class ZdsrForumDialog(wx.Dialog):
    """Keyboard and screen-reader friendly forum login and reading window."""

    def __init__(self, parent, client=None):
        super().__init__(
            parent,
            title="争渡论坛",
            style=wx.DEFAULT_DIALOG_STYLE | wx.RESIZE_BORDER,
            size=wx.Size(850, 650),
        )
        self.client = client or ZdsrForumClient()
        self._closed = False
        self._auto_login_pending = False
        self._operation_id = 0
        self._loading_from_list = False
        self._loading_all_pages = False
        self._history = []
        self._page = None
        self._home_page = None
        self._menu_kind = None
        self._reading_full_post = False
        self._visited_pages = {}
        self._post_view_mode = config.conf["zdsr_forum"]["post_view_mode"]
        self._recent_pages = self._read_saved_links("recent_pages_json")
        self._favorites = self._read_saved_links("favorites_json")
        self._search_history = self._read_search_history()
        self._create_controls()
        self.Bind(wx.EVT_CLOSE, self._on_close)
        self.Bind(wx.EVT_CHAR_HOOK, self._on_dialog_key)
        self.CentreOnParent()
        self._load_saved_login()

    def _create_controls(self):
        panel = wx.Panel(self)
        self._content_panel = panel
        outer = wx.BoxSizer(wx.VERTICAL)

        self.login_panel = wx.Panel(panel)
        login_sizer = wx.FlexGridSizer(cols=2, vgap=8, hgap=8)
        login_sizer.AddGrowableCol(1, 1)
        login_sizer.Add(
            wx.StaticText(self.login_panel, label="账号："),
            0,
            wx.ALIGN_CENTER_VERTICAL,
        )
        self.username = wx.TextCtrl(self.login_panel, style=wx.TE_PROCESS_ENTER)
        self.username.SetName("争渡论坛账号")
        login_sizer.Add(self.username, 1, wx.EXPAND)
        login_sizer.Add(
            wx.StaticText(self.login_panel, label="密码："),
            0,
            wx.ALIGN_CENTER_VERTICAL,
        )
        self.password = wx.TextCtrl(
            self.login_panel,
            style=wx.TE_PASSWORD | wx.TE_PROCESS_ENTER,
        )
        self.password.SetName("争渡论坛密码")
        login_sizer.Add(self.password, 1, wx.EXPAND)
        login_sizer.AddSpacer(1)
        self.remember = wx.CheckBox(
            self.login_panel,
            label="记住密码并在下次自动登录",
        )
        login_sizer.Add(self.remember, 0)
        login_sizer.AddSpacer(1)
        login_buttons = wx.BoxSizer(wx.HORIZONTAL)
        self.login_button = wx.Button(self.login_panel, label="登录")
        self.login_button.SetDefault()
        self.register_button = wx.Button(self.login_panel, label="注册账号")
        self.reset_button = wx.Button(self.login_panel, label="找回密码")
        login_buttons.Add(self.login_button, 0, wx.RIGHT, 8)
        login_buttons.Add(self.register_button, 0, wx.RIGHT, 8)
        login_buttons.Add(self.reset_button, 0)
        login_sizer.Add(login_buttons, 0)
        self.login_panel.SetSizer(login_sizer)
        outer.Add(self.login_panel, 0, wx.EXPAND | wx.ALL, 12)

        self.browser_panel = wx.Panel(panel)
        browser_sizer = wx.BoxSizer(wx.VERTICAL)
        self.page_title = wx.StaticText(self.browser_panel, label="争渡论坛")
        self.page_title.SetName("当前论坛页面")
        browser_sizer.Add(self.page_title, 0, wx.EXPAND | wx.BOTTOM, 6)
        search_row = wx.BoxSizer(wx.HORIZONTAL)
        self.search_input = wx.ComboBox(
            self.browser_panel, choices=self._search_history,
            style=wx.CB_DROPDOWN | wx.TE_PROCESS_ENTER,
        )
        self.search_input.SetName("帖子关键词")
        self.search_button = wx.Button(self.browser_panel, label="搜索(S)")
        search_row.Add(self.search_input, 1, wx.RIGHT, 8)
        search_row.Add(self.search_button, 0)
        browser_sizer.Add(search_row, 0, wx.EXPAND | wx.BOTTOM, 8)
        self.page_text = wx.TextCtrl(
            self.browser_panel,
            style=wx.TE_MULTILINE | wx.TE_READONLY | wx.TE_RICH2,
        )
        self.page_text.SetName("论坛页面正文")
        self.link_list = wx.ListBox(self.browser_panel, style=wx.LB_SINGLE)
        self.link_list.SetName("论坛项目")
        # The home menu is a navigation container. Keep its native list items
        # and keyboard behavior without announcing an extra list role on entry.
        forum_ref = weakref.ref(self)
        set_reading_role(
            self.link_list,
            lambda: wx.ROLE_SYSTEM_CLIENT if (forum := forum_ref()) and forum._menu_kind == "home"
            else wx.ROLE_SYSTEM_LIST,
        )
        browser_sizer.Add(self.link_list, 3, wx.EXPAND | wx.BOTTOM, 8)
        browser_sizer.Add(self.page_text, 2, wx.EXPAND | wx.BOTTOM, 8)
        self.post_link_list = wx.ListBox(self.browser_panel, style=wx.LB_SINGLE)
        self.post_link_list.SetName("本楼链接")
        browser_sizer.Add(self.post_link_list, 0, wx.EXPAND | wx.BOTTOM, 8)
        navigation = wx.BoxSizer(wx.HORIZONTAL)
        self.back_button = wx.Button(self.browser_panel, label="后退")
        self.refresh_button = wx.Button(self.browser_panel, label="刷新")
        self.logout_button = wx.Button(self.browser_panel, label="退出登录")
        self.menu_button = wx.Button(self.browser_panel, label="主菜单(M)")
        navigation.Add(self.back_button, 0, wx.RIGHT, 8)
        navigation.Add(self.refresh_button, 0, wx.RIGHT, 8)
        navigation.Add(self.logout_button, 0)
        navigation.Add(self.menu_button, 0, wx.LEFT, 8)
        browser_sizer.Add(navigation, 0)
        self.browser_panel.SetSizer(browser_sizer)
        self.browser_panel.Hide()
        outer.Add(self.browser_panel, 1, wx.EXPAND | wx.LEFT | wx.RIGHT, 12)

        self.status = wx.StaticText(panel, label="请输入争渡论坛账号和密码。")
        self.status.SetCanFocus(True)
        self.status.SetName("争渡论坛状态")
        set_reading_role(self.status, wx.ROLE_SYSTEM_CLIENT, suppress_readonly=True)
        outer.Add(self.status, 0, wx.EXPAND | wx.ALL, 12)
        close_button = wx.Button(panel, wx.ID_CLOSE, "关闭")
        outer.Add(
            close_button,
            0,
            wx.ALIGN_RIGHT | wx.LEFT | wx.RIGHT | wx.BOTTOM,
            12,
        )
        panel.SetSizer(outer)
        dialog_sizer = wx.BoxSizer(wx.VERTICAL)
        dialog_sizer.Add(panel, 1, wx.EXPAND)
        self.SetSizer(dialog_sizer)

        self.Bind(wx.EVT_BUTTON, self._on_login, self.login_button)
        self.Bind(wx.EVT_TEXT_ENTER, self._on_login, self.username)
        self.Bind(wx.EVT_TEXT_ENTER, self._on_login, self.password)
        self.Bind(
            wx.EVT_BUTTON,
            lambda event: wx.LaunchDefaultBrowser(REGISTER_URL),
            self.register_button,
        )
        self.Bind(
            wx.EVT_BUTTON,
            lambda event: wx.LaunchDefaultBrowser(RESET_PASSWORD_URL),
            self.reset_button,
        )
        self.Bind(wx.EVT_LISTBOX_DCLICK, self._on_open_link, self.link_list)
        self.Bind(wx.EVT_LISTBOX, self._on_link_selected, self.link_list)
        self.link_list.Bind(wx.EVT_KEY_DOWN, self._on_link_key_down)
        self.Bind(wx.EVT_TEXT_ENTER, self._on_search, self.search_input)
        self.Bind(wx.EVT_BUTTON, self._on_search, self.search_button)
        self.Bind(wx.EVT_BUTTON, self._on_menu, self.menu_button)
        self.link_list.Bind(wx.EVT_CONTEXT_MENU, self._on_list_context_menu)
        self.page_text.Bind(wx.EVT_CONTEXT_MENU, self._on_list_context_menu)
        self.post_link_list.Bind(wx.EVT_KEY_DOWN, self._on_post_link_key)
        self.Bind(wx.EVT_LISTBOX_DCLICK, self._on_open_post_link, self.post_link_list)
        self.Bind(wx.EVT_BUTTON, self._on_back, self.back_button)
        self.Bind(wx.EVT_BUTTON, self._on_refresh, self.refresh_button)
        self.Bind(wx.EVT_BUTTON, self._on_logout, self.logout_button)
        self.Bind(wx.EVT_BUTTON, self._on_close, close_button)

    def _load_saved_login(self):
        try:
            saved = load_saved_credentials()
        except CredentialStorageError as exc:
            self.status.SetLabel(str(exc))
            self.username.SetFocus()
            return
        if saved is None:
            self.username.SetFocus()
            return
        username, password = saved
        self.username.SetValue(username)
        self.password.SetValue(password)
        self.remember.SetValue(True)
        self.status.SetLabel("正在使用已保存的账号自动登录...")
        self._auto_login_pending = True
        wx.CallAfter(self._start_login, True)

    def _set_busy(self, busy, message, *, keep_list_focus=False):
        # Disabling the focused native list makes screen readers announce its
        # container again when the next page selects an item in the same list.
        self._loading_from_list = busy and keep_list_focus and self.link_list.HasFocus()
        for control in (
            self.username,
            self.password,
            self.remember,
            self.login_button,
            self.register_button,
            self.reset_button,
            self.back_button,
            self.refresh_button,
            self.logout_button,
            self.link_list,
            self.post_link_list,
            self.search_input,
            self.search_button,
            self.menu_button,
        ):
            if control is self.link_list:
                if not self._loading_from_list:
                    has_items = self._page and (self._page.links or self._page.posts)
                    control.Enable(not busy and bool(has_items))
            else:
                control.Enable(not busy)
        if not busy:
            self.back_button.Enable(self.browser_panel.IsShown())
        self.status.SetLabel(message)

    def _next_operation(self):
        self._operation_id += 1
        return self._operation_id

    def _is_current(self, operation_id):
        return not self._closed and operation_id == self._operation_id

    def _on_login(self, _event):
        self._start_login(False)

    def _start_login(self, automatic=False):
        username = self.username.GetValue().strip()
        password = self.password.GetValue()
        if not username or not password:
            self.status.SetLabel("请输入争渡论坛账号和密码。")
            (self.username if not username else self.password).SetFocus()
            return
        remember = self.remember.GetValue()
        operation_id = self._next_operation()
        # Keep focus on the loading status while login controls are disabled.
        # Otherwise Windows briefly sends it to the only enabled Close button.
        self.status.SetFocusFromKbd()
        self._set_busy(True, "正在登录争渡论坛...")

        def worker():
            try:
                page = self.client.login(username, password)
            except Exception as exc:
                wx.CallAfter(self._finish_error, operation_id, exc, automatic)
                return
            credential_warning = None
            try:
                if remember:
                    save_credentials(username, password)
                else:
                    delete_saved_credentials()
            except CredentialStorageError as exc:
                credential_warning = str(exc)
            wx.CallAfter(
                self._finish_login,
                operation_id,
                page,
                remember,
                credential_warning,
            )

        threading.Thread(target=worker, name="zdsr-forum-login", daemon=True).start()

    def _finish_login(
        self,
        operation_id,
        page,
        remember,
        credential_warning=None,
    ):
        if not self._is_current(operation_id):
            return
        self._auto_login_pending = False
        if not remember:
            self.password.SetValue("")
        self.login_panel.Hide()
        self.browser_panel.Show()
        self._history = []
        self._home_page = page
        self._visited_pages = {}
        self._show_page(make_forum_menu(page, "home"), menu_kind="home")
        status = credential_warning or "登录成功。上下方向键选择链接，回车打开。"
        self._set_busy(False, status)
        self.Layout()
        self._focus_page_content()
        if credential_warning:
            wx.MessageBox(
                f"论坛已登录，但自动登录未能启用：{credential_warning}",
                "争渡论坛",
                wx.OK | wx.ICON_WARNING,
                self,
            )

    def _finish_error(self, operation_id, error, automatic=False):
        if not self._is_current(operation_id):
            return
        self._auto_login_pending = False
        self._set_busy(False, str(error))
        if automatic and isinstance(error, ForumLoginError):
            with contextlib.suppress(CredentialStorageError):
                delete_saved_credentials()
            self.remember.SetValue(False)
            self.password.SetValue("")
        wx.MessageBox(str(error), "争渡论坛登录失败", wx.OK | wx.ICON_ERROR, self)
        self.password.SetFocus()

    def _show_page(self, page, menu_kind=None, selection=0):
        self._page = page
        self._menu_kind = menu_kind
        self._reading_full_post = False
        self.page_title.SetLabel(page.title)
        self._shown_post_count = len(page.posts)
        self.menu_button.SetLabel("工具菜单(M)" if page.posts else "主菜单(M)")
        self.post_link_list.Clear()
        self.post_link_list.Hide()
        has_topic_list = any(is_thread_url(link.url) for link in page.links)
        show_page_text = bool(page.text.strip()) and not page.posts and not has_topic_list
        self.page_text.Show(show_page_text)
        self.link_list.Show(True)
        self.link_list.SetName("帖子" if page.posts else "论坛项目")
        self.page_text.SetName("论坛页面正文")
        self.page_text.SetValue(page.text if show_page_text else "")
        self.page_text.SetInsertionPoint(0)
        summary_limit = 256 if self._post_view_mode == "classic" else 120
        forum_settings = config.conf["zdsr_forum"] if config.conf is not None else None
        content_only = forum_settings is not None and forum_settings.get("list_author_and_content_only", False)
        show_floor_labels = _show_floor_labels() and not content_only
        clean_reading = forum_settings is not None and forum_settings["read_posts_without_quotes"]
        show_full_posts = content_only or clean_reading or self._post_view_mode == "full"
        post_labels = [
            f"{_post_label(post, index, show_floor_labels)}："
            f"{text if show_full_posts else text[:summary_limit]}"
            for index, post in enumerate(page.posts)
            for text in ((post.content_only_text if post.content_only_text is not None else post.text)
                         if content_only else _post_reading_text(post),)
        ]
        labels = post_labels + [link.list_label or link.label for link in page.links]
        if page.posts and is_thread_url(page.url):
            labels.append("回复帖子")
        self.link_list.Set(labels)
        self.back_button.Enable(True)
        if self.link_list.GetCount():
            self.link_list.SetSelection(min(max(selection, 0), self.link_list.GetCount() - 1))
            focus_target = self.link_list
        else:
            self.page_text.SetValue(page.text)
            self.page_text.Show(True)
            focus_target = self.page_text
        # Size all three levels after showing the browser panel and before
        # focusing a list item. Otherwise accessibility may report it offscreen.
        self.Layout()
        self._content_panel.Layout()
        self.browser_panel.Layout()
        if focus_target.IsEnabled() and not focus_target.HasFocus():
            focus_target.SetFocus()

    def _focus_page_content(self):
        target = self.link_list if self._page and self.link_list.GetCount() else self.page_text
        if not target.HasFocus():
            target.SetFocus()

    def _show_selected_post(self):
        selected = self.link_list.GetSelection()
        if self._page and 0 <= selected < len(self._page.posts):
            post = self._page.posts[selected]
            self.page_text.SetValue(f"{_post_label(post, selected, _show_floor_labels())}：{_post_reading_text(post)}")
            self.page_text.SetName("帖子正文")
            self.page_text.SetInsertionPoint(0)
            self.post_link_list.Set([link.label for link in post.links])
            if post.links:
                self.post_link_list.SetSelection(0)
            self._reading_full_post = True
            self.link_list.Hide()
            self.page_text.Show(True)
            self.post_link_list.Show(bool(post.links))
            self.browser_panel.Layout()
            self.back_button.Enable(True)
            self.page_text.SetFocus()

    def _return_to_post_list(self):
        self._reading_full_post = False
        self.post_link_list.Hide()
        self.page_text.Hide()
        self.link_list.Show(True)
        self.browser_panel.Layout()
        self.back_button.Enable(bool(self._history))
        self.link_list.SetFocus()

    def _on_post_link_key(self, event):
        if event.GetKeyCode() in (wx.WXK_RETURN, wx.WXK_NUMPAD_ENTER):
            self._on_open_post_link(event)
            return
        event.Skip()

    def _on_open_post_link(self, _event):
        selected_post = self.link_list.GetSelection()
        selected_link = self.post_link_list.GetSelection()
        if not self._page or not 0 <= selected_post < len(self._page.posts) or selected_link == wx.NOT_FOUND:
            return
        link = self._page.posts[selected_post].links[selected_link]
        if link.kind == "audio":
            self._play_post_audio(link.url)
            return
        if ZdsrForumClient._same_origin_url(link.url, self._page.url):
            self._load_page(link.url, add_history=True)
        else:
            wx.LaunchDefaultBrowser(link.url)

    def _on_link_selected(self, _event):
        if not self._loading_from_list:
            self.status.SetLabel("按回车阅读所选内容，退格返回上一层。")

    def _on_link_key_down(self, event):
        if event.GetKeyCode() in (wx.WXK_RETURN, wx.WXK_NUMPAD_ENTER):
            self._on_open_link(event)
            return
        event.Skip()

    def _on_dialog_key(self, event):
        key = event.GetKeyCode()
        modifiers = event.GetModifiers()
        if (self._loading_from_list and self.link_list.HasFocus()
                and key in (wx.WXK_RETURN, wx.WXK_NUMPAD_ENTER)):
            return
        if (self.browser_panel.IsShown() and self._reading_full_post
                and wx.Window.FindFocus() == self.page_text
                and key in (wx.WXK_RETURN, wx.WXK_NUMPAD_ENTER)
                and not event.HasAnyModifiers()):
            self._open_post_content()
            return
        if (self.browser_panel.IsShown() and modifiers == wx.MOD_CONTROL
                and key in (wx.WXK_RETURN, wx.WXK_NUMPAD_ENTER)
                and wx.Window.FindFocus() in (self.link_list, self.page_text)
                and self._page and 0 <= self.link_list.GetSelection() < len(self._page.posts)):
            self._on_reply_to_selected_post(event)
            return
        if self.browser_panel.IsShown() and modifiers == wx.MOD_ALT:
            if key in (ord("Z"), ord("z")):
                if self._loading_all_pages:
                    self._next_operation()
                    self._loading_all_pages = False
                    self._set_busy(False, "已返回论坛首页。")
                self._history.clear()
                self._show_page(make_forum_menu(self._home_page, "home"), menu_kind="home")
                return
            if key in (ord("S"), ord("s")):
                self.search_input.SetFocus()
                return
            if key in (ord("X"), ord("x")):
                if self._reading_full_post:
                    self._return_to_post_list()
                else:
                    self.link_list.SetFocus()
                return
            if key in (ord("M"), ord("m")):
                self._on_menu(event)
                return
            if key in (wx.WXK_UP, wx.WXK_DOWN) and self._page and self._page.posts:
                if self._reading_full_post:
                    self._return_to_post_list()
                current = self.link_list.GetSelection()
                self.link_list.SetSelection(max(0, min(len(self._page.posts) - 1, current + (-1 if key == wx.WXK_UP else 1))))
                self.link_list.SetFocus()
                return
        if key == wx.WXK_BACK and not event.HasAnyModifiers():
            focused = wx.Window.FindFocus()
            if not (focused is not None and hasattr(focused, "IsEditable") and focused.IsEditable()):
                self._on_back(event)
                return
        if key == wx.WXK_ESCAPE and config.conf["zdsr_forum"]["escape_closes"]:
            self._on_close(event)
            return
        if (
            wx.Window.FindFocus() == self.link_list
            and key in (wx.WXK_RETURN, wx.WXK_NUMPAD_ENTER)
            and not event.HasAnyModifiers()
        ):
            self._on_open_link(event)
            return
        if wx.Window.FindFocus() == self.post_link_list and key in (wx.WXK_RETURN, wx.WXK_NUMPAD_ENTER) and not event.HasAnyModifiers():
            self._on_open_post_link(event)
            return
        event.Skip()

    def _open_post_content(self):
        selected = self.link_list.GetSelection()
        if not self._page or not 0 <= selected < len(self._page.posts):
            return
        links = tuple(link for link in self._page.posts[selected].links if link.label != "查看作者资料")
        if not links:
            self.status.SetLabel("本楼没有音乐或链接。")
            return
        audio = next((link for link in links if link.kind == "audio"), None)
        if audio:
            self._play_post_audio(audio.url)
        else:
            wx.LaunchDefaultBrowser(links[0].url)

    def _play_post_audio(self, url):
        operation_id = self._next_operation()
        referer = self._page.url if self._page else FORUM_URL
        self._set_busy(True, "正在获取本楼音乐，请稍候...")

        def worker():
            try:
                path = self.client.download_post_audio(url, referer)
            except Exception as exc:
                wx.CallAfter(self._finish_post_audio_error, operation_id, exc)
            else:
                wx.CallAfter(self._finish_post_audio, operation_id, path)

        threading.Thread(target=worker, name="zdsr-forum-audio", daemon=True).start()

    def _finish_post_audio(self, operation_id, path):
        if not self._is_current(operation_id):
            return
        self._set_busy(False, "即将使用内置播放器播放本楼音乐。")
        from bookworm.media_player import open_media_player
        open_media_player(self, path, "论坛音乐播放器")

    def _finish_post_audio_error(self, operation_id, error):
        if not self._is_current(operation_id):
            return
        self._set_busy(False, str(error))
        wx.MessageBox(str(error), "播放帖子音乐", wx.OK | wx.ICON_ERROR, self)

    def _on_open_link(self, _event):
        if self._loading_from_list:
            return
        selected = self.link_list.GetSelection()
        if self._page is None or selected == wx.NOT_FOUND:
            return
        if selected < len(self._page.posts):
            self._show_selected_post()
            return
        if (is_thread_url(self._page.url)
                and selected == len(self._page.posts) + len(self._page.links)):
            self._on_reply_to_thread(_event)
            return
        link = self._page.links[selected - len(self._page.posts)]
        if link.url == "menu:pagejump":
            self._on_page_jump()
            return
        if link.url.startswith("menu:"):
            kind = link.url.removeprefix("menu:")
            self._history.append((self._page, self._menu_kind, selected))
            if kind == "争渡足迹":
                page = self._trail_page(kind)
            elif kind in ("最近浏览", "我的收藏"):
                page = self._trail_page(kind)
            else:
                page = make_forum_menu(self._home_page, kind, self._home_page)
            self._show_page(page, menu_kind=kind)
            return
        if not link.url:
            wx.MessageBox(f"当前论坛页面没有找到“{link.label}”的入口，请刷新后重试。", "争渡论坛", wx.OK | wx.ICON_INFORMATION, self)
            return
        if re.fullmatch(r"/follow-(create|delete)-uid-\d+-ajax-1\.htm", urlparse(link.url).path):
            self._perform_forum_action("follow_user", link.url)
            return
        if urlparse(link.url).path == "/post-thread.htm":
            self._on_new_thread(_event)
            return
        self._load_page(link.url, add_history=True)

    def _load_page(self, url, add_history, menu_kind=None, focus_post_url=""):
        operation_id = self._next_operation()
        previous = (self._page, self._menu_kind, self.link_list.GetSelection())
        all_pages = (is_thread_url(url) and config.conf is not None
                     and config.conf["zdsr_forum"]["show_all_thread_posts"])
        self._loading_all_pages = all_pages
        if all_pages and not self.link_list.HasFocus():
            self.status.SetFocusFromKbd()
        self._set_busy(True, "正在读取主题全部楼层..." if all_pages else "正在读取争渡论坛页面...",
                       keep_list_focus=True)

        def worker():
            try:
                if all_pages:
                    page = self.client.fetch_all_thread_posts(
                        url,
                        progress=lambda current, total: wx.CallAfter(
                            self._show_all_pages_progress, operation_id, current, total
                        ),
                    )
                else:
                    page = self.client.fetch(url)
            except Exception as exc:
                wx.CallAfter(self._finish_page_error, operation_id, exc)
            else:
                wx.CallAfter(
                    self._finish_page,
                    operation_id,
                    page,
                    previous if add_history else None,
                    menu_kind,
                    focus_post_url,
                )

        threading.Thread(target=worker, name="zdsr-forum-page", daemon=True).start()

    def _show_all_pages_progress(self, operation_id, current, total):
        if self._is_current(operation_id) and self._loading_all_pages:
            self.status.SetLabel(f"正在读取主题全部楼层：第{current}页，共{total}页。")

    def _finish_page(self, operation_id, page, previous, menu_kind=None, focus_post_url=""):
        if not self._is_current(operation_id):
            return
        self._loading_all_pages = False
        if previous is not None:
            self._history.append(previous)
        if menu_kind == "home":
            self._home_page = page
            page = make_forum_menu(page, "home")
        elif menu_kind in FORUM_SECTIONS:
            page = make_forum_menu(page, menu_kind, self._home_page)
        elif urlparse(page.url).path == "/my.htm":
            page = make_personal_menu(page)
            menu_kind = "个人中心"
        elif is_thread_url(page.url):
            page = ForumPage(page.title, page.text, page.url, make_page_navigation(page), page.posts)
            self._visited_pages[page.url] = page
            self._remember_thread(page)
        else:
            page = prioritize_forum_topics(page)
            self._visited_pages[page.url] = page
        selection = next((index for index, post in enumerate(page.posts)
                          if focus_post_url and post.web_url == focus_post_url), 0)
        self._show_page(page, menu_kind=menu_kind, selection=selection)
        self._set_busy(False, "页面已读取。上下方向键选择链接，回车打开。")
        self._focus_page_content()
        if is_thread_url(page.url):
            self._offer_post_audio(page)

    def _offer_post_audio(self, page):
        audio_urls = list(dict.fromkeys(
            link.url for post in page.posts for link in post.links
            if link.kind == "audio"
        ))
        if not audio_urls:
            return
        dialog = wx.MessageDialog(
            self,
            f"帖子内含有{len(audio_urls)}首音乐，是否播放？",
            "播放帖子音乐",
            wx.YES_NO | wx.ICON_QUESTION,
        )
        dialog.SetYesNoLabels("是(&Y)", "否(&N)")
        try:
            if dialog.ShowModal() == wx.ID_YES:
                self._play_post_audio(audio_urls[0])
        finally:
            dialog.Destroy()

    def _finish_page_error(self, operation_id, error):
        if not self._is_current(operation_id):
            return
        self._loading_all_pages = False
        self._set_busy(False, str(error))
        if isinstance(error, ForumLoginError):
            self.browser_panel.Hide()
            self.login_panel.Show()
            self.password.SetValue("")
            self.Layout()
            self.password.SetFocus()
        wx.MessageBox(str(error), "争渡论坛", wx.OK | wx.ICON_ERROR, self)

    def _on_back(self, _event):
        if getattr(self, "_loading_all_pages", False):
            self._next_operation()
            self._loading_all_pages = False
            self._set_busy(False, "已返回当前页面。")
            self._focus_page_content()
            return
        if self._reading_full_post:
            self._return_to_post_list()
            self.status.SetLabel("已返回本主题的楼层列表。")
            return
        if not self._history:
            self.Close()
            return
        page, menu_kind, selection = self._history.pop()
        self._show_page(page, menu_kind=menu_kind, selection=selection)
        self.status.SetLabel("已返回上一页。")

    def navigate_back(self):
        self._on_back(None)

    def _on_refresh(self, _event):
        if self._menu_kind in ("争渡足迹", "最近浏览", "我的收藏"):
            self._show_page(self._trail_page(self._menu_kind), menu_kind=self._menu_kind)
            return
        if self._page is not None:
            self._load_page(self._page.url, add_history=False, menu_kind=self._menu_kind)

    def _on_search(self, _event):
        keyword = self.search_input.GetValue().strip()
        if not keyword:
            self.status.SetLabel("请输入帖子搜索关键词。")
            self.search_input.SetFocus()
            return
        self._search_history = [keyword, *(
            item for item in self._search_history if item != keyword
        )][:10]
        self.search_input.SetItems(self._search_history)
        self.search_input.SetValue(keyword)
        config.conf["zdsr_forum"]["search_history_json"] = json.dumps(
            self._search_history, ensure_ascii=False
        )
        config.save()
        url = urljoin(FORUM_URL, "search") + "?" + urlencode({"keyword": keyword})
        self._load_page(url, add_history=True)

    def _on_page_jump(self):
        label = self._page.links[-1].label
        match = re.search(r"共(\d+)页", label)
        if match is None:
            return
        last_page = int(match.group(1))
        with wx.TextEntryDialog(self, f"请输入页码，范围 1 到 {last_page}：", "页数跳转") as dialog:
            if dialog.ShowModal() != wx.ID_OK:
                return
            value = dialog.GetValue().strip()
        if not value.isdigit() or not 1 <= int(value) <= last_page:
            self.status.SetLabel(f"页码应为 1 到 {last_page}。")
            return
        parsed = urlparse(self._page.url)
        query = [(key, item) for key, item in parse_qsl(parsed.query) if key != "page"]
        query.append(("page", value))
        self._load_page(urlunparse(parsed._replace(query=urlencode(query))), add_history=True)

    def _set_post_view_mode(self, mode):
        self._post_view_mode = mode
        config.conf["zdsr_forum"]["post_view_mode"] = mode
        config.save()
        if self._page is not None:
            self._show_page(self._page, self._menu_kind, self.link_list.GetSelection())

    def _toggle_escape_closes(self):
        setting = config.conf["zdsr_forum"]
        setting["escape_closes"] = not setting["escape_closes"]
        config.save()

    def _toggle_floor_labels(self):
        setting = config.conf["zdsr_forum"]
        setting["show_floor_labels"] = not setting["show_floor_labels"]
        config.save()
        if self._page is not None:
            selected = self.link_list.GetSelection()
            reading = self._reading_full_post
            self._show_page(self._page, self._menu_kind, selected)
            if reading:
                self._show_selected_post()

    def _toggle_read_posts_without_quotes(self):
        setting = config.conf["zdsr_forum"]
        setting["read_posts_without_quotes"] = not setting["read_posts_without_quotes"]
        config.save()
        if self._page is not None:
            selected = self.link_list.GetSelection()
            reading = self._reading_full_post
            self._show_page(self._page, self._menu_kind, selected)
            if reading:
                self._show_selected_post()

    def _toggle_list_author_and_content_only(self):
        setting = config.conf["zdsr_forum"]
        setting["list_author_and_content_only"] = not setting["list_author_and_content_only"]
        config.save()
        if self._page is not None:
            selected = self.link_list.GetSelection()
            reading = self._reading_full_post
            self._show_page(self._page, self._menu_kind, selected)
            if reading:
                self._show_selected_post()

    def _toggle_show_all_thread_posts(self):
        setting = config.conf["zdsr_forum"]
        setting["show_all_thread_posts"] = not setting["show_all_thread_posts"]
        config.save()
        if self._page is not None and is_thread_url(self._page.url):
            selected = self.link_list.GetSelection()
            post_url = self._page.posts[selected].web_url if 0 <= selected < len(self._page.posts) else ""
            url = self._page.url if setting["show_all_thread_posts"] or not post_url else post_url.split("#", 1)[0]
            self._load_page(url, add_history=False, focus_post_url=post_url)

    def _on_menu(self, _event):
        menu = wx.Menu()
        account = menu.Append(wx.ID_ANY, "登录注册或更换账号")
        menu.Bind(wx.EVT_MENU, self._on_change_account, account)
        menu.AppendSeparator()
        new_thread = menu.Append(wx.ID_ANY, "开新帖")
        menu.Bind(wx.EVT_MENU, self._on_new_thread, new_thread)
        check_in = menu.Append(wx.ID_ANY, "每日签到")
        menu.Bind(wx.EVT_MENU, lambda event: self._perform_forum_action("check_in"), check_in)
        if self._page and is_thread_url(self._page.url) and self._page.posts:
            reply_thread = menu.Append(wx.ID_ANY, "回复主题")
            menu.Bind(wx.EVT_MENU, self._on_reply_to_thread, reply_thread)
        search = menu.Append(wx.ID_ANY, "搜索帖子\tAlt+S")
        refresh = menu.Append(wx.ID_ANY, "刷新当前页")
        back = menu.Append(wx.ID_ANY, "返回上一层\tBackspace")
        menu.Bind(wx.EVT_MENU, lambda event: self.search_input.SetFocus(), search)
        menu.Bind(wx.EVT_MENU, self._on_refresh, refresh)
        menu.Bind(wx.EVT_MENU, self._on_back, back)
        menu.AppendSeparator()
        settings = wx.Menu()
        classic = settings.AppendRadioItem(wx.ID_ANY, "楼层列表：较长摘要")
        listing = settings.AppendRadioItem(wx.ID_ANY, "楼层列表：简短摘要")
        full = settings.AppendRadioItem(wx.ID_ANY, "楼层列表：完整正文")
        {"classic": classic, "list": listing, "full": full}[self._post_view_mode].Check(True)
        settings.Bind(wx.EVT_MENU, lambda event: self._set_post_view_mode("classic"), classic)
        settings.Bind(wx.EVT_MENU, lambda event: self._set_post_view_mode("list"), listing)
        settings.Bind(wx.EVT_MENU, lambda event: self._set_post_view_mode("full"), full)
        settings.AppendSeparator()
        floor_labels = settings.AppendCheckItem(wx.ID_ANY, "显示楼层、沙发和地板")
        floor_labels.Check(config.conf["zdsr_forum"]["show_floor_labels"])
        settings.Bind(wx.EVT_MENU, lambda event: self._toggle_floor_labels(), floor_labels)
        clean_reading = settings.AppendCheckItem(wx.ID_ANY, "逐楼阅读：不读引用和来源")
        clean_reading.Check(config.conf["zdsr_forum"]["read_posts_without_quotes"])
        settings.Bind(wx.EVT_MENU, lambda event: self._toggle_read_posts_without_quotes(), clean_reading)
        content_only = settings.AppendCheckItem(wx.ID_ANY, "楼层列表只读作者和正文")
        content_only.Check(config.conf["zdsr_forum"]["list_author_and_content_only"])
        settings.Bind(wx.EVT_MENU, lambda event: self._toggle_list_author_and_content_only(), content_only)
        all_posts = settings.AppendCheckItem(wx.ID_ANY, "自动展开主题全部楼层")
        all_posts.Check(config.conf["zdsr_forum"]["show_all_thread_posts"])
        settings.Bind(wx.EVT_MENU, lambda event: self._toggle_show_all_thread_posts(), all_posts)
        escape = settings.AppendCheckItem(wx.ID_ANY, "按 Esc 关闭论坛")
        escape.Check(config.conf["zdsr_forum"]["escape_closes"])
        settings.Bind(wx.EVT_MENU, lambda event: self._toggle_escape_closes(), escape)
        menu.AppendSubMenu(settings, "更多设置")
        self.menu_button.PopupMenu(menu)
        menu.Destroy()

    def _perform_forum_action(self, method, *args):
        operation_id = self._next_operation()
        self._set_busy(True, "正在提交论坛操作...")
        current_url = self._page.url if self._page else FORUM_URL

        def worker():
            try:
                result = getattr(self.client, method)(*args)
            except Exception as exc:
                wx.CallAfter(self._finish_forum_action_error, operation_id, exc, method)
            else:
                wx.CallAfter(self._finish_forum_action, operation_id, result, current_url, method)

        threading.Thread(target=worker, name="zdsr-forum-action", daemon=True).start()

    def _finish_forum_action(self, operation_id, result, current_url, method):
        if not self._is_current(operation_id):
            return
        if method == "check_in" and result == "签到成功。":
            play_cue("forum_checkin_success")
        self._set_busy(False, result)
        if method == "check_in":
            wx.MessageBox(result, "争渡论坛", wx.OK | wx.ICON_INFORMATION, self)
        self._load_page(current_url, add_history=False, menu_kind=self._menu_kind)

    def _finish_forum_action_error(self, operation_id, error, method):
        if not self._is_current(operation_id):
            return
        play_cue("forum_reply_failure" if method == "check_in" else "forum_post_failure")
        self._set_busy(False, str(error))
        wx.MessageBox(str(error), "争渡论坛", wx.OK | wx.ICON_ERROR, self)

    def _on_new_thread(self, _event):
        boards = [
            _find_named_link(label, self._home_page)
            for label in FORUM_SECTIONS["板块大厅"]
        ]
        boards = [link for link in boards if re.fullmatch(
            r"/forum/\d+", urlparse(link.url).path
        )]
        if not boards:
            self.status.SetLabel("尚未读取到可选板块，请刷新论坛首页。")
            return
        with wx.Dialog(self, title="选择发帖板块", size=wx.Size(420, 220),
                       style=wx.DEFAULT_DIALOG_STYLE | wx.RESIZE_BORDER) as dialog:
            layout = wx.BoxSizer(wx.VERTICAL)
            layout.Add(wx.StaticText(dialog, label="选择发布板块："), 0, wx.ALL, 10)
            board_choice = wx.Choice(dialog, choices=[link.label for link in boards])
            board_choice.SetName("发布板块")
            current_path = urlparse(self._page.url).path if self._page else ""
            board_choice.SetSelection(next((
                index for index, link in enumerate(boards)
                if urlparse(link.url).path == current_path
            ), 0))
            layout.Add(board_choice, 0, wx.EXPAND | wx.LEFT | wx.RIGHT, 10)
            buttons = dialog.CreateSeparatedButtonSizer(wx.OK | wx.CANCEL)
            layout.Add(buttons, 0, wx.EXPAND | wx.ALL, 10)
            dialog.SetSizer(layout)
            dialog.FindWindow(wx.ID_OK).SetLabel("下一步")
            board_choice.SetFocus()
            if dialog.ShowModal() != wx.ID_OK:
                return
            board = boards[board_choice.GetSelection()]
        operation_id = self._next_operation()
        self._set_busy(True, "正在读取板块分类...")

        def read_categories():
            try:
                categories = self.client.thread_categories(board.url)
            except Exception as exc:
                wx.CallAfter(self._finish_new_thread_error, operation_id, exc)
            else:
                wx.CallAfter(self._compose_thread, operation_id, board, categories)

        threading.Thread(target=read_categories, name="zdsr-forum-thread-form", daemon=True).start()

    def _compose_thread(self, operation_id, board, categories):
        if not self._is_current(operation_id):
            return
        self._set_busy(False, "请填写新帖标题和内容。")
        with wx.Dialog(self, title=f"开新帖 - {board.label}", size=wx.Size(700, 540),
                       style=wx.DEFAULT_DIALOG_STYLE | wx.RESIZE_BORDER) as dialog:
            layout = wx.BoxSizer(wx.VERTICAL)
            layout.Add(wx.StaticText(dialog, label=f"发布到：{board.label}"), 0, wx.ALL, 10)
            layout.Add(wx.StaticText(dialog, label="标题："), 0, wx.LEFT | wx.RIGHT, 10)
            subject_input = wx.TextCtrl(dialog)
            subject_input.SetName("新帖标题")
            layout.Add(subject_input, 0, wx.EXPAND | wx.ALL, 10)
            category_choice = None
            if categories:
                layout.Add(wx.StaticText(dialog, label="分类："), 0, wx.LEFT | wx.RIGHT, 10)
                category_choice = wx.Choice(dialog, choices=[label for _, label in categories])
                category_choice.SetName("帖子分类")
                category_choice.SetSelection(next((
                    index for index, (value, _) in enumerate(categories) if value != "0"
                ), 0))
                layout.Add(category_choice, 0, wx.EXPAND | wx.ALL, 10)
            layout.Add(wx.StaticText(dialog, label="内容："), 0, wx.LEFT | wx.RIGHT, 10)
            message_input = wx.TextCtrl(dialog, style=wx.TE_MULTILINE)
            message_input.SetName("新帖内容")
            layout.Add(message_input, 1, wx.EXPAND | wx.ALL, 10)
            add_link = wx.Button(dialog, label="插入下载链接或音乐直连")
            layout.Add(add_link, 0, wx.ALL, 10)

            def insert_link(_event):
                with wx.TextEntryDialog(dialog, "输入 http 或 https 下载链接、音乐直连地址：", "插入链接") as prompt:
                    if prompt.ShowModal() != wx.ID_OK:
                        return
                    url = prompt.GetValue().strip()
                if urlparse(url).scheme not in ("http", "https") or not urlparse(url).netloc:
                    wx.MessageBox("请输入有效的 http 或 https 网址。", "插入链接", wx.OK | wx.ICON_ERROR, dialog)
                    return
                message_input.AppendText(("\n" if message_input.GetValue() else "") + url + "\n")
                message_input.SetFocus()

            add_link.Bind(wx.EVT_BUTTON, insert_link)
            buttons = dialog.CreateSeparatedButtonSizer(wx.OK | wx.CANCEL)
            layout.Add(buttons, 0, wx.EXPAND | wx.ALL, 10)
            dialog.SetSizer(layout)
            dialog.FindWindow(wx.ID_OK).SetLabel("发布帖子")
            subject_input.SetFocus()
            if dialog.ShowModal() != wx.ID_OK:
                return
            subject = subject_input.GetValue().strip()
            message = message_input.GetValue().strip()
            category = categories[category_choice.GetSelection()][0] if category_choice else "0"
        if not subject or not message:
            self.status.SetLabel("标题和内容都不能为空。")
            return
        previous = (self._page, self._menu_kind, self.link_list.GetSelection())
        operation_id = self._next_operation()
        self._set_busy(True, "正在发布帖子...")

        def worker():
            try:
                page = self.client.create_thread(board.url, subject, message, category)
            except Exception as exc:
                wx.CallAfter(self._finish_new_thread_error, operation_id, exc)
            else:
                wx.CallAfter(self._finish_new_thread, operation_id, page, previous)

        threading.Thread(target=worker, name="zdsr-forum-new-thread", daemon=True).start()

    def _finish_new_thread(self, operation_id, page, previous):
        if not self._is_current(operation_id):
            return
        play_cue("forum_post_success")
        self._finish_page(operation_id, page, previous, None)

    def _finish_new_thread_error(self, operation_id, error):
        if not self._is_current(operation_id):
            return
        play_cue("forum_post_failure")
        self._set_busy(False, str(error))
        wx.MessageBox(str(error), "争渡论坛", wx.OK | wx.ICON_ERROR, self)

    def _on_list_context_menu(self, _event):
        if self._loading_from_list:
            return
        selected = self.link_list.GetSelection()
        if selected == wx.NOT_FOUND or self._page is None:
            return
        menu = wx.Menu()
        if selected < len(self._page.posts):
            post = self._page.posts[selected]
            body = post.text
            url = post.web_url or self._page.url
            browser = menu.Append(wx.ID_ANY, "用默认浏览器打开网页")
            menu.Bind(wx.EVT_MENU, self._open_selected_post_in_browser, browser)
            copy_items = (("复制内容", body), ("复制网址", url))
        elif selected < len(self._page.posts) + len(self._page.links):
            link = self._page.links[selected - len(self._page.posts)]
            title, body, url = link.label, link.label, link.url
            open_item = menu.Append(wx.ID_ANY, "打开所选内容\tEnter")
            menu.Bind(wx.EVT_MENU, self._on_open_link, open_item)
            copy_items = (("复制标题", title), ("复制内容", body), ("复制网址", url))
        else:
            title, body, url = "回复帖子", "", self._page.url
            open_item = menu.Append(wx.ID_ANY, "打开所选内容\tEnter")
            menu.Bind(wx.EVT_MENU, self._on_open_link, open_item)
            copy_items = (("复制标题", title), ("复制内容", body), ("复制网址", url))
        menu.AppendSeparator()
        for label, value in copy_items:
            item = menu.Append(wx.ID_ANY, label)
            menu.Bind(wx.EVT_MENU, lambda event, text=value: self._copy_text(text), item)
        if selected < len(self._page.posts) and self._page.posts[selected].reply_url:
            reply = menu.Append(wx.ID_ANY, "指定回复\tCtrl+Enter")
            menu.Bind(wx.EVT_MENU, self._on_reply_to_selected_post, reply)
        if selected < len(self._page.posts) and self._page.posts[selected].edit_url:
            edit = menu.Append(wx.ID_ANY, "编辑本楼")
            menu.Bind(wx.EVT_MENU, self._on_edit_post, edit)
        if is_thread_url(self._page.url):
            menu.AppendSeparator()
            reply_thread = menu.Append(wx.ID_ANY, "回复主题")
            menu.Bind(wx.EVT_MENU, self._on_reply_to_thread, reply_thread)
            is_favorite = any(link.url == self._page.url for link in self._favorites)
            favorite = menu.Append(wx.ID_ANY, "取消收藏当前帖子" if is_favorite else "收藏当前帖子")
            menu.Bind(wx.EVT_MENU, lambda event: self._toggle_favorite(), favorite)
        self.link_list.PopupMenu(menu)
        menu.Destroy()

    def _open_selected_post_in_browser(self, _event=None):
        selected = self.link_list.GetSelection()
        if self._page and 0 <= selected < len(self._page.posts):
            post = self._page.posts[selected]
            wx.LaunchDefaultBrowser(post.web_url or self._page.url)

    def _on_reply_to_selected_post(self, _event):
        selected = self.link_list.GetSelection()
        if not self._page or not 0 <= selected < len(self._page.posts):
            return
        post = self._page.posts[selected]
        if not post.reply_url:
            self.status.SetLabel("此楼没有可用的指定回复入口。")
            return
        match = re.match(r"(\d+楼)\s*(.*)", post.heading)
        floor = match.group(1) if match else f"{selected + 1}楼"
        author = match.group(2).strip() if match else post.heading
        prompt = f"回复 {author} 的 {floor}输入(Z)"
        self._compose_reply(post.reply_url, prompt, "指定回复")

    def _on_edit_post(self, _event):
        selected = self.link_list.GetSelection()
        if not self._page or not 0 <= selected < len(self._page.posts):
            return
        edit_url = self._page.posts[selected].edit_url
        if not edit_url:
            return
        operation_id = self._next_operation()
        self._set_busy(True, "正在读取编辑表单...")

        def worker():
            try:
                subject, message = self.client.get_edit_content(edit_url)
            except Exception as exc:
                wx.CallAfter(self._finish_new_thread_error, operation_id, exc)
            else:
                wx.CallAfter(self._show_edit_form, operation_id, edit_url, subject, message)

        threading.Thread(target=worker, name="zdsr-forum-edit-form", daemon=True).start()

    def _show_edit_form(self, operation_id, edit_url, subject, message):
        if not self._is_current(operation_id):
            return
        self._set_busy(False, "请检查并修改帖子内容。")
        with wx.Dialog(self, title="编辑帖子", size=wx.Size(700, 540),
                       style=wx.DEFAULT_DIALOG_STYLE | wx.RESIZE_BORDER) as dialog:
            layout = wx.BoxSizer(wx.VERTICAL)
            subject_input = None
            if subject is not None:
                layout.Add(wx.StaticText(dialog, label="标题："), 0, wx.ALL, 10)
                subject_input = wx.TextCtrl(dialog, value=subject)
                subject_input.SetName("编辑帖子标题")
                layout.Add(subject_input, 0, wx.EXPAND | wx.LEFT | wx.RIGHT, 10)
            layout.Add(wx.StaticText(dialog, label="内容："), 0, wx.ALL, 10)
            message_input = wx.TextCtrl(dialog, value=message, style=wx.TE_MULTILINE)
            message_input.SetName("编辑帖子内容")
            layout.Add(message_input, 1, wx.EXPAND | wx.LEFT | wx.RIGHT, 10)
            layout.Add(dialog.CreateSeparatedButtonSizer(wx.OK | wx.CANCEL), 0, wx.EXPAND | wx.ALL, 10)
            dialog.SetSizer(layout)
            dialog.FindWindow(wx.ID_OK).SetLabel("保存修改")
            (subject_input or message_input).SetFocus()
            if dialog.ShowModal() != wx.ID_OK:
                return
            new_subject = subject_input.GetValue().strip() if subject_input else None
            new_message = message_input.GetValue().strip()
        if not new_message or (subject_input and not new_subject):
            self.status.SetLabel("标题和内容都不能为空。")
            return
        previous = (self._page, self._menu_kind, self.link_list.GetSelection())
        operation_id = self._next_operation()
        self._set_busy(True, "正在保存修改...")
        show_all = config.conf["zdsr_forum"]["show_all_thread_posts"]

        def worker():
            try:
                page = self.client.edit_post(edit_url, new_subject, new_message)
            except Exception as exc:
                wx.CallAfter(self._finish_new_thread_error, operation_id, exc)
            else:
                if show_all and is_thread_url(page.url):
                    # An edit is already saved; a later read failure must not
                    # report that saving failed or invite a duplicate submit.
                    with contextlib.suppress(Exception):
                        page = self.client.fetch_all_thread_posts(page.url)
                wx.CallAfter(self._finish_new_thread, operation_id, page, previous)

        threading.Thread(target=worker, name="zdsr-forum-edit", daemon=True).start()

    def _on_reply_to_thread(self, _event):
        if not self._page or not is_thread_url(self._page.url) or not self._page.posts:
            return
        first_reply = self._page.posts[0].reply_url
        parsed = urlparse(first_reply)
        query = parse_qs(parsed.query)
        if not all(query.get(key) for key in ("fid", "tid")):
            self.status.SetLabel("当前主题没有可用的回复入口。")
            return
        reply_url = urlunparse(parsed._replace(query=urlencode({
            "fid": query["fid"][0], "tid": query["tid"][0], "pid": "0",
        })))
        self._compose_reply(reply_url, "回复本主题输入(Z)", "回复主题")

    def _compose_reply(self, reply_url, prompt, title):
        with wx.Dialog(self, title=title, size=wx.Size(650, 420),
                       style=wx.DEFAULT_DIALOG_STYLE | wx.RESIZE_BORDER) as dialog:
            layout = wx.BoxSizer(wx.VERTICAL)
            layout.Add(wx.StaticText(dialog, label=prompt), 0, wx.ALL, 10)
            editor = wx.TextCtrl(dialog, style=wx.TE_MULTILINE)
            editor.SetName(prompt)
            layout.Add(editor, 1, wx.EXPAND | wx.LEFT | wx.RIGHT, 10)
            buttons = dialog.CreateSeparatedButtonSizer(wx.OK | wx.CANCEL)
            layout.Add(buttons, 0, wx.EXPAND | wx.ALL, 10)
            dialog.SetSizer(layout)
            dialog.FindWindow(wx.ID_OK).SetLabel("发送回复")
            editor.SetFocus()
            if dialog.ShowModal() != wx.ID_OK:
                return
            message = editor.GetValue().strip()
        if not message:
            self.status.SetLabel("回复内容不能为空。")
            return
        operation_id = self._next_operation()
        self._set_busy(True, "正在发送回复...")
        show_all = config.conf["zdsr_forum"]["show_all_thread_posts"]

        def worker():
            try:
                page = self.client.reply_to_post(reply_url, message)
            except Exception as exc:
                wx.CallAfter(self._finish_reply, operation_id, None, exc)
            else:
                all_pages_failed = False
                if show_all:
                    try:
                        page = self.client.fetch_all_thread_posts(page.url)
                    except Exception:
                        all_pages_failed = True
                wx.CallAfter(self._finish_reply, operation_id, page, None, all_pages_failed)

        threading.Thread(target=worker, name="zdsr-forum-reply", daemon=True).start()

    def _finish_reply(self, operation_id, page, error, all_pages_failed=False):
        if not self._is_current(operation_id):
            return
        self._set_busy(False, "回复已提交。" if error is None else str(error))
        if error is None:
            play_cue("forum_reply_success")
            self._finish_page(operation_id, page, None)
            if page.posts:
                self.link_list.SetSelection(len(page.posts) - 1)
                self.link_list.SetFocus()
            if all_pages_failed:
                self.status.SetLabel("回复已提交，全部楼层暂未载入；可刷新主题重试。")
        else:
            play_cue("forum_reply_failure")
            wx.MessageBox(str(error), "指定回复", wx.OK | wx.ICON_ERROR, self)

    @staticmethod
    def _read_saved_links(setting_name):
        try:
            data = json.loads(config.conf["zdsr_forum"][setting_name])
            return [ForumLink(str(item["label"]), str(item["url"])) for item in data
                if isinstance(item, dict) and ZdsrForumClient._same_origin_url(item.get("url", ""), FORUM_URL)]
        except (ValueError, TypeError, KeyError):
            return []

    @staticmethod
    def _read_search_history():
        try:
            data = json.loads(config.conf["zdsr_forum"]["search_history_json"])
            return [str(item) for item in data if isinstance(item, str) and item.strip()][:10]
        except (ValueError, TypeError, KeyError):
            return []

    def _trail_page(self, kind):
        if kind == "争渡足迹":
            links = (ForumLink("最近浏览", "menu:最近浏览"), ForumLink("我的收藏", "menu:我的收藏"))
        else:
            links = tuple(self._recent_pages if kind == "最近浏览" else self._favorites)
        return ForumPage(kind, "上下选择，回车进入。", self._home_page.url, links)

    def _save_links(self, setting_name, links):
        config.conf["zdsr_forum"][setting_name] = json.dumps(
            [{"label": item.label, "url": item.url} for item in links], ensure_ascii=False
        )
        config.save()

    def _remember_thread(self, page):
        self._recent_pages = [ForumLink(page.title, page.url), *(
            link for link in self._recent_pages if link.url != page.url
        )][:50]
        self._save_links("recent_pages_json", self._recent_pages)

    def _toggle_favorite(self):
        page = self._page
        if any(link.url == page.url for link in self._favorites):
            self._favorites = [link for link in self._favorites if link.url != page.url]
            self.status.SetLabel("已取消收藏。")
        else:
            self._favorites.insert(0, ForumLink(page.title, page.url))
            self.status.SetLabel("已收藏当前帖子。")
        self._save_links("favorites_json", self._favorites)

    @staticmethod
    def _copy_text(value):
        if wx.TheClipboard.Open():
            try:
                wx.TheClipboard.SetData(wx.TextDataObject(value))
            finally:
                wx.TheClipboard.Close()

    def _on_change_account(self, event):
        answer = wx.MessageBox(
            "更换账号将退出当前论坛账号并删除保存的密码，是否继续？",
            "争渡论坛",
            wx.YES_NO | wx.ICON_QUESTION,
            self,
        )
        if answer == wx.YES:
            self._on_logout(event)

    def _on_logout(self, _event):
        self._next_operation()
        self.client.close()
        self.client = ZdsrForumClient()
        try:
            delete_saved_credentials()
        except CredentialStorageError as exc:
            self.status.SetLabel(str(exc))
        self.browser_panel.Hide()
        self.login_panel.Show()
        self.password.SetValue("")
        self.remember.SetValue(False)
        self._history = []
        self._page = None
        self._home_page = None
        self._menu_kind = None
        self.status.SetLabel("已退出登录，保存的密码已删除。")
        self.Layout()
        self.username.SetFocus()

    def _on_close(self, event):
        from bookworm.background_window import forget, hide_to_tray

        if isinstance(event, wx.CloseEvent) and event.CanVeto() and hide_to_tray(self, event):
            return
        self._closed = True
        self._next_operation()
        self.client.close()
        forget(self)
        if self.IsModal():
            self.EndModal(wx.ID_CLOSE)
        else:
            self.Destroy()


def open_forum(view):
    """Show the in-app, authenticated forum reader."""
    from bookworm.background_window import is_alive

    dialog = getattr(view, "_forum_window", None)
    if not is_alive(dialog):
        dialog = view._forum_window = ZdsrForumDialog(view)
    dialog.Show()
    dialog.Raise()
    if getattr(dialog, "_auto_login_pending", False) is True:
        dialog.status.SetFocusFromKbd()
    return True
