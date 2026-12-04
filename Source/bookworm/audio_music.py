# coding: utf-8
"""Search music, manage LX source scripts, and hand audio to Windows."""

from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import threading
from dataclasses import dataclass
from pathlib import Path
from urllib.parse import urlparse

import requests
import wx

from bookworm import paths
from bookworm.feedback_sounds import play_cue
from bookworm.local_music import LocalMusicDialog, play_order
from bookworm.background_window import forget, hide_to_tray, is_alive, toolbox_window

SEARCH_URL = "https://music.163.com/api/search/get"
CATALOG_URL = "https://music.163.com/api/"
MAX_SCRIPT_SIZE = 2 * 1024 * 1024


@dataclass(frozen=True)
class Song:
    name: str
    singer: str
    album: str
    song_id: str


@dataclass(frozen=True)
class BrowseEntry:
    name: str
    kind: str
    entry_id: str
    subtitle: str = ""


def _catalog_get(path: str, params: dict | None = None) -> dict:
    response = requests.get(
        CATALOG_URL + path, params=params,
        headers={"User-Agent": "Mozilla/5.0", "Referer": "https://music.163.com/"},
        timeout=15,
    )
    response.raise_for_status()
    data = response.json()
    if not isinstance(data, dict) or data.get("code") != 200:
        raise RuntimeError("音乐目录暂时无法使用。")
    return data


def _song_from_item(item: dict) -> Song:
    artists = item.get("artists") or item.get("ar") or []
    album = item.get("album") or item.get("al") or {}
    return Song(
        str(item.get("name") or "未命名"),
        "、".join(str(a.get("name") or "") for a in artists if isinstance(a, dict)),
        str(album.get("name") or "") if isinstance(album, dict) else "",
        str(item["id"]),
    )


def browse_categories() -> list[BrowseEntry]:
    data = _catalog_get("playlist/catalogue")
    groups = data.get("categories") or {}
    return [
        BrowseEntry(f"{groups.get(str(item.get('category')), '其他')}：{item['name']}", "category", item["name"],
                    f"约 {item.get('resourceCount', 0)} 个歌单")
        for item in data.get("sub") or []
        if isinstance(item, dict) and item.get("name")
    ]


def browse_entry(entry: BrowseEntry, offset: int = 0) -> tuple[str, list[BrowseEntry] | list[Song]]:
    if entry.kind == "category":
        data = _catalog_get("playlist/list", {"cat": entry.entry_id, "order": "hot", "limit": 30, "offset": offset})
        return "playlists", [
            BrowseEntry(str(item.get("name") or "未命名歌单"), "playlist", str(item["id"]),
                        f"{item.get('trackCount', 0)} 首")
            for item in data.get("playlists") or [] if isinstance(item, dict) and item.get("id")
        ]
    if entry.kind == "artist_list":
        data = _catalog_get("artist/list", {"limit": 30, "offset": offset})
        artists = [
            BrowseEntry(str(item.get("name") or "未命名歌手"), "artist", str(item["id"]),
                        f"{item.get('musicSize', 0)} 首")
            for item in data.get("artists") or [] if isinstance(item, dict) and item.get("id")
        ]
        if artists and data.get("more"):
            artists.append(BrowseEntry("加载更多歌手...", "more_artists", ""))
        return "artists", artists
    if entry.kind == "artist":
        data = _catalog_get("artist/" + entry.entry_id)
        return "songs", [_song_from_item(item) for item in data.get("hotSongs") or [] if isinstance(item, dict) and item.get("id")]
    if entry.kind == "playlist":
        data = _catalog_get("v6/playlist/detail", {"id": entry.entry_id})
        playlist = data.get("playlist") or {}
        ids = [item.get("id") for item in playlist.get("trackIds") or [] if isinstance(item, dict) and item.get("id")]
        songs = []
        for start in range(0, min(len(ids), 300), 100):
            details = _catalog_get("song/detail", {"ids": json.dumps(ids[start:start + 100])})
            songs.extend(_song_from_item(item) for item in details.get("songs") or [] if isinstance(item, dict) and item.get("id"))
        return "songs", songs
    raise ValueError("未知的浏览项目。")


