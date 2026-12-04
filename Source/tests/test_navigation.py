import sys
import time
from contextlib import nullcontext
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from bookworm.document import SINGLE_PAGE_DOCUMENT_PAGER, Section
from bookworm.gui import book_viewer
from bookworm.gui.guide_browser import GUIDE_TOPICS, GuideBrowserWindow, guide_path
from bookworm.gui.book_viewer import BookViewerWindow, EBOOK_ITEMS, HOME_ITEMS
from bookworm.gui.book_viewer.navigation import NavigationProvider
from bookworm.gui.book_viewer.position_mapping import TextCtrlPositionMap
from bookworm.gui.contentview_ctrl import ContentViewCtrl
from bookworm.gui.text_ctrl_mixin import ContentViewCtrlMixin
from bookworm.structured_text import SemanticElementType, TextRange
from bookworm.structured_text.structured_html_parser import StructuredHtmlParser

if sys.platform == "win32":
    from bookworm.platforms.win32.controls import richedit


def test_home_alt_menu_places_feature_hotkeys_after_home_hotkeys(monkeypatch):
    labels = []
    menu = Mock()
    menu.Append.side_effect = lambda _id, label: labels.append(label) or Mock()
    monkeypatch.setattr(book_viewer.wx, "Menu", lambda: menu)
    viewer = SimpleNamespace(
        homeList=Mock(), _show_user_guide=Mock(), _show_sound_effects=Mock(),
        _show_home_hotkey_settings=Mock(), _show_feature_hotkey_settings=Mock(),
    )
    viewer.homeList.IsShownOnScreen.return_value = True

    BookViewerWindow._show_home_alt_menu(viewer)

    assert labels == ["软件使用说明", "音效文件导入修改", "首页功能全局快捷键设置", "功能细节全局热键设置"]
    menu.Destroy.assert_called_once_with()


def test_feature_guides_are_individual_txt_documents():
    assert len(GUIDE_TOPICS) == len({label for label, _ in GUIDE_TOPICS})
    assert len(GUIDE_TOPICS) == len({filename for _, filename in GUIDE_TOPICS})
    for label, filename in GUIDE_TOPICS:
        assert filename.endswith(".txt")
        document = guide_path(filename).read_text(encoding="utf-8-sig")
        assert document.startswith(label) or label in document.splitlines()[0]
        assert len(document.strip()) > 100
    assert "Ctrl+O" in guide_path("download_tool.txt").read_text(encoding="utf-8-sig")
    assert "功能细节全局热键设置" in guide_path("wechat_reader.txt").read_text(encoding="utf-8-sig")
    assert "F1" in guide_path("recorder.txt").read_text(encoding="utf-8-sig")


def test_guide_browser_opens_selected_document_and_returns_to_list():
    app = book_viewer.wx.GetApp() or book_viewer.wx.App(False)
    window = GuideBrowserWindow(None)
    try:
        window.Show()
        index = [filename for _, filename in GUIDE_TOPICS].index("download_tool.txt")
        window.topics.SetSelection(index)
        enter = SimpleNamespace(HasAnyModifiers=lambda: False,
                                GetKeyCode=lambda: book_viewer.wx.WXK_RETURN)
        window._on_key(enter)
        assert window.content.IsShown()
        assert not window.topics.IsShown()
        assert "Ctrl+O" in window.content.GetValue()
        assert window._reading
        back = SimpleNamespace(HasAnyModifiers=lambda: False,
                               GetKeyCode=lambda: book_viewer.wx.WXK_BACK)
        window._on_key(back)
        assert window.topics.IsShown()
        assert window.topics.GetSelection() == index
        assert not window._reading
    finally:
        window.Destroy()
        app.ProcessPendingEvents()


def test_ebook_search_context_menu_opens_favorites_without_search(monkeypatch):
    labels = []
    menu = Mock()
    item = Mock()
    menu.Append.side_effect = lambda _id, label: labels.append(label) or item
    monkeypatch.setattr(book_viewer.wx, "Menu", lambda: menu)
    favorites = Mock()
    search = Mock()
    viewer = SimpleNamespace(
        _home_section="ebooks", homeList=Mock(),
        fileMenu=SimpleNamespace(onOpenBookFavorites=favorites, onSearchDownloadBooks=search),
    )
    viewer.homeList.GetSelection.return_value = 2
    event = Mock()

    BookViewerWindow._on_ebook_context_menu(viewer, event)

    assert labels == ["电子书收藏"]
    menu.Bind.assert_called_once_with(book_viewer.wx.EVT_MENU, favorites, item)
    viewer.homeList.PopupMenu.assert_called_once_with(menu)
    search.assert_not_called()
    event.Skip.assert_not_called()

    viewer.homeList.GetSelection.return_value = 1
    BookViewerWindow._on_ebook_context_menu(viewer, event)
    event.Skip.assert_called_once_with()


