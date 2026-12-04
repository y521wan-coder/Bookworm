# coding: utf-8

from __future__ import annotations

import threading
import weakref
from collections import OrderedDict
from concurrent.futures import ThreadPoolExecutor, as_completed
import os
import winreg
from pathlib import Path

import wx

from bookworm import config, speech
from bookworm.gui.accessible_roles import set_reading_role
from bookworm.logger import logger
from bookworm.speechdriver.enumerations import EngineEvent, SynthState
from bookworm.speechdriver.utterance import SpeechUtterance

from .engine import (
    BookDownloadCancelled,
    BookSourceEngine,
    BookSourceError,
    SearchResult,
    filter_readable_results,
    get_explore_categories,
    make_default_filename,
    safe_folder_name,
    search_multiple_sources,
)
from .favorites import FavoriteBookStore, OnlineReadingPositionStore
from .storage import BookSourceStore, BookSourceValidationError

log = logger.getChild(__name__)
reading_positions = OnlineReadingPositionStore()


def _last_read_chapters(results: list[SearchResult]) -> list[str]:
    try:
        return [f"(上次读到){position.chapter_name}" if position else ""
                for position in reading_positions.get_many(results)]
    except Exception:
        log.exception("Could not read online book position")
        return [""] * len(results)


def _favorite_label(result: SearchResult, last_read: str = "") -> str:
    parts = [result.name]
    if last_read:
        parts.append(last_read)
    parts.extend((result.author or "作者未知", result.source_name or "书源未知"))
    return "，".join(parts)


def default_download_folder() -> Path:
    """Use the Windows Downloads known-folder location, including redirection."""
    try:
        with winreg.OpenKey(
            winreg.HKEY_CURRENT_USER,
            r"Software\Microsoft\Windows\CurrentVersion\Explorer\User Shell Folders",
        ) as key:
            value, _ = winreg.QueryValueEx(
                key, "{374DE290-123F-4565-9164-39C4925E467B}"
            )
        folder = Path(os.path.expandvars(value))
        if folder.is_dir():
            return folder
    except OSError:
        pass
    return Path.home() / "Downloads"


