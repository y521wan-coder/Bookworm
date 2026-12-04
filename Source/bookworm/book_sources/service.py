# coding: utf-8

from __future__ import annotations

import wx

from bookworm.logger import logger
from bookworm.feedback_sounds import play_cue
from bookworm.background_window import is_alive
from bookworm.service import BookwormService

from .gui import BookSearchDialog, open_favorite_books
from .storage import BookSourceStore, BookSourceValidationError

log = logger.getChild(__name__)


class BookSourceMenu(wx.Menu):
    def __init__(self, service):
        super().__init__()
        self.service = service
        self.import_id = wx.NewIdRef()
        self.restore_id = wx.NewIdRef()
        self.info_id = wx.NewIdRef()
        self.Append(self.import_id, "导入书源...")
        self.Append(self.restore_id, "恢复内置书源")
        self.Append(self.info_id, "查看当前书源信息")
        self.AppendSeparator()
        self.Append(wx.ID_PREFERENCES, "首选项...")
        view = service.view
        view.Bind(wx.EVT_MENU, service.on_import, id=self.import_id)
        view.Bind(wx.EVT_MENU, service.on_restore, id=self.restore_id)
        view.Bind(wx.EVT_MENU, service.on_info, id=self.info_id)


class BookSourceService(BookwormService):
    name = "book_sources"
    has_gui = True

    def __post_init__(self):
        self.store = BookSourceStore()
        self.menu = BookSourceMenu(self)

    def process_menubar(self, menubar):
        return (19, self.menu, "设置(&S)")

    def on_search(self, event):
        dialog = getattr(self.view, "_book_search_window", None)
        if not is_alive(dialog):
            dialog = self.view._book_search_window = BookSearchDialog(self.view, self.store)
        dialog.Show()
        dialog.Raise()

    def on_favorites(self, event):
        open_favorite_books(self.view)

    def on_import(self, event):
        with wx.FileDialog(
            self.view,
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
            play_cue("task_failure")
            wx.MessageBox(str(exc), "导入书源失败", wx.OK | wx.ICON_ERROR, self.view)
            return
        play_cue("book_sources_imported")
        wx.MessageBox(
            f"导入成功：共 {info.total} 个书源，其中 {info.compatible} 个可安全使用。",
            "导入书源",
            wx.OK | wx.ICON_INFORMATION,
            self.view,
        )

    def on_restore(self, event):
        if not self.store.user_path.is_file():
            wx.MessageBox(
                "当前已经在使用内置书源。",
                "恢复内置书源",
                wx.OK | wx.ICON_INFORMATION,
                self.view,
            )
            return
        answer = wx.MessageBox(
            "确定放弃当前导入的书源并恢复软件内置书源吗？",
            "恢复内置书源",
            wx.YES_NO | wx.NO_DEFAULT | wx.ICON_QUESTION,
            self.view,
        )
        if answer != wx.YES:
            return
        try:
            info = self.store.restore_builtin()
        except BookSourceValidationError as exc:
            log.exception("Failed to restore bundled book sources")
            wx.MessageBox(str(exc), "恢复失败", wx.OK | wx.ICON_ERROR, self.view)
            return
        wx.MessageBox(
            f"已恢复内置书源：共 {info.total} 个，其中 {info.compatible} 个可安全使用。",
            "恢复内置书源",
            wx.OK | wx.ICON_INFORMATION,
            self.view,
        )

    def on_info(self, event):
        try:
            info = self.store.inspect()
        except BookSourceValidationError as exc:
            wx.MessageBox(str(exc), "书源信息", wx.OK | wx.ICON_ERROR, self.view)
            return
        source_kind = "用户导入书源" if info.is_custom else "软件内置书源"
        wx.MessageBox(
            f"当前：{source_kind}\n"
            f"总数：{info.total}\n"
            f"启用：{info.enabled}\n"
            f"可安全搜索和下载：{info.compatible}\n\n"
            "说明：为保护电脑安全，含 JavaScript 或其他可执行规则的书源不会运行。",
            "书源信息",
            wx.OK | wx.ICON_INFORMATION,
            self.view,
        )
