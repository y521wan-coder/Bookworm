import math
import time
import webbrowser
from functools import partial
from pathlib import Path

import wx
import wx.adv

from bookworm import app, config, speech
from bookworm import download_converter, lanzou_cloud, wechat_reader
from bookworm.concurrency import CancellationToken
from bookworm.global_hotkeys import GlobalHotkeys, key_code, reserved_shortcuts
from bookworm.document import (
    ArchiveContainsMultipleDocuments,
    ArchiveContainsNoDocumentsError,
    DocumentRestrictedError,
    DocumentUri,
    DummyDocument,
)
from bookworm.gui.browseable_message import browseable_message
from bookworm.gui.components import AsyncSnakDialog, TocTreeManager
from bookworm.gui.contentview_ctrl import ContentViewCtrl
from bookworm.logger import logger
from bookworm.paths import app_path, fonts_path
from bookworm.reader import (
    DecryptionRequired,
    EBookReader,
    ReaderError,
    ResourceDoesNotExist,
    UnsupportedDocumentError,
    UriResolver,
)
from bookworm.resources import app_icons, sounds
from bookworm.runtime import keep_awake
from bookworm.signals import (
    reader_book_loaded,
    reader_book_unloaded,
    reading_position_change,
    should_auto_navigate_to_next_page,
)
from bookworm.structured_text import (
    SEMANTIC_ELEMENT_OUTPUT_OPTIONS,
    SemanticElementType,
    Style,
    TextRange,
)
from bookworm.utils import gui_thread_safe

from . import recents_manager
from .menubar import BookRelatedMenuIds, BookwormTrayIcon, MenubarProvider
from .navigation import NavigationProvider
from .position_mapping import TextCtrlPositionMap
from .render_view import EmbeddedImageDialog
from .state import StateProvider

log = logger.getChild(__name__)

HOME_ACTION_LABELS = {
    "ebooks": "电子书", "forum": "争渡论坛", "music": "有声音乐",
    "wechat": "微信消息朗读", "downloads": "下载工具", "lanzou": "蓝奏云",
    "recorder": "录音机", "deepseek": "DeepSeek搜索", "settings": "设置", "exit": "退出",
}
HOME_ACTIONS = tuple(HOME_ACTION_LABELS)
HOME_ITEMS = tuple(HOME_ACTION_LABELS.values())
EBOOK_ITEMS = ("打开本地电子书", "打开分张电子书文件夹", "搜索并下载电子书...")
EBOOK_FEATURE_ACTIONS = ("open_local_ebook", "open_chapter_folder", "search_download_ebooks")
FEATURE_ACTION_LABELS = {
    "wechat_repeat_latest": "微信消息最新一条重新朗读一下",
    **dict(zip(EBOOK_FEATURE_ACTIONS, EBOOK_ITEMS)),
}


def _defer_global_hotkey_for_dialog(view, callback):
    """Cancel the active modal layer, then run the latest requested hotkey."""
    modal = next((window for window in reversed(wx.GetTopLevelWindows())
                  if isinstance(window, wx.Dialog) and window.IsModal()
                  and window.IsShown() and window.IsEnabled()), None)
    if modal is not None:
        modal.EndModal(wx.ID_CANCEL)
    if modal is None and view.IsEnabled():
        return False
    view._pending_global_hotkey_action = callback
    if not view.__dict__.get("_global_hotkey_retry_scheduled", False):
        view._global_hotkey_retry_scheduled = True
        wx.CallLater(100, _retry_global_hotkey, view)
    return True


def _retry_global_hotkey(view):
    view._global_hotkey_retry_scheduled = False
    if view._really_exiting:
        view._pending_global_hotkey_action = None
        return
    callback = view.__dict__.get("_pending_global_hotkey_action")
    if callback is None or _defer_global_hotkey_for_dialog(view, callback):
        return
    view._pending_global_hotkey_action = None
    callback()


def _home_reserved_shortcuts():
    # These local shortcuts are handled by controls rather than the menu accelerators.
    reserved = reserved_shortcuts()
    controls = {
        wx.MOD_ALT: ("F4", "Home", "End", "PageUp", "PageDown", "Up", "Down", "Z", "S", "M", "X"),
        wx.MOD_CONTROL: ("A", "C", "V", "X", "Y", "Z", "U", "D", "0", "-", "=", "Enter"),
        wx.MOD_SHIFT: ("F10", "Enter", "Tab"),
    }
    for modifiers, keys in controls.items():
        reserved.update((modifiers, key_code(key)) for key in keys)
    return reserved

# Style to wx TextCtrl Styles
STYLE_TO_WX_TEXT_ATTR_STYLES = {
    Style.BOLD: (wx.TextAttr.SetFontWeight, (wx.FONTWEIGHT_BOLD,)),
    Style.ITALIC: (wx.TextAttr.SetFontStyle, (wx.FONTSTYLE_ITALIC,)),
    Style.MONOSPACED: (wx.TextAttr.SetFontStyle, (wx.FONTSTYLE_ITALIC,)),
    Style.UNDERLINED: (wx.TextAttr.SetFontUnderlined, (True,)),
    Style.STRIKETHROUGH: (
        wx.TextAttr.SetTextEffects,
        (wx.TEXT_ATTR_EFFECT_STRIKETHROUGH,),
    ),
    Style.SUPERSCRIPT: (wx.TextAttr.SetTextEffects, (wx.TEXT_ATTR_EFFECT_SUPERSCRIPT,)),
    Style.SUBSCRIPT: (wx.TextAttr.SetTextEffects, (wx.TEXT_ATTR_EFFECT_SUBSCRIPT,)),
    Style.HIGHLIGHTED: (wx.TextAttr.SetBackgroundColour, (wx.YELLOW,)),
    Style.DISPLAY_1: (wx.TextAttr.SetFontWeight, (800,)),
    Style.DISPLAY_2: (wx.TextAttr.SetFontWeight, (600,)),
    Style.DISPLAY_3: (wx.TextAttr.SetFontWeight, (400,)),
    Style.DISPLAY_4: (wx.TextAttr.SetFontWeight, (200,)),
}


def _get_structural_navigation_speech(text, element_label, element_type):
    is_generic_image = (
        element_type is SemanticElementType.FIGURE and text.strip() == f"[{element_label}]"
    )
    if is_generic_image:
        return element_label, ""
    return _("{text}: {item_type}").format(
        text=text,
        item_type=element_label,
    ), element_label