class StructuralNavigationHarness:
    navigate_to_structural_element = BookViewerWindow.navigate_to_structural_element


def test_home_ebook_folder_opens_three_actions_and_back_returns(monkeypatch):
    assert HOME_ITEMS == (
        "电子书", "争渡论坛", "有声音乐", "微信消息朗读", "下载工具",
        "蓝奏云", "录音机", "DeepSeek搜索", "设置", "退出",
    )
    assert EBOOK_ITEMS == (
        "打开本地电子书", "打开分张电子书文件夹", "搜索并下载电子书...",
    )
    assert not set(EBOOK_ITEMS) & set(HOME_ITEMS)
    selected = [0]
    items = []
    name = []
    actions = [Mock(), Mock(), Mock()]
    listbox = SimpleNamespace(
        GetSelection=lambda: selected[0],
        SetSelection=lambda index: selected.__setitem__(0, index),
        Set=lambda values: items.__setitem__(slice(None), values),
        SetName=name.append,
        SetFocus=Mock(),
    )
    viewer = SimpleNamespace(
        homeList=listbox, _home_section="home",
        fileMenu=SimpleNamespace(
            onOpenEBook=actions[0], onOpenChapterFolder=actions[1],
            onSearchDownloadBooks=actions[2], onOpenZdsrForum=Mock(),
            onOpenAudioMusic=Mock(), onPreferences=Mock(),
        ),
        _open_recorder=Mock(), _open_ai_search=Mock(), request_exit=Mock(),
    )
    viewer._show_ebook_items = lambda event: BookViewerWindow._show_ebook_items(viewer, event)
    viewer._show_home_items = lambda: BookViewerWindow._show_home_items(viewer)
    viewer._open_home_action = BookViewerWindow._open_home_action.__get__(viewer)
    viewer._open_ebook_item = BookViewerWindow._open_ebook_item.__get__(viewer)
    viewer.homeList.IsShown = lambda: True
    viewer.hide_to_tray = Mock()
    viewer.navigate_back = lambda: BookViewerWindow.navigate_back(viewer)

    BookViewerWindow.on_home_action(viewer, None)
    assert viewer._home_section == "ebooks"
    assert tuple(items) == EBOOK_ITEMS
    assert name[-1] == "电子书"
    for index in range(3):
        selected[0] = index
        BookViewerWindow.on_home_action(viewer, None)
        actions[index].assert_called_once_with(None)

    event = SimpleNamespace(GetKeyCode=lambda: book_viewer.wx.WXK_BACK,
                            HasAnyModifiers=lambda: False)
    BookViewerWindow._on_home_key_down(viewer, event)
    assert viewer._home_section == "home"
    assert tuple(items) == HOME_ITEMS
    assert name[-1] == "飞船工具箱首页"
    assert selected[0] == 0

    open_wechat = Mock()
    open_downloader = Mock()
    open_cloud = Mock()
    monkeypatch.setattr(book_viewer.wechat_reader, "open_wechat_reader", open_wechat)
    monkeypatch.setattr(book_viewer.download_converter, "open_download_converter", open_downloader)
    monkeypatch.setattr(book_viewer.lanzou_cloud, "open_lanzou_cloud", open_cloud)
    other_actions = (
        viewer.fileMenu.onOpenZdsrForum, viewer.fileMenu.onOpenAudioMusic,
        open_wechat, open_downloader, open_cloud, viewer._open_recorder,
        viewer._open_ai_search, viewer.fileMenu.onPreferences,
    )
    for index, action in enumerate(other_actions, start=1):
        selected[0] = index
        BookViewerWindow.on_home_action(viewer, None)
        action.assert_called_once()
    selected[0] = HOME_ITEMS.index("退出")
    BookViewerWindow.on_home_action(viewer, None)
    viewer.request_exit.assert_called_once_with()


@pytest.mark.parametrize("action", book_viewer.HOME_ACTIONS)
def test_background_hotkey_dispatches_without_using_current_selection(monkeypatch, action):
    monkeypatch.setattr(book_viewer.wx, "GetTopLevelWindows", lambda: [])
    viewer = Mock(_really_exiting=False)
    viewer.IsEnabled.return_value = True
    viewer.IsIconized.return_value = True
    viewer.homeList.IsShown.return_value = True
    BookViewerWindow._on_home_hotkey(viewer, action)
    viewer._open_home_action.assert_called_once_with(action)
    if action in ("wechat", "downloads", "lanzou", "exit"):
        viewer.restore_from_tray.assert_not_called()
    else:
        viewer.Iconize.assert_called_once_with(False)
        viewer.restore_from_tray.assert_called_once_with()
    viewer.homeList.GetSelection.assert_not_called()


