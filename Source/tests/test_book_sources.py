import json
import base64
from threading import Event
from unittest.mock import Mock, call

import pytest
import requests
import wx

from bookworm.book_sources.engine import (
    BookSourceEngine,
    BookSourceError,
    BookDownloadCancelled,
    Chapter,
    get_explore_categories,
    has_readable_chapters,
    filter_readable_results,
    RequestSpec,
    SearchResult,
    _expand_template,
    _extract_text,
    _extract_values,
    search_multiple_sources,
)
from bookworm.book_sources.gui import BookSearchDialog, BookChapterDialog, BookChapterTextDialog, ChapterContentCache, FavoriteBooksDialog, open_favorite_books
from bookworm.book_sources.favorites import FavoriteBookStore, OnlineReadingPositionStore
from bookworm.speechdriver.enumerations import SynthState
from bookworm.book_sources.storage import (
    BookSourceStore,
    BookSourceValidationError,
    is_static_source_supported,
)
from bookworm.book_sources.qimao_content import fetch_qimao_content
from bookworm.book_sources.qimao_source import QIMAO_SOURCE
from bookworm.service.handler import BUILTIN_SERVICES
from bookworm.document import create_document
from bookworm.document.uri import DocumentUri


class FakeResponse:
    def __init__(self, text, *, encoding="utf-8"):
        self.content = text.encode(encoding)
        self.encoding = encoding
        self.apparent_encoding = encoding

    def raise_for_status(self):
        return None


class FakeSession:
    def __init__(self, responses):
        self.responses = responses
        self.requests = []

    def request(self, method, url, **kwargs):
        self.requests.append((method, url, kwargs))
        return self.responses[(method, url)]


class FlakySession:
    def __init__(self, failures, response):
        self.failures = failures
        self.response = response
        self.requests = 0

    def request(self, method, url, **kwargs):
        self.requests += 1
        if self.requests <= self.failures:
            raise requests.ReadTimeout("temporary timeout")
        return self.response


def test_qimao_dynamic_chapter_content_and_identity():
    from cryptography.hazmat.primitives import padding
    from cryptography.hazmat.primitives.ciphers import Cipher, algorithms, modes

    chapter_url = "https://www.qimao.com/shuku/119155-17959505477400/"
    expected = "凌霄大殿内，周围布置了重重禁制。"
    padder = padding.PKCS7(128).padder()
    padded = padder.update(expected.encode("utf-8")) + padder.finalize()
    iv = b"0123456789abcdef"
    encryptor = Cipher(algorithms.AES(b"242ccb8230d709e1"), modes.CBC(iv)).encryptor()
    encoded = base64.b64encode(iv + encryptor.update(padded) + encryptor.finalize()).decode()
    response = Mock()
    response.json.return_value = {"data": {"id": "17959505477400", "content": encoded}}
    session = Mock()
    session.get.return_value = response
    assert fetch_qimao_content(session, chapter_url, (4, 8)) == expected
    assert session.get.call_args.kwargs["params"]["id"] == "119155"
    response.json.return_value["data"]["id"] = "another-chapter"
    with pytest.raises(ValueError, match="所选章节"):
        fetch_qimao_content(session, chapter_url, (4, 8))


def test_qimao_reader_uses_content_api_when_page_has_only_canvas(monkeypatch):
    chapter = Chapter("第七千三百九十九章 两件事", "https://www.qimao.com/shuku/119155-17959505477400/")
    page = FakeResponse('<div class="reader-box"><div class="qm-canvas-txt"></div></div>'
                        '<div class="reader-box"><div class="article">别的小说</div></div>')
    session = FakeSession({("GET", chapter.url): page})
    engine = BookSourceEngine(QIMAO_SOURCE, session=session)
    monkeypatch.setattr("bookworm.book_sources.qimao_content.fetch_qimao_content",
                        lambda *_: "凌霄大殿内，周围布置了重重禁制。")
    assert engine.get_chapter_content(chapter) == "凌霄大殿内，周围布置了重重禁制。"


@pytest.mark.parametrize(
    ("raw_content", "expected"),
    [
        ("最新网址：www.mayiwsk.info少年体外，一层有灵性的天光劲流转。",
         "少年体外，一层有灵性的天光劲流转。"),
        ("秦铭也不得不出手，再次展现少年祖师级的风采。最新网址：www.mayiwsk.info",
         "秦铭也不得不出手，再次展现少年祖师级的风采。"),
        ("最新网址：https://www.mayiwsk.info\n少年体外。\n秦铭出手。\n最新网址：www.mayiwsk.info",
         "少年体外。\n秦铭出手。"),
        ("少年体外。\n最新网址：www.mayiwsk.info\n秦铭出手。",
         "少年体外。\n最新网址：www.mayiwsk.info\n秦铭出手。"),
        ("少年体外。最新网址：书中提到的网址。", "少年体外。最新网址：书中提到的网址。"),
    ],
)
def test_chapter_content_filters_only_edge_site_urls(html_source, raw_content, expected):
    chapter = Chapter("第一章", "https://example.test/book/1")
    page = FakeResponse(f'<div id="content">{raw_content}</div>')
    session = FakeSession({("GET", chapter.url): page})
    assert BookSourceEngine(html_source, session=session).get_chapter_content(chapter) == expected


def test_search_result_enter_opens_chapters_and_context_menu_keeps_download(monkeypatch):
    result = SearchResult(name="测试书", book_url="https://example.test/book", source={})
    opened = []

    class ChapterDialog:
        def __init__(self, parent, selected):
            opened.append(selected)

        def Show(self):
            pass

        def Raise(self):
            pass

    monkeypatch.setattr("bookworm.book_sources.gui.BookChapterDialog", ChapterDialog)
    listing = Mock()
    listing.GetFirstSelected.return_value = 0
    search = type("Search", (), {"results_list": listing, "results": [result]})()
    BookSearchDialog._on_browse_book(search, Mock())
    assert opened == [result]
    listing.SetFocus.assert_not_called()

    menu = Mock()
    download_item = Mock()
    split_item = Mock()
    menu.Append.return_value = download_item
    menu.AppendCheckItem.return_value = split_item
    monkeypatch.setattr("bookworm.book_sources.gui.wx.Menu", lambda: menu)
    search._on_download = Mock()
    search._on_add_favorite = Mock()
    search._split_chapters = False
    search._on_toggle_split_chapters = lambda event: BookSearchDialog._on_toggle_split_chapters(search, event)
    BookSearchDialog._on_result_context_menu(search, Mock())
    split_item.Check.assert_called_once_with(False)
    menu.Bind.assert_has_calls([
        call(wx.EVT_MENU, search._on_add_favorite, download_item),
        call(wx.EVT_MENU, search._on_toggle_split_chapters, split_item),
        call(wx.EVT_MENU, search._on_download, download_item),
    ])
    checked = Mock()
    checked.IsChecked.return_value = True
    search._on_toggle_split_chapters(checked)
    assert search._split_chapters is True
    BookSearchDialog._on_result_context_menu(search, Mock())
    split_item.Check.assert_called_with(True)