def search_songs(keyword: str) -> list[Song]:
    keyword = keyword.strip()
    if not keyword:
        return []
    response = requests.get(
        SEARCH_URL,
        params={"s": keyword, "type": 1, "limit": 30},
        headers={"User-Agent": "Mozilla/5.0"},
        timeout=15,
    )
    response.raise_for_status()
    result = response.json().get("result") or {}
    return [_song_from_item(item) for item in result.get("songs") or [] if isinstance(item, dict) and item.get("id")]


def _safe_name(value: str) -> str:
    return re.sub(r'[<>:"/\\|?*\x00-\x1f]', "_", value).strip(" .")[:120] or "音频"


class MusicSources:
    def __init__(self):
        self.builtin = paths.resources_path("music_sources")
        self.user = paths.data_path("music_sources")
        self.user.mkdir(parents=True, exist_ok=True)

    def list(self) -> list[Path]:
        sources = {}
        for folder in (self.builtin, self.user):
            if folder.is_dir():
                for file in sorted(folder.glob("*.js")):
                    sources[file.name] = file
        return list(sources.values())

    def import_file(self, selected: str) -> Path:
        src = Path(selected)
        if src.suffix.lower() != ".js" or not src.is_file() or src.stat().st_size > MAX_SCRIPT_SIZE:
            raise ValueError("请选择小于 2 MiB 的洛雪音乐源 .js 文件。")
        data = src.read_bytes()
        if b"globalThis.lx" not in data or b"EVENT_NAMES" not in data:
            raise ValueError("文件不是可识别的洛雪音乐源。")
        target = self.user / _safe_name(src.stem)
        target = target.with_suffix(".js")
        temp = target.with_suffix(".tmp")
        temp.write_bytes(data)
        temp.replace(target)
        return target


class MusicLibrary:
    def __init__(self):
        self.path = paths.data_path("music_library.json")

    def load(self) -> list[Song]:
        try:
            data = json.loads(self.path.read_text(encoding="utf-8"))
            return [Song(**item) for item in data if isinstance(item, dict)]
        except (OSError, ValueError, TypeError, KeyError):
            return []

    def save(self, songs: list[Song]):
        temp = self.path.with_suffix(".tmp")
        temp.write_text(json.dumps([song.__dict__ for song in songs], ensure_ascii=False), encoding="utf-8")
        temp.replace(self.path)


def resolve_url(script: Path, song: Song, lossless: bool = False) -> str:
    node = Path(sys.executable).parent / "_internal" / "node.exe"
    if not node.is_file():
        found = shutil.which("node")
        if not found:
            raise RuntimeError("缺少音乐源运行环境 Node.js。")
        node = Path(found)
    bridge = paths.resources_path("music_source_bridge.js")
    payload = {"script": script.read_text(encoding="utf-8-sig"), "song": song.__dict__, "lossless": lossless}
    completed = subprocess.run(
        [str(node), "--permission", f"--allow-fs-read={bridge}", "--allow-net", str(bridge)],
        input=json.dumps(payload, ensure_ascii=False), text=True, capture_output=True,
        timeout=30, encoding="utf-8", creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
    )
    try:
        result = json.loads(completed.stdout.strip().splitlines()[-1])
    except (IndexError, ValueError) as exc:
        raise RuntimeError("音源未返回播放地址。") from exc
    if result.get("error"):
        raise RuntimeError(str(result["error"])[:300])
    url = result.get("url")
    if not isinstance(url, str) or urlparse(url).scheme not in {"http", "https"}:
        raise RuntimeError("音源返回的播放地址无效。")
    return url