class ResourceLoader:
    """Loads a document into the view."""

    def __init__(self, view, uri, callback=None):
        self.view = view
        self.callback = callback
        self._cancellation_token = CancellationToken()
        self.init_resolver(uri)

    def init_resolver(self, uri):
        try:
            resolver = UriResolver(uri)
        except ReaderError:
            log.exception(f"Failed to resolve document uri: {uri}", exc_info=True)
            self.view.notify_user(
                _("Failed to open document"),
                _("The document you are trying to open could not be opened in Bookworm."),
                icon=wx.ICON_ERROR,
            )
            return
        if not resolver.should_read_async():
            self.resolve_document(resolver.read_document, uri)
        else:
            AsyncSnakDialog(
                task=partial(resolver.read_document),
                done_callback=lambda fut: self.resolve_document(fut.result, uri),
                dismiss_callback=lambda: self._cancellation_token.request_cancellation() or True,
                message=_("Opening document, please wait..."),
                parent=self.view,
            )

    def resolve_document(self, resolve_doc_func, uri):
        _last_exception = None
        try:
            doc, original_uri = resolve_doc_func()
            if doc is not None:
                self.load(doc, original_uri)
        except DecryptionRequired:
            self.view.decrypt_document(uri)
        except ResourceDoesNotExist as e:
            _last_exception = e
            log.exception("Failed to open file. File does not exist", exc_info=True)
            wx.CallAfter(
                self.view.notify_user,
                "文件已删除",
                "文件已删除或已移动，无法打开。请检查原文件路径。",
                icon=wx.ICON_ERROR,
            )
        except DocumentRestrictedError as e:
            _last_exception = e
            log.exception(
                "Failed to open document. The document is restricted by the author.",
                exc_info=True,
            )
            wx.CallAfter(
                self.view.notify_user,
                # Translators: the title of an error message
                _("Document Restricted"),
                # Translators: the content of an error message
                _("Could not open Document.\nThe document is restricted by the publisher."),
                icon=wx.ICON_ERROR,
            )
        except UnsupportedDocumentError as e:
            _last_exception = e
            log.exception("Unsupported file format", exc_info=True)
            wx.CallAfter(
                self.view.notify_user,
                # Translators: the title of a message shown
                # when the format of the e-book is not supported
                _("Unsupported Document Format"),
                # Translators: the content of a message shown
                # when the format of the e-book is not supported
                _("The format of the given document is not supported by Bookworm."),
                icon=wx.ICON_WARNING,
            )
        except ArchiveContainsNoDocumentsError as e:
            _last_exception = e
            log.exception("Archive contains no documents", exc_info=True)
            wx.CallAfter(
                self.view.notify_user,
                # Translators: the title of an error message
                _("Archive contains no documents"),
                # Translators: the content of an error message
                _("Bookworm cannot open this archive file.\nThe archive contains no documents."),
                icon=wx.ICON_ERROR,
            )
        except ArchiveContainsMultipleDocuments as e:
            log.info("Archive contains multiple documents")
            dlg = wx.SingleChoiceDialog(
                self.view,
                _("Documents"),
                _("Multiple documents found"),
                e.args[0],
                wx.CHOICEDLG_STYLE,
            )
            if dlg.ShowModal() == wx.ID_OK:
                member = dlg.GetStringSelection()
                new_uri = uri.create_copy(view_args={"member": member})
                self.view.open_uri(new_uri)
        except ReaderError as e:
            _last_exception = e
            log.exception("Unsupported file format", exc_info=True)
            wx.CallAfter(
                self.view.notify_user,
                # Translators: the title of an error message
                _("Error Opening Document"),
                # Translators: the content of an error message
                _(
                    "Could not open file\n."
                    "Either the file  has been damaged during download, "
                    "or it has been corrupted in some other way."
                ),
                icon=wx.ICON_ERROR,
            )
        except Exception as e:
            _last_exception = e
            log.exception("Unknown error occurred", exc_info=True)
            wx.CallAfter(
                self.view.notify_user,
                # Translators: the title of an error message
                _("Error Openning Document"),
                # Translators: the content of an error message
                _("Could not open document.\nAn unknown error occurred while loading the file."),
                icon=wx.ICON_ERROR,
            )
        finally:
            if _last_exception is not None:
                wx.CallAfter(self.view.unloadCurrentEbook)
                if uri.view_args.get("from_list"):
                    retval = wx.MessageBox(
                        # Translators: content of a message
                        _(
                            "Failed to open document.\nWould you like to remove its entry from the 'recent documents' and 'pinned documents' lists?"
                        ),
                        # Translators: title of a message box
                        _("Remove from lists?"),
                        style=wx.YES_NO | wx.ICON_WARNING,
                    )
                    if retval == wx.YES:
                        recents_manager.remove_from_recents(uri)
                        recents_manager.remove_from_pinned(uri)
                        self.view.fileMenu.populate_recent_file_list()
                        self.view.fileMenu.populate_pinned_documents_list()
                if app.debug:
                    raise _last_exception

    def load(self, document, original_uri):
        if (document is None) or (self._cancellation_token.is_cancellation_requested()):
            return
        self.view.load_document(document, original_uri)
        if self.callback is not None:
            self.callback()