def test_book_favorites_persist_source_rules_without_count_limit(tmp_path):
    path = tmp_path / "favorites.sqlite3"
    store = FavoriteBookStore(path)
    source = {"bookSourceName": "原书源", "bookSourceUrl": "https://books.example", "ruleToc": {"chapterList": ".chapter"}}
    for index in range(120):
        result = SearchResult(name=f"书{index}", book_url=f"https://books.example/{index}",
                              author="作者", source_name="原书源", source=source)
        assert store.add(result)
    source["ruleToc"]["chapterList"] = ".changed"
    reopened = FavoriteBookStore(path).list()
    assert len(reopened) == 120
    assert reopened[0].result.name == "书119"
    assert reopened[0].result.source["ruleToc"]["chapterList"] == ".chapter"
    assert not store.add(SearchResult(name="书119新版", book_url="https://books.example/119",
                                      source_name="原书源", source=source))
    assert len(store.list()) == 120
    assert store.list()[0].result.name == "书119新版"
    store.remove(reopened[0].id)
    assert len(store.list()) == 119


def test_online_reading_position_survives_reopen_without_favorite(tmp_path):
    path = tmp_path / "favorites.sqlite3"
    source = {"bookSourceName": "原书源", "bookSourceUrl": "https://books.example"}
    book = SearchResult(name="九星霸体诀", book_url="https://books.example/book",
                        source_name="原书源", source=source)
    other_book = SearchResult(name="另一部书", book_url="https://books.example/other",
                              source_name="原书源", source=source)
    chapter = Chapter("第七千四百零三章 流星火雨", "https://books.example/7403")
    store = OnlineReadingPositionStore(path)
    assert store.get(book) is None
    store.save(book, chapter)
    position = OnlineReadingPositionStore(path).get(book)
    assert (position.chapter_url, position.chapter_name) == (chapter.url, chapter.name)
    assert store.get(other_book) is None
    assert FavoriteBookStore(path).list() == []


def test_online_reading_batch_preserves_order_source_and_freshness(monkeypatch, tmp_path):
    store = OnlineReadingPositionStore(tmp_path / "favorites.sqlite3")
    books = [SearchResult(name=str(index), book_url="https://books.example/book",
                          source={"bookSourceName": str(index)}) for index in range(120)]
    missing = SearchResult(name="未读", book_url="https://books.example/unread")
    empty = SearchResult(name="无地址", book_url="")
    for index, book in enumerate(books):
        store.save(book, Chapter(str(index), f"https://books.example/{index}"))
    connect = Mock(wraps=store._connect)
    monkeypatch.setattr(store, "_connect", connect)
    results = [missing, *reversed(books), empty, books[0]]
    positions = store.get_many(results)
    assert connect.call_count == 1
    assert positions[0] is None and positions[-2] is None
    assert [item.chapter_name for item in positions[1:-2]] == list(map(str, reversed(range(120))))
    assert positions[-1].chapter_name == "0"
    store.save(books[0], Chapter("新章节", "https://books.example/new"))
    assert store.get_many([books[0]])[0].chapter_name == "新章节"
    connect.reset_mock()
    assert store.get_many([]) == []
    assert store.get_many([empty]) == [None]
    connect.assert_not_called()


def test_online_reading_batch_failure_keeps_book_labels(monkeypatch):
    from bookworm.book_sources import gui
    books = [SearchResult(name="测试书", book_url="https://books.example/book")]
    store = Mock()
    store.get_many.side_effect = OSError("unavailable")
    monkeypatch.setattr(gui, "reading_positions", store)
    labels = gui._last_read_chapters(books)
    assert labels == [""]
    assert gui._favorite_label(books[0], labels[0]).startswith("测试书，")
    store.get_many.assert_called_once_with(books)


def test_online_chapter_directory_resumes_saved_chapter(monkeypatch, tmp_path):
    from types import SimpleNamespace
    from bookworm.book_sources import gui

    store = OnlineReadingPositionStore(tmp_path / "favorites.sqlite3")
    monkeypatch.setattr(gui, "reading_positions", store)
    book = SearchResult(name="测试书", book_url="https://books.example/book",
                        source={"bookSourceUrl": "https://books.example"})
    chapters = [Chapter("第一章", "https://books.example/1"),
                Chapter("第三章", "https://books.example/3")]
    store.save(book, chapters[1])
    listing = Mock()
    browser = SimpleNamespace(_closed=False, _request_id=1, _loading=True,
                              result=book, chapter_list=listing, status=Mock(),
                              _schedule_prefetch=Mock(), _open_selected_chapter=Mock(),
                              _last_read_index=-1)
    BookChapterDialog._finish_chapters(browser, 1, chapters)
    listing.Set.assert_called_once_with(["第一章", "(上次读到)第三章"])
    listing.SetSelection.assert_called_once_with(1)
    listing.SetFocus.assert_called_once_with()
    browser._open_selected_chapter.assert_not_called()


def test_deleted_local_book_reports_missing_source_without_unloading(tmp_path):
    from types import SimpleNamespace
    from bookworm.gui.book_viewer import BookViewerWindow

    source = tmp_path / "missing.txt"
    view = SimpleNamespace(notify_user=Mock(), unloadCurrentEbook=Mock())
    BookViewerWindow.open_uri(view, DocumentUri(format="txt", path=str(source), openner_args={}))
    assert view.notify_user.call_args.args[0] == "文件已删除"
    assert str(source) in view.notify_user.call_args.args[1]
    view.unloadCurrentEbook.assert_not_called()