class BookSearchDialog(wx.Dialog):
    """Accessible search and download interface for compatible book sources."""

    def __init__(self, parent, store: BookSourceStore):
        super().__init__(
            parent,
            title="搜索并下载电子书",
            style=wx.DEFAULT_DIALOG_STYLE | wx.RESIZE_BORDER,
            size=wx.Size(920, 650),
        )
        self.store = store
        self.favorites = FavoriteBookStore()
        self.sources = []
        self.visible_sources = []
        self.results: list[SearchResult] = []
        self._closed = False
        self._operation_id = 0
        self._cancel_event = threading.Event()
        self._download_in_progress = False
        self._download_progress_message = ""
        self._split_chapters = False
        self._create_controls()
        self._load_sources()
        self.Bind(wx.EVT_CLOSE, self._on_close)
        self.CentreOnParent()

    def _create_controls(self):
        panel = wx.Panel(self)
        outer = wx.BoxSizer(wx.VERTICAL)

        source_row = wx.BoxSizer(wx.HORIZONTAL)
        source_row.Add(wx.StaticText(panel, label="书源分组："), 0, wx.ALIGN_CENTER_VERTICAL)
        self.group_choice = wx.Choice(panel)
        self.group_choice.SetName("书源分组")
        source_row.Add(self.group_choice, 1, wx.RIGHT, 10)
        source_row.Add(wx.StaticText(panel, label="书源："), 0, wx.ALIGN_CENTER_VERTICAL)
        self.source_choice = wx.Choice(panel)
        self.source_choice.SetName("书源")
        source_row.Add(self.source_choice, 2, wx.RIGHT, 10)
        self.import_button = wx.Button(panel, label="导入书源...")
        source_row.Add(self.import_button, 0)
        outer.Add(source_row, 0, wx.EXPAND | wx.ALL, 10)

        category_row = wx.BoxSizer(wx.HORIZONTAL)
        category_row.Add(wx.StaticText(panel, label="书源分类："), 0, wx.ALIGN_CENTER_VERTICAL | wx.RIGHT, 8)
        self.category_choice = wx.Choice(panel)
        self.category_choice.SetName("书源分类，包含完本、玄幻、武侠等")
        category_row.Add(self.category_choice, 1, wx.RIGHT, 8)
        self.browse_button = wx.Button(panel, label="浏览所选分类")
        category_row.Add(self.browse_button, 0)
        outer.Add(category_row, 0, wx.EXPAND | wx.LEFT | wx.RIGHT | wx.BOTTOM, 10)

        search_row = wx.BoxSizer(wx.HORIZONTAL)
        search_row.Add(wx.StaticText(panel, label="书名或作者："), 0, wx.ALIGN_CENTER_VERTICAL)
        self.keyword = wx.TextCtrl(panel, style=wx.TE_PROCESS_ENTER)
        self.keyword.SetName("要搜索的书名或作者")
        search_row.Add(self.keyword, 1)
        outer.Add(search_row, 0, wx.EXPAND | wx.LEFT | wx.RIGHT | wx.BOTTOM, 10)

        self.results_list = wx.ListCtrl(
            panel, style=wx.LC_REPORT | wx.LC_SINGLE_SEL | wx.BORDER_SUNKEN
        )
        self.results_list.SetName("搜索结果")
        self.results_list.InsertColumn(0, "书名", width=220)
        self.results_list.InsertColumn(1, "最新章节", width=260)
        self.results_list.InsertColumn(2, "作者", width=130)
        self.results_list.InsertColumn(3, "书源", width=170)
        self.results_list.InsertColumn(4, "类型", width=100)
        outer.Add(self.results_list, 1, wx.EXPAND | wx.LEFT | wx.RIGHT, 10)

        self.status = wx.StaticText(panel, label="正在读取内置书源...")
        self.status.SetName("状态")
        outer.Add(self.status, 0, wx.EXPAND | wx.ALL, 10)

        button_row = wx.BoxSizer(wx.HORIZONTAL)
        self.cancel_button = wx.Button(panel, label="取消当前任务")
        self.cancel_button.Enable(False)
        close_button = wx.Button(panel, wx.ID_CLOSE, "关闭")
        button_row.Add(self.cancel_button, 0, wx.RIGHT, 8)
        button_row.AddStretchSpacer()
        button_row.Add(close_button, 0)
        outer.Add(button_row, 0, wx.EXPAND | wx.LEFT | wx.RIGHT | wx.BOTTOM, 10)

        panel.SetSizer(outer)
        self.Bind(wx.EVT_CHOICE, self._on_group_changed, self.group_choice)
        self.Bind(wx.EVT_CHOICE, self._on_source_changed, self.source_choice)
        self.Bind(wx.EVT_BUTTON, self._on_browse_category, self.browse_button)
        self.Bind(wx.EVT_TEXT_ENTER, self._on_search, self.keyword)
        self.Bind(wx.EVT_LIST_ITEM_ACTIVATED, self._on_browse_book, self.results_list)
        self.results_list.Bind(wx.EVT_CONTEXT_MENU, self._on_result_context_menu)
        self.Bind(wx.EVT_BUTTON, self._on_cancel, self.cancel_button)
        self.Bind(wx.EVT_BUTTON, self._on_import, self.import_button)
        self.Bind(wx.EVT_BUTTON, self._on_close, close_button)
        self.Bind(wx.EVT_CHAR_HOOK, self._on_char_hook)
        # Native controls such as ListCtrl can keep key events from reaching the dialog.
        for control in (
            self.group_choice, self.source_choice, self.category_choice,
            self.keyword, self.import_button, self.browse_button,
            self.results_list, self.cancel_button, close_button,
        ):
            control.Bind(wx.EVT_KEY_DOWN, self._on_progress_key_down)

    def _load_sources(self):
        try:
            self.sources = self.store.load_sources(compatible_only=True)
            info = self.store.inspect()
        except BookSourceValidationError as exc:
            self.sources = []
            self.status.SetLabel(str(exc))
            return
        groups = sorted(
            {
                str(source.get("bookSourceGroup") or "未分组").strip() or "未分组"
                for source in self.sources
            }
        )
        self.group_choice.Set(["全部分组", *groups])
        self.group_choice.SetSelection(0)
        self._populate_source_choice()
        active_label = "用户导入书源" if info.is_custom else "内置书源"
        self.status.SetLabel(
            f"{active_label}：共 {info.total} 个，启用 {info.enabled} 个，"
            f"其中 {info.compatible} 个可安全搜索和下载。"
        )
        if self.sources:
            self.keyword.SetFocus()

    def _populate_source_choice(self):
        selected_group = self.group_choice.GetStringSelection()
        if not selected_group or selected_group == "全部分组":
            self.visible_sources = list(self.sources)
        else:
            self.visible_sources = [
                source
                for source in self.sources
                if (str(source.get("bookSourceGroup") or "未分组").strip() or "未分组")
                == selected_group
            ]
        labels = ["自动搜索全部书源（推荐）"]
        seen = {}
        for source in self.visible_sources:
            name = str(source.get("bookSourceName") or "未命名书源")
            seen[name] = seen.get(name, 0) + 1
            labels.append(name if seen[name] == 1 else f"{name} ({seen[name]})")
        self.source_choice.Set(labels)
        self.source_choice.SetSelection(0)
        self._populate_category_choice()

    def _populate_category_choice(self):
        source_index = self.source_choice.GetSelection()
        if source_index <= 0:
            self._categories = ["完本", "玄幻", "武侠", "仙侠", "都市", "历史", "科幻", "言情"]
        else:
            source = self.visible_sources[source_index - 1]
            self._categories = list(get_explore_categories(source))
            self._categories.sort(key=lambda item: 0 if "完本" in item.title else 1)
        self.category_choice.Set(["请选择分类", *[
            item if isinstance(item, str) else item.title for item in self._categories
        ]])
        self.category_choice.SetSelection(0)
        self.browse_button.Enable(bool(self._categories))

    def _on_source_changed(self, _event):
        self._populate_category_choice()

    def _on_group_changed(self, event):
        self._populate_source_choice()

    def _set_busy(self, busy: bool):
        self.import_button.Enable(not busy)
        self.group_choice.Enable(not busy)
        self.source_choice.Enable(not busy)
        self.category_choice.Enable(not busy)
        self.browse_button.Enable(not busy and bool(self._categories))
        self.cancel_button.Enable(busy)

    def _begin_operation(self) -> int:
        self._operation_id += 1
        self._cancel_event = threading.Event()
        self._set_busy(True)
        return self._operation_id

    def _is_current(self, operation_id: int) -> bool:
        return not self._closed and operation_id == self._operation_id

    def _on_search(self, event):
        keyword = self.keyword.GetValue().strip()
        source_index = self.source_choice.GetSelection()
        if not keyword:
            if self.category_choice.GetSelection() > 0:
                self._on_browse_category(event)
                return
            wx.MessageBox("请输入要搜索的书名或作者。", "搜索电子书", wx.OK | wx.ICON_INFORMATION, self)
            self.keyword.SetFocus()
            return
        if source_index < 0:
            wx.MessageBox("请选择一个可用书源。", "搜索电子书", wx.OK | wx.ICON_WARNING, self)
            return
        source = None if source_index == 0 else self.visible_sources[source_index - 1]
        operation_id = self._begin_operation()
        self.results = []
        self.results_list.DeleteAllItems()
        self.results_list.SetFocus()
        if source is None:
            self.status.SetLabel(f"正在分批搜索并验证正文：“{keyword}”...")
        else:
            self.status.SetLabel(f"正在使用“{source.get('bookSourceName')}”搜索并验证正文：“{keyword}”...")

        def auto_progress(completed: int, total: int, found: int, source_name: str):
            wx.CallAfter(
                self._show_progress,
                operation_id,
                f"已搜索 {completed}/{total} 个书源，找到 {found} 条；刚完成：{source_name}",
            )

        def auto_results(new_results: list[SearchResult]):
            for offset in range(0, len(new_results), 5):
                wx.CallAfter(
                    self._add_search_results, operation_id, new_results[offset:offset + 5]
                )

        def worker():
            try:
                if source is None:
                    results = search_multiple_sources(
                        self.visible_sources,
                        keyword,
                        cancel_event=self._cancel_event,
                        progress=auto_progress,
                        on_results=auto_results,
                        minimum_results=5,
                        verify_readable=True,
                    )
                else:
                    results = BookSourceEngine(source).search(keyword)
                    results = filter_readable_results(
                        results, cancel_event=self._cancel_event,
                        on_result=lambda result: auto_results([result]),
                        query=keyword,
                    )
            except Exception as exc:
                log.exception("Book-source search failed")
                wx.CallAfter(self._finish_error, operation_id, exc)
            else:
                wx.CallAfter(self._finish_search, operation_id, results)

        threading.Thread(target=worker, name="book-source-search", daemon=True).start()

    def _on_browse_category(self, _event):
        selected = self.category_choice.GetSelection()
        if selected <= 0:
            wx.MessageBox("请先选择要浏览的分类。", "浏览电子书", wx.OK | wx.ICON_INFORMATION, self)
            self.category_choice.SetFocus()
            return
        category = self._categories[selected - 1]
        source_index = self.source_choice.GetSelection()
        if source_index == 0:
            candidates = []
            for source in self.visible_sources:
                matches = [item for item in get_explore_categories(source) if category in item.title]
                if matches:
                    candidates.append((source, matches[0]))
                if len(candidates) >= 12:
                    break
        else:
            candidates = [(self.visible_sources[source_index - 1], category)]
        if not candidates:
            self.status.SetLabel(f"当前书源没有“{category}”的安全分类入口。")
            return
        operation_id = self._begin_operation()
        self.results = []
        self.results_list.DeleteAllItems()
        title = category if isinstance(category, str) else category.title
        self.status.SetLabel(f"正在浏览“{title}”分类，共 {len(candidates)} 个书源...")

        def worker():
            results = []
            failures = []
            def browse_one(source_and_category):
                source, item = source_and_category
                engine = BookSourceEngine(source, timeout=(5, 10), request_attempts=2)
                return engine.explore(item)

            with ThreadPoolExecutor(max_workers=min(4, len(candidates))) as pool:
                futures = [pool.submit(browse_one, item) for item in candidates]
                for completed, future in enumerate(as_completed(futures), 1):
                    if self._cancel_event.is_set():
                        for task in futures:
                            task.cancel()
                        wx.CallAfter(self._finish_error, operation_id, BookDownloadCancelled("任务已取消。"))
                        return
                    try:
                        results.extend(future.result())
                    except Exception as exc:
                        failures.append(str(exc))
                    wx.CallAfter(self._show_progress, operation_id,
                        f"已浏览 {len(results)} 本书，完成 {completed}/{len(candidates)} 个书源。")
            if not results and failures:
                wx.CallAfter(self._finish_error, operation_id, BookSourceError(
                    f"分类浏览失败：{failures[0]}，请更换书源。"))
            else:
                wx.CallAfter(self._finish_search, operation_id, results, "分类浏览")

        threading.Thread(target=worker, name="book-source-explore", daemon=True).start()

    def _finish_search(self, operation_id: int, results: list[SearchResult], action="搜索"):
        if not self._is_current(operation_id):
            return
        if len(self.results) != len(results):
            self.results = []
            self.results_list.DeleteAllItems()
            self._add_search_results(operation_id, results)
        self.status.SetLabel(
            f"{action}完成，共找到 {len(results)} 本书。"
            if results
            else "没有找到可读取正文的结果；可尝试其他书源或检查该书源是否仍有效。"
        )
        self._set_busy(False)
        if results:
            if self.results_list.GetFirstSelected() == -1:
                state = wx.LIST_STATE_SELECTED | wx.LIST_STATE_FOCUSED
                self.results_list.SetItemState(0, state, state)
        else:
            self.keyword.SetFocus()

    def _add_search_results(self, operation_id: int, new_results: list[SearchResult]):
        if not self._is_current(operation_id):
            return
        last_reads = _last_read_chapters(new_results)
        for result, last_read in zip(new_results, last_reads):
            self.results.append(result)
            row = self.results_list.InsertItem(self.results_list.GetItemCount(), result.name)
            self.results_list.SetItem(row, 1, f"{last_read}；最新章节：{result.last_chapter}" if last_read else result.last_chapter)
            self.results_list.SetItem(row, 2, result.author)
            self.results_list.SetItem(row, 3, result.source_name)
            self.results_list.SetItem(row, 4, result.kind)
        if self.results_list.GetFirstSelected() == -1:
            state = wx.LIST_STATE_SELECTED | wx.LIST_STATE_FOCUSED
            self.results_list.SetItemState(0, state, state)
            self.results_list.EnsureVisible(0)
            self.results_list.Update()

    def _finish_error(self, operation_id: int, error: Exception):
        if not self._is_current(operation_id):
            return
        self._set_busy(False)
        if isinstance(error, BookDownloadCancelled):
            self.status.SetLabel("任务已取消。")
            return
        message = str(error) if isinstance(error, BookSourceError) else f"未知错误：{error}"
        self.status.SetLabel(f"操作失败：{message}")
        wx.MessageBox(message, "电子书操作失败", wx.OK | wx.ICON_ERROR, self)

    def _on_browse_book(self, event):
        selected = self.results_list.GetFirstSelected()
        if selected < 0 or selected >= len(self.results):
            return
        from bookworm.background_window import toolbox_window

        dialog = BookChapterDialog(toolbox_window(self) or self, self.results[selected])
        dialog._return_focus = self.results_list
        dialog.Show()
        dialog.Raise()

    def _on_result_context_menu(self, event):
        if self.results_list.GetFirstSelected() < 0:
            return
        menu = wx.Menu()
        favorite_item = menu.Append(wx.ID_ANY, "把这本书加入收藏")
        menu.Bind(wx.EVT_MENU, self._on_add_favorite, favorite_item)
        menu.AppendSeparator()
        split_item = menu.AppendCheckItem(wx.ID_ANY, "按章节分别保存为 TXT")
        split_item.Check(self._split_chapters)
        menu.Bind(wx.EVT_MENU, self._on_toggle_split_chapters, split_item)
        download_item = menu.Append(wx.ID_ANY, "下载这本书...")
        menu.Bind(wx.EVT_MENU, self._on_download, download_item)
        self.results_list.PopupMenu(menu)
        menu.Destroy()

    def _on_add_favorite(self, event):
        selected = self.results_list.GetFirstSelected()
        if selected < 0 or selected >= len(self.results):
            return
        result = self.results[selected]
        try:
            added = self.favorites.add(result)
        except Exception as exc:
            log.exception("Could not save book favorite")
            wx.MessageBox(f"收藏失败：{exc}", "电子书收藏", wx.OK | wx.ICON_ERROR, self)
            return
        message = (f"《{result.name}》收藏成功。" if added
                   else f"《{result.name}》已在电子书收藏中。")
        self.status.SetLabel(message)
        wx.MessageBox(message, "电子书收藏", wx.OK | wx.ICON_INFORMATION, self)
        self.results_list.SetFocus()

    def _on_toggle_split_chapters(self, event):
        self._split_chapters = event.IsChecked()

    def _on_download(self, event):
        selected = self.results_list.GetFirstSelected()
        if selected < 0 or selected >= len(self.results):
            return
        result = self.results[selected]
        saved_folder = config.conf["history"]["book_download_folder"]
        initial_folder = Path(saved_folder) if saved_folder and Path(saved_folder).is_dir() else default_download_folder()
        split_chapters = self._split_chapters
        if split_chapters:
            target = self._choose_chapter_folder(result, initial_folder)
            if target is None:
                return
        else:
            with wx.FileDialog(
                self,
                message="保存电子书",
                defaultDir=str(initial_folder),
                defaultFile=make_default_filename(result),
                wildcard="文本文件 (*.txt)|*.txt",
                style=wx.FD_SAVE | wx.FD_OVERWRITE_PROMPT,
            ) as dialog:
                if dialog.ShowModal() != wx.ID_OK:
                    return
                target = Path(dialog.GetPath())
        config.conf["history"]["book_download_folder"] = str(target.parent)
        config.save()
        operation_id = self._begin_operation()
        self._download_in_progress = True
        self._download_progress_message = f"正在准备下载《{result.name}》..."
        self.SetTitle("任务正在处理")
        self.status.SetLabel(self._download_progress_message)
        cancel_event = self._cancel_event

        def progress(current: int, total: int, chapter_name: str):
            percentage = int(current * 100 / total) if total else 0
            wx.CallAfter(
                self._show_download_progress,
                operation_id,
                f"已下载 {current}/{total} 章（{percentage}%）：{chapter_name}",
            )

        def status(message: str):
            wx.CallAfter(self._show_download_progress, operation_id, message)

        def worker():
            try:
                saved_path = BookSourceEngine(result.source).download(
                    result,
                    target,
                    cancel_event=cancel_event,
                    progress=progress,
                    status=status,
                    split_chapters=split_chapters,
                )
            except Exception as exc:
                log.exception("Book-source download failed")
                wx.CallAfter(
                    self._finish_download_error,
                    operation_id,
                    result.source_name,
                    exc,
                )
            else:
                wx.CallAfter(self._finish_download, operation_id, saved_path)

        threading.Thread(target=worker, name="book-source-download", daemon=True).start()

    def _choose_chapter_folder(self, result, initial_folder):
        while True:
            with wx.DirDialog(
                self,
                message="选择保存书籍文件夹的位置",
                defaultPath=str(initial_folder),
            ) as dialog:
                if dialog.ShowModal() != wx.ID_OK:
                    return None
                parent = Path(dialog.GetPath())
            folder_name = safe_folder_name(result.name)
            while True:
                target = parent / folder_name
                if not target.exists():
                    return target
                wx.MessageBox(
                    f"书籍文件夹“{target}”已存在。请改名，或取消后重新选择保存位置。",
                    "分章下载",
                    wx.OK | wx.ICON_INFORMATION,
                    self,
                )
                with wx.TextEntryDialog(
                    self,
                    "输入新的书籍文件夹名称；取消可重新选择保存位置。",
                    "书籍文件夹已存在",
                    value=folder_name,
                ) as name_dialog:
                    if name_dialog.ShowModal() != wx.ID_OK:
                        initial_folder = parent
                        break
                    folder_name = safe_folder_name(name_dialog.GetValue())

    def _show_progress(self, operation_id: int, message: str):
        if self._is_current(operation_id):
            self.status.SetLabel(message)

    def _show_download_progress(self, operation_id: int, message: str):
        if self._is_current(operation_id):
            self._download_progress_message = message
            self.status.SetLabel(message)
            import re
            match = re.search(r"(\d+)%", message)
            self.SetTitle(f"当前进度 {match.group(1)}%" if match else "任务正在处理")

    def _finish_download_error(
        self, operation_id: int, source_name: str, error: Exception
    ):
        if not self._is_current(operation_id):
            return
        self._download_in_progress = False
        self.SetTitle("搜索并下载电子书")
        self._set_busy(False)
        if isinstance(error, BookDownloadCancelled):
            self._download_progress_message = "下载已取消。"
            self.status.SetLabel(self._download_progress_message)
            return
        from bookworm.feedback_sounds import play_cue
        play_cue("ebook_failure")
        detail = str(error) if isinstance(error, BookSourceError) else f"未知错误：{error}"
        message = (
            f"从书源“{source_name}”下载失败：{detail}\n\n"
            "请选择搜索结果中的其他书源后重试。"
        )
        self._download_progress_message = message
        self.status.SetLabel(f"下载失败：{detail}")
        speech.announce(f"电子书下载失败。{detail}", urgent=True)
        wx.MessageBox(message, "电子书下载失败", wx.OK | wx.ICON_ERROR, self)
        self.results_list.SetFocus()

    def _finish_download(self, operation_id: int, saved_path: Path):
        if not self._is_current(operation_id):
            return
        from bookworm.feedback_sounds import play_cue
        play_cue("ebook_success")
        self._download_in_progress = False
        self.SetTitle("搜索并下载电子书")
        self._set_busy(False)
        self._download_progress_message = f"下载完成：{saved_path}"
        self.status.SetLabel(self._download_progress_message)
        speech.announce(self._download_progress_message, urgent=True)
        wx.MessageBox(
            f"电子书已保存到：\n{saved_path}",
            "下载完成",
            wx.OK | wx.ICON_INFORMATION,
            self,
        )
        self.results_list.SetFocus()

    def _on_cancel(self, event):
        self._cancel_event.set()
        self._download_progress_message = "正在取消，请稍候..."
        self.status.SetLabel(self._download_progress_message)
        self.cancel_button.Enable(False)

    def _on_char_hook(self, event):
        if self._announce_progress_for_key(event):
            return
        if event.GetKeyCode() == wx.WXK_BACK and not event.HasAnyModifiers():
            focused = wx.Window.FindFocus()
            if focused == self.keyword:
                event.Skip()
                return
            if self.results:
                self.keyword.SetFocus()
                self.status.SetLabel("已返回搜索条件；可修改后按回车重新搜索。")
            else:
                self.Close()
            return
        event.Skip()

    def navigate_back(self):
        if self.results:
            self.keyword.SetFocus()
            self.status.SetLabel("已返回搜索条件；可修改后按回车重新搜索。")
        else:
            self.Close()

    def _on_progress_key_down(self, event):
        if self._announce_progress_for_key(event, allow_up=True):
            return
        event.Skip()

    def _announce_progress_for_key(self, event, allow_up=False):
        if not self._download_in_progress or event.HasAnyModifiers():
            return False
        keycode = event.GetKeyCode()
        numpad_keys = {wx.WXK_NUMPAD8, getattr(wx, "WXK_NUMPAD_UP", None)}
        raw_keycode = getattr(event, "GetRawKeyCode", lambda: None)()
        if raw_keycode == 0x68:  # Windows VK_NUMPAD8 with Num Lock on.
            self._speak_download_progress()
            return True
        if keycode not in numpad_keys:
            # With Num Lock off, Windows reports keypad 8 as Up. The extended
            # bit distinguishes the separate arrow cluster from the keypad.
            if keycode != wx.WXK_UP:
                return False
            if not allow_up:
                return False
            raw_flags = getattr(event, "GetRawKeyFlags", lambda: 0)()
            if raw_flags & 0x01000000:
                return False
            # Preserve ordinary Up navigation in controls that report no flags.
            self._speak_download_progress()
            return False
        self._speak_download_progress()
        return True

    def _speak_download_progress(self):
        message = self._download_progress_message or "正在准备下载，请稍候..."
        self.status.SetLabel(message)
        speech.announce(message, urgent=True)

    def _on_import(self, event):
        with wx.FileDialog(
            self,
            message="导入 Legado/阅读书源 JSON",
            wildcard="JSON 书源文件 (*.json)|*.json|所有文件 (*.*)|*.*",
            style=wx.FD_OPEN | wx.FD_FILE_MUST_EXIST,
        ) as dialog:
            if dialog.ShowModal() != wx.ID_OK:
                return
            selected_path = dialog.GetPath()
        try:
            info = self.store.import_file(selected_path)
        except BookSourceValidationError as exc:
            wx.MessageBox(str(exc), "导入书源失败", wx.OK | wx.ICON_ERROR, self)
            return
        self._load_sources()
        wx.MessageBox(
            f"导入成功：共 {info.total} 个书源，其中 {info.compatible} 个可安全使用。",
            "导入书源",
            wx.OK | wx.ICON_INFORMATION,
            self,
        )

    def _on_close(self, event):
        from bookworm.background_window import forget, hide_to_tray

        if isinstance(event, wx.CloseEvent) and event.CanVeto() and hide_to_tray(self, event):
            return
        self._closed = True
        self._operation_id += 1
        self._cancel_event.set()
        if self.IsModal():
            self.EndModal(wx.ID_CLOSE)
        forget(self)
        self.Destroy()


