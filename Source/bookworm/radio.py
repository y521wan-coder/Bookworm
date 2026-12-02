"""Radio Browser searches, domestic presets, and the last working station routes."""

import json
import os
import random
import re
import socket
import tempfile
from dataclasses import asdict, dataclass
from functools import lru_cache
from pathlib import Path
from urllib.parse import urljoin, urlsplit, urlunsplit
from uuid import UUID

import requests

from bookworm import paths

USER_AGENT = "FeichuanToolbox-Radio/1.0"
PAGE_SIZE = 50
RECENT_LIMIT = 20


def stream_url(value):
    if not isinstance(value, str) or any(ord(c) < 32 for c in value):
        return ""
    try:
        parts = urlsplit(value)
        if not parts.hostname or parts.username or parts.password or parts.port == 0:
            return ""
        if parts.scheme in ("udp", "rtp"):
            # VLC receives datagrams at @address:port. M3U providers often omit the @.
            if not parts.port or parts.path not in ("", "/"):
                return ""
            return urlunsplit((parts.scheme, "@" + parts.netloc.lstrip("@"), "", parts.query, ""))
        if parts.scheme in ("http", "https", "rtsp", "rtmp", "rtmps", "srt"):
            return value
    except ValueError:
        pass
    return ""


def station_identity(station):
    name = re.sub(r"[\s·_()（）-]", "", station.name.casefold())
    name = name.removesuffix("电视伴音").removesuffix("伴音").removesuffix("频道")
    cctv = re.match(r"^cctv(\d+)(\+?)(?:中文国际(欧洲|美洲))?", name)
    if cctv:
        return station.country, "cctv", cctv.group(1), cctv.group(2), cctv.group(3) or ""
    return station.country, name


@dataclass(frozen=True)
class Station:
    name: str
    country: str
    urls: tuple[str, ...]
    region: str = ""
    uuid: str = ""

    @property
    def key(self):
        if self.uuid:
            return (self.uuid,)
        return self.country, self.region.casefold(), self.name.casefold()


DOMESTIC = (
    Station("中国之声", "CN", (
        "https://ngcdn001.cnr.cn/live/zgzs/index.m3u8",
        "https://lhttp.qtfm.cn/live/15318317/64k.mp3")),
    Station("经济之声", "CN", ("https://ngcdn002.cnr.cn/live/jjzs/index.m3u8",)),
    Station("北京交通广播", "CN", (
        "https://brtv-radiolive.rbc.cn/alive/fm1039.m3u8",
        "https://lhttp.qingting.fm/live/336/64k.mp3")),
    Station("上海新闻广播", "CN", (
        "https://lhttp-hw.qtfm.cn/live/270/64k.mp3",
        "http://lhttp.qingting.fm/live/270/64k.mp3")),
    Station("广东音乐之声", "CN", ("https://lhttp.qtfm.cn/live/1260/64k.mp3",)),
    Station("湖南音乐之声（芒果音乐台）", "CN", ("https://lhttp-hw.qtfm.cn/live/4979/64k.mp3",)),
    Station("浙江之声", "CN", ("http://ali-m-l.cztv.com/channels/lantian/fm88/128k.m3u8",)),
    Station("央广音乐之声", "CN", ("https://ngcdn001.cnr.cn/live/yyzs/index.m3u8",)),
    Station("中国交通广播", "CN", ("https://ngcdn002.cnr.cn/live/gsgljtgb/index.m3u8",)),
    Station("北京音乐广播", "CN", ("https://brtv-radiolive.rbc.cn/alive/fm974.m3u8",
                                "https://lhttp.qtfm.cn/live/332/64k.mp3")),
)


TV_PLAYLISTS = (
    "https://guovin.github.io/iptv-api/result.m3u",
    "https://raw.githubusercontent.com/fanmingming/live/main/tv/m3u/ipv6.m3u",
    "https://raw.githubusercontent.com/YueChan/Live/main/IPTV.m3u?WithCaption",
)


@lru_cache(maxsize=1)
def tv_audio_stations():
    """Channels whose audio was decoded with the bundled VLC during source review."""
    rows = json.loads(paths.resources_path("radio_tv_sources.json").read_text(encoding="utf-8"))
    return tuple(Station(row["name"] + "（电视伴音）", "CN",
                         tuple(dict.fromkeys(filter(None, map(stream_url, row["urls"])))))
                 for row in rows)


def refresh_tv_audio_routes(stations):
    """Append current playlist routes for reviewed channels without changing their names."""
    selected = {station_identity(station): station for station in stations}
    routes = {identity: [] for identity in selected}
    for playlist in TV_PLAYLISTS:
        try:
            response = requests.get(playlist, headers={"User-Agent": USER_AGENT}, timeout=(3, 8))
            response.raise_for_status()
            if len(response.content) > 1024 * 1024:
                continue
            lines = response.content.decode("utf-8-sig", errors="replace").splitlines()
        except requests.RequestException:
            continue
        added_from_playlist = {}
        for index, line in enumerate(lines[:-1]):
            if not line.startswith("#EXTINF:"):
                continue
            identity = station_identity(Station(line.rsplit(",", 1)[-1].strip(), "CN", ()))
            if identity in routes:
                url = stream_url(lines[index + 1].strip())
                if url and url not in routes[identity] and added_from_playlist.get(identity, 0) < 3:
                    routes[identity].append(url)
                    added_from_playlist[identity] = added_from_playlist.get(identity, 0) + 1
    updated = {}
    for identity, urls in routes.items():
        if not urls:
            continue
        current_web = [url for url in urls if url.startswith(("http://", "https://"))][:3]
        multicast = [url for url in urls if url.startswith(("rtp://", "udp://"))][:1]
        updated[identity] = tuple(dict.fromkeys((*current_web, *selected[identity].urls, *multicast)))
    return updated