def test_local_book_and_chapter_folder_return_to_saved_list(monkeypatch):
    from types import SimpleNamespace
    from bookworm.gui import book_viewer
    from bookworm.gui.book_viewer import BookViewerWindow

    content = Mock()
    toc = Mock()
    section = object()
    view = SimpleNamespace(contentTextCtrl=content, tocTreeCtrl=toc,
                           reader=SimpleNamespace(active_section=section,
                                                  document=SimpleNamespace(toc_tree=SimpleNamespace(children=[section]))),
                           tocTreeSetSelection=Mock(),
                           show_chapter_folder_list=Mock(), open_uri=Mock())
    BookViewerWindow.default_book_loaded_callback(view)
    view.tocTreeSetSelection.assert_called_once_with(section)
    toc.SetFocus.assert_called_once_with()
    content.SetFocus.assert_not_called()
    view.reader.document.toc_tree.children = []
    BookViewerWindow.default_book_loaded_callback(view)
    content.SetFocus.assert_called_once_with()
    view.reader.document.toc_tree.children = [section]
    BookViewerWindow.open_chapter_folder(view, "C:\\book")
    assert view.open_uri.call_args.kwargs["callback"] is view.show_chapter_folder_list

    service = SimpleNamespace(is_reading=False)
    monkeypatch.setattr(book_viewer.wx, "GetApp", lambda: SimpleNamespace(
        service_handler=SimpleNamespace(get_service=lambda _name: service)))
    view.is_chapter_folder_document = lambda: True
    view.tocTreeSetSelection.reset_mock()
    toc.SetFocus.reset_mock()
    view.set_status = Mock()
    BookViewerWindow.show_chapter_folder_list(view)
    view.tocTreeSetSelection.assert_called_once_with(section)
    toc.SetFocus.assert_called_once_with()


def test_online_chapter_enter_starts_at_beginning(monkeypatch, tmp_path):
    from types import SimpleNamespace
    from bookworm.book_sources import gui

    store = OnlineReadingPositionStore(tmp_path / "favorites.sqlite3")
    monkeypatch.setattr(gui, "reading_positions", store)
    book = SearchResult(name="测试书", book_url="https://books.example/book",
                        source={"bookSourceUrl": "https://books.example"})
    chapter = Chapter("第三章", "https://books.example/3")
    text = Mock()
    reader = SimpleNamespace(_closed=False, text=text, result=book, chapter=chapter,
                             GetParent=lambda: None, status=Mock())
    BookChapterTextDialog._finish_content(reader, "正文内容")
    text.SetInsertionPoint.assert_called_once_with(0)
    assert store.get(book).chapter_name == "第三章"


def test_local_chapter_enter_resets_old_within_chapter_offset():
    from types import SimpleNamespace
    from bookworm.gui.book_viewer import BookViewerWindow

    section = object()
    reader = Mock()
    reader.document.is_single_page_document.return_value = False
    toc = Mock()
    toc.GetItemData.return_value = section
    view = SimpleNamespace(reader=reader, tocTreeCtrl=toc, contentTextCtrl=Mock(),
                           is_chapter_folder_document=lambda: False,
                           set_insertion_point=Mock())
    BookViewerWindow.onTOCItemClick(view, Mock())
    assert reader.active_section is section
    reader.go_to_first_of_section.assert_called_once_with()
    view.set_insertion_point.assert_called_once_with(0)


def test_favorite_list_opens_existing_chapter_reader(monkeypatch, tmp_path):
    store = FavoriteBookStore(tmp_path / "favorites.sqlite3")
    result = SearchResult(name="收藏书", book_url="https://books.example/book",
                          source_name="原书源", source={"bookSourceUrl": "https://books.example"})
    store.add(result)
    opened = []

    class ChapterDialog:
        def __init__(self, parent, selected):
            opened.append(selected)

        def Show(self):
            pass

        def Raise(self):
            pass

    monkeypatch.setattr("bookworm.book_sources.gui.BookChapterDialog", ChapterDialog)
    listing = Mock()
    listing.GetSelection.return_value = 0
    browser = type("Favorites", (), {"books": listing, "favorites": store.list()})()
    FavoriteBooksDialog._open_selected(browser, Mock())
    assert opened[0].name == "收藏书"
    assert opened[0].source == result.source
    listing.SetFocus.assert_not_called()

    # Enter must be handled by the dialog's character hook while the list has focus.
    monkeypatch.setattr(wx.Window, "FindFocus", lambda: listing)
    browser._open_selected = Mock()
    key = Mock()
    key.HasAnyModifiers.return_value = False
    key.GetKeyCode.return_value = wx.WXK_RETURN
    FavoriteBooksDialog._on_key(browser, key)
    browser._open_selected.assert_called_once_with(key)
    key.Skip.assert_not_called()

    monkeypatch.setattr(wx.Window, "FindFocus", lambda: None)
    FavoriteBooksDialog._on_key(browser, key)
    key.Skip.assert_called_once()


def test_home_favorites_opens_and_reuses_favorites_window(monkeypatch, tmp_path):
    from types import SimpleNamespace
    from bookworm import background_window

    owner = SimpleNamespace()
    store = FavoriteBookStore(tmp_path / "favorites.sqlite3")
    dialogs = []

    class FavoritesWindow:
        def __init__(self, parent, saved_store):
            assert parent is owner
            assert saved_store is store
            self.books = SimpleNamespace(GetSelection=lambda: 0)
            self.Show = Mock()
            self.Raise = Mock()
            self._reload = Mock()
            dialogs.append(self)

    monkeypatch.setattr(background_window, "toolbox_window", lambda parent: owner)
    monkeypatch.setattr(background_window, "is_alive", lambda dialog: dialog is not None)
    monkeypatch.setattr("bookworm.book_sources.gui.FavoriteBookStore", lambda: store)
    monkeypatch.setattr("bookworm.book_sources.gui.FavoriteBooksDialog", FavoritesWindow)

    open_favorite_books(owner)
    open_favorite_books(owner)

    assert len(dialogs) == 1
    dialogs[0]._reload.assert_called_once_with(0)
    assert dialogs[0].Show.call_count == dialogs[0].Raise.call_count == 2


def test_search_result_adds_selected_book_to_favorites(tmp_path, monkeypatch):
    from types import SimpleNamespace

    store = FavoriteBookStore(tmp_path / "favorites.sqlite3")
    result = SearchResult(name="分类找到的书", book_url="https://books.example/book",
                          source_name="分类书源", source={"bookSourceUrl": "https://books.example"})
    listing = Mock()
    listing.GetFirstSelected.return_value = 0
    message_box = Mock()
    monkeypatch.setattr(wx, "MessageBox", message_box)
    search = SimpleNamespace(results_list=listing, results=[result], favorites=store,
                             status=SimpleNamespace(SetLabel=Mock()))
    BookSearchDialog._on_add_favorite(search, None)
    assert store.list()[0].result.name == "分类找到的书"
    search.status.SetLabel.assert_called_with("《分类找到的书》收藏成功。")
    assert message_box.call_args.args[:2] == ("《分类找到的书》收藏成功。", "电子书收藏")
    listing.SetFocus.assert_called_once()
    BookSearchDialog._on_add_favorite(search, None)
    assert len(store.list()) == 1
    search.status.SetLabel.assert_called_with("《分类找到的书》已在电子书收藏中。")
    assert message_box.call_args.args[:2] == ("《分类找到的书》已在电子书收藏中。", "电子书收藏")