@pytest.mark.parametrize("action", ["settings", "exit"])
def test_home_hotkey_closes_modal_then_runs_requested_action(monkeypatch, action):
    modal = Mock(spec=book_viewer.wx.Dialog)
    modal.IsModal.return_value = modal.IsEnabled.return_value = modal.IsShown.return_value = True
    monkeypatch.setattr(book_viewer.wx, "GetTopLevelWindows", lambda: [modal])
    scheduled = []
    monkeypatch.setattr(book_viewer.wx, "CallLater", lambda delay, fn, *args: scheduled.append((fn, args)))
    viewer = Mock(_really_exiting=False)
    viewer.IsEnabled.return_value = False
    viewer._on_home_hotkey.side_effect = lambda selected: BookViewerWindow._on_home_hotkey(viewer, selected)

    BookViewerWindow._on_home_hotkey(viewer, action)

    modal.EndModal.assert_called_once_with(book_viewer.wx.ID_CANCEL)
    viewer._open_home_action.assert_not_called()
    modal.IsModal.return_value = False
    viewer.IsEnabled.return_value = True
    scheduled.pop()[0](viewer)
    viewer._open_home_action.assert_called_once_with(action)


def test_disabled_owner_keeps_latest_global_hotkey_until_dialog_closes(monkeypatch):
    monkeypatch.setattr(book_viewer.wx, "GetTopLevelWindows", lambda: [])
    scheduled = []
    monkeypatch.setattr(book_viewer.wx, "CallLater", lambda delay, fn, *args: scheduled.append((fn, args)))
    viewer = Mock(_really_exiting=False)
    viewer.IsEnabled.return_value = False
    viewer._on_home_hotkey.side_effect = lambda action: BookViewerWindow._on_home_hotkey(viewer, action)

    BookViewerWindow._on_home_hotkey(viewer, "settings")
    BookViewerWindow._on_home_hotkey(viewer, "exit")
    assert len(scheduled) == 1
    viewer._open_home_action.assert_not_called()

    viewer.IsEnabled.return_value = True
    scheduled.pop()[0](viewer)
    viewer._open_home_action.assert_called_once_with("exit")


@pytest.mark.parametrize("confirmed", [True, False])
def test_ebook_hotkey_from_reader_preserves_book_until_choice(monkeypatch, confirmed):
    monkeypatch.setattr(book_viewer.wx, "GetTopLevelWindows", lambda: [])
    dialog = Mock()
    dialog.ShowModal.return_value = book_viewer.wx.ID_OK if confirmed else book_viewer.wx.ID_CANCEL
    dialog.GetSelection.return_value = 2
    monkeypatch.setattr(book_viewer.wx, "SingleChoiceDialog", lambda *args: nullcontext(dialog))
    viewer = Mock(_really_exiting=False)
    viewer.homeList.IsShown.return_value = False
    BookViewerWindow._on_home_hotkey(viewer, "ebooks")
    if confirmed:
        viewer._open_ebook_item.assert_called_once_with(2)
    else:
        viewer._open_ebook_item.assert_not_called()
    viewer.unloadCurrentEbook.assert_not_called()


@pytest.mark.parametrize("index", range(len(EBOOK_ITEMS)))
def test_ebook_feature_hotkey_opens_exact_entry_from_reader_or_tray(monkeypatch, index):
    monkeypatch.setattr(book_viewer.wx, "GetTopLevelWindows", lambda: [])
    viewer = Mock(_really_exiting=False)
    viewer.IsEnabled.return_value = True
    viewer.IsIconized.return_value = True
    viewer.homeList.IsShown.return_value = False

    BookViewerWindow._on_ebook_feature_hotkey(viewer, index)

    viewer.Iconize.assert_called_once_with(False)
    viewer.restore_from_tray.assert_called_once_with()
    viewer._open_ebook_item.assert_called_once_with(index)
    viewer.unloadCurrentEbook.assert_not_called()


def test_ebook_feature_hotkey_closes_modal_then_opens_entry(monkeypatch):
    modal = Mock(spec=book_viewer.wx.Dialog)
    modal.IsModal.return_value = modal.IsEnabled.return_value = modal.IsShown.return_value = True
    monkeypatch.setattr(book_viewer.wx, "GetTopLevelWindows", lambda: [modal])
    scheduled = []
    monkeypatch.setattr(book_viewer.wx, "CallLater", lambda delay, fn, *args: scheduled.append((fn, args)))
    viewer = Mock(_really_exiting=False)
    viewer.IsEnabled.return_value = False
    viewer._on_ebook_feature_hotkey.side_effect = lambda index: BookViewerWindow._on_ebook_feature_hotkey(viewer, index)

    BookViewerWindow._on_ebook_feature_hotkey(viewer, 0)

    modal.EndModal.assert_called_once_with(book_viewer.wx.ID_CANCEL)
    viewer._open_ebook_item.assert_not_called()
    modal.IsModal.return_value = False
    viewer.IsEnabled.return_value = True
    scheduled.pop()[0](viewer)
    viewer._open_ebook_item.assert_called_once_with(0)