@lru_cache(maxsize=1)
def directory_servers():
    domain = "api.radio-browser.info"
    names = set()
    try:
        for ip in socket.gethostbyname_ex("all." + domain)[2]:
            try:
                name = socket.gethostbyaddr(ip)[0].lower().rstrip(".")
            except OSError:
                continue
            if name.endswith("." + domain):
                names.add(name)
    except OSError:
        pass
    servers = sorted(names)
    random.shuffle(servers)
    return list(dict.fromkeys([*servers, "de1." + domain, "de2." + domain]))


def station_uuid(value):
    try:
        return str(UUID(str(value)))
    except ValueError:
        return ""


def search_stations(name="", country="", language="", offset=0):
    params = dict(name=name, countrycode=country, language=language, offset=offset,
                  hidebroken="true", order="clickcount", reverse="true", limit=PAGE_SIZE + 1)
    for server in directory_servers():
        try:
            response = requests.get(f"https://{server}/json/stations/search",
                                    params={k: v for k, v in params.items() if v != ""},
                                    headers={"User-Agent": USER_AGENT}, timeout=(3, 7))
            response.raise_for_status()
            rows = response.json()
            if not isinstance(rows, list):
                continue
        except (requests.RequestException, ValueError):
            continue
        stations = {}
        for row in rows[:PAGE_SIZE]:
            if not isinstance(row, dict):
                continue
            title = " ".join(str(row.get("name") or "").split())
            urls = tuple(dict.fromkeys(filter(None, (stream_url(row.get(key))
                                                     for key in ("url_resolved", "url")))))
            if not title or not urls:
                continue
            station = Station(title, str(row.get("countrycode") or "").upper(), urls,
                              str(row.get("state") or "").strip(), station_uuid(row.get("stationuuid")))
            previous = stations.get(station.key)
            if previous:
                station = Station(title, station.country, tuple(dict.fromkeys(previous.urls + urls)),
                                  station.region, previous.uuid or station.uuid)
            stations[station.key] = station
        return list(stations.values()), len(rows) > PAGE_SIZE, server
    raise RuntimeError("电台目录暂时连接失败，可以重试或从国内电台、最近收听中选台。")


def count_listen(server, uuid):
    if not station_uuid(uuid) or not re.fullmatch(r"[\w-]+\.api\.radio-browser\.info", server):
        return
    try:
        requests.get(f"https://{server}/json/url/{uuid}", headers={"User-Agent": USER_AGENT},
                     timeout=(3, 4)).close()
    except requests.RequestException:
        pass


def is_pls(url):
    parts = urlsplit(url)
    return parts.scheme in ("https", "http") and parts.path.lower().endswith(".pls")


def pls_streams(url):
    """Resolve station-provided PLS mirrors without handing a playlist to VLC."""
    with requests.get(url, headers={"User-Agent": USER_AGENT}, stream=True,
                      timeout=(3, 6)) as response:
        response.raise_for_status()
        data = bytearray()
        for chunk in response.iter_content(8192):
            data.extend(chunk)
            if len(data) > 256 * 1024:
                return []
        urls = []
        for entry in re.findall(r"^File\d+\s*=\s*(.+)$", data.decode("utf-8-sig", errors="replace"),
                                flags=re.IGNORECASE | re.MULTILINE):
            candidate = stream_url(urljoin(response.url, entry.strip()))
            if candidate and not is_pls(candidate) and candidate not in urls:
                urls.append(candidate)
        return urls


class RadioHistory:
    def __init__(self, file=None):
        self.path = Path(file) if file is not None else paths.data_path("radio_recent.json")
        self.stations = []
        try:
            rows = json.loads(self.path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return
        if isinstance(rows, list):
            seen = set()
            for row in rows:
                if not isinstance(row, dict) or not isinstance(row.get("urls"), list):
                    continue
                urls = tuple(dict.fromkeys(filter(None, map(stream_url, row["urls"]))))
                if urls and isinstance(row.get("name"), str) and row["name"]:
                    station = Station(row["name"], str(row.get("country") or ""), urls,
                                      str(row.get("region") or ""), station_uuid(row.get("uuid")))
                    if station.key not in seen:
                        self.stations.append(station)
                        seen.add(station.key)
                    if len(self.stations) == RECENT_LIMIT:
                        break

    def routes(self, station):
        previous = next((item.urls for item in self.stations if item.key == station.key), ())
        return tuple(dict.fromkeys(previous[:1] + station.urls + previous[1:]))

    def remember(self, station, url):
        routes = tuple(dict.fromkeys((url,) + self.routes(station)))
        recent = Station(station.name, station.country, routes, station.region, station.uuid)
        self.stations = [recent, *(item for item in self.stations if item.key != station.key)][:RECENT_LIMIT]
        temp = None
        try:
            with tempfile.NamedTemporaryFile(mode="w", encoding="utf-8", dir=self.path.parent,
                                             prefix=".radio-", delete=False) as f:
                temp = Path(f.name)
                json.dump([asdict(item) for item in self.stations], f, ensure_ascii=False)
            os.replace(temp, self.path)
        finally:
            if temp is not None:
                temp.unlink(missing_ok=True)