def download_audio(url: str, target: Path, lossless: bool = False, progress=None) -> Path:
    temp = target.with_name(target.name + ".part")
    try:
        with requests.get(url, stream=True, timeout=(10, 45), headers={"User-Agent": "Mozilla/5.0"}) as response:
            response.raise_for_status()
            content_type = response.headers.get("Content-Type", "").lower()
            if "text/html" in content_type or "application/json" in content_type:
                raise RuntimeError("音源返回的是网页或错误信息，不是音频。")
            with temp.open("wb") as output:
                total = int(response.headers.get("Content-Length") or 0)
                received = 0
                last_percent = -1
                for chunk in response.iter_content(1024 * 256):
                    if chunk:
                        output.write(chunk)
                        received += len(chunk)
                        if progress and total > 0:
                            percent = min(100, int(received * 100 / total))
                            if percent != last_percent:
                                progress(percent)
                                last_percent = percent
        if temp.stat().st_size == 0:
            raise RuntimeError("下载的音频为空。")
        if lossless:
            with temp.open("rb") as audio:
                if audio.read(4) != b"fLaC":
                    raise RuntimeError("音源返回的不是无损 FLAC 音频。")
        temp.replace(target)
        return target
    except Exception:
        temp.unlink(missing_ok=True)
        raise


def download_from_sources(song: Song, sources: list[Path], target: Path, lossless: bool = False, progress=None) -> tuple[Path, str]:
    if not sources:
        raise RuntimeError("没有可用音源。")
    failures = []
    for source in sources:
        try:
            url = resolve_url(source, song, lossless=lossless) if lossless else resolve_url(source, song)
            if progress:
                progress(None)
            if progress:
                saved = download_audio(url, target, lossless=lossless, progress=progress)
            elif lossless:
                saved = download_audio(url, target, lossless=True)
            else:
                saved = download_audio(url, target)
            return saved, source.stem.removeprefix("音乐源_")
        except (OSError, ValueError, RuntimeError, requests.RequestException, subprocess.TimeoutExpired) as exc:
            failures.append(f"{source.stem.removeprefix('音乐源_')}：{str(exc)[:100]}")
    raise RuntimeError("所有音源均未能取得音频。\n" + "\n".join(failures))