def test_checked_chapter_menu_uses_folder_download(monkeypatch, tmp_path):
    from types import SimpleNamespace
    from bookworm.book_sources import gui

    result = SearchResult(name="测试书", book_url="https://example.test/book", source={})
    listing = Mock()
    listing.GetFirstSelected.return_value = 0
    choose_folder = Mock(return_value=None)
    search = SimpleNamespace(
        results_list=listing, results=[result], _split_chapters=True,
        _choose_chapter_folder=choose_folder,
    )
    monkeypatch.setattr(gui.config, "conf", {"history": {"book_download_folder": ""}})
    monkeypatch.setattr(gui, "default_download_folder", lambda: tmp_path)
    BookSearchDialog._on_download(search, None)
    choose_folder.assert_called_once_with(result, tmp_path)


def test_chapter_navigation_returns_to_same_selection(monkeypatch):
    chapter = Chapter("第三章", "https://example.test/chapter/3")
    opened = []

    class TextDialog:
        def __init__(self, parent, result, selected, content_cache=None):
            opened.append(selected)

        def Show(self):
            pass

        def Raise(self):
            pass

    monkeypatch.setattr("bookworm.book_sources.gui.BookChapterTextDialog", TextDialog)
    listing = Mock()
    listing.GetSelection.return_value = 2
    browser = type("Browser", (), {
        "chapter_list": listing,
        "chapters": [Chapter("第一章", "a"), Chapter("第二章", "b"), chapter],
        "_loading": False,
        "result": SearchResult("测试书", "https://example.test/book"),
        "_selected_chapter_index": lambda self: 2,
        "_stop_voice": Mock(),
        "_voice_engine": None,
        "_content_cache": Mock(),
    })()
    BookChapterDialog._open_selected_chapter(browser, Mock())
    assert opened == [chapter]
    listing.SetFocus.assert_not_called()
    listing.SetSelection.assert_not_called()

    back = Mock()
    back.HasAnyModifiers.return_value = False
    back.GetKeyCode.return_value = wx.WXK_BACK
    browser.navigate_back = Mock()
    BookChapterDialog._on_key(browser, back)
    browser.navigate_back.assert_called_once()
    reader = type("Reader", (), {"_really_close": Mock()})()
    BookChapterTextDialog._on_key(reader, back)
    reader._really_close.assert_called_once()


def test_chapter_enter_hook_opens_reader_and_voice_finishes_or_advances():
    opened = Mock()
    event = Mock()
    event.HasAnyModifiers.return_value = False
    event.GetKeyCode.return_value = wx.WXK_RETURN
    browser = type("Browser", (), {"_open_selected_chapter": opened})()
    BookChapterDialog._on_key(browser, event)
    opened.assert_called_once_with(event)
    event.Skip.assert_not_called()

    engine = object()
    browser = type("VoiceBrowser", (), {
        "_closed": False,
        "_voice_engine": engine,
        "_voice_busy_seen": False,
        "_voice_continuous": True,
        "_voice_chapter_index": 1,
        "chapters": [Chapter(str(i), str(i)) for i in range(3)],
        "_load_voice_chapter": Mock(),
        "_stop_voice": Mock(),
        "status": Mock(),
    })()
    BookChapterDialog._on_voice_state(browser, engine, SynthState.busy)
    BookChapterDialog._on_voice_state(browser, engine, SynthState.ready)
    assert browser._voice_chapter_index == 2
    browser._load_voice_chapter.assert_called_once_with(2)
    BookChapterDialog._on_voice_state(browser, engine, SynthState.busy)
    BookChapterDialog._on_voice_state(browser, engine, SynthState.ready)
    browser._stop_voice.assert_called_once()


def test_chapter_context_menu_exposes_single_and_continuous_voice(monkeypatch):
    menu = Mock()
    first, second = Mock(), Mock()
    menu.Append.side_effect = [first, second]
    monkeypatch.setattr("bookworm.book_sources.gui.wx.Menu", lambda: menu)
    listing = Mock()
    browser = type("Browser", (), {
        "chapter_list": listing,
        "chapters": [Chapter("第一章", "a")],
        "_loading": False,
        "_voice_engine": None,
        "_selected_chapter_index": lambda self: 0,
        "_start_voice": Mock(),
    })()
    BookChapterDialog._on_chapter_context_menu(browser, Mock())
    assert [call.args[1] for call in menu.Append.call_args_list] == [
        "用软件的语音库开始朗读", "从当前章节连续朗读"
    ]
    handlers = [call.args[1] for call in menu.Bind.call_args_list]
    handlers[0](Mock())
    handlers[1](Mock())
    assert [call.args[0] for call in browser._start_voice.call_args_list] == [False, True]
    listing.PopupMenu.assert_called_once_with(menu)


def test_chapter_cache_reuses_inflight_and_loaded_content(monkeypatch):
    started, release, delivered = Event(), Event(), Event()
    calls = []

    class Engine:
        def __init__(self, source):
            pass

        def get_chapter_content(self, chapter, **kwargs):
            calls.append(chapter.url)
            started.set()
            assert release.wait(3)
            return "第三章正文"

    monkeypatch.setattr("bookworm.book_sources.gui.BookSourceEngine", Engine)
    monkeypatch.setattr("bookworm.book_sources.gui.wx.CallAfter", lambda callback, *args: callback(*args))
    cache = ChapterContentCache({}, Event())
    chapter = Chapter("第三章", "https://example.test/3")
    cache.load(chapter)
    assert started.wait(3)
    cache.load(chapter, lambda text: delivered.set() if text == "第三章正文" else None)
    release.set()
    assert delivered.wait(3)
    cache.load(chapter, lambda text: assert_content(text))
    assert calls == [chapter.url]


def assert_content(text):
    assert text == "第三章正文"