@pytest.mark.parametrize(
    ("modifiers", "expected_page_turns"),
    [
        (0, 1),
        (book_viewer.wx.MOD_CONTROL | book_viewer.wx.MOD_ALT | book_viewer.wx.MOD_WIN, 0),
    ],
)
def test_modified_space_does_not_navigate_to_next_page(
    modifiers, expected_page_turns
):
    provider = object.__new__(NavigationProvider)
    provider._nav_ctrl = object()
    provider.callback_func = Mock()
    provider.zoom_callback = None
    provider.reader = SimpleNamespace(
        ready=True,
        document=SimpleNamespace(supports_links=lambda: False),
        go_to_next=Mock(),
        go_to_prev=Mock(),
    )
    event = Mock()
    event.GetKeyCode.return_value = book_viewer.wx.WXK_SPACE
    event.GetModifiers.return_value = modifiers

    provider.onKeyUp(event)

    assert provider.reader.go_to_next.call_count == expected_page_turns
    assert provider.callback_func.call_count == expected_page_turns


def test_backspace_does_not_turn_reader_pages_in_content_navigation():
    provider = object.__new__(NavigationProvider)
    provider.reader = SimpleNamespace(ready=True, go_to_prev=Mock())
    provider.view = SimpleNamespace(show_chapter_folder_list=Mock(return_value=True))
    event = SimpleNamespace(KeyCode=book_viewer.wx.WXK_BACK)

    provider.onTextCtrlNavigate(event)

    provider.view.show_chapter_folder_list.assert_not_called()
    provider.reader.go_to_prev.assert_not_called()


def test_backspace_at_first_document_page_returns_to_empty_main_view():
    provider = object.__new__(NavigationProvider)
    provider.reader = SimpleNamespace(ready=True, go_to_prev=Mock(return_value=False))
    provider.view = SimpleNamespace(
        show_chapter_folder_list=Mock(return_value=False),
        unloadCurrentEbook=Mock(),
        contentTextCtrl=SimpleNamespace(SetFocus=Mock()),
    )
    provider.onTextCtrlNavigate(SimpleNamespace(KeyCode=book_viewer.wx.WXK_BACK))
    provider.view.unloadCurrentEbook.assert_not_called()
    provider.view.contentTextCtrl.SetFocus.assert_not_called()


def test_backspace_from_chapter_folder_toc_returns_to_main(monkeypatch):
    viewer = SimpleNamespace(
        tocTreeCtrl=object(),
        navigate_back=Mock(),
        unloadCurrentEbook=Mock(),
    )
    monkeypatch.setattr(book_viewer.wx.Window, "FindFocus", lambda: viewer.tocTreeCtrl)
    event = Mock()
    event.GetKeyCode.return_value = book_viewer.wx.WXK_BACK
    event.HasAnyModifiers.return_value = False
    BookViewerWindow.on_key_press_local(viewer, event)
    viewer.navigate_back.assert_called_once_with()
    viewer.unloadCurrentEbook.assert_not_called()


def test_chapter_content_forward_key_stays_in_chapter():
    provider = object.__new__(NavigationProvider)
    provider.reader = SimpleNamespace(ready=True, go_to_next=Mock())
    provider.view = SimpleNamespace(can_advance_from_chapter_content=lambda: False)
    provider.onTextCtrlNavigate(SimpleNamespace(KeyCode=book_viewer.wx.WXK_RETURN))
    provider.reader.go_to_next.assert_not_called()


def test_repeated_down_arrow_at_chapter_end_stays_in_chapter():
    provider = object.__new__(NavigationProvider)
    provider.reader = SimpleNamespace(current_page=0, go_to_next=Mock())
    provider.view = SimpleNamespace(
        get_line_number=lambda *args: 5,
        get_last_position=lambda: 100,
        get_insertion_point=lambda: 100,
        get_containing_line=lambda position: (90, 100),
        can_advance_from_chapter_content=lambda: False,
    )
    provider._key_press_record = {book_viewer.wx.WXK_DOWN: time.time()}
    provider._auto_navigate(None, book_viewer.wx.WXK_DOWN)
    provider.reader.go_to_next.assert_not_called()