class FavoriteBooksDialog(wx.Dialog):
    """Open saved online books with the existing chapter reader."""

    def __init__(self, parent, store: FavoriteBookStore):
        super().__init__(parent, title="电子书收藏",
                         style=wx.DEFAULT_DIALOG_STYLE | wx.RESIZE_BORDER,
                         size=wx.Size(720, 520))
        self.store = store
        self.favorites = []
        panel = wx.Panel(self)
        layout = wx.BoxSizer(wx.VERTICAL)
        self.books = wx.ListBox(panel)
        self.books.SetName("收藏的电子书")
        layout.Add(self.books, 1, wx.EXPAND | wx.ALL, 10)
        self.status = wx.StaticText(panel, label="")
        layout.Add(self.status, 0, wx.EXPAND | wx.LEFT | wx.RIGHT | wx.BOTTOM, 10)
        close_button = wx.Button(panel, wx.ID_CLOSE, "关闭")
        layout.Add(close_button, 0, wx.ALIGN_RIGHT | wx.LEFT | wx.RIGHT | wx.BOTTOM, 10)
        panel.SetSizer(layout)
        frame = wx.BoxSizer(wx.VERTICAL)
        frame.Add(panel, 1, wx.EXPAND)
        self.SetSizer(frame)
        self.books.Bind(wx.EVT_LISTBOX_DCLICK, self._open_selected)
        self.books.Bind(wx.EVT_CONTEXT_MENU, self._on_context_menu)
        # Windows list boxes handle Enter internally before EVT_KEY_DOWN reaches
        # the control. Intercept it at the dialog, as the chapter list does.
        self.Bind(wx.EVT_CHAR_HOOK, self._on_key)
        self.Bind(wx.EVT_BUTTON, self._really_close, close_button)
        self.Bind(wx.EVT_CLOSE, self._on_close)
        self._reload()
        self.books.SetFocus()

    def _reload(self, selection=0):
        try:
            self.favorites = self.store.list()
        except Exception as exc:
            log.exception("Could not load book favorites")
            wx.MessageBox(f"读取收藏失败：{exc}", "电子书收藏", wx.OK | wx.ICON_ERROR, self)
            self.favorites = []
        results = [item.result for item in self.favorites]
        self.books.Set([_favorite_label(result, last_read)
                        for result, last_read in zip(results, _last_read_chapters(results))])
        self.status.SetLabel(f"共收藏 {len(self.favorites)} 本书。" if self.favorites else "暂无收藏的电子书。")
        if self.favorites:
            self.books.SetSelection(min(selection, len(self.favorites) - 1))

    def _open_selected(self, event):
        index = self.books.GetSelection()
        if index < 0 or index >= len(self.favorites):
            return
        from bookworm.background_window import toolbox_window

        dialog = BookChapterDialog(toolbox_window(self) or self, self.favorites[index].result)
        dialog._return_focus = self.books
        dialog.Show()
        dialog.Raise()

    def _remove_selected(self, event):
        index = self.books.GetSelection()
        if index < 0 or index >= len(self.favorites):
            return
        favorite = self.favorites[index]
        try:
            self.store.remove(favorite.id)
        except Exception as exc:
            log.exception("Could not remove book favorite")
            wx.MessageBox(f"移出收藏失败：{exc}", "电子书收藏", wx.OK | wx.ICON_ERROR, self)
            return
        self._reload(index)
        self.books.SetFocus()

    def _on_context_menu(self, event):
        if self.books.GetSelection() < 0:
            return
        menu = wx.Menu()
        remove_item = menu.Append(wx.ID_ANY, "将这本书移出收藏")
        menu.Bind(wx.EVT_MENU, self._remove_selected, remove_item)
        self.books.PopupMenu(menu)
        menu.Destroy()

    def _on_key(self, event):
        if (wx.Window.FindFocus() == self.books and not event.HasAnyModifiers()
                and event.GetKeyCode() in (wx.WXK_RETURN, wx.WXK_NUMPAD_ENTER)):
            self._open_selected(event)
        else:
            event.Skip()

    def _on_close(self, event):
        from bookworm.background_window import forget, hide_to_tray

        if event.CanVeto() and hide_to_tray(self, event):
            return
        forget(self)
        event.Skip()

    def _really_close(self, event=None):
        from bookworm.background_window import forget

        forget(self)
        self.Destroy()