@pytest.fixture
def html_source():
    return {
        "bookSourceName": "测试静态书源",
        "bookSourceGroup": "测试",
        "bookSourceUrl": "https://example.test",
        "enabled": True,
        "searchUrl": "/search?q={{key}}",
        "ruleSearch": {
            "bookList": "@css:.book",
            "name": "@css:a.title@text",
            "bookUrl": "@css:a.title@href",
            "author": "@css:.author@text",
            "kind": "@css:.kind@text",
            "lastChapter": "@css:.latest@text",
        },
        "ruleBookInfo": {
            "name": "@css:h1@text",
            "author": "@css:.writer@text##^作者：",
            "intro": "@css:.intro@text",
            "tocUrl": "@css:#toc@href",
        },
        "ruleToc": {
            "chapterList": "@css:.chapter",
            "chapterName": "@css:a@text",
            "chapterUrl": "@css:a@href",
        },
        "ruleContent": {"content": "@css:#content@html"},
    }


def test_static_html_source_searches_and_downloads_atomically(tmp_path, html_source):
    responses = {
        (
            "GET",
            "https://example.test/search?q=%E4%B8%89%E5%9B%BD",
        ): FakeResponse(
            """
            <div class="book"><a class="title" href="/book/1">三国演义</a>
            <span class="author">罗贯中</span><span class="kind">古典小说</span>
            <span class="latest">第一百二十回</span></div>
            """
        ),
        ("GET", "https://example.test/book/1"): FakeResponse(
            '<h1>三国演义</h1><span class="writer">作者：罗贯中</span>'
            '<p class="intro">天下大势，分久必合。</p><a id="toc" href="/book/1/toc">目录</a>'
        ),
        ("GET", "https://example.test/book/1/toc"): FakeResponse(
            '<div class="chapter"><a href="/book/1/1">第一回</a></div>'
            '<div class="chapter"><a href="/book/1/2">第二回</a></div>'
        ),
        ("GET", "https://example.test/book/1/1"): FakeResponse(
            '<div id="content">桃园结义<br>英雄相逢</div>'
        ),
        ("GET", "https://example.test/book/1/2"): FakeResponse(
            '<div id="content">群雄逐鹿</div>'
        ),
    }
    session = FakeSession(responses)
    engine = BookSourceEngine(html_source, session=session)
    results = engine.search("三国")
    assert [(book.name, book.author, book.book_url) for book in results] == [
        ("三国演义", "罗贯中", "https://example.test/book/1")
    ]

    destination = tmp_path / "三国演义.txt"
    progress = []
    status = []
    engine.download(
        results[0],
        destination,
        progress=lambda *args: progress.append(args),
        status=status.append,
    )
    downloaded = destination.read_text(encoding="utf-8-sig")
    assert "作者：罗贯中" in downloaded
    assert "第一回" in downloaded
    assert "桃园结义\n英雄相逢" in downloaded
    assert "第二回" in downloaded
    assert "群雄逐鹿" in downloaded
    assert [item[0] for item in progress] == [1, 2]
    assert status == [
        "正在获取书籍信息...",
        "正在获取章节目录...",
        "目录获取完成，共 2 章；正在准备下载正文...",
    ]
    assert not list(tmp_path.glob("*.part"))


def test_chapter_list_excludes_first_and_last_links(html_source):
    html_source["ruleToc"] = {
        "chapterList": "#chapterlist@a!0:-1",
        "chapterName": "text",
        "chapterUrl": "href",
    }
    toc_url = "https://example.test/book/toc"
    page = FakeResponse(
        '<div id="chapterlist"><a href="/">首页</a>'
        '<a href="1">第一章</a><a href="2">第二章</a>'
        '<a href="/next">下一页</a></div>'
    )
    engine = BookSourceEngine(html_source, session=FakeSession({("GET", toc_url): page}))

    assert engine.get_chapters(toc_url) == [
        Chapter("第一章", "https://example.test/book/1"),
        Chapter("第二章", "https://example.test/book/2"),
    ]


def test_static_source_explores_completed_category_and_reuses_download_result(html_source):
    source = dict(html_source)
    source["exploreUrl"] = '[{"title":"完本","url":"/wanben?page={{page}}"}]'
    source["ruleExplore"] = {
        "bookList": "@css:.book", "name": "@css:.title@text",
        "bookUrl": "@css:.title@href", "author": "@css:.author@text",
    }
    response = FakeResponse(
        '<div class="book"><a class="title" href="/book/1">完本小说</a>'
        '<span class="author">作者</span></div>'
    )
    session = FakeSession({("GET", "https://example.test/wanben?page=1"): response})
    categories = get_explore_categories(source)
    results = BookSourceEngine(source, session=session).explore(categories[0])
    assert [(item.name, item.book_url, item.kind) for item in results] == [
        ("完本小说", "https://example.test/book/1", "完本")
    ]
    assert results[0].source is source


def test_explore_categories_reject_executable_rules(html_source):
    source = dict(html_source)
    source["exploreUrl"] = '[{"title":"完本","url":"/wanben"}]'
    source["ruleExplore"] = {
        "bookList": "@js:evil()", "name": "@css:.title@text", "bookUrl": "@css:a@href"
    }
    assert get_explore_categories(source) == ()


def test_empty_keyword_browses_selected_category(monkeypatch):
    from types import SimpleNamespace
    from unittest.mock import Mock

    dialog = SimpleNamespace(
        keyword=SimpleNamespace(GetValue=lambda: ""),
        source_choice=SimpleNamespace(GetSelection=lambda: 0),
        category_choice=SimpleNamespace(GetSelection=lambda: 1),
        _on_browse_category=Mock(),
    )
    event = object()
    BookSearchDialog._on_search(dialog, event)
    dialog._on_browse_category.assert_called_once_with(event)


def test_split_download_opens_as_ordered_chapter_folder(tmp_path, html_source, monkeypatch):
    engine = BookSourceEngine(html_source, session=FakeSession({}))
    result = SearchResult(name="测试书", book_url="https://example.test/book")
    chapters = [Chapter("第二章/续", "https://example.test/2"), Chapter("第二章/续", "https://example.test/3")]
    monkeypatch.setattr(engine, "get_book_info", lambda result: (result, "https://example.test/toc"))
    monkeypatch.setattr(engine, "get_chapters", lambda *args, **kwargs: chapters)
    monkeypatch.setattr(engine, "get_chapter_content", lambda chapter, **kwargs: f"正文 {chapter.url}")
    target = tmp_path / "测试书"

    assert engine.download(result, target, split_chapters=True) == target
    assert [path.name for path in target.iterdir()] == [
        "0001_第二章_续.txt", "0002_第二章_续.txt"
    ]
    document = create_document(DocumentUri(format="chapter-folder", path=str(target), openner_args={}))
    assert len(document) == 2
    assert document.chapter_titles == ("0001 第二章_续", "0002 第二章_续")
    assert "正文 https://example.test/3" in document[1].get_text()
    assert not list(tmp_path.glob("*.part"))