@pytest.mark.parametrize("key,position,bounds", [
    (book_viewer.wx.WXK_UP, 50, (40, 60)),
    (book_viewer.wx.WXK_DOWN, 50, (40, 60)),
])
def test_ordinary_arrow_navigation_avoids_richedit_end_layout(key, position, bounds):
    provider = object.__new__(NavigationProvider)
    provider.reader = SimpleNamespace(current_page=0, go_to_prev=Mock(), go_to_next=Mock())
    provider.view = SimpleNamespace(
        get_insertion_point=lambda: position,
        get_containing_line=lambda value: bounds,
        get_last_position=lambda: 100,
        get_line_number=Mock(side_effect=AssertionError("unexpected RichEdit layout")),
    )
    provider._key_press_record = {}
    provider._auto_navigate(None, key)
    provider.view.get_line_number.assert_not_called()
    provider.reader.go_to_prev.assert_not_called()
    provider.reader.go_to_next.assert_not_called()


class PositionMappingHarness:
    control_to_view_position = BookViewerWindow.control_to_view_position
    view_to_control_position = BookViewerWindow.view_to_control_position
    get_insertion_point = BookViewerWindow.get_insertion_point
    get_containing_line = BookViewerWindow.get_containing_line
    get_line_number = BookViewerWindow.get_line_number


class SetContentHarness(PositionMappingHarness):
    set_content = BookViewerWindow.set_content
    set_content_view_font = BookViewerWindow.set_content_view_font
    set_insertion_point = BookViewerWindow.set_insertion_point

    def __init__(self, content_style):
        self._has_text_zoom = False
        self.content_style = content_style
        self.contentTextCtrl = StyleRecordingTextCtrl()

    def get_content_view_text_style(self, font_size=None):
        assert font_size is None
        return self.content_style


class SliderNavigationHarness:
    onSliderValueChanged = BookViewerWindow.onSliderValueChanged
    onSliderKeyDown = BookViewerWindow.onSliderKeyDown


class TocFocusHarness:
    def __init__(self, insertion_point, reader):
        self.insertion_point = insertion_point
        self.reader = reader
        self.selected_sections = []

    def get_insertion_point(self):
        return self.insertion_point

    def tocTreeSetSelection(self, section):  # noqa: N802
        self.selected_sections.append(section)


class StyleRecordingTextCtrl:
    def __init__(self):
        self.calls = []
        self.value = ""
        self.default_font_result = True

    def Freeze(self):
        self.calls.append(("Freeze",))

    def Thaw(self):
        self.calls.append(("Thaw",))

    def SetDefaultStyle(self, style):
        self.calls.append(("SetDefaultStyle", style))

    def set_all_text_font(self, font):
        self.calls.append(("set_all_text_font", font))
        return True

    def set_default_text_font(self, font):
        self.calls.append(("set_default_text_font", font))
        return self.default_font_result

    def set_all_text_point_size(self, point_size):
        self.calls.append(("set_all_text_point_size", point_size))
        return True

    def SetValue(self, value):
        self.value = value
        self.calls.append(("SetValue", value))

    def GetLastPosition(self):
        return len(self.value)

    def SetStyle(self, start, stop, style):
        self.calls.append(("SetStyle", start, stop, style))

    def ShowPosition(self, pos):
        self.calls.append(("ShowPosition", pos))

    def SetInsertionPoint(self, pos):
        self.calls.append(("SetInsertionPoint", pos))

    def SetFocusFromKbd(self):
        self.calls.append(("SetFocusFromKbd",))


class LineNumberTextCtrl:
    def __init__(self, insertion_point=0):
        self.insertion_point = insertion_point
        self.position_queries = []

    def GetInsertionPoint(self):
        return self.insertion_point

    def PositionToXY(self, pos):
        self.position_queries.append(pos)
        return 0, 0, pos


class ContainingLineTextCtrl:
    def __init__(self, line_start, line_end):
        self.line_start = line_start
        self.line_end = line_end
        self.position_queries = []

    def GetContainingLine(self, pos):
        self.position_queries.append(pos)
        return self.line_start, self.line_end


class FakeFocusEvent:
    def __init__(self):
        self.skipped = False
        self.focused = False

    def Skip(self, skip=True):  # noqa: N802
        self.skipped = skip

    def GetEventObject(self):  # noqa: N802
        return self

    def SetFocus(self):  # noqa: N802
        self.focused = True


def line_bounds(text, pos):
    pos = max(0, min(pos, len(text)))
    start = text.rfind("\n", 0, pos) + 1
    end = text.find("\n", pos)
    if end == -1:
        end = len(text)
    return start, end


def noop(*_args, **_kwargs):
    pass


def make_section(title, start, stop):
    return Section(
        title=title,
        pager=SINGLE_PAGE_DOCUMENT_PAGER,
        text_range=TextRange(start, stop),
    )