def open_favorite_books(parent):
    """Open the shared favorites window directly from the main book menu."""
    from bookworm.background_window import is_alive, toolbox_window

    owner = toolbox_window(parent) or parent
    dialog = getattr(owner, "_favorite_books_window", None)
    if not is_alive(dialog):
        dialog = owner._favorite_books_window = FavoriteBooksDialog(owner, FavoriteBookStore())
    else:
        dialog._reload(dialog.books.GetSelection())
    dialog.Show()
    dialog.Raise()


class ChapterContentCache:
    """Share in-flight chapter fetches and retain a few recently selected chapters."""

    def __init__(self, source, cancel_event, capacity=3):
        self.source = source
        self.cancel_event = cancel_event
        self.capacity = capacity
        self._lock = threading.Lock()
        self._contents = OrderedDict()
        self._pending = {}

    def load(self, chapter, on_content=None, on_error=None):
        with self._lock:
            if chapter.url in self._contents:
                content = self._contents[chapter.url]
                self._contents.move_to_end(chapter.url)
                if on_content:
                    wx.CallAfter(on_content, content)
                return
            if chapter.url in self._pending:
                self._pending[chapter.url].append((on_content, on_error))
                return
            self._pending[chapter.url] = [(on_content, on_error)]

        def worker():
            try:
                content = BookSourceEngine(self.source).get_chapter_content(
                    chapter, cancel_event=self.cancel_event
                )
                if not content.strip():
                    raise BookSourceError("该章节没有可阅读的正文，请尝试其他书源。")
                error = None
            except Exception as exc:
                content, error = None, exc
            with self._lock:
                callbacks = self._pending.pop(chapter.url, [])
                if content is not None and not self.cancel_event.is_set():
                    self._contents[chapter.url] = content
                    while len(self._contents) > self.capacity:
                        self._contents.popitem(last=False)
            if self.cancel_event.is_set():
                return
            for success, failure in callbacks:
                if error is None and success:
                    wx.CallAfter(success, content)
                elif error is not None and failure:
                    wx.CallAfter(failure, error)

        threading.Thread(target=worker, name="book-chapter-cache", daemon=True).start()