def test_split_download_preserves_existing_folder_and_cleans_cancelled_staging(tmp_path, html_source, monkeypatch):
    engine = BookSourceEngine(html_source, session=FakeSession({}))
    result = SearchResult(name="测试书", book_url="https://example.test/book")
    monkeypatch.setattr(engine, "get_book_info", lambda result: (result, "https://example.test/toc"))
    monkeypatch.setattr(engine, "get_chapters", lambda *args, **kwargs: [Chapter("第一章", "https://example.test/1")])
    target = tmp_path / "测试书"
    target.mkdir()
    (target / "existing.txt").write_text("保留", encoding="utf-8")
    with pytest.raises(BookSourceError, match="已存在"):
        engine.download(result, target, split_chapters=True)
    assert (target / "existing.txt").read_text(encoding="utf-8") == "保留"
    target = tmp_path / "另一书"
    cancel = Event()
    cancel.set()
    with pytest.raises(BookDownloadCancelled):
        engine.download(result, target, split_chapters=True, cancel_event=cancel)
    assert not target.exists()
    assert not list(tmp_path.glob("*.part"))


def test_transient_network_failure_is_retried(html_source):
    session = FlakySession(2, FakeResponse("ok"))
    engine = BookSourceEngine(
        html_source,
        session=session,
        request_attempts=3,
    )
    assert engine._fetch(RequestSpec("https://example.test/retry")) == "ok"
    assert session.requests == 3


def test_numpad_8_announces_active_download_progress(monkeypatch):
    announced = []

    class Status:
        def SetLabel(self, message):
            self.message = message

    class Event:
        def GetKeyCode(self):
            return wx.WXK_NUMPAD8

        def HasAnyModifiers(self):
            return False

        def Skip(self):
            raise AssertionError("active progress shortcut must consume the key")

    dialog = type(
        "Dialog",
        (),
        {
            "_download_in_progress": True,
            "_download_progress_message": "已下载 320/890 章（35%）",
            "status": Status(),
            "_announce_progress_for_key": BookSearchDialog._announce_progress_for_key,
            "_speak_download_progress": BookSearchDialog._speak_download_progress,
        },
    )()
    monkeypatch.setattr(
        "bookworm.book_sources.gui.speech.announce",
        lambda message, urgent=False: announced.append((message, urgent)),
    )
    BookSearchDialog._on_char_hook(dialog, Event())
    assert dialog.status.message == "已下载 320/890 章（35%）"
    assert announced == [("已下载 320/890 章（35%）", True)]


@pytest.mark.parametrize("keycode", [wx.WXK_NUMPAD8, getattr(wx, "WXK_NUMPAD_UP", wx.WXK_NUMPAD8), wx.WXK_UP])
def test_download_progress_key_works_in_child_control_with_num_lock_on_or_off(monkeypatch, keycode):
    announced = []
    event = Mock()
    event.GetKeyCode.return_value = keycode
    event.HasAnyModifiers.return_value = False
    event.GetRawKeyFlags.return_value = 0
    dialog = type("Dialog", (), {
        "_download_in_progress": True,
        "_download_progress_message": "已下载 4/10 章（40%）",
        "status": Mock(),
        "_announce_progress_for_key": BookSearchDialog._announce_progress_for_key,
        "_speak_download_progress": BookSearchDialog._speak_download_progress,
    })()
    monkeypatch.setattr("bookworm.book_sources.gui.speech.announce", lambda message, urgent=False: announced.append((message, urgent)))

    BookSearchDialog._on_progress_key_down(dialog, event)

    assert announced == [("已下载 4/10 章（40%）", True)]
    dialog.status.SetLabel.assert_called_once_with("已下载 4/10 章（40%）")
    if keycode == wx.WXK_UP:
        event.Skip.assert_called_once()
    else:
        event.Skip.assert_not_called()


def test_jsonpath_source_and_page_expression_are_supported():
    source = {
        "bookSourceName": "JSON 测试源",
        "bookSourceUrl": "https://api.example.test",
        "enabled": True,
        "searchUrl": "/search?q={{key}}&offset={{(page-1)*20}}",
        "ruleSearch": {
            "bookList": "$.data[*]",
            "name": "$.title",
            "bookUrl": "/book/{{$.id}}",
        },
        "ruleBookInfo": {},
        "ruleToc": {
            "chapterList": "$.chapters[*]",
            "chapterName": "$.name",
            "chapterUrl": "$.url",
        },
        "ruleContent": {"content": "$.content"},
    }
    session = FakeSession(
        {
            ("GET", "https://api.example.test/search?q=test&offset=20"): FakeResponse(
                json.dumps({"data": [{"id": 7, "title": "JSON Book"}]})
            )
        }
    )
    results = BookSourceEngine(source, session=session).search("test", page=2)
    assert results[0].name == "JSON Book"
    assert results[0].book_url == "https://api.example.test/book/7"


def test_legacy_request_options_custom_attributes_and_relative_xpath(html_source):
    source = dict(html_source)
    source["searchUrl"] = "/search,{'method':'POST','body':'q={{key}}'}"
    source["ruleSearch"] = dict(
        html_source["ruleSearch"], coverUrl="@css:img@data-original"
    )
    session = FakeSession(
        {
            ("POST", "https://example.test/search"): FakeResponse(
                '<div class="book"><a class="title" href="/book/1">测试书</a>'
                '<span><a>相对 XPath 作者</a></span>'
                '<img data-original="/cover.jpg"></div>'
            )
        }
    )
    results = BookSourceEngine(source, session=session).search("测试")
    assert results[0].cover_url == "https://example.test/cover.jpg"
    assert session.requests[0][2]["data"] == "q=%E6%B5%8B%E8%AF%95"
    soup = __import__("bs4").BeautifulSoup("<div><span><a>作者</a></span></div>", "lxml")
    assert _extract_text(soup.select_one("div"), "/span[1]/a/text()") == "作者"


def test_safe_base_url_template_and_json_array_expansion():
    template = (
        "/toc?id={{String(baseUrl).match(/\\d+(?=\\.)/)[0]}}"
    )
    assert _expand_template(
        template, base_url="https://example.test/info/7/7399.html"
    ) == "/toc?id=7399"
    assert _extract_values(
        {"items": [{"name": "一"}, {"name": "二"}]}, "items", want_nodes=True
    ) == [{"name": "一"}, {"name": "二"}]