def test_toc_focus_syncs_tree_without_moving_single_page_reading_position():
    old_section = make_section("Old", 0, 10)
    current_section = make_section("Current", 40, 80)
    insertion_point = 50

    class FakeReader:
        ready = True
        active_section = old_section

        def __init__(self):
            self.set_active_section_calls = []
            self.document = SimpleNamespace(
                is_single_page_document=lambda: True,
                get_section_at_position=lambda _position: current_section,
            )

        def set_active_section(self, section, update_view=True):
            self.set_active_section_calls.append((section, update_view))
            self.active_section = section

    reader = FakeReader()
    viewer = TocFocusHarness(insertion_point, reader)
    event = FakeFocusEvent()

    BookViewerWindow.onTocTreeFocus(viewer, event)

    assert event.skipped
    assert event.focused
    assert reader.active_section is current_section
    assert reader.set_active_section_calls == [(current_section, False)]
    assert viewer.selected_sections == [current_section]
    assert viewer.insertion_point == insertion_point


def test_position_mapping_handles_non_bmp_rich_edit_offsets():
    text = "\U0001d445a\U0001d446\U0001d447bc"
    position_map = TextCtrlPositionMap(text)

    assert position_map.control_to_view_position(0) == -1
    assert position_map.view_to_control_position(-1) == 0

    expected_control_positions = [1, 3, 4, 6, 8, 9, 10]
    assert [
        position_map.view_to_control_position(position) for position in range(len(text) + 1)
    ] == expected_control_positions

    for view_position, control_position in enumerate(expected_control_positions):
        assert position_map.control_to_view_position(control_position) == view_position

    trailing_sentinel_position = position_map.view_to_control_position(len(text)) + 1
    assert position_map.control_to_view_position(trailing_sentinel_position) == len(text)
    assert position_map.to_text_ctrl_value() == f"\n{text}\n\n\n\n"


def test_line_lookup_uses_clean_text_without_querying_native_control():
    text = "exercise with \U0001d445\U0001d446\U0001d447 before heading\nHeading\nbody"
    heading_start = text.index("Heading")
    non_bmp_before_heading = 3
    control_heading_start = 1 + heading_start + non_bmp_before_heading
    viewer = PositionMappingHarness()
    viewer._text_position_map = TextCtrlPositionMap(text)
    viewer.contentTextCtrl = ContainingLineTextCtrl(
        control_heading_start,
        control_heading_start + len("Heading"),
    )

    assert viewer.get_containing_line(heading_start) == (
        heading_start,
        heading_start + len("Heading"),
    )
    # Native RichEdit line lookup lays out all preceding text and is extremely
    # slow for multi-megabyte documents.  Clean-text lookup avoids that work.
    assert viewer.contentTextCtrl.position_queries == []


@pytest.mark.parametrize("confirm_key", [book_viewer.wx.WXK_TAB, book_viewer.wx.WXK_RETURN])
def test_slider_navigation_waits_for_enter_after_repeated_events(confirm_key):
    class Timer:
        stopped = False

        def Stop(self):
            self.stopped = True

    previous_timer = Timer()
    scheduled = []
    viewer = SliderNavigationHarness()
    viewer._progress_navigation_timer = previous_timer
    viewer._pending_slider_percentage = None
    viewer.readingProgressSlider = SimpleNamespace(GetValue=lambda: 0)
    viewer._schedule_slider_navigation = lambda percentage, **kwargs: scheduled.append(
        (percentage, kwargs)
    )

    for percentage in range(60, 74):
        viewer.onSliderValueChanged(SimpleNamespace(GetInt=lambda p=percentage: p))

    assert viewer._pending_slider_percentage == 73
    assert scheduled == []
    assert not previous_timer.stopped

    enter_event = SimpleNamespace(
        GetKeyCode=lambda: confirm_key,
        Skip=lambda: (_ for _ in ()).throw(AssertionError("Enter must be consumed")),
    )
    viewer.onSliderKeyDown(enter_event)

    assert previous_timer.stopped
    assert scheduled == [(73, {"delay": 1, "start_reading": True})]


def test_get_line_number_uses_raw_caret_when_position_is_omitted():
    viewer = PositionMappingHarness()
    viewer._text_position_map = TextCtrlPositionMap("first line")
    viewer.contentTextCtrl = LineNumberTextCtrl(insertion_point=0)

    assert viewer.get_line_number() == 0
    assert viewer.contentTextCtrl.position_queries == [0]


