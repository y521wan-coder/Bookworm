"""Keyboard-accessible live radio directory and playback."""

import threading
import time
from itertools import chain

import wx
from babel import Locale

from bookworm import radio, speech
from bookworm.media_player import LibVlcPlayer
from bookworm.background_window import forget, hide_to_tray


DISPLAY_BATCH_SIZE = 5


class RadioDialog(wx.Dialog):
    def __init__(self, parent):
        super().__init__(parent, title="收音机", size=(780, 550),
                         style=wx.DEFAULT_DIALOG_STYLE | wx.RESIZE_BORDER)
        self.history = radio.RadioHistory()
        self.player = None
        self.current = None
        self.suspended_station = None
        self.stations = []
        self.server = ""
        self.search_id = 0
        self.play_id = 0
        self.closed = False
        self.territories = Locale.parse("zh_Hans").territories

        panel = wx.Panel(self)
        layout = wx.BoxSizer(wx.VERTICAL)
        layout.Add(wx.StaticText(panel, label="搜索电台："), 0, wx.LEFT | wx.TOP, 8)
        self.keyword = wx.TextCtrl(panel, style=wx.TE_PROCESS_ENTER)
        self.keyword.SetName("搜索电台")
        layout.Add(self.keyword, 0, wx.EXPAND | wx.ALL, 8)
        self.scope = wx.Choice(panel, choices=["国内电台", "国际电台", "最近收听"])
        self.scope.SetName("电台范围")
        self.scope.SetSelection(0)
        layout.Add(self.scope, 0, wx.EXPAND | wx.LEFT | wx.RIGHT, 8)
        self.results = wx.ListBox(panel, style=wx.LB_SINGLE)
        self.results.SetName("电台列表，上下选择，回车收听，空格停止或恢复")
        layout.Add(self.results, 1, wx.EXPAND | wx.ALL, 8)
        self.list_status = wx.StaticText(panel)
        self.play_status = wx.StaticText(panel, label="已停止播放")
        layout.Add(self.list_status, 0, wx.EXPAND | wx.LEFT, 8)
        layout.Add(self.play_status, 0, wx.EXPAND | wx.ALL, 8)
        buttons = wx.BoxSizer(wx.HORIZONTAL)
        play = wx.Button(panel, label="收听所选电台")
        close = wx.Button(panel, wx.ID_CLOSE, "关闭")
        for button in (play, close):
            buttons.Add(button, 0, wx.RIGHT, 6)
        layout.Add(buttons, 0, wx.ALL, 8)
        panel.SetSizer(layout)
        outer = wx.BoxSizer(wx.VERTICAL)
        outer.Add(panel, 1, wx.EXPAND)
        self.SetSizer(outer)
        self.timer = wx.Timer(self)
        self.Bind(wx.EVT_TIMER, self._poll, self.timer)
        self.scope.Bind(wx.EVT_CHOICE, self._scope_changed)
        self.keyword.Bind(wx.EVT_TEXT_ENTER, self._search)
        self.results.Bind(wx.EVT_SET_FOCUS, self._list_focused)
        self.results.Bind(wx.EVT_LISTBOX_DCLICK, self._play)
        self.Bind(wx.EVT_CHAR_HOOK, self._key)
        play.Bind(wx.EVT_BUTTON, self._play)
        close.Bind(wx.EVT_BUTTON, self._really_close)
        self.Bind(wx.EVT_CLOSE, self._on_close)
        self.keyword.SetFocus()
        self._scope_changed(None)
        self.CentreOnParent()

    def _scope_changed(self, event):
        self.search_id += 1
        self.server = ""
        self.seen_keys = set()
        self.seen_urls = set()
        self.seen_names = set()
        self.tv_routes = {}
        self.results.Clear()
        self.stations.clear()
        scope = self.scope.GetSelection()
        if scope == 2:
            self._show_recent()
            return
        self.query = self.keyword.GetValue().strip()
        presets = []
        if scope == 0:
            presets = [s for s in (*radio.DOMESTIC, *radio.tv_audio_stations())
                       if self.query.casefold() in s.name.casefold()]
        self._append_batch(self.search_id, presets, 0)
        if scope == 0:
            ticket = self.search_id
            threading.Thread(target=self._refresh_tv, args=(ticket,), daemon=True).start()

    def _refresh_tv(self, ticket):
        routes = radio.refresh_tv_audio_routes(radio.tv_audio_stations())
        wx.CallAfter(self._tv_refreshed, ticket, routes)

    def _tv_refreshed(self, ticket, routes):
        if not self._active(ticket):
            return
        self.tv_routes = routes
        for index, station in enumerate(self.stations):
            updated_urls = routes.get(radio.station_identity(station))
            if updated_urls:
                self.stations[index] = radio.Station(
                    station.name, station.country, updated_urls, station.region, station.uuid)
                self.seen_urls.update(updated_urls)

    def _search(self, event):
        self._scope_changed(None)
        self.results.SetFocus()

    def _station_label(self, station):
        return "，".join(filter(None, (station.name, self.territories.get(station.country, station.country),
                                      station.region)))

    def _show_recent(self):
        index = self.results.GetSelection()
        selected = self.stations[index].key if index != wx.NOT_FOUND else None
        self.stations = self.history.stations[:]
        self.results.Set([self._station_label(s) for s in self.stations])
        if self.results.HasFocus() and self.stations:
            self.results.SetSelection(next((i for i, s in enumerate(self.stations) if s.key == selected), 0))
        self.list_status.SetLabel(f"最近收听 {len(self.stations)} 个电台。" if self.stations else "还没有收听记录。")

    def _list_focused(self, event):
        if self.stations and self.results.GetSelection() == wx.NOT_FOUND:
            self.results.SetSelection(0)
        elif not self.stations and self.list_status.GetLabel():
            speech.announce(self.list_status.GetLabel())
        event.Skip()

    def _active(self, ticket):
        return not self.closed and ticket == self.search_id and not self.IsBeingDeleted()

    def _fetch(self, ticket, offset):
        if not self._active(ticket):
            return
        domestic = self.scope.GetSelection() == 0
        query = self.query

        def work():
            try:
                stations, more, server = radio.search_stations(query, "CN" if domestic else "", offset=offset)
                if not domestic:
                    stations = [s for s in stations if s.country != "CN"]
                error = ""
            except Exception as exc:
                stations, more, server, error = [], False, "", str(exc)
            wx.CallAfter(self._found, ticket, offset, stations, more, server, error)
        threading.Thread(target=work, daemon=True).start()

    def _found(self, ticket, offset, stations, more, server, error):
        if not self._active(ticket):
            return
        if error:
            self.list_status.SetLabel(error)
            if self.results.HasFocus():
                speech.announce(error)
            return
        self.server = server
        self._append_batch(ticket, stations, offset + radio.PAGE_SIZE if more else None)

    def _append_batch(self, ticket, stations, next_offset):
        if not self._active(ticket):
            return
        for station in stations[:DISPLAY_BATCH_SIZE]:
            identity = radio.station_identity(station)
            if station.key in self.seen_keys or self.seen_urls.intersection(station.urls) or identity in self.seen_names:
                continue
            if identity in self.tv_routes:
                station = radio.Station(station.name, station.country, self.tv_routes[identity],
                                        station.region, station.uuid)
            self.seen_keys.add(station.key)
            self.seen_urls.update(station.urls)
            self.seen_names.add(identity)
            self.stations.append(station)
            self.results.Append(self._station_label(station))
        remaining = stations[DISPLAY_BATCH_SIZE:]
        if self.stations and self.results.HasFocus() and self.results.GetSelection() == wx.NOT_FOUND:
            self.results.SetSelection(0)
        count = len(self.stations)
        if remaining or next_offset is not None:
            self.list_status.SetLabel(f"已显示 {count} 个电台，正在加载。")
            if remaining:
                wx.CallLater(200, self._append_batch, ticket, remaining, next_offset)
            else:
                wx.CallLater(200, self._fetch, ticket, next_offset)
        else:
            message = f"共 {count} 个电台。" if count else "没有找到匹配的电台。"
            self.list_status.SetLabel(message)
            if not count and self.results.HasFocus():
                speech.announce(message)

    def _key(self, event):
        if wx.Window.FindFocus() == self.results and not event.HasAnyModifiers():
            if event.GetKeyCode() == wx.WXK_SPACE and (
                    self.current is not None or self.suspended_station is not None):
                self._toggle_playback()
                return
            if event.GetKeyCode() in (wx.WXK_RETURN, wx.WXK_NUMPAD_ENTER):
                self._play(event)
                return
            if event.GetKeyCode() == wx.WXK_BACK:
                self._really_close()
                return
        event.Skip()

    def _report(self, message):
        self.play_status.SetLabel(message)
        speech.announce(message, urgent=True)

    def _play(self, event):
        index = self.results.GetSelection()
        if index == wx.NOT_FOUND:
            self._report("请先选择电台。")
            return
        self.suspended_station = None
        self._play_station(self.stations[index])

    def _toggle_playback(self):
        if self.current is not None:
            self.suspended_station = self.current
            self._stop()
            self.play_status.SetLabel("")
        elif self.suspended_station is not None:
            station = self.suspended_station
            self.suspended_station = None
            self._play_station(station, count_listen=False)

    def _play_station(self, station, *, count_listen=True):
        self._stop()
        try:
            if self.player is None:
                self.player = LibVlcPlayer()
        except Exception as exc:
            self._report(str(exc))
            return
        self.current = station
        self.connected = False
        self.routes = iter(self.history.routes(self.current))
        self.attempted = set()
        self.click_server = self.server if count_listen else ""
        self._try_route()

    def _try_route(self):
        self.timer.Stop()
        for url in self.routes:
            if url in self.attempted:
                continue
            self.attempted.add(url)
            if radio.is_pls(url):
                self._report("正在读取备用线路：" + self.current.name)
                threading.Thread(target=self._read_playlist, args=(self.play_id, url), daemon=True).start()
                return
            self.url = url
            self.last_decoded = 0
            self.connected = False
            self.progress_time = time.monotonic()
            if self.player.LoadStream(url) and self.player.Play():
                self.timer.Start(400)
                self._report("正在连接：" + self.current.name)
                return
            self.player.Stop()
        name = self.current.name
        self.current = None
        self._report(name + " 的线路暂时无法播放，请稍后再试。")

    def _read_playlist(self, ticket, url):
        try:
            routes = radio.pls_streams(url)
        except (OSError, ValueError):
            routes = []
        wx.CallAfter(self._playlist_ready, ticket, routes)

    def _playlist_ready(self, ticket, routes):
        if self.closed or self.play_id != ticket:
            return
        self.routes = chain(routes, self.routes)
        self._try_route()

    def _poll(self, event):
        if self.closed or self.current is None or not self.timer.IsRunning():
            return
        now = time.monotonic()
        state = self.player.GetState()
        decoded = self.player.decoded_audio()
        if decoded > self.last_decoded:
            self.last_decoded = decoded
            self.progress_time = now
            if not self.connected:
                self.connected = True
                message = "正在收听：" + self.current.name
                try:
                    self.history.remember(self.current, self.url)
                except OSError:
                    message += "。最近收听未能保存。"
                if self.scope.GetSelection() == 2 and self.stations != self.history.stations:
                    self._show_recent()
                self._report(message)
                if self.click_server and self.current.uuid:
                    threading.Thread(target=radio.count_listen, args=(self.click_server, self.current.uuid),
                                     daemon=True).start()
                    self.click_server = ""
        if state in (self.player.vlc.State.Ended, self.player.vlc.State.Error) or now - self.progress_time >= 15:
            self.player.Stop()
            self._try_route()

    def _stop(self):
        self.timer.Stop()
        self.play_id += 1
        self.current = None
        if self.player is not None:
            self.player.Stop()

    def shutdown(self):
        if self.closed:
            return
        self.closed = True
        self.timer.Stop()
        if self.player is not None:
            self.player.close()

    def _on_close(self, event):
        if event.CanVeto() and hide_to_tray(self, event):
            return
        self.shutdown()
        forget(self)
        event.Skip()

    def _really_close(self, event=None):
        self.shutdown()
        forget(self)
        self.Destroy()