def test_javascript_sources_are_not_executed(html_source):
    source = dict(html_source)
    source["searchUrl"] = "@js:java.ajax('https://example.test')"
    assert not is_static_source_supported(source)


def test_store_imports_valid_sources_and_restores_builtin(tmp_path, html_source):
    builtin = tmp_path / "builtin.json"
    imported = tmp_path / "imported.json"
    user = tmp_path / "config" / "book_sources.json"
    builtin.write_text(json.dumps([html_source]), encoding="utf-8")
    imported_source = dict(html_source, bookSourceName="新书源")
    imported.write_text(json.dumps([imported_source]), encoding="utf-8")
    store = BookSourceStore(builtin_path=builtin, user_path=user)

    assert store.inspect().is_custom is False
    info = store.import_file(imported)
    assert info.is_custom is True
    assert store.load_sources()[0]["bookSourceName"] == "七猫中文网"
    assert store.load_sources()[1]["bookSourceName"] == "新书源"
    restored = store.restore_builtin()
    assert restored.is_custom is False
    assert store.load_sources()[1]["bookSourceName"] == "测试静态书源"


def test_store_rejects_files_with_only_executable_sources(tmp_path, html_source):
    builtin = tmp_path / "builtin.json"
    imported = tmp_path / "imported.json"
    user = tmp_path / "user.json"
    builtin.write_text(json.dumps([html_source]), encoding="utf-8")
    js_source = dict(html_source, searchUrl="@js:result")
    imported.write_text(json.dumps([js_source]), encoding="utf-8")
    store = BookSourceStore(builtin_path=builtin, user_path=user)
    with pytest.raises(BookSourceValidationError):
        store.import_file(imported)
    assert not user.exists()


def test_bundled_source_collection_is_available():
    info = BookSourceStore().inspect()
    assert info.total == 3212
    assert info.enabled == 3177
    assert info.compatible >= 1600


def test_bundled_sources_fall_back_to_kernel_copy(tmp_path):
    store = BookSourceStore(
        builtin_path=tmp_path / "missing-builtin.json",
        user_path=tmp_path / "missing-user.json",
    )
    info = store.inspect()
    assert info.total == 3212
    assert info.compatible >= 1600


def test_book_source_service_is_registered():
    assert "book_sources" in {service.name for service in BUILTIN_SERVICES}


def test_automatic_search_uses_later_sources_and_deduplicates(monkeypatch, html_source):
    sources = [dict(html_source, bookSourceName=f"源{i}") for i in range(6)]

    def fake_search(self, keyword, *, page=1):
        if self.source["bookSourceName"] not in {"源3", "源4"}:
            return []
        return [
            SearchResult(
                name="三国演义",
                author="罗贯中",
                book_url=f"https://example.test/{self.source['bookSourceName']}",
                source_name=self.source["bookSourceName"],
                source=self.source,
            )
        ]

    monkeypatch.setattr(BookSourceEngine, "search", fake_search)
    progress = []
    streamed = []
    results = search_multiple_sources(
        sources,
        "三国演义",
        batch_size=3,
        progress=lambda *args: progress.append(args),
        on_results=lambda batch: streamed.extend(batch),
    )
    assert [
        (result.name, result.author, result.source_name) for result in results
    ] == [
        ("三国演义", "罗贯中", "源3"),
        ("三国演义", "罗贯中", "源4"),
    ]
    assert progress[-1][0] == 6
    assert {result.source_name for result in streamed} == {"源3", "源4"}


def test_search_matches_title_or_all_returned_books_by_author(monkeypatch, html_source):
    source = dict(html_source, bookSourceName="示例书源")

    def fake_search(self, keyword, *, page=1):
        return [
            SearchResult(name="三国演义", author="罗贯中", book_url="https://example.test/1",
                         source_name="示例书源", source=source),
            SearchResult(name="平妖传", author="罗贯中", book_url="https://example.test/2",
                         source_name="示例书源", source=source),
            SearchResult(name="三国志", author="陈寿", book_url="https://example.test/3",
                         source_name="示例书源", source=source),
        ]

    monkeypatch.setattr(BookSourceEngine, "search", fake_search)
    assert [result.name for result in search_multiple_sources([source], "三国演义")] == ["三国演义"]
    streamed = []
    results = search_multiple_sources(
        [source], "罗贯中", on_results=lambda batch: streamed.extend(batch)
    )
    assert {result.name for result in results} == {"三国演义", "平妖传"}
    assert {result.name for result in streamed} == {"三国演义", "平妖传"}


def test_selected_source_streams_author_match_after_book_info_enrichment(monkeypatch):
    books = [
        SearchResult(name="三国演义", book_url="https://example.test/1"),
        SearchResult(name="三国志", book_url="https://example.test/2"),
    ]

    def fake_readable(result, **kwargs):
        result.author = "罗贯中" if result.name == "三国演义" else "陈寿"
        return True

    monkeypatch.setattr("bookworm.book_sources.engine.has_readable_chapters", fake_readable)
    streamed = []
    matched = filter_readable_results(books, query="罗贯中", on_result=streamed.append)
    assert [result.name for result in matched] == ["三国演义"]
    assert streamed == matched


def test_preferred_title_search_continues_to_fill_first_five(monkeypatch, html_source):
    sources = [dict(html_source, bookSourceName="七猫", bookSourceUrl="https://www.qimao.com")]
    sources += [dict(html_source, bookSourceName=f"书源{index}") for index in range(5)]

    def fake_search(self, keyword, *, page=1):
        return [SearchResult(
            name=keyword, author="罗贯中", source_name=self.source["bookSourceName"],
            book_url=f"https://example.test/{self.source['bookSourceName']}", source=self.source,
        )]

    monkeypatch.setattr(BookSourceEngine, "search", fake_search)
    streamed = []
    results = search_multiple_sources(
        sources, "三国演义", minimum_results=5, minimum_exact_sources=5,
        batch_size=5, on_results=lambda batch: streamed.extend(batch),
    )
    assert len(results) == len(streamed) == 6
    assert results[0].source_name == streamed[0].source_name == "七猫"