class BookChapterDialog(wx.Dialog):
    """Browse an online book's complete available table of contents."""

    def __init__(self, parent, result: SearchResult):
        super().__init__(
            parent, title=f"《{result.name}》章节目录",
            style=wx.DEFAULT_DIALOG_STYLE | wx.RESIZE_BORDER,
            size=wx.Size(780, 600),
        )
        self.result = result
        self.chapters = []
        self._closed = False
        self._loading = False
        self._request_id = 0
        self._cancel_event = threading.Event()
        self._content_cache = ChapterContentCache(result.source, self._cancel_event)
        self._prefetch_timer = None
        self._voice_engine = None
        self._voice_request_id = 0
        self._voice_cancel_event = threading.Event()
        self._voice_continuous = False
        self._voice_busy_seen = False
        self._voice_chapter_index = -1
        self._last_read_index = -1
        panel = wx.Panel(self)
        layout = wx.BoxSizer(wx.VERTICAL)
        self.chapter_list = wx.ListBox(panel)
        self.chapter_list.SetName("章节目录")
        layout.Add(self.chapter_list, 1, wx.EXPAND | wx.ALL, 10)
        self.status = wx.StaticText(panel, label="正在读取章节目录...")
        layout.Add(self.status, 0, wx.EXPAND | wx.LEFT | wx.RIGHT | wx.BOTTOM, 10)
        panel.SetSizer(layout)
        frame = wx.BoxSizer(wx.VERTICAL)
        frame.Add(panel, 1, wx.EXPAND)
        self.SetSizer(frame)
        self.chapter_list.Bind(wx.EVT_LISTBOX_DCLICK, self._open_selected_chapter)
        self.chapter_list.Bind(wx.EVT_LISTBOX, self._on_chapter_selected)
        self.chapter_list.Bind(wx.EVT_KEY_DOWN, self._on_chapter_key)
        self.chapter_list.Bind(wx.EVT_CONTEXT_MENU, self._on_chapter_context_menu)
        self.Bind(wx.EVT_CHAR_HOOK, self._on_key)
        self.Bind(wx.EVT_CLOSE, self._on_close)
        self._load_chapters()

    def _load_chapters(self):
        self._loading = True
        self._request_id += 1
        request_id = self._request_id

        def worker():
            try:
                engine = BookSourceEngine(self.result.source)
                _, toc_url = engine.get_book_info(self.result)
                chapters = engine.get_chapters(toc_url, cancel_event=self._cancel_event)
            except Exception as exc:
                wx.CallAfter(self._finish_error, request_id, exc)
            else:
                wx.CallAfter(self._finish_chapters, request_id, chapters)

        threading.Thread(target=worker, name="book-chapter-list", daemon=True).start()

    def _finish_chapters(self, request_id, chapters):
        if self._closed or request_id != self._request_id:
            return
        self._loading = False
        self.chapters = chapters
        try:
            position = reading_positions.get(self.result)
        except Exception:
            log.exception("Could not restore online book position")
            position = None
        last_index = next((index for index, chapter in enumerate(chapters)
                           if position and chapter.url == position.chapter_url), -1)
        if last_index < 0 and position:
            last_index = next((index for index, chapter in enumerate(chapters)
                               if chapter.name == position.chapter_name), -1)
        self._last_read_index = last_index
        self.chapter_list.Set([
            f"(上次读到){chapter.name}" if index == last_index else chapter.name
            for index, chapter in enumerate(chapters)
        ])
        self.status.SetLabel(f"共 {len(chapters)} 章；上下键浏览，回车阅读，菜单键可朗读，退格返回搜索结果。")
        self.chapter_list.SetSelection(max(0, last_index))
        self.chapter_list.SetFocus()
        self._schedule_prefetch()

    def _mark_last_read(self, index):
        previous = self._last_read_index
        if previous != index:
            if 0 <= previous < len(self.chapters):
                self.chapter_list.SetString(previous, self.chapters[previous].name)
            self.chapter_list.SetString(index, f"(上次读到){self.chapters[index].name}")
            self._last_read_index = index

    def _finish_error(self, request_id, error):
        if self._closed or request_id != self._request_id:
            return
        self._loading = False
        self.status.SetLabel(f"读取章节目录失败：{error}")
        wx.MessageBox(str(error), "读取章节目录失败", wx.OK | wx.ICON_ERROR, self)

    def _open_selected_chapter(self, event):
        index = self._selected_chapter_index()
        if self._loading or index < 0 or index >= len(self.chapters):
            return
        self._stop_voice()
        dialog = BookChapterTextDialog(self, self.result,
                                       self.chapters[index], self._content_cache)
        dialog._return_focus = self.chapter_list
        dialog.Show()
        dialog.Raise()

    def _on_chapter_selected(self, event):
        self._schedule_prefetch()
        event.Skip()

    def _schedule_prefetch(self):
        if self._prefetch_timer is not None:
            self._prefetch_timer.Stop()
        self._prefetch_timer = wx.CallLater(250, self._prefetch_selected)

    def _prefetch_selected(self):
        if self._closed:
            return
        index = self._selected_chapter_index()
        if 0 <= index < len(self.chapters):
            self._content_cache.load(self.chapters[index])

    def _selected_chapter_index(self):
        index = self.chapter_list.GetSelection()
        # Some screen readers move the caret without committing ListBox selection.
        if index == wx.NOT_FOUND:
            index = self.chapter_list.GetFocusedItem() if hasattr(self.chapter_list, "GetFocusedItem") else wx.NOT_FOUND
        return index

    def _on_chapter_context_menu(self, event):
        index = self._selected_chapter_index()
        if self._loading or index < 0 or index >= len(self.chapters):
            return
        menu = wx.Menu()
        single = menu.Append(wx.ID_ANY, "用软件的语音库开始朗读")
        continuous = menu.Append(wx.ID_ANY, "从当前章节连续朗读")
        menu.Bind(wx.EVT_MENU, lambda _event: self._start_voice(False), single)
        menu.Bind(wx.EVT_MENU, lambda _event: self._start_voice(True), continuous)
        if self._voice_engine is not None:
            stop = menu.Append(wx.ID_ANY, "停止朗读")
            menu.Bind(wx.EVT_MENU, lambda _event: self._stop_voice(), stop)
        self.chapter_list.PopupMenu(menu)
        menu.Destroy()

    def _start_voice(self, continuous):
        index = self._selected_chapter_index()
        if self._loading or index < 0 or index >= len(self.chapters):
            return
        self._stop_voice()
        service = wx.GetApp().service_handler.get_service("text_to_speech")
        if service is None:
            self.status.SetLabel("当前没有可用的软件语音库。")
            return
        try:
            if service.is_reading and service.is_engine_ready:
                service.stop_speech(user_requested=True)
            engine_class = service.get_engine(service.config_manager["engine"])
            engine = engine_class()
            self._voice_engine = engine
            engine.configure(service.config_manager)
            owner = weakref.ref(self)

            def on_state_changed(sender, state):
                dialog = owner()
                if dialog is not None:
                    wx.CallAfter(dialog._on_voice_state, sender, state)

            engine.bind(EngineEvent.state_changed, on_state_changed)
        except Exception as exc:
            log.exception("Could not start online book speech")
            self._stop_voice()
            self.status.SetLabel(f"语音库启动失败：{exc}")
            return
        self._voice_continuous = continuous
        self._voice_chapter_index = index
        self._load_voice_chapter(index)

    def _load_voice_chapter(self, index):
        self._voice_request_id += 1
        request_id = self._voice_request_id
        chapter = self.chapters[index]
        cancel_event = self._voice_cancel_event
        self._voice_busy_seen = False
        self.chapter_list.SetSelection(index)
        self.status.SetLabel(f"正在读取第 {index + 1}/{len(self.chapters)} 章：{chapter.name}")

        def worker():
            try:
                content = BookSourceEngine(self.result.source).get_chapter_content(
                    chapter, cancel_event=cancel_event
                )
                if not content.strip():
                    raise BookSourceError("该章节没有可朗读的正文，请尝试其他书源。")
            except Exception as exc:
                wx.CallAfter(self._voice_error, request_id, exc)
            else:
                wx.CallAfter(self._speak_voice_chapter, request_id, chapter.name, content)

        threading.Thread(target=worker, name="book-chapter-voice", daemon=True).start()

    def _speak_voice_chapter(self, request_id, title, content):
        if self._closed or request_id != self._voice_request_id or self._voice_engine is None:
            return
        utterance = SpeechUtterance()
        utterance.add_text(title)
        utterance.add_pause(300)
        for paragraph in content.splitlines():
            if paragraph.strip():
                utterance.add_text(paragraph)
                utterance.add_pause(250)
        self.status.SetLabel(f"正在朗读第 {self._voice_chapter_index + 1}/{len(self.chapters)} 章：{title}")
        try:
            self._voice_engine.speak(utterance)
        except Exception as exc:
            self._voice_error(request_id, exc)
            return
        try:
            reading_positions.save(self.result, self.chapters[self._voice_chapter_index])
            self._mark_last_read(self._voice_chapter_index)
        except Exception:
            log.exception("Could not save spoken chapter position")

    def _on_voice_state(self, sender, state):
        if self._closed or sender is not self._voice_engine:
            return
        if state is SynthState.busy:
            self._voice_busy_seen = True
        elif state is SynthState.ready and self._voice_busy_seen:
            self._voice_busy_seen = False
            if self._voice_continuous and self._voice_chapter_index + 1 < len(self.chapters):
                self._voice_chapter_index += 1
                self._load_voice_chapter(self._voice_chapter_index)
            else:
                self._stop_voice()
                self.status.SetLabel("朗读结束；上下键选择章节，菜单键可再次朗读。")

    def _voice_error(self, request_id, error):
        if self._closed or request_id != self._voice_request_id:
            return
        self._stop_voice()
        self.status.SetLabel(f"朗读失败：{error}")

    def _stop_voice(self):
        self._voice_request_id += 1
        self._voice_cancel_event.set()
        self._voice_cancel_event = threading.Event()
        engine = self._voice_engine
        self._voice_engine = None
        self._voice_busy_seen = False
        if engine is not None:
            try:
                engine.stop()
            except Exception:
                log.exception("Could not stop online book speech")
            finally:
                engine.close()

    def _on_chapter_key(self, event):
        if not event.HasAnyModifiers() and event.GetKeyCode() in (wx.WXK_RETURN, wx.WXK_NUMPAD_ENTER):
            self._open_selected_chapter(event)
        else:
            event.Skip()

    def navigate_back(self):
        from bookworm.background_window import forget, hide_to_tray, is_alive

        focus = getattr(self, "_return_focus", None)
        if not hide_to_tray(self):
            self._really_close()
            return
        if is_alive(focus):
            previous = wx.GetTopLevelParent(focus)
            if is_alive(previous):
                forget(previous)
                previous.Show()
                previous.Raise()
                wx.CallAfter(focus.SetFocus)

    def _on_key(self, event):
        if not event.HasAnyModifiers():
            key = event.GetKeyCode()
            if key == wx.WXK_BACK:
                self.navigate_back()
                return
            if key in (wx.WXK_RETURN, wx.WXK_NUMPAD_ENTER):
                self._open_selected_chapter(event)
                return
        event.Skip()

    def _on_close(self, event):
        from bookworm.background_window import forget, hide_to_tray

        if event.CanVeto() and hide_to_tray(self, event):
            return
        self._closed = True
        if self._prefetch_timer is not None:
            self._prefetch_timer.Stop()
        self._cancel_event.set()
        self._stop_voice()
        self._request_id += 1
        if self.IsModal():
            self.EndModal(wx.ID_CLOSE)
        else:
            forget(self)
            self.Destroy()

    def _really_close(self):
        from bookworm.background_window import is_alive

        focus = getattr(self, "_return_focus", None)
        if self._prefetch_timer is not None:
            self._prefetch_timer.Stop()
        self._closed = True
        self._cancel_event.set()
        self._stop_voice()
        self._request_id += 1
        from bookworm.background_window import forget

        forget(self)
        self.Destroy()
        if is_alive(focus):
            wx.CallAfter(focus.SetFocus)