@pytest.mark.parametrize("default_font_result", [True, False])
def test_set_content_sets_font_before_control_value(default_font_result):
    text = "intro \U0001d445\U0001d446"
    font = object()
    content_style = SimpleNamespace(Font=font)
    viewer = SetContentHarness(content_style)
    viewer.contentTextCtrl.default_font_result = default_font_result

    viewer.set_content(text)

    text_ctrl_value = TextCtrlPositionMap(text).to_text_ctrl_value()
    assert viewer.contentTextCtrl.value == text_ctrl_value
    expected_calls = [
        ("set_default_text_font", font),
        ("SetValue", text_ctrl_value),
    ]
    if not default_font_result:
        expected_calls.append(("set_all_text_font", font))
    expected_calls.append(("SetDefaultStyle", content_style))
    assert viewer.contentTextCtrl.calls[1 : 1 + len(expected_calls)] == expected_calls


def test_set_content_view_font_updates_existing_and_default_text_styles():
    font = object()
    content_style = SimpleNamespace(Font=font)
    viewer = SetContentHarness(content_style)

    viewer.set_content_view_font()

    assert viewer.contentTextCtrl.calls == [
        ("set_default_text_font", font),
        ("set_all_text_font", font),
        ("SetDefaultStyle", content_style),
    ]


class FakeZoomFont:
    def __init__(self, point_size):
        self.point_size = point_size

    def GetPointSize(self):  # noqa: N802
        return self.point_size

    def MakeLarger(self):  # noqa: N802
        return FakeZoomFont(self.point_size + 2)

    def MakeSmaller(self):  # noqa: N802
        return FakeZoomFont(self.point_size - 2)


class ZoomRecordingTextCtrl:
    def __init__(self, point_size=12, default_point_size=11, result=True):
        self.font = FakeZoomFont(point_size)
        self.default_style = SimpleNamespace(Font=FakeZoomFont(default_point_size))
        self.result = result
        self.calls = []

    def GetStyle(self, position, style):  # noqa: N802
        style.Font = self.font
        self.calls.append(("GetStyle", position))
        return True

    def GetDefaultStyle(self):  # noqa: N802
        self.calls.append(("GetDefaultStyle",))
        return self.default_style

    def set_all_text_point_size(self, point_size):
        self.calls.append(("set_all_text_point_size", point_size))
        return self.result


@pytest.mark.parametrize(
    ("direction", "expected_point_size", "expected_has_zoom"),
    [
        (1, 14, True),
        (-1, 10, True),
        (0, 11, False),
    ],
)
def test_text_zoom_changes_only_the_point_size(
    monkeypatch, direction, expected_point_size, expected_has_zoom
):
    text_ctrl = ZoomRecordingTextCtrl()
    viewer = SimpleNamespace(contentTextCtrl=text_ctrl, _has_text_zoom=False)
    announcements = []
    monkeypatch.setattr(book_viewer.wx, "TextAttr", lambda: SimpleNamespace(Font=None))
    monkeypatch.setattr(book_viewer.speech, "announce", announcements.append)

    BookViewerWindow.onTextCtrlZoom(viewer, direction)

    assert text_ctrl.calls[-1] == ("set_all_text_point_size", expected_point_size)
    assert viewer._has_text_zoom is expected_has_zoom
    assert len(announcements) == 1


def test_text_zoom_does_not_announce_when_formatting_fails(monkeypatch):
    text_ctrl = ZoomRecordingTextCtrl(result=False)
    viewer = SimpleNamespace(contentTextCtrl=text_ctrl, _has_text_zoom=False)
    announcements = []
    bells = []
    monkeypatch.setattr(book_viewer.wx, "TextAttr", lambda: SimpleNamespace(Font=None))
    monkeypatch.setattr(book_viewer.speech, "announce", announcements.append)
    monkeypatch.setattr(book_viewer.wx, "Bell", lambda: bells.append(True))

    BookViewerWindow.onTextCtrlZoom(viewer, 1)

    assert viewer._has_text_zoom is False
    assert announcements == []
    assert bells == [True]


@pytest.mark.skipif(sys.platform != "win32", reason="RichEdit is Windows-specific")
@pytest.mark.parametrize(
    ("method_name", "panel_method_name", "value"),
    [
        ("set_all_text_font", "set_all_text_font", object()),
        ("set_default_text_font", "set_default_text_font", object()),
        ("set_all_text_point_size", "set_all_text_point_size", 14),
    ],
)
def test_native_text_formatting_failure_uses_wx_fallback(
    monkeypatch, method_name, panel_method_name, value
):
    ctrl = ContentViewCtrl.__new__(ContentViewCtrl)
    ctrl.panel = SimpleNamespace(**{panel_method_name: lambda _value: False})
    fallback_calls = []
    warnings = []
    monkeypatch.setattr(
        ContentViewCtrlMixin,
        method_name,
        lambda _self, fallback_value: fallback_calls.append(fallback_value) or True,
    )
    monkeypatch.setattr(richedit.log, "warning", lambda *args: warnings.append(args))

    assert getattr(ctrl, method_name)(value)
    assert getattr(ctrl, method_name)(value)
    assert fallback_calls == [value, value]
    assert len(warnings) == 1