def test_verified_results_stream_before_source_finishes(monkeypatch, html_source):
    from threading import Thread

    source = dict(html_source, bookSourceName="示例书源")
    release_last = Event()
    first_shown = Event()
    finished = Event()

    def fake_search(self, keyword, *, page=1):
        return [SearchResult(name=f"{keyword}{index}", book_url=f"https://example.test/{index}",
                             source_name="示例书源", source=source) for index in range(6)]

    def fake_readable(result, **kwargs):
        if result.book_url.endswith("/5"):
            assert release_last.wait(3)
        return True

    monkeypatch.setattr(BookSourceEngine, "search", fake_search)
    monkeypatch.setattr("bookworm.book_sources.engine.has_readable_chapters", fake_readable)

    def run_search():
        try:
            search_multiple_sources(
                [source], "三国演义", verify_readable=True,
                on_results=lambda batch: first_shown.set(),
            )
        finally:
            finished.set()

    thread = Thread(target=run_search)
    thread.start()
    try:
        assert first_shown.wait(3)
        assert not finished.is_set()
    finally:
        release_last.set()
        thread.join(3)
    assert finished.is_set()


def test_search_enter_focuses_results_and_streams_at_most_five_per_update(monkeypatch):
    from types import SimpleNamespace
    from bookworm.book_sources import gui

    results = [SearchResult(name=f"书{index}", book_url=f"https://example.test/{index}")
               for index in range(12)]
    queued = []
    search_options = {}

    def fake_search(sources, keyword, **options):
        search_options.update(options)
        options["on_results"](results)
        return results

    class ImmediateThread:
        def __init__(self, *, target, **kwargs):
            self.target = target

        def start(self):
            self.target()

    monkeypatch.setattr(gui, "search_multiple_sources", fake_search)
    monkeypatch.setattr(gui.threading, "Thread", ImmediateThread)
    monkeypatch.setattr(wx, "CallAfter", lambda callback, *args: queued.append((callback, args)))
    listing = SimpleNamespace(DeleteAllItems=Mock(), SetFocus=Mock())
    dialog = SimpleNamespace(
        keyword=SimpleNamespace(GetValue=lambda: "三国演义"),
        source_choice=SimpleNamespace(GetSelection=lambda: 0),
        visible_sources=[{}], _cancel_event=Event(), _begin_operation=lambda: 7,
        results_list=listing, status=SimpleNamespace(SetLabel=Mock()),
        _add_search_results=Mock(), _finish_search=Mock(), _finish_error=Mock(),
        _show_progress=Mock(), results=[],
    )
    BookSearchDialog._on_search(dialog, object())
    listing.SetFocus.assert_called_once_with()
    batches = [args[1] for callback, args in queued if callback == dialog._add_search_results]
    assert [len(batch) for batch in batches] == [5, 5, 2]
    assert search_options["minimum_results"] == 5


def test_search_probe_rejects_book_with_directory_but_empty_chapter(html_source):
    book_url = "https://example.test/book/1"
    toc_url = book_url + "/toc"
    first_url = book_url + "/1"
    last_url = book_url + "/2"
    responses = {
        ("GET", book_url): FakeResponse(
            '<h1>测试书</h1><a id="toc" href="/book/1/toc">目录</a>'
        ),
        ("GET", toc_url): FakeResponse(
            '<div class="chapter"><a href="/book/1/1">第一章</a></div>'
            '<div class="chapter"><a href="/book/1/2">第二章</a></div>'
        ),
        ("GET", first_url): FakeResponse('<div id="content">第一章正文</div>'),
        ("GET", last_url): FakeResponse('<div id="other">没有正文节点</div>'),
    }
    result = SearchResult(name="测试书", book_url=book_url, source=html_source)
    session = FakeSession(responses)
    engine = BookSourceEngine(html_source, session=session)
    assert not has_readable_chapters(result, engine=engine)
    assert [url for _, url, _ in session.requests] == [book_url, toc_url, first_url, last_url]
    responses[("GET", last_url)] = FakeResponse('<div id="content">第二章正文</div>')
    assert has_readable_chapters(result, engine=engine)


def test_search_probe_checks_first_middle_and_latest_chapters(html_source):
    result = SearchResult(name="测试书", book_url="https://example.test/book",
                          last_chapter="第五章", source=html_source)
    chapters = [Chapter(f"第{number}章", f"https://example.test/{number}")
                for number in range(1, 6)]
    engine = Mock()
    engine.get_book_info.return_value = (result, "https://example.test/toc")
    engine.get_chapters.return_value = chapters
    engine.get_chapter_content.side_effect = lambda chapter, **kwargs: "正文" if chapter != chapters[2] else ""

    assert not has_readable_chapters(result, engine=engine)
    assert [item.args[0] for item in engine.get_chapter_content.call_args_list] == [chapters[0], chapters[2]]
    engine.get_chapter_content.reset_mock()
    engine.get_chapter_content.side_effect = lambda chapter, **kwargs: "正文"
    assert has_readable_chapters(result, engine=engine)
    assert [item.args[0] for item in engine.get_chapter_content.call_args_list] == [
        chapters[0], chapters[2], chapters[4],
    ]


def test_auto_search_streams_only_books_with_readable_chapters(monkeypatch, html_source):
    sources = [dict(html_source, bookSourceName=name) for name in ("失效源", "可读源")]

    def fake_search(self, keyword, *, page=1):
        name = self.source["bookSourceName"]
        return [SearchResult(name=keyword, book_url=f"https://example.test/{name}",
                             source_name=name, source=self.source)]

    monkeypatch.setattr(BookSourceEngine, "search", fake_search)
    monkeypatch.setattr("bookworm.book_sources.engine.has_readable_chapters",
                        lambda result, **kwargs: result.source_name == "可读源")
    streamed = []
    results = search_multiple_sources(
        sources, "测试书", verify_readable=True, batch_size=2,
        on_results=lambda batch: streamed.extend(batch),
    )
    assert [result.source_name for result in results] == ["可读源"]
    assert [result.source_name for result in streamed] == ["可读源"]


def test_unreadable_preferred_result_does_not_scan_every_source(monkeypatch, html_source):
    sources = [dict(html_source, bookSourceName="七猫", bookSourceUrl="https://www.qimao.com")]
    sources += [dict(html_source, bookSourceName=f"备用源{index}") for index in range(4)]
    searched = []

    def fake_search(self, keyword, *, page=1):
        name = self.source["bookSourceName"]
        searched.append(name)
        if name != "七猫":
            return []
        return [SearchResult(name=keyword, book_url="https://www.qimao.com/book",
                             source_name=name, source=self.source)]

    monkeypatch.setattr(BookSourceEngine, "search", fake_search)
    monkeypatch.setattr("bookworm.book_sources.engine.has_readable_chapters",
                        lambda result, **kwargs: False)
    assert search_multiple_sources(
        sources, "测试书", verify_readable=True, batch_size=1,
        max_extra_batches=1,
    ) == []
    assert searched == ["七猫", "备用源0", "备用源1"]