class AudioMusicDialog(wx.Dialog):
    def __init__(self, parent):
        super().__init__(parent, title="有声音乐", size=(850, 610), style=wx.DEFAULT_DIALOG_STYLE | wx.RESIZE_BORDER)
        self.sources = MusicSources()
        self.library = MusicLibrary()
        self.songs: list[Song] = []
        self.entries: list[BrowseEntry] = []
        self._history: list[tuple[list[BrowseEntry], list[Song], BrowseEntry | None, str, int]] = []
        self._parent_entry: BrowseEntry | None = None
        self._view_label = ""
        self._busy = False
        self._download_active = False
        self._download_percent = None
        self._section = "hub"
        panel = wx.Panel(self)
        self.main_panel = panel
        layout = wx.BoxSizer(wx.VERTICAL)
        self.hub_list = wx.ListBox(panel, choices=["在线音乐", "本地音乐", "收音机"])
        self.hub_list.SetName("有声音乐功能列表")
        self.hub_list.SetSelection(0)
        layout.Add(self.hub_list, 1, wx.EXPAND | wx.ALL, 10)
        self.online_panel = wx.Panel(panel)
        online_layout = wx.BoxSizer(wx.VERTICAL)
        search_row = wx.BoxSizer(wx.HORIZONTAL)
        search_row.Add(wx.StaticText(self.online_panel, label="歌曲或有声作品："), 0, wx.ALIGN_CENTER_VERTICAL)
        self.keyword = wx.TextCtrl(self.online_panel, style=wx.TE_PROCESS_ENTER)
        self.keyword.SetName("歌曲或有声作品")
        search_row.Add(self.keyword, 1)
        online_layout.Add(search_row, 0, wx.EXPAND | wx.ALL, 10)
        source_row = wx.BoxSizer(wx.HORIZONTAL)
        source_row.Add(wx.StaticText(self.online_panel, label="音源："), 0, wx.ALIGN_CENTER_VERTICAL)
        self.source_choice = wx.Choice(self.online_panel)
        self.source_choice.SetName("音源")
        source_row.Add(self.source_choice, 1)
        online_layout.Add(source_row, 0, wx.EXPAND | wx.LEFT | wx.RIGHT | wx.BOTTOM, 10)
        browse_row = wx.BoxSizer(wx.HORIZONTAL)
        categories = wx.Button(self.online_panel, label="按分类浏览")
        artists = wx.Button(self.online_panel, label="按歌手浏览")
        for button in (categories, artists):
            browse_row.Add(button, 0, wx.RIGHT, 8)
        online_layout.Add(browse_row, 0, wx.LEFT | wx.RIGHT | wx.BOTTOM, 10)
        self.results = wx.ListCtrl(self.online_panel, style=wx.LC_REPORT | wx.LC_SINGLE_SEL)
        self.results.Disable()
        self.results.SetName("歌曲列表")
        self.results.InsertColumn(0, "名称", width=340)
        self.results.InsertColumn(1, "演唱或作者", width=210)
        self.results.InsertColumn(2, "专辑", width=240)
        online_layout.Add(self.results, 1, wx.EXPAND | wx.LEFT | wx.RIGHT, 10)
        self.online_panel.SetSizer(online_layout)
        layout.Add(self.online_panel, 1, wx.EXPAND)
        self.online_panel.Hide()
        self.status = wx.StaticText(panel, label="选择在线音乐、本地音乐或收音机。")
        layout.Add(self.status, 0, wx.ALL, 10)
        actions = wx.BoxSizer(wx.HORIZONTAL)
        close = wx.Button(panel, wx.ID_CLOSE, "关闭")
        actions.AddStretchSpacer()
        actions.Add(close)
        layout.Add(actions, 0, wx.EXPAND | wx.LEFT | wx.RIGHT | wx.BOTTOM, 10)
        panel.SetSizer(layout)
        outer = wx.BoxSizer(wx.VERTICAL)
        outer.Add(panel, 1, wx.EXPAND)
        self.SetSizer(outer)
        self._refresh_sources()
        self.hub_list.Bind(wx.EVT_CHAR_HOOK, self._on_hub_key)
        self.hub_list.Bind(wx.EVT_LISTBOX_DCLICK, lambda event: self._activate_hub())
        categories.Bind(wx.EVT_BUTTON, self._open_categories)
        artists.Bind(wx.EVT_BUTTON, self._open_artists)
        self.keyword.Bind(wx.EVT_TEXT_ENTER, self._search)
        self.results.Bind(wx.EVT_LIST_ITEM_ACTIVATED, lambda event: self._activate_item())
        self.results.Bind(wx.EVT_CHAR_HOOK, self._on_list_key)
        self.results.Bind(wx.EVT_CONTEXT_MENU, self._show_song_menu)
        self.source_choice.Bind(wx.EVT_CONTEXT_MENU, self._show_song_menu)
        self.keyword.Bind(wx.EVT_CONTEXT_MENU, self._show_song_menu)
        self.Bind(wx.EVT_CHAR_HOOK, self._on_dialog_key)
        close.Bind(wx.EVT_BUTTON, self._really_close)
        self.Bind(wx.EVT_CLOSE, self._on_close)
        self.hub_list.SetFocus()
        self.CentreOnParent()

    def _on_hub_key(self, event):
        key = event.GetKeyCode()
        if key in (wx.WXK_RETURN, wx.WXK_NUMPAD_ENTER) and not event.HasAnyModifiers():
            self._activate_hub()
        elif key == wx.WXK_BACK and not event.HasAnyModifiers():
            self._back()
        else:
            event.Skip()

    def _activate_hub(self):
        selected = self.hub_list.GetSelection()
        if selected == 0:
            self._show_online()
        elif selected == 1:
            self._open_local_music(None)
        elif selected == 2:
            self._open_radio(None)

    def _show_online(self):
        self._section = "online"
        self.hub_list.Hide()
        self.online_panel.Show()
        self.main_panel.Layout()
        self.keyword.SetFocus()
        self.status.SetLabel("输入名称搜索；回车或双击试听。")

    def _show_hub(self):
        self._section = "hub"
        self.online_panel.Hide()
        self.hub_list.Show()
        self.main_panel.Layout()
        self.status.SetLabel("选择在线音乐、本地音乐或收音机。")
        self.hub_list.SetFocus()

    def _on_list_key(self, event):
        if event.GetKeyCode() == wx.WXK_MENU or (event.GetKeyCode() == wx.WXK_F10 and event.ShiftDown()):
            self._show_song_menu(event)
            return
        if event.GetKeyCode() in (wx.WXK_RETURN, wx.WXK_NUMPAD_ENTER) and not (
            event.ControlDown() or event.AltDown() or event.ShiftDown()
        ):
            self._activate_item()
            return
        if event.GetKeyCode() == wx.WXK_BACK and not (
            event.ControlDown() or event.AltDown() or event.ShiftDown()
        ):
            self._back()
            return
        event.Skip()

    def _show_song_menu(self, event):
        menu = wx.Menu()
        selected = self.results.GetFirstSelected() >= 0
        has_more = self.entries and self._parent_entry is not None and (
            self._parent_entry.kind != "artist_list"
            or any(entry.kind == "more_artists" for entry in self.entries)
        )
        if has_more:
            item = menu.Append(wx.ID_ANY, "更多")
            menu.Bind(wx.EVT_MENU, lambda evt: self._more(), item)
        elif selected and self.songs:
            for label, mode in (("从当前歌曲连续播放", "sequential"), ("随机播放当前歌单", "random")):
                item = menu.Append(wx.ID_ANY, label)
                menu.Bind(wx.EVT_MENU, lambda evt, value=mode: self._audio(True, value), item)
            menu.AppendSeparator()
            item = menu.Append(wx.ID_ANY, "加入我的列表")
            menu.Bind(wx.EVT_MENU, self._add_to_library, item)
            item = menu.Append(wx.ID_ANY, "从我的列表移除")
            menu.Bind(wx.EVT_MENU, self._remove_from_library, item)
        if menu.GetMenuItemCount():
            menu.AppendSeparator()
        item = menu.Append(wx.ID_ANY, "我的列表")
        menu.Bind(wx.EVT_MENU, lambda evt: self._open_library(), item)
        menu.AppendSeparator()
        item = menu.Append(wx.ID_ANY, "导入音源...")
        menu.Bind(wx.EVT_MENU, self._import, item)
        item = menu.Append(wx.ID_ANY, "下载到本地...")
        item.Enable(selected and bool(self.songs) and not self.entries)
        menu.Bind(wx.EVT_MENU, lambda evt: self._audio(False), item)
        self.results.PopupMenu(menu)
        menu.Destroy()

    def _on_dialog_key(self, event):
        if getattr(self, "_section", "online") == "hub" and event.GetKeyCode() in (wx.WXK_MENU, wx.WXK_F10):
            event.Skip()
            return
        if event.GetKeyCode() == wx.WXK_MENU or (event.GetKeyCode() == wx.WXK_F10 and event.ShiftDown()):
            self._show_song_menu(event)
            return
        if self._download_active and not event.HasAnyModifiers():
            key = event.GetKeyCode()
            raw = getattr(event, "GetRawKeyCode", lambda: None)()
            flags = getattr(event, "GetRawKeyFlags", lambda: 0)()
            if key == wx.WXK_NUMPAD8 or raw == 0x68 or (key == wx.WXK_UP and flags and not flags & 0x01000000):
                from bookworm import speech
                speech.announce(self._download_status_text(), urgent=True)
                return
        if event.GetKeyCode() == wx.WXK_BACK and not event.HasAnyModifiers():
            focused = wx.Window.FindFocus()
            if isinstance(focused, wx.TextCtrl) and focused.IsEditable():
                event.Skip()
                return
            self._back()
            return
        event.Skip()

    def _download_status_text(self):
        return f"当前进度 {self._download_percent}%" if self._download_percent is not None else "任务正在处理"

    def _set_download_percent(self, percent):
        if not self._download_active:
            return
        self._download_percent = percent
        self.SetTitle(self._download_status_text())

    def _refresh_sources(self):
        self.source_files = self.sources.list()
        self.source_choice.Set(["全部来源（按顺序尝试）", "无损音乐（全部来源）"] + [p.stem.removeprefix("音乐源_") for p in self.source_files])
        self.source_choice.SetSelection(0)

    def _import(self, event):
        with wx.FileDialog(self, "导入洛雪音乐源", wildcard="洛雪音乐源 (*.js)|*.js", style=wx.FD_OPEN | wx.FD_FILE_MUST_EXIST) as dialog:
            if dialog.ShowModal() != wx.ID_OK:
                return
            path = dialog.GetPath()
        try:
            imported = self.sources.import_file(path)
        except (OSError, ValueError) as exc:
            wx.MessageBox(str(exc), "导入失败", wx.OK | wx.ICON_ERROR, self)
            return
        self._refresh_sources()
        self.source_choice.SetSelection(self.source_files.index(imported) + 2)
        self.status.SetLabel(f"已导入 {imported.stem}。")

    def _run(self, work, done):
        if self._busy:
            return
        self._busy = True
        def runner():
            try:
                result = work()
                error = None
            except Exception as exc:
                result, error = None, str(exc)
            wx.CallAfter(self._finish, done, result, error)
        threading.Thread(target=runner, daemon=True).start()

    def _finish(self, done, result, error):
        self._busy = False
        if not self:
            return
        if error:
            failed_download = self._download_active
            if self._download_active:
                self._download_active = False
                self.SetTitle("有声音乐")
            play_cue("music_failure" if failed_download else "task_failure")
            self.status.SetLabel("操作失败：" + error[:200])
            wx.MessageBox(error, "有声音乐", wx.OK | wx.ICON_ERROR, self)
        else:
            done(result)

    def _search(self, event):
        keyword = self.keyword.GetValue().strip()
        if not keyword:
            self.status.SetLabel("请输入歌曲或作品名称。")
            return
        self.status.SetLabel("正在搜索...")
        self._run(lambda: search_songs(keyword), lambda songs: self._show_songs(songs, reset=True))

    def _open_categories(self, event):
        self.status.SetLabel("正在读取分类...")
        self._run(browse_categories, lambda entries: self._show_entries(entries, "音乐分类", reset=True))

    def _open_local_music(self, event):
        owner = toolbox_window(self) or self
        dialog = getattr(owner, "_local_music_window", None)
        if not is_alive(dialog):
            dialog = owner._local_music_window = LocalMusicDialog(owner)
        dialog.Show()
        dialog.Raise()

    def _open_radio(self, event):
        from bookworm.radio_gui import RadioDialog

        owner = toolbox_window(self) or self
        dialog = getattr(owner, "_radio_window", None)
        if not is_alive(dialog):
            dialog = owner._radio_window = RadioDialog(owner)
        dialog.Show()
        dialog.Raise()

    def _open_artists(self, event):
        listing = BrowseEntry("歌手列表", "artist_list", "")
        self.status.SetLabel("正在读取歌手列表...")
        self._run(
            lambda: browse_entry(listing),
            lambda result: self._show_entries(result[1], "歌手列表", reset=True, parent=listing),
        )

    def _open_library(self):
        self._show_songs(self.library.load(), reset=True)

    def _snapshot(self):
        return (self.entries[:], self.songs[:], self._parent_entry, self._view_label, self.results.GetFirstSelected())

    def _show_entries(self, entries: list[BrowseEntry], label: str, *, reset=False, parent=None):
        if reset:
            self._history.clear()
            self._history.append(([], [], None, "", -1))
        self.entries = entries
        self.songs = []
        self._view_label = label
        self._parent_entry = parent
        self.results.Enable(bool(entries))
        self.results.DeleteAllItems()
        for entry in entries:
            row = self.results.InsertItem(self.results.GetItemCount(), entry.name)
            self.results.SetItem(row, 1, entry.subtitle)
        count = sum(entry.kind != "more_artists" for entry in entries)
        self.status.SetLabel(f"{label}：{count} 项。选中后按回车进入，退格返回。")
        if entries and self._section == "online":
            self.results.Select(0)
            self.results.SetFocus()

    def _show_songs(self, songs, *, reset=False):
        if reset:
            self._history.clear()
            self._history.append(([], [], None, "", -1))
        self.entries = []
        self.songs = songs
        self._parent_entry = None
        self._view_label = "歌曲"
        self.results.Enable(bool(songs))
        self.results.DeleteAllItems()
        for song in songs:
            row = self.results.InsertItem(self.results.GetItemCount(), song.name)
            self.results.SetItem(row, 1, song.singer)
            self.results.SetItem(row, 2, song.album)
        self.status.SetLabel(f"找到 {len(songs)} 项。")
        if songs and self._section == "online":
            self.results.Select(0)
            self.results.SetFocus()

    def _activate_item(self):
        index = self.results.GetFirstSelected()
        if index < 0:
            return
        if not self.entries:
            self._audio(True)
            return
        entry = self.entries[index]
        if entry.kind == "more_artists":
            self._more()
            return
        previous = self._snapshot()
        self.status.SetLabel(f"正在读取{entry.name}...")
        def done(result):
            self._history.append(previous)
            kind, items = result
            if kind == "songs":
                self._show_songs(items)
            else:
                self._show_entries(items, entry.name, parent=entry)
        self._run(lambda: browse_entry(entry), done)

    def _back(self):
        if self._section == "hub":
            self.Close()
            return
        if not self._history:
            self._show_hub()
            return
        entries, songs, parent, label, selection = self._history.pop()
        if not label:
            self.entries = []
            self.songs = []
            self._parent_entry = None
            self._view_label = ""
            self.results.DeleteAllItems()
            self.results.Disable()
            self.status.SetLabel("已返回在线音乐；再按退格返回有声音乐功能列表。")
            self.keyword.SetFocus()
        elif entries:
            self._show_entries(entries, label, parent=parent)
        else:
            self._show_songs(songs)
        if 0 <= selection < self.results.GetItemCount():
            self.results.Select(selection)
            self.results.EnsureVisible(selection)

    def navigate_back(self):
        self._back()

    def _more(self):
        parent = self._parent_entry
        if parent is None or not self.entries:
            self.status.SetLabel("当前列表没有更多分类页。")
            return
        if parent.kind == "artist_list" and not any(entry.kind == "more_artists" for entry in self.entries):
            self.status.SetLabel("没有更多歌手。")
            return
        loaded = [entry for entry in self.entries if entry.kind != "more_artists"]
        offset = len(loaded)
        self.status.SetLabel("正在读取更多...")
        def done(result):
            _, items = result
            if not items or all(item.kind == "more_artists" for item in items):
                if parent.kind == "artist_list":
                    self._show_entries(loaded, self._view_label, parent=parent)
                self.status.SetLabel("没有更多项目。")
                return
            self._show_entries(loaded + items, self._view_label, parent=parent)
            self.results.Select(offset)
            self.results.EnsureVisible(offset)
        self._run(lambda: browse_entry(parent, offset), done)

    def _add_to_library(self, event):
        index = self.results.GetFirstSelected()
        if index < 0 or self.entries:
            return
        items = self.library.load()
        song = self.songs[index]
        if not any(item.song_id == song.song_id for item in items):
            items.append(song)
            self.library.save(items)
        self.status.SetLabel(f"已加入我的列表：{song.name}")

    def _remove_from_library(self, event):
        index = self.results.GetFirstSelected()
        if index < 0 or self.entries:
            return
        song = self.songs[index]
        items = [item for item in self.library.load() if item.song_id != song.song_id]
        self.library.save(items)
        self._show_songs(items)
        self.status.SetLabel(f"已从我的列表移除：{song.name}")

    def _audio(self, play: bool, mode="single"):
        if self._busy:
            return
        index = self.results.GetFirstSelected()
        source_index = self.source_choice.GetSelection()
        if index < 0 or source_index < 0 or self.entries:
            self.status.SetLabel("请先选择歌曲和音源。")
            return
        song = self.songs[index]
        remaining = [self.songs[position] for position in play_order(len(self.songs), index, mode)[1:]]
        lossless = source_index == 1
        sources = self.source_files if source_index < 2 else [self.source_files[source_index - 2]]
        extension = ".flac" if lossless else ".mp3"
        filename = _safe_name(f"{song.name} - {song.singer}") + extension
        if play:
            target = Path(tempfile.gettempdir()) / "BookwormMusic" / filename
            target.parent.mkdir(parents=True, exist_ok=True)
        else:
            wildcard = "FLAC 无损音频 (*.flac)|*.flac|所有文件 (*.*)|*.*" if lossless else "MP3 音频 (*.mp3)|*.mp3|所有文件 (*.*)|*.*"
            with wx.FileDialog(self, "保存音频", defaultFile=filename, wildcard=wildcard, style=wx.FD_SAVE | wx.FD_OVERWRITE_PROMPT) as dialog:
                if dialog.ShowModal() != wx.ID_OK:
                    return
                target = Path(dialog.GetPath())
        self.status.SetLabel("正在解析并获取音频，请稍候...")
        self._download_active = True
        self._set_download_percent(None)
        def progress(percent):
            wx.CallAfter(self._set_download_percent, percent)
        def work():
            return download_from_sources(song, sources, target, lossless=lossless, progress=progress)
        def done(result):
            self._download_active = False
            self.SetTitle("有声音乐")
            saved, source_name = result
            if not play:
                play_cue("music_success")
            self.status.SetLabel(f"已保存：{saved}" if not play else "即将使用内置播放器播放。")
            if play:
                from bookworm.media_player import open_media_player
                def next_track():
                    while remaining:
                        following = remaining.pop(0)
                        next_name = _safe_name(f"{following.name} - {following.singer}") + extension
                        next_target = Path(tempfile.gettempdir()) / "BookwormMusic" / next_name
                        next_target.parent.mkdir(parents=True, exist_ok=True)
                        try:
                            return (download_from_sources(following, sources, next_target, lossless=True) if lossless else download_from_sources(following, sources, next_target))[0]
                        except (OSError, RuntimeError):
                            continue
                    return None
                open_media_player(self, saved, "有声音乐播放器", next_track if remaining else None)
        def finished(result):
            done(result)
        self._run(work, finished)


    def _on_close(self, event):
        if event.CanVeto() and hide_to_tray(self, event):
            return
        forget(self)
        event.Skip()

    def _really_close(self, event=None):
        forget(self)
        self.Destroy()


def open_audio_music(parent):
    dialog = getattr(parent, "_audio_music_window", None)
    if not is_alive(dialog):
        dialog = parent._audio_music_window = AudioMusicDialog(parent)
    dialog.Show()
    dialog.Raise()
    return dialog