@pytest.mark.skipif(sys.platform != "win32", reason="RichEdit is Windows-specific")
@pytest.mark.parametrize(
    ("face_name", "accepted"),
    [
        ("A" * 29 + "\U0001f600", True),
        ("A" * 30 + "\U0001f600", False),
    ],
)
def test_native_font_formatter_counts_face_length_in_utf16_code_units(face_name, accepted):
    native_calls = []
    panel = SimpleNamespace(
        _set_all_text_font=lambda *args: native_calls.append(args) or 1,
        text_ctrl=SimpleNamespace(GetHandle=lambda: 1),
    )
    font = SimpleNamespace(
        IsOk=lambda: True,
        GetFaceName=lambda: face_name,
        GetPointSize=lambda: 12,
        GetWeight=lambda: book_viewer.wx.FONTWEIGHT_NORMAL,
    )

    result = richedit.WNDProcPanel._call_text_font_formatter(panel, panel._set_all_text_font, font)

    assert result is accepted
    assert len(native_calls) == int(accepted)
    if accepted:
        assert native_calls[0][2] == 31


@pytest.mark.parametrize(
    "element_type",
    [
        SemanticElementType.LIST,
        SemanticElementType.TABLE,
        SemanticElementType.QUOTE,
    ],
)
def test_structural_navigation_moves_multiline_elements_to_first_line(monkeypatch, element_type):
    text = "intro\nfirst element line\nsecond element line\noutro\n"
    start = text.index("first element line")
    stop = text.index("\noutro")
    viewer = StructuralNavigationHarness()
    viewer._BookViewerWindow__latest_structured_navigation_position = None
    viewer.insertion_point = 0

    def get_semantic_element(_requested_type, _forward, _anchor):
        return (start, stop), element_type

    viewer.reader = SimpleNamespace(
        ready=True,
        get_semantic_element=get_semantic_element,
    )
    viewer.get_insertion_point = lambda: viewer.insertion_point
    viewer.get_containing_line = lambda pos: line_bounds(text, pos)
    viewer.get_text_by_range = lambda range_start, range_stop: text[range_start:range_stop]
    viewer.set_insertion_point = lambda pos: setattr(viewer, "insertion_point", pos)

    monkeypatch.setattr(book_viewer.speech, "announce", noop)
    monkeypatch.setattr(
        book_viewer.sounds,
        "structured_navigation",
        SimpleNamespace(play=noop),
    )
    monkeypatch.setattr(
        book_viewer.reading_position_change,
        "send",
        noop,
    )

    BookViewerWindow.navigate_to_structural_element(viewer, element_type, True)

    assert viewer.insertion_point == start


def test_empty_href_does_not_reassign_previous_link_target():
    parser = StructuredHtmlParser.from_string(
        """
        <html><body>
            <p>
                <a href="https://one.example">one</a>
                <a href="#empty"></a>
                <span id="empty">target</span>
            </p>
        </body></html>
        """
    )
    text = parser.get_text()
    link_range = next(iter(parser.link_targets))

    assert text[link_range[0] : link_range[1]] == "one"
    assert parser.link_targets[link_range] == "https://one.example"


def test_named_anchor_without_href_is_not_a_semantic_link():
    parser = StructuredHtmlParser.from_string(
        """
        <html><body>
            <p><a name="spot">anchor text</a> <a href="#spot">jump</a></p>
        </body></html>
        """
    )
    text = parser.get_text()

    link_texts = [
        text[start:stop] for start, stop in parser.semantic_elements[SemanticElementType.LINK]
    ]

    assert link_texts == ["jump"]


def test_table_links_without_reliable_targets_are_not_semantic_links():
    parser = StructuredHtmlParser.from_string(
        """
        <html><body>
            <table>
                <tr>
                    <td><a href="https://example.com/table">table link</a></td>
                </tr>
            </table>
        </body></html>
        """
    )

    assert parser.link_targets == {}
    assert SemanticElementType.LINK not in parser.semantic_elements
    assert len(parser.semantic_elements[SemanticElementType.TABLE]) == 1


def test_table_links_do_not_misalign_with_non_rendered_links():
    parser = StructuredHtmlParser.from_string(
        """
        <html><body>
            <table>
                <tr>
                    <td>
                        <a href="https://example.com/hidden">
                            <span style="display:none">hidden</span>
                        </a>
                        <a href="https://example.com/visible">visible link</a>
                    </td>
                </tr>
            </table>
        </body></html>
        """
    )

    assert parser.link_targets == {}
    assert SemanticElementType.LINK not in parser.semantic_elements