class BookChapterTextDialog(wx.Dialog):
    """Read one online chapter and return to the selected chapter in the list."""

    def __init__(self, parent, result: SearchResult, chapter, content_cache=None):
        super().__init__(
            parent, title=f"《{result.name}》{chapter.name}",
            style=wx.DEFAULT_DIALOG_STYLE | wx.RESIZE_BORDER,
            size=wx.Size(820, 650),
        )
        self._closed = False
        self._cancel_event = threading.Event()
        self.result = result
        self.chapter = chapter
        panel = wx.Panel(self)
        layout = wx.BoxSizer(wx.VERTICAL)
        self.text = wx.TextCtrl(panel, style=wx.TE_MULTILINE | wx.TE_READONLY)
        self.text.SetName(f"{chapter.name}正文")
        # This is a reading document, while the native edit control keeps
        # selection, copying and line-by-line keyboard navigation intact.
        set_reading_role(self.text, wx.ROLE_SYSTEM_DOCUMENT, suppress_readonly=True)
        self.text.SetValue("正在加载正文，请稍候...")
        layout.Add(self.text, 1, wx.EXPAND | wx.ALL, 10)
        self.status = wx.StaticText(panel, label="正在读取正文...")
        layout.Add(self.status, 0, wx.EXPAND | wx.LEFT | wx.RIGHT | wx.BOTTOM, 10)
        panel.SetSizer(layout)
        frame = wx.BoxSizer(wx.VERTICAL)
        frame.Add(panel, 1, wx.EXPAND)
        self.SetSizer(frame)
        self.Bind(wx.EVT_CHAR_HOOK, self._on_key)
        self.Bind(wx.EVT_CLOSE, self._on_close)

        if content_cache is None:
            content_cache = ChapterContentCache(result.source, self._cancel_event)
        content_cache.load(chapter, self._finish_content, self._finish_error)

    def _finish_content(self, content):
        if self._closed:
            return
        self.text.SetValue(content)
        self.text.SetInsertionPoint(0)
        try:
            reading_positions.save(self.result, self.chapter)
            parent = self.GetParent()
            if isinstance(parent, BookChapterDialog):
                parent._mark_last_read(parent.chapters.index(self.chapter))
        except Exception:
            log.exception("Could not save online chapter position")
        self.status.SetLabel("退格返回章节目录。")
        self.text.SetFocus()

    def _finish_error(self, error):
        if self._closed:
            return
        self.status.SetLabel(f"读取正文失败：{error}")
        self.text.SetValue(f"读取正文失败：{error}")
        wx.MessageBox(str(error), "读取正文失败", wx.OK | wx.ICON_ERROR, self)

    def _on_key(self, event):
        if not event.HasAnyModifiers() and event.GetKeyCode() == wx.WXK_BACK:
            self._really_close()
        else:
            event.Skip()

    def navigate_back(self):
        self._really_close()

    def _on_close(self, event):
        from bookworm.background_window import forget, hide_to_tray

        if event.CanVeto() and hide_to_tray(self, event):
            return
        self._closed = True
        self._cancel_event.set()
        if self.IsModal():
            self.EndModal(wx.ID_CLOSE)
        else:
            forget(self)
            self.Destroy()

    def _really_close(self):
        from bookworm.background_window import is_alive

        focus = getattr(self, "_return_focus", None)
        self._closed = True
        self._cancel_event.set()
        from bookworm.background_window import forget

        forget(self)
        self.Destroy()
        if is_alive(focus):
            wx.CallAfter(focus.SetFocus)