class BookViewerWindow(wx.Frame, MenubarProvider, StateProvider):
    """The book viewer window."""

    def __init__(self, parent, title):
        wx.Frame.__init__(self, parent, -1, title, name="main_window")
        self._really_exiting = False
        self._tray_icon = None
        self.wx_key_map = {
            wx.WXK_MEDIA_PLAY_PAUSE: "play_pause",
            wx.WXK_MEDIA_NEXT_TRACK: "next",
            wx.WXK_MEDIA_PREV_TRACK: "prev",
        }
        self.setFrameIcon()

        self.reader = EBookReader(self)
        self._book_loaded_handlers = []
        self.createControls()

        self.toolbar = self.CreateToolBar()
        self.toolbar.SetWindowStyle(wx.TB_FLAT | wx.TB_HORIZONTAL | wx.NO_BORDER | wx.TB_TEXT)
        self.statusBar = self.CreateStatusBar()
        self._nav_provider = NavigationProvider(
            ctrl=self.contentTextCtrl,
            reader=self.reader,
            zoom_callback=self.onTextCtrlZoom,
            view=self,
        )

        # Used in continuous reading feature
        self._last_page_turn_time = 0
        self._chapter_folder_continuous_reading = False

        # Bind Events
        self.tocTreeCtrl.Bind(wx.EVT_SET_FOCUS, self.onTocTreeFocus, self.tocTreeCtrl)
        self.tocTreeCtrl.Bind(
            wx.EVT_CONTEXT_MENU,
            self.onChapterFolderContextMenu,
            self.tocTreeCtrl,
        )
        self.Bind(wx.EVT_TREE_ITEM_ACTIVATED, self.onTOCItemClick, self.tocTreeCtrl)
        self.Bind(wx.EVT_TOOL, lambda e: self.onTextCtrlZoom(-1), id=wx.ID_PREVIEW_ZOOM_OUT)
        self.Bind(wx.EVT_TOOL, lambda e: self.onTextCtrlZoom(1), id=wx.ID_PREVIEW_ZOOM_IN)
        self.Bind(
            self.contentTextCtrl.EVT_CARET,
            self.onCaretMoved,
            id=self.contentTextCtrl.GetId(),
        )
        self.Bind(
            wx.EVT_SLIDER,
            self.onSliderValueChanged,
            id=self.readingProgressSlider.GetId(),
        )
        self.readingProgressSlider.Bind(wx.EVT_KEY_DOWN, self.onSliderKeyDown)

        self.Bind(wx.EVT_CHAR_HOOK, self.on_key_press_local)

        self.toc_tree_manager = TocTreeManager(self.tocTreeCtrl)
        # Set status bar text
        # Translators: the text of the status bar when no book is currently open.
        # It is being used also as a label for the page content text area when no book is opened.
        self._no_open_book_status = _("Press (Ctrl + O) to open a document")
        self._has_text_zoom = False
        self._progress_navigation_timer = None
        self._caret_position_save_timer = None
        self._pending_slider_percentage = None
        self.__latest_structured_navigation_position = None
        self.__skip_next_image_earcon_position = None
        self._text_position_map = TextCtrlPositionMap("")
        self.set_status(self._no_open_book_status)
        StateProvider.__init__(self)
        MenubarProvider.__init__(self)
        from bookworm.back_navigation import BackNavigationFilter

        self._back_navigation_filter = BackNavigationFilter(self)
        wx.EvtHandler.AddFilter(self._back_navigation_filter)
        self.Bind(wx.EVT_WINDOW_DESTROY, self._remove_back_navigation_filter)
        self._setup_global_hotkeys()

    def _remove_back_navigation_filter(self, event):
        if event.GetEventObject() is self:
            back_filter = getattr(self, "_back_navigation_filter", None)
            if back_filter is not None:
                wx.EvtHandler.RemoveFilter(back_filter)
                self._back_navigation_filter = None
        event.Skip()

    def _setup_global_hotkeys(self):
        from bookworm.recorder_hotkeys import RecorderHotkeys

        self._recorder_hotkeys = RecorderHotkeys(self)
        self._home_hotkeys = GlobalHotkeys(
            self, config_section="home_hotkeys", actions=HOME_ACTION_LABELS,
            handlers={action: partial(self._on_home_hotkey, action) for action in HOME_ACTIONS},
            title="首页功能", reserved_provider=_home_reserved_shortcuts,
        )
        self._feature_hotkeys = GlobalHotkeys(
            self, config_section="feature_hotkeys",
            actions=FEATURE_ACTION_LABELS,
            handlers={
                "wechat_repeat_latest": wechat_reader.repeat_latest_message,
                **{
                    action: partial(self._on_ebook_feature_hotkey, index)
                    for index, action in enumerate(EBOOK_FEATURE_ACTIONS)
                },
            },
            title="功能细节", reserved_provider=_home_reserved_shortcuts,
        )

    def show_home(self):
        self.readerPanel.Hide()
        self.homeList.Show()
        if self.GetMenuBar() is not None:
            self.SetMenuBar(None)
        self.mainPanel.Layout()
        self._show_home_items()

    def _show_home_items(self):
        self._home_section = "home"
        self.homeList.Set(HOME_ITEMS)
        self.homeList.SetName(f"{app.display_name}首页")
        self.homeList.SetSelection(0)
        self.homeList.SetFocus()

    def _show_ebook_items(self, _event):
        self._home_section = "ebooks"
        self.homeList.Set(EBOOK_ITEMS)
        self.homeList.SetName("电子书")
        self.homeList.SetSelection(0)
        self.homeList.SetFocus()

    def show_reader(self):
        self.homeList.Hide()
        self.readerPanel.Show()
        if self.GetMenuBar() is None:
            self.SetMenuBar(self.menuBar)
        self.mainPanel.Layout()

    def _open_home_action(self, action, event=None):
        handlers = {
            "ebooks": self._show_ebook_items,
            "forum": self.fileMenu.onOpenZdsrForum,
            "music": self.fileMenu.onOpenAudioMusic,
            "wechat": lambda _: wechat_reader.open_wechat_reader(self),
            "downloads": lambda _: download_converter.open_download_converter(self),
            "lanzou": lambda _: lanzou_cloud.open_lanzou_cloud(self),
            "recorder": self._open_recorder,
            "deepseek": self._open_ai_search,
            "settings": self.fileMenu.onPreferences,
            "exit": lambda _: self.request_exit(),
        }
        handlers[action](event)

    def _open_ebook_item(self, index, event=None):
        actions = (self.fileMenu.onOpenEBook, self.fileMenu.onOpenChapterFolder,
                   self.fileMenu.onSearchDownloadBooks)
        actions[index](event)

    def on_home_action(self, event):
        index = self.homeList.GetSelection()
        if self._home_section == "ebooks":
            if 0 <= index < len(EBOOK_ITEMS):
                self._open_ebook_item(index, event)
        elif 0 <= index < len(HOME_ACTIONS):
            self._open_home_action(HOME_ACTIONS[index], event)

    def _on_ebook_context_menu(self, event):
        if self._home_section != "ebooks" or self.homeList.GetSelection() != 2:
            event.Skip()
            return
        menu = wx.Menu()
        favorites_item = menu.Append(wx.ID_ANY, "电子书收藏")
        menu.Bind(wx.EVT_MENU, self.fileMenu.onOpenBookFavorites, favorites_item)
        self.homeList.PopupMenu(menu)
        menu.Destroy()

    def _on_home_hotkey(self, action):
        if self._really_exiting:
            return
        self._home_alt_pressed = False
        if action in ("wechat", "downloads", "lanzou"):
            self._open_home_action(action)
            return
        if _defer_global_hotkey_for_dialog(
            self, lambda: self._on_home_hotkey(action)
        ):
            return
        if action != "exit":
            if self.IsIconized():
                self.Iconize(False)
            self.restore_from_tray()
        if action == "ebooks" and not self.homeList.IsShown():
            # Keep the open reader (including its selection and reading position) in place.
            with wx.SingleChoiceDialog(self, "选择电子书功能", "电子书", EBOOK_ITEMS) as dialog:
                if dialog.ShowModal() != wx.ID_OK:
                    return
                index = dialog.GetSelection()
            self._open_ebook_item(index)
            return
        self._open_home_action(action)

    def _on_ebook_feature_hotkey(self, index):
        if self._really_exiting:
            return
        self._home_alt_pressed = False
        if _defer_global_hotkey_for_dialog(
            self, lambda: self._on_ebook_feature_hotkey(index)
        ):
            return
        if self.IsIconized():
            self.Iconize(False)
        self.restore_from_tray()
        self._open_ebook_item(index)

    def _open_recorder(self, _event):
        try:
            from bookworm.recorder_gui import open_recorder
            open_recorder(self)
        except Exception as exc:
            log.exception("Failed to open recorder")
            wx.MessageBox(str(exc), "无法打开录音机", wx.OK | wx.ICON_ERROR, self)

    def _open_ai_search(self, _event):
        try:
            from bookworm.ai_search_gui import open_ai_search

            open_ai_search(self)
        except Exception as exc:
            log.exception("Failed to open AI search")
            wx.MessageBox(str(exc), "无法打开DeepSeek搜索", wx.OK | wx.ICON_ERROR, self)

    def _on_home_key_down(self, event):
        if event.GetKeyCode() in (wx.WXK_RETURN, wx.WXK_NUMPAD_ENTER) and not event.HasAnyModifiers():
            self.on_home_action(event)
        elif event.GetKeyCode() == wx.WXK_BACK and not event.HasAnyModifiers():
            self.navigate_back()
        elif event.GetKeyCode() == wx.WXK_ESCAPE and not event.HasAnyModifiers() and self._home_section == "ebooks":
            self._show_home_items()
        else:
            event.Skip()

    def _on_home_key(self, event):
        if event.GetKeyCode() == wx.WXK_ALT and not (event.ControlDown() or event.ShiftDown()):
            self._home_alt_pressed = True
            return
        self._home_alt_pressed = False
        if event.GetKeyCode() in (wx.WXK_RETURN, wx.WXK_NUMPAD_ENTER) and not event.HasAnyModifiers():
            self.on_home_action(event)
        elif event.GetKeyCode() == wx.WXK_BACK and not event.HasAnyModifiers():
            self.navigate_back()
        elif event.GetKeyCode() == wx.WXK_ESCAPE and not event.HasAnyModifiers() and self._home_section == "ebooks":
            self._show_home_items()
        else:
            event.Skip()

    def _on_home_key_up(self, event):
        if event.GetKeyCode() == wx.WXK_ALT and self._home_alt_pressed:
            self._home_alt_pressed = False
            wx.CallAfter(self._show_home_alt_menu)
            return
        event.Skip()

    def _show_home_alt_menu(self):
        if not self.homeList.IsShownOnScreen():
            return
        menu = wx.Menu()
        guide = menu.Append(wx.ID_ANY, "软件使用说明")
        menu.Bind(wx.EVT_MENU, self._show_user_guide, guide)
        sounds_item = menu.Append(wx.ID_ANY, "音效文件导入修改")
        menu.Bind(wx.EVT_MENU, self._show_sound_effects, sounds_item)
        hotkeys_item = menu.Append(wx.ID_ANY, "首页功能全局快捷键设置")
        menu.Bind(wx.EVT_MENU, self._show_home_hotkey_settings, hotkeys_item)
        feature_hotkeys_item = menu.Append(wx.ID_ANY, "功能细节全局热键设置")
        menu.Bind(wx.EVT_MENU, self._show_feature_hotkey_settings, feature_hotkeys_item)
        self.homeList.PopupMenu(menu)
        menu.Destroy()

    def _show_home_hotkey_settings(self, _event):
        from bookworm.global_hotkeys_gui import GlobalHotkeySettingsDialog

        if self._home_hotkeys.startup_errors:
            wx.MessageBox("以下快捷键未能注册，请重新设置。\n" + "\n".join(self._home_hotkeys.startup_errors),
                          "首页功能全局快捷键", wx.OK | wx.ICON_WARNING, self)
        with GlobalHotkeySettingsDialog(self, self._home_hotkeys) as dialog:
            dialog.ShowModal()
        self.homeList.SetFocus()

    def _show_feature_hotkey_settings(self, _event):
        from bookworm.global_hotkeys_gui import GlobalHotkeySettingsDialog

        if self._feature_hotkeys.startup_errors:
            wx.MessageBox("以下快捷键未能注册，请重新设置。\n" + "\n".join(self._feature_hotkeys.startup_errors),
                          "功能细节全局热键", wx.OK | wx.ICON_WARNING, self)
        with GlobalHotkeySettingsDialog(self, self._feature_hotkeys) as dialog:
            dialog.ShowModal()
        self.homeList.SetFocus()

    def _show_sound_effects(self, _event):
        from bookworm.feedback_sounds_gui import SoundEffectsDialog

        with SoundEffectsDialog(self) as dialog:
            dialog.ShowModal()
        self.homeList.SetFocus()

    def _show_user_guide(self, _event):
        from bookworm.gui.guide_browser import open_user_guide

        open_user_guide(self)

    def on_key_press_local(self, event: wx.KeyEvent):
        """Handles local (in-focus) key presses via EVT_CHAR_HOOK."""
        keycode = event.GetKeyCode()
        if keycode == wx.WXK_BACK and not event.HasAnyModifiers():
            from bookworm.back_navigation import is_editable_input

            if is_editable_input(wx.Window.FindFocus()):
                event.Skip()
                return
            self.navigate_back()
            return
        if (
            keycode in (wx.WXK_TAB, wx.WXK_RETURN, wx.WXK_NUMPAD_ENTER)
            and wx.Window.FindFocus() == self.readingProgressSlider
            and not event.HasAnyModifiers()
        ):
            self.onSliderKeyDown(event)
            return
        key_name = self.wx_key_map.get(keycode)
        # If global mode is on, only the pynput listener should handle media keys.
        if config.conf["reading"]["enable_global_media_keys"]:
            if key_name:
                log.debug(f"Local media key '{key_name}' ignored; global mode is active.")
            event.Skip()  # Pass all other keys (like Tab) through.
            return
        # --- Local Mode Handling ---
        if key_name:
            tts_service = wx.GetApp().service_handler.get_service("text_to_speech")
            if tts_service:
                log.info(f"Local media key handled: '{key_name}'.")
                actions = {
                    "play_pause": tts_service.pause_or_resume,
                    "next": tts_service.fastforward,
                    "prev": tts_service.rewind,
                }
                actions[key_name]()
            # Consume the event; do not call event.Skip().
        else:
            # Not a media key, so let other controls handle it.
            event.Skip()

    def createControls(self):
        # Now create the Panel to put the other controls on.
        rect = wx.GetClientDisplayRect()
        panel = wx.Panel(self, size=(rect.width * 0.8, rect.height * 0.75))
        self.mainPanel = panel
        reader_panel = wx.Panel(panel)
        self.readerPanel = reader_panel
        self.homeList = wx.ListBox(panel, choices=HOME_ITEMS)
        self.homeList.SetName(f"{app.display_name}首页")
        self._home_section = "home"
        self._home_alt_pressed = False
        self.homeList.Bind(wx.EVT_LISTBOX_DCLICK, self.on_home_action)
        self.homeList.Bind(wx.EVT_CONTEXT_MENU, self._on_ebook_context_menu)
        self.homeList.Bind(wx.EVT_CHAR_HOOK, self._on_home_key)
        self.homeList.Bind(wx.EVT_KEY_DOWN, self._on_home_key_down)
        self.homeList.Bind(wx.EVT_KEY_UP, self._on_home_key_up)

        # Create the book reader controls
        # Translators: the label of the table-of-contents tree
        tocTreeLabel = wx.StaticText(reader_panel, -1, _("Table of Contents"))
        self.tocTreeCtrl = wx.TreeCtrl(
            reader_panel,
            size=(280, 160),
            style=wx.TR_HAS_BUTTONS
            | wx.TR_TWIST_BUTTONS
            | wx.TR_LINES_AT_ROOT
            | wx.TR_FULL_ROW_HIGHLIGHT
            | wx.TR_SINGLE
            | wx.TR_ROW_LINES,
            name="toc_tree",
        )
        self.contentTextCtrl = ContentViewCtrl(
            reader_panel,
            # Translators: the label of the text area which shows the
            # content of the current page
            label=_("Content"),
            size=(200, 160),
            name="content_view",
        )
        self.set_text_view_margins()
        # Translators: label for the reading progress slider
        readingProgressLabel = wx.StaticText(reader_panel, -1, _("Reading progress percentage"))
        self.readingProgressSlider = wx.Slider(
            reader_panel,
            -1,
            style=wx.SL_HORIZONTAL,  # | wx.SL_LABELS
        )
        self.readingProgressSlider.SetTick(5)

        # Use a sizer to layout the controls, stacked horizontally and with
        # a 10 pixel border around each
        mainSizer = wx.BoxSizer(wx.HORIZONTAL)
        lftSizer = wx.BoxSizer(wx.VERTICAL)
        rgtSizer = wx.BoxSizer(wx.VERTICAL)
        rgtBottomSizer = wx.BoxSizer(wx.HORIZONTAL)
        lftSizer.Add(tocTreeLabel, 0, wx.ALL, 5)
        lftSizer.Add(self.tocTreeCtrl, 1, wx.ALL, 5)
        rgtSizer.Add(self.contentTextCtrl.panel, 1, wx.EXPAND | wx.ALL, 3)
        rgtBottomSizer.Add(readingProgressLabel, 1, wx.ALL, 1)
        rgtBottomSizer.Add(self.readingProgressSlider, 1, wx.EXPAND | wx.ALL, 1)
        rgtSizer.Add(rgtBottomSizer, 0, wx.ALL | wx.EXPAND, 4)
        mainSizer.Add(lftSizer, 0, wx.ALL | wx.EXPAND, 10)
        mainSizer.Add(rgtSizer, 1, wx.ALL | wx.EXPAND, 10)
        reader_panel.SetSizer(mainSizer)
        homeSizer = wx.BoxSizer(wx.VERTICAL)
        homeSizer.Add(self.homeList, 1, wx.EXPAND | wx.ALL, 10)
        homeSizer.Add(reader_panel, 1, wx.EXPAND)
        panel.SetSizer(homeSizer)
        self.homeList.Hide()
        panel.Layout()

        # And also use a sizer to manage the size of the panel such
        # that it fills the frame
        sizer = wx.BoxSizer()
        sizer.Add(panel, 1, wx.EXPAND)
        self.SetSizer(sizer)
        self.Fit()
        self.SetSize(wx.Size(1300, 750))
        self.CenterOnScreen(wx.BOTH)

    def finalize_gui_creation(self):
        opendyslexic_font_filename = fonts_path("opendyslexic", "OpenDyslexic-Regular.ttf")
        wx.Font.AddPrivateFont(str(opendyslexic_font_filename))
        self.set_content_view_font()
        self.add_tools()
        self.toolbar.Realize()
        # Process services menubar
        for retval in wx.GetApp().service_handler.process_menubar(self.menuBar):
            if retval is None:
                continue
            menu_order, menu_object, menu_label = retval
            self.registerMenu(menu_order, menu_object, menu_label)
        self.doAddMenus()
        self.SetMenuBar(self.menuBar)
        # Set accelerators for the menu items
        self._set_menu_accelerators()
        if not config.conf["appearance"]["show_application_toolbar"]:
            self.toolbar.Hide()
        self._maximize_on_first_show = config.conf["appearance"]["start_maximized"]
        # XXX sent explicitly to disable items upon startup
        reader_book_unloaded.send(self.reader)
        self.show_home()

    def set_content_view_font(self):
        configured_text_style = self.get_content_view_text_style()
        self.contentTextCtrl.set_default_text_font(configured_text_style.Font)
        self.contentTextCtrl.set_all_text_font(configured_text_style.Font)
        self.contentTextCtrl.SetDefaultStyle(configured_text_style)

    def get_content_view_text_style(self, *, font_size=None):
        finfo = wx.FontInfo().FaceName(config.conf["appearance"]["font_facename"])
        configured_font = wx.Font(finfo)
        font_point_size = (
            font_size if font_size is not None else config.conf["appearance"]["font_point_size"]
        )
        configured_font.SetPointSize(font_point_size)
        if config.conf["appearance"]["use_bold_font"]:
            configured_font.SetWeight(wx.FONTWEIGHT_BOLD)
        base_text_style = self.contentTextCtrl.GetDefaultStyle()
        base_text_style.SetFont(configured_font)
        return base_text_style

    def add_tools(self):
        tsize = (16, 16)
        self.toolbar.SetToolBitmapSize(tsize)
        tool_info = [
            # Translators: the label of a button in the application toolbar
            (0, "open", _("Open"), wx.ID_OPEN),
            (1, "", "", None),
            # Translators: the label of a button in the application toolbar
            (10, "search", _("Search"), wx.ID_FIND),
            # Translators: the label of a button in the application toolbar
            (20, "reading_mode", _("Mode"), BookRelatedMenuIds.changeReadingMode),
            (32, "", "", None),
            # Translators: the label of a button in the application toolbar
            (60, "zoom_out", _("Small"), wx.ID_PREVIEW_ZOOM_OUT),
            # Translators: the label of a button in the application toolbar
            (70, "zoom_in", _("Big"), wx.ID_PREVIEW_ZOOM_IN),
            (71, "", "", None),
        ]
        tool_info.extend(wx.GetApp().service_handler.get_toolbar_items())
        tool_info.sort()
        for pos, imagename, label, ident in tool_info:
            if ident is None:
                self.toolbar.AddSeparator()
                continue
            image = getattr(app_icons, imagename).GetBitmap()
            # Add toolbar item
            self.toolbar.AddTool(ident, label, image)

    def add_load_handler(self, func):
        self._book_loaded_handlers.append(func)

    def invoke_load_handlers(self):
        for func in self._book_loaded_handlers:
            func(self.reader)

    def default_book_loaded_callback(self):
        # The saved document position identifies the last section; reading
        # begins at that section's start only after the user presses Enter.
        if self.reader.document.toc_tree.children:
            self.tocTreeSetSelection(self.reader.active_section)
            self.tocTreeCtrl.SetFocus()
        else:
            # A plain TXT (and some PDFs) has no chapters to select.
            self.contentTextCtrl.SetFocus()

    def load_document(self, document, original_uri=None) -> bool:
        with reader_book_loaded.connected_to(self.book_loaded_handler, sender=self.reader):
            self.reader.set_document(document, original_uri=original_uri)

    @gui_thread_safe
    def book_loaded_handler(self, sender):
        self.show_reader()
        self.invoke_load_handlers()

    def open_uri(self, uri, callback=None):
        # Keep the current book open when a recent file or chapter folder has gone.
        source_path = Path(uri.path)
        if source_path.is_absolute() and not source_path.exists():
            self.notify_user("文件已删除", f"文件已删除或已移动：{source_path}", icon=wx.ICON_ERROR)
            return
        if uri.format != "chapter-folder":
            self._chapter_folder_continuous_reading = False
        self.unloadCurrentEbook()
        ResourceLoader(self, uri, callback=callback or self.default_book_loaded_callback)

    def open_chapter_folder(self, folder):
        self._chapter_folder_continuous_reading = False
        uri = DocumentUri(format="chapter-folder", path=folder, openner_args={})
        self.open_uri(uri, callback=self.show_chapter_folder_list)

    def is_chapter_folder_document(self):
        return self.reader.ready and getattr(
            self.reader.document, "is_chapter_folder", False
        )

    def is_chapter_folder_continuous_reading(self):
        return (
            self.is_chapter_folder_document()
            and self._chapter_folder_continuous_reading
        )

    def can_advance_from_chapter_content(self):
        """Ordinary content navigation never opens the next TXT chapter."""
        return not self.is_chapter_folder_document()

    def show_chapter_folder_list(self):
        if not self.is_chapter_folder_document():
            return False
        self._chapter_folder_continuous_reading = False
        tts_service = wx.GetApp().service_handler.get_service("text_to_speech")
        if tts_service and tts_service.is_reading:
            tts_service.stop_speech(user_requested=True)
        self.tocTreeSetSelection(self.reader.active_section)
        self.tocTreeCtrl.SetFocus()
        self.set_status("章节列表：上下方向键选择，回车打开，菜单键可连续朗读")
        return True

    def _get_selected_chapter_section(self):
        section = self.toc_tree_manager.get_selected_item_data()
        if section is not None and section.is_root:
            section = section.first_child
        return section

    def onChapterFolderContextMenu(self, event):
        if not self.is_chapter_folder_document():
            event.Skip()
            return
        menu = wx.Menu()
        item = menu.Append(wx.ID_ANY, "从当前章节连续阅读")
        menu.Bind(
            wx.EVT_MENU,
            self.onStartChapterFolderContinuousReading,
            id=item.GetId(),
        )
        self.tocTreeCtrl.PopupMenu(menu)
        menu.Destroy()

    def onStartChapterFolderContinuousReading(self, event):
        section = self._get_selected_chapter_section()
        if section is None:
            wx.Bell()
            return
        tts_service = wx.GetApp().service_handler.get_service("text_to_speech")
        if tts_service is None:
            wx.Bell()
            return
        if tts_service.is_reading:
            tts_service.stop_speech(user_requested=True)
        self.reader.active_section = section
        self.reader.go_to_page(section.pager.first, 0)
        self._chapter_folder_continuous_reading = True
        self.contentTextCtrl.SetFocusFromKbd()
        tts_service.play_or_resume()

    def decrypt_document(self, uri):
        if uri.view_args.get("n_attempts"):
            self.notify_user(
                # Translators: title of a message telling the user that they entered an incorrect
                # password for opening the book
                _("Incorrect Password"),
                # Translators: content of a message telling the user that they entered an incorrect
                # password for opening the book
                _(
                    "The password you provided is incorrect.\n"
                    "Please try again with the correct password."
                ),
                icon=wx.ICON_ERROR,
            )
        retval = self.get_password_from_user()
        if retval is None:
            return None
        new_uri = uri.create_copy(view_args={"decryption_key": retval, "n_attempts": "1"})
        return self.open_uri(new_uri)

    def open_document(self, document):
        self.unloadCurrentEbook()
        self.load_document(document)

    def set_content(self, content, set_focus_to_text_ctrl=True):
        self._text_position_map = TextCtrlPositionMap(content)
        self.contentTextCtrl.Freeze()
        if self._has_text_zoom:
            current_style = wx.TextAttr(self.contentTextCtrl.GetDefaultStyle())
            self.contentTextCtrl.GetStyle(0, current_style)
            current_font_size = current_style.Font.GetPointSize()
        else:
            current_font_size = None
        content_style = self.get_content_view_text_style(font_size=current_font_size)
        default_font_set = self.contentTextCtrl.set_default_text_font(content_style.Font)
        self.contentTextCtrl.SetValue(self._text_position_map.to_text_ctrl_value())
        if not default_font_set:
            self.contentTextCtrl.set_all_text_font(content_style.Font)
        self.contentTextCtrl.SetDefaultStyle(content_style)
        self.set_insertion_point(0, set_focus_to_text_ctrl)
        self.contentTextCtrl.Thaw()

    def set_title(self, title):
        self.SetTitle(title)

    def set_status(self, text, statusbar_only=False, *args, **kwargs):
        super().SetStatusText(text, *args, **kwargs)
        if not statusbar_only:
            self.contentTextCtrl.SetControlLabel(text)

    def unloadCurrentEbook(self):
        true_unload_opt = (
            not isinstance(self.reader.document, DummyDocument) and self.reader.document is not None
        )
        self.readingProgressSlider.SetValue(0)
        self.reader.unload()
        self.clear_toc_tree()
        self.set_title(app.display_name)
        self.set_content("")
        if self._has_text_zoom:
            self.onTextCtrlZoom(0, announce=False)
        self.clear_highlight()
        self.set_status(self._no_open_book_status)
        if hasattr(self, "homeList"):
            self.show_home()
        if true_unload_opt:
            sounds.close_document.play()
            # Translators: spoken message when the document has been closed
            speech.announce(_("Document closed."))

    def add_toc_tree(self, tree):
        self.toc_tree_manager.build_tree(tree)

    def tocTreeSetSelection(self, item):
        self.toc_tree_manager.set_selection(item)

    def clear_toc_tree(self):
        self.toc_tree_manager.clear_tree()

    def set_state_on_section_change(self, current):
        self.tocTreeSetSelection(current)
        is_single_page_doc = self.reader.document.is_single_page_document()
        if is_single_page_doc:
            target_pos = self.get_containing_line(current.text_range.start + 1)[0]
            self.set_insertion_point(target_pos)
        if is_single_page_doc:
            sounds.navigation.play()

    def update_reading_progress(self):
        self.readingProgressSlider.Enable(
            config.conf["general"]["show_reading_progress_percentage"]
        )
        if self.reader.document.is_single_page_document():
            char_count = self.get_last_position()
            if char_count == 0:
                return
            current_ratio = self.get_insertion_point() / char_count
        else:
            current_ratio = (self.reader.current_page + 1) / len(self.reader.document)
        percentage_ratio = math.ceil(current_ratio * 100)
        if self._pending_slider_percentage is None:
            self.readingProgressSlider.SetValue(percentage_ratio)
        percentage_display = app.current_language.format_percentage(percentage_ratio / 100)
        # Translators: text of reading progress shown in the status bar
        status_text = _("{percentage} completed").format(percentage=percentage_display)
        if existing_status := self.get_statusbar_text():
            status_text = f"{status_text} {chr(0x00B7)} {existing_status}"
        wx.CallAfter(self.set_status, status_text, statusbar_only=True)

    def onCaretMoved(self, event):
        event.Skip(True)
        if not self.reader.ready:
            return
        clean_position = self.control_to_view_position(event.Position)
        self._process_image_earcon_for_position(clean_position)
        if self._caret_position_save_timer is not None:
            self._caret_position_save_timer.Stop()
        document_info = self.reader.stored_document_info
        self._caret_position_save_timer = wx.CallLater(
            250,
            self._after_caret_moved,
            document_info,
            self.reader.current_page,
            self.reader.view_to_storage_position(clean_position),
        )
        if (
            config.conf["general"]["use_continuous_reading"]
            and event.Position == self.contentTextCtrl.GetLastPosition()
        ):
            # TTS owns page turns while reading, including during a pause.
            # Its selection/highlighting can move the caret to the page end.
            tts_service = wx.GetApp().service_handler.get_service("text_to_speech")
            should_navigate = not (tts_service and tts_service.is_reading) and all(
                retval for _, retval in should_auto_navigate_to_next_page.send(self)
            )
            if should_navigate and self.can_advance_from_chapter_content():
                if (time.monotonic() - self._last_page_turn_time) <= 0.75:
                    return
                self.reader.go_to_next()
                self._last_page_turn_time = time.monotonic()
        wx.CallAfter(keep_awake)

    def _after_caret_moved(self, document_info, page, position):
        self._caret_position_save_timer = None
        if (
            not self.reader.ready
            or document_info is None
            or self.reader.stored_document_info is not document_info
        ):
            return
        try:
            document_info.save_position(page, position)
        except Exception:
            log.exception("Failed to save current position", exc_info=True)
        if self.reader.document.is_single_page_document():
            self.update_reading_progress()

    def _process_image_earcon_for_position(self, position):
        skip_position = getattr(self, "_BookViewerWindow__skip_next_image_earcon_position", None)
        if skip_position is not None:
            self.__skip_next_image_earcon_position = None
            if skip_position == (self.reader.current_page, position):
                return
        if config.conf["reading"][
            "play_image_earcon_when_navigating_text"
        ] and self._is_position_in_or_on_line_with_image(position):
            sounds.image.play()

    def _is_position_in_or_on_line_with_image(self, position):
        if position < 0:
            return False
        line_start, line_stop = self.get_containing_line(position)
        page_key = (id(self.reader.document), self.reader.current_page)
        if getattr(self, "_image_ranges_page_key", None) != page_key:
            self._image_ranges = tuple(self.reader.iter_semantic_ranges_for_elements_of_type(
                SemanticElementType.FIGURE
            ))
            self._image_ranges_page_key = page_key
        for start, stop in self._image_ranges:
            if start < line_stop and stop > line_start:
                return True
        return False

    def onTocTreeFocus(self, event):
        event.Skip(True)
        if not self.reader.ready or not self.reader.document.is_single_page_document():
            return
        insertion_point = self.get_insertion_point()
        condition = (
            self.reader.active_section is not None
            and insertion_point not in self.reader.active_section.text_range
        )
        if condition:
            section = self.reader.document.get_section_at_position(insertion_point)
            self.reader.set_active_section(section, update_view=False)
            self.tocTreeSetSelection(section)
            event.GetEventObject().SetFocus()

    def onTOCItemClick(self, event):
        selectedItem = event.GetItem()
        section = self.tocTreeCtrl.GetItemData(selectedItem)
        if self.is_chapter_folder_document() and section.is_root:
            section = section.first_child
        if section is None:
            return
        if self.is_chapter_folder_document():
            self._chapter_folder_continuous_reading = False
        self.reader.active_section = section
        self.reader.go_to_first_of_section()
        if not self.reader.document.is_single_page_document():
            self.set_insertion_point(0)
        self.contentTextCtrl.SetFocus()

    def set_state_on_page_change(self, page):
        self.set_content(page.get_text())
        if config.conf["general"]["play_pagination_sound"]:
            sounds.pagination.play()
        status_text = self.get_statusbar_text()
        self.set_status(status_text)
        if self.reader.document.is_single_page_document():
            # Translators: label of content text control when the currently opened
            # document is a single page document
            self.contentTextCtrl.SetControlLabel(_("Document content"))
        wx.CallAfter(self.update_reading_progress)

    def navigate_to_structural_element(self, element_type, forward):
        if not self.reader.ready:
            wx.Bell()
            return None
        current_insertion_point = self.get_insertion_point()
        pos = self.reader.get_semantic_element(
            element_type,
            forward,
            current_insertion_point,
        )
        if pos is not None:
            ((start, stop), actual_element_type) = pos
            pos_info = (current_insertion_point, pos)
            if self.__latest_structured_navigation_position == pos_info:
                self.set_insertion_point(stop)
                return self.navigate_to_structural_element(element_type, forward)
            self.__latest_structured_navigation_position = pos_info
            (
                element_label,
                should_speak_whole_text,
                move_to_start_of_line,
            ) = SEMANTIC_ELEMENT_OUTPUT_OPTIONS[actual_element_type]
            text_start, text_stop = (
                self.get_containing_line(start + 1) if should_speak_whole_text else (start, stop)
            )
            text = self.get_text_by_range(text_start, text_stop)
            element_label = _(element_label)
            msg, tts_speech_prefix = _get_structural_navigation_speech(
                text,
                element_label,
                actual_element_type,
            )
            target_position = (
                start if not move_to_start_of_line else self.get_containing_line(start + 1)[0]
            )
            if actual_element_type is SemanticElementType.FIGURE:
                self.__skip_next_image_earcon_position = (
                    self.reader.current_page,
                    target_position,
                )
            self.set_insertion_point(target_position)
            speech.announce(msg, True)
            sounds.structured_navigation.play()
            reading_position_change.send(
                self,
                position=start,
                tts_speech_prefix=tts_speech_prefix,
            )
        else:
            element_label = SEMANTIC_ELEMENT_OUTPUT_OPTIONS[element_type][0]
            if forward:
                msg = _("No next {item}")
            else:
                msg = _("No previous {item}")
            speech.announce(msg.format(item=_(element_label)), True)

    def onTextCtrlZoom(self, direction, announce=True):
        existing_style = wx.TextAttr()
        self.contentTextCtrl.GetStyle(0, existing_style)
        font = existing_style.Font
        size = font.GetPointSize()
        if direction == 1:
            if size > 64:
                return wx.Bell()
            new_point_size = font.MakeLarger().GetPointSize()
            # Translators: a message telling the user that the font size has been increased
            msg = _("The font size has been Increased")
        elif direction == -1:
            if size < 8:
                return wx.Bell()
            new_point_size = font.MakeSmaller().GetPointSize()
            # Translators: a message telling the user that the font size has been decreased
            msg = _("The font size has been decreased")
        else:
            new_point_size = self.contentTextCtrl.GetDefaultStyle().Font.GetPointSize()
            # Translators: a message telling the user that the font size has been reset
            msg = _("The font size has been reset")
        if not self.contentTextCtrl.set_all_text_point_size(new_point_size):
            return wx.Bell()
        self._has_text_zoom = direction != 0
        if announce:
            speech.announce(msg)

    def onSliderValueChanged(self, event):
        target_nav_percentage = event.GetInt()
        self._pending_slider_percentage = target_nav_percentage

    def onSliderKeyDown(self, event):
        if event.GetKeyCode() in (wx.WXK_TAB, wx.WXK_RETURN, wx.WXK_NUMPAD_ENTER):
            if self._progress_navigation_timer is not None:
                self._progress_navigation_timer.Stop()
                self._progress_navigation_timer = None
            target_nav_percentage = self._pending_slider_percentage
            if target_nav_percentage is None:
                target_nav_percentage = self.readingProgressSlider.GetValue()
            self._schedule_slider_navigation(
                target_nav_percentage,
                delay=1,
                start_reading=True,
            )
            return
        event.Skip()

    def navigate_back(self):
        if self.homeList.IsShown():
            if self._home_section == "ebooks":
                self._show_home_items()
            else:
                self.hide_to_tray()
            return

        focused = wx.Window.FindFocus()
        if focused is self.readingProgressSlider:
            self.contentTextCtrl.SetFocus()
        elif focused is self.contentTextCtrl and self.tocTreeCtrl.GetCount() > 1:
            if self.is_chapter_folder_document():
                self.show_chapter_folder_list()
            else:
                self.tocTreeCtrl.SetFocus()
        else:
            self.return_to_home()

    def _schedule_slider_navigation(
        self, target_nav_percentage, delay=150, start_reading=False
    ):
        if self._progress_navigation_timer is not None:
            self._progress_navigation_timer.Stop()
        self._progress_navigation_timer = wx.CallLater(
            delay,
            self._apply_slider_navigation,
            target_nav_percentage,
            start_reading,
        )

    def _apply_slider_navigation(self, target_nav_percentage, start_reading=False):
        self._progress_navigation_timer = None
        self._pending_slider_percentage = None
        if not self.reader.ready:
            return
        if self.reader.document.is_single_page_document():
            pos_percentage = math.floor(self.get_last_position() * (target_nav_percentage / 100))
            # PositionToXY/XYToPosition forces RichEdit to lay out everything
            # preceding the target.  On a large book that can block for seconds.
            # The clean source text already has the exact line boundary.
            target_position = self._text_position_map.text.rfind(
                "\n", 0, max(0, pos_percentage)
            ) + 1
            self.set_insertion_point(target_position, set_focus_to_text_ctrl=False)
        else:
            page_count = len(self.reader.document)
            target_page = min(
                math.floor(page_count * (target_nav_percentage / 100)), page_count - 1
            )
            self.reader.go_to_page(target_page, set_focus_to_text_ctrl=False)
            target_position = 0
        percentage_display = app.current_language.format_percentage(target_nav_percentage / 100)
        reading_position_change.send(
            self,
            position=target_position,
            text_to_announce="",
            start_reading=start_reading,
            tts_speech_prefix=_("Reading progress: {percentage}").format(
                percentage=percentage_display
            ),
        )
        # Loading a different logical page temporarily focuses the text view.
        # Return focus to the slider so another arrow press or held-key repeat
        # can continue adjusting the percentage.
        self.contentTextCtrl.SetFocus()

    def setFrameIcon(self):
        icon_file = app_path(f"{app.name}.ico")
        if icon_file.exists():
            self.SetIcon(wx.Icon(str(icon_file)))

    def set_text_view_margins(self):
        config_margin = round(1000 * (config.conf["appearance"]["text_view_margins"] / 100))
        margins = wx.Point(config_margin, config_margin)
        self.contentTextCtrl.SetMargins(margins)

    def get_password_from_user(self):
        password = wx.GetPasswordFromUser(
            # Translators: the content of a dialog asking the user
            # for the password to decrypt the current e-book
            _(
                "This document is encrypted with a password.\n"
                "You need to provide the password in order to access its content.\n"
                "Please provide the password and press enter."
            ),
            # Translators: the title of a dialog asking the user to enter a password to decrypt the e-book
            _("Enter Password"),
            parent=self,
        )
        return password if password else None

    def highlight_range(self, start, end, foreground=wx.NullColour, background=wx.NullColour):
        line_start = self.get_containing_line(start)[0]
        attr = wx.TextAttr()
        self.contentTextCtrl.GetStyle(self.view_to_control_position(line_start), attr)
        attr.SetBackgroundColour(wx.YELLOW)
        self.contentTextCtrl.SetStyle(
            self.view_to_control_position(start),
            self.view_to_control_position(end),
            attr,
        )

    def clear_highlight(self, start=0, end=-1):
        textCtrl = self.contentTextCtrl
        actual_start = self.view_to_control_position(start)
        actual_end = end if end < 0 else self.view_to_control_position(end)
        if end < 0 or end >= self.get_last_position():
            actual_end = textCtrl.GetLastPosition()
        attr = wx.TextAttr()
        textCtrl.GetStyle(actual_start, attr)
        attr.SetBackgroundColour(textCtrl.BackgroundColour)
        attr.SetTextColour(textCtrl.ForegroundColour)
        textCtrl.SetStyle(actual_start, actual_end, attr)

    def get_statusbar_text(self):
        page = self.reader.get_current_page_object()
        if self.reader.document.is_single_page_document():
            return self.reader.current_book.title
        page_number = page.number
        if self.reader.document.uses_chapter_by_chapter_navigation_model():
            # Translators: the label of the page content text area
            label_msg = "{chapter}"
        else:
            # Translators: the label of the page content text area
            label_msg = _("Page {page} of {total}")
            label_msg = f"{label_msg} " + chr(0x00B7) + " {chapter}"
            if config.conf["general"]["include_page_label"] and (page_label := page.get_label()):
                page_number = f"{page_number} ({page_label})"
        return label_msg.format(
            page=page_number,
            total=len(self.reader.document),
            chapter=page.section.title,
        )

    def unselect_text(self):
        self.contentTextCtrl.SelectNone()

    def get_selection_range(self):
        # WHY: Convert real selection range to a clean range.
        start, end = self.contentTextCtrl.GetSelection()
        # If nothing is selected, start can be -1. Handle this gracefully.
        if start == -1:
            return TextRange(self.get_insertion_point(), self.get_insertion_point())
        return TextRange(
            self.control_to_view_position(start),
            self.control_to_view_position(end),
        )

    def get_containing_line(self, pos):
        """
        Returns the left and right boundaries
        for the line containing the given position.
        """
        text = self._text_position_map.text
        pos = max(0, min(pos, len(text)))
        start = text.rfind("\n", 0, pos) + 1
        stop = text.find("\n", pos)
        if stop < 0:
            stop = len(text)
        return start, stop

    def set_text_direction(self, rtl=False):
        style = self.contentTextCtrl.GetDefaultStyle()
        style.SetAlignment(wx.TEXT_ALIGNMENT_RIGHT if rtl else wx.TEXT_ALIGNMENT_LEFT)
        self.contentTextCtrl.SetDefaultStyle(style)

    def notify_user(self, title, message, icon=wx.ICON_INFORMATION, parent=None):
        return wx.MessageBox(message, title, style=icon, parent=parent or self)

    def notify_invalid_action(self):
        wx.Bell()

    def show_html_dialog(self, markup, title):
        browseable_message(markup, title=title, is_html=True)

    def show_image_dialog(self, image, title, suggested_filename=None):
        with EmbeddedImageDialog(
            self,
            title=title,
            image_io=image,
            suggested_filename=suggested_filename,
        ) as dlg:
            dlg.ShowModal()

    def get_line_number(self, pos=None):
        if pos is None:
            pos = self.get_insertion_point()
        control_pos = self.view_to_control_position(pos)
        __, __, line_number = self.contentTextCtrl.PositionToXY(control_pos)
        return line_number

    def get_start_of_line(self, line_number):
        # WHY: Get the real position from the control, then convert to clean.
        real_pos = self.contentTextCtrl.XYToPosition(0, line_number)
        return max(0, self.control_to_view_position(real_pos))

    def select_text(self, fpos, tpos):
        self.contentTextCtrl.SetFocusFromKbd()
        self.contentTextCtrl.SetSelection(
            self.view_to_control_position(fpos),
            self.view_to_control_position(tpos),
        )

    def set_insertion_point(self, to, set_focus_to_text_ctrl=True):
        actual_position = self.view_to_control_position(to)
        self.contentTextCtrl.ShowPosition(actual_position)
        self.contentTextCtrl.SetInsertionPoint(actual_position)
        if set_focus_to_text_ctrl:
            self.contentTextCtrl.SetFocusFromKbd()

    def apply_text_styles(self, style_info):
        default_style = self.contentTextCtrl.GetDefaultStyle()
        available_styles = set(STYLE_TO_WX_TEXT_ATTR_STYLES).intersection(style_info)
        for style_type in available_styles:
            style = wx.TextAttr()
            attr_func, args = STYLE_TO_WX_TEXT_ATTR_STYLES[style_type]
            if callable(args):
                args = (args(default_style),)
            attr_func(style, *args)
            for start, stop in style_info[style_type]:
                self.contentTextCtrl.SetStyle(
                    self.view_to_control_position(start),
                    self.view_to_control_position(stop),
                    style,
                )

    def get_insertion_point(self):
        return self.control_to_view_position(self.contentTextCtrl.GetInsertionPoint())

    def control_to_view_position(self, pos):
        return self._text_position_map.control_to_view_position(pos)

    def view_to_control_position(self, pos):
        return self._text_position_map.view_to_control_position(pos)

    def get_last_position(self):
        return self._text_position_map.last_position

    def get_text_by_range(self, start, end):
        """Get text by indexes. If end is less than 0 return the text from `start` to the end of the text."""
        return self._text_position_map.get_text_by_range(start, end)

    def get_text_from_user(self, title, label, style=wx.OK | wx.CANCEL | wx.CENTER, value=""):
        dlg = wx.TextEntryDialog(self, label, title, style=style, value=value)
        if dlg.ShowModal() == wx.ID_OK:
            return dlg.GetValue().strip()

    def go_to_webpage(self, url):
        speech.announce(_("Opening page: {url}").format(url=url))
        webbrowser.open_new_tab(url)

    def go_to_position(self, start_pos, end_pos=None):
        if end_pos is None:
            start, end = self.get_containing_line(start_pos)
        else:
            start, end = start_pos, end_pos
        line_text = self.get_text_by_range(start, end)
        self.set_insertion_point(start)
        sounds.navigation.play()
        speech.announce(line_text)

    def is_empty(self):
        return self.get_last_position() <= 0
