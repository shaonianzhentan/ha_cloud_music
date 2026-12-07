"""媒体库浏览树与 URI 路由。

所有节点都挂在 ``cloudmusic://`` 协议下，保持和旧版兼容的地址：

- ``cloudmusic://163/playlist?id=``
- ``cloudmusic://163/radio/playlist?id=``
- ``cloudmusic://163/artist/playlist?id=``
- ``cloudmusic://163/my/daily`` / ``my/ilike``
- ``cloudmusic://play/song?kv=关键词``
"""

from __future__ import annotations

import logging
import time
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any
from urllib.parse import parse_qs, quote, urlparse

from homeassistant.components import media_source
from homeassistant.components.media_player import (
    BrowseError,
    BrowseMedia,
    MediaClass,
    MediaType,
)

from .api import Collection, LoginRequired, NeteaseError, Song
from .const import NAME, QR_IMAGE_URL

if TYPE_CHECKING:
    from homeassistant.components.media_player import MediaPlayerEntity

    from .runtime import CloudMusicRuntime

_LOGGER = logging.getLogger(__name__)

PROTOCOL = "cloudmusic://"

LOCAL_QUEUE = f"{PROTOCOL}local/playlist"
MY = f"{PROTOCOL}163/my"
TOPLIST = f"{PROTOCOL}163/toplist"
PLAYLIST = f"{PROTOCOL}163/playlist"
ALBUM = f"{PROTOCOL}163/album"
RADIO_PLAYLIST = f"{PROTOCOL}163/radio/playlist"
ARTIST_PLAYLIST = f"{PROTOCOL}163/artist/playlist"
SEARCH = f"{PROTOCOL}search"
MEDIA_SOURCE = "media-source://media_source"

MY_DAILY = f"{MY}/daily"
MY_ILIKE = f"{MY}/ilike"
MY_CLOUD = f"{MY}/cloud"
MY_CREATED = f"{MY}/created"
MY_RADIO = f"{MY}/radio"
MY_ARTIST = f"{MY}/artist"
MY_RECOMMEND = f"{MY}/recommend_resource"
MY_LOGIN = f"{MY}/login"


@dataclass(slots=True)
class PlayRequest:
    songs: list[Song]
    index: int = 0


def _node(
    title: str,
    content_id: str,
    media_class: str,
    media_type: str,
    *,
    can_play: bool = False,
    can_expand: bool = False,
    thumbnail: str | None = None,
    children: list[BrowseMedia] | None = None,
) -> BrowseMedia:
    return BrowseMedia(
        title=title,
        media_class=media_class,
        media_content_type=media_type,
        media_content_id=content_id,
        can_play=can_play,
        can_expand=can_expand,
        thumbnail=thumbnail,
        children=children or [],
    )


class CloudMusicBrowser:
    """把网易云数据和 HA 的 BrowseMedia 树互相转换。"""

    def __init__(self, runtime: "CloudMusicRuntime") -> None:
        self.runtime = runtime

    @property
    def hass(self):
        return self.runtime.hass

    @property
    def client(self):
        assert self.runtime.client is not None
        return self.runtime.client

    # ------------------------------------------------------------------
    # 浏览
    # ------------------------------------------------------------------

    async def async_browse(
        self,
        media_player: "MediaPlayerEntity",
        media_content_type: str | None = None,
        media_content_id: str | None = None,
    ) -> BrowseMedia | None:
        content_id = media_content_id

        if content_id and content_id.startswith("media-source://"):
            if content_id.startswith("media-source://?title="):
                content_id = None
            return await media_source.async_browse_media(
                self.hass,
                content_id,
                content_filter=lambda item: item.media_content_type.startswith("audio/"),
            )

        if not content_id or content_id in (PROTOCOL, f"{PROTOCOL}163"):
            return self._root()

        if not content_id.startswith(PROTOCOL):
            return None

        parsed = urlparse(content_id)
        route = f"{parsed.netloc}/{parsed.path.strip('/')}"
        query = parse_qs(parsed.query)
        title = self._q(query, "title") or ""
        item_id = self._q(query, "id")

        try:
            if route == "local/playlist":
                return self._queue_node(media_player, content_id, title)

            if route == "163/toplist":
                return await self._toplist(content_id, title)
            if route == "163/playlist":
                songs = await self.client.async_playlist_songs(item_id)
                return self._songs_node(title or "歌单", content_id, songs, can_play=True)
            if route == "163/album":
                songs = await self.client.async_album_songs(item_id)
                return self._songs_node(title or "专辑", content_id, songs, can_play=True)
            if route == "163/radio/playlist":
                songs = await self.client.async_dj_programs(item_id)
                return self._songs_node(title or "电台", content_id, songs, can_play=True)
            if route == "163/artist/playlist":
                songs = await self.client.async_artist_songs(item_id)
                return self._songs_node(title or "歌手", content_id, songs, can_play=True)

            if route == "163/my":
                return self._my_node(content_id, title)
            if route == "163/my/daily":
                songs = await self.client.async_recommend_songs()
                return self._songs_node(title or "每日推荐歌曲", content_id, songs, can_play=True)
            if route == "163/my/ilike":
                songs = await self._liked_songs()
                return self._songs_node(title or "我喜欢的音乐", content_id, songs, can_play=True)
            if route == "163/my/cloud":
                songs = await self.client.async_user_cloud()
                return self._songs_node(title or "我的云盘", content_id, songs, can_play=True)
            if route == "163/my/created":
                return await self._user_playlists(content_id, title)
            if route == "163/my/radio":
                return await self._user_radios(content_id, title)
            if route == "163/my/artist":
                return await self._user_artists(content_id, title)
            if route == "163/my/recommend_resource":
                collections = await self.client.async_recommend_resources()
                return self._collections_node(title or "每日推荐歌单", content_id, collections)
            if route == "163/my/login":
                return await self._login_node(content_id, query, title)

            if route == "search":
                return await self._search(content_id, query, title)
            if route == "search/songs":
                keyword = self._q(query, "kv") or ""
                songs = await self.client.async_search_songs(keyword, limit=50)
                return self._songs_node(title or f"歌曲：{keyword}", content_id, songs, can_play=True)
            if route == "search/artists":
                keyword = self._q(query, "kv") or ""
                collections = await self.client.async_search_artists(keyword)
                return self._collections_node(title or f"歌手：{keyword}", content_id, collections)
            if route == "search/playlists":
                keyword = self._q(query, "kv") or ""
                collections = await self.client.async_search_playlists(keyword)
                return self._collections_node(title or f"歌单：{keyword}", content_id, collections)
            if route == "search/radios":
                keyword = self._q(query, "kv") or ""
                collections = await self.client.async_search_radios(keyword)
                return self._collections_node(title or f"电台：{keyword}", content_id, collections)
        except NeteaseError as err:
            raise BrowseError(str(err)) from err

        return None

    # ------------------------------------------------------------------
    # 播放解析
    # ------------------------------------------------------------------

    async def async_resolve(
        self, media_player: "MediaPlayerEntity", media_content_id: str
    ) -> PlayRequest | None:
        if not media_content_id.startswith(PROTOCOL):
            return None
        parsed = urlparse(media_content_id)
        route = f"{parsed.netloc}/{parsed.path.strip('/')}"
        query = parse_qs(parsed.query)
        index = int(self._q(query, "index") or 0)

        if route == "local/playlist":
            return PlayRequest(list(media_player.queue), index)

        try:
            songs = await self._songs_for(route, query)
        except NeteaseError as err:
            raise BrowseError(str(err)) from err
        if not songs:
            return None
        return PlayRequest(songs, max(0, min(index, len(songs) - 1)))

    async def _songs_for(self, route: str, query: dict[str, list[str]]) -> list[Song]:
        item_id = self._q(query, "id")
        keyword = self._q(query, "kv") or ""

        if route == "163/playlist":
            return await self.client.async_playlist_songs(item_id)
        if route == "163/album":
            return await self.client.async_album_songs(item_id)
        if route == "163/radio/playlist":
            return await self.client.async_dj_programs(item_id)
        if route == "163/artist/playlist":
            return await self.client.async_artist_songs(item_id)
        if route == "163/my/daily":
            return await self.client.async_recommend_songs()
        if route == "163/my/ilike":
            return await self._liked_songs()
        if route == "163/my/cloud":
            return await self.client.async_user_cloud()
        if route == "search/songs":
            return await self.client.async_search_songs(keyword, limit=50)
        # 旧版快捷播放 URI
        if route == "play/song":
            songs = await self.client.async_search_songs(keyword, limit=1)
            return songs
        if route == "play/singer":
            artists = await self.client.async_search_artists(keyword, limit=1)
            return await self.client.async_artist_songs(artists[0].id) if artists else []
        if route == "play/list":
            playlists = await self.client.async_search_playlists(keyword, limit=1)
            return await self.client.async_playlist_songs(playlists[0].id) if playlists else []
        if route == "play/radio":
            radios = await self.client.async_search_radios(keyword, limit=1)
            return await self.client.async_dj_programs(radios[0].id) if radios else []
        if route == "search":
            return await self.client.async_search_songs(keyword, limit=50)
        return []

    # ------------------------------------------------------------------
    # 节点构造
    # ------------------------------------------------------------------

    def _root(self) -> BrowseMedia:
        children = [
            _node(
                "我的音乐",
                MY,
                MediaClass.DIRECTORY,
                MediaType.CHANNEL,
                can_expand=True,
                thumbnail="https://p2.music.126.net/tGHU62DTszbFQ37W9qPHcg==/2002210674180197.jpg",
            ),
            _node(
                "排行榜",
                TOPLIST,
                MediaClass.PLAYLIST,
                MediaType.PLAYLIST,
                can_expand=True,
                thumbnail="https://p2.music.126.net/pcYHpMkdC69VVvWiynNklA==/109951166952713766.jpg",
            ),
            _node(
                "搜索",
                SEARCH,
                MediaClass.DIRECTORY,
                MediaType.CHANNEL,
                can_expand=True,
            ),
            _node(
                "媒体库",
                MEDIA_SOURCE,
                MediaClass.DIRECTORY,
                MediaType.CHANNEL,
                can_expand=True,
                thumbnail="https://brands.home-assistant.io/_/media_source/icon.png",
            ),
            _node(
                "播放队列",
                LOCAL_QUEUE,
                MediaClass.PLAYLIST,
                MediaType.PLAYLIST,
                can_expand=True,
            ),
        ]
        return _node(
            NAME,
            PROTOCOL,
            MediaClass.DIRECTORY,
            MediaType.CHANNEL,
            can_expand=True,
            children=children,
        )

    def _my_node(self, content_id: str, title: str) -> BrowseMedia:
        if not self.runtime.logged_in:
            account = "未登录"
            children = [
                _node(
                    "扫码登录",
                    f"{MY_LOGIN}?action=menu&title={quote('扫码登录')}",
                    MediaClass.DIRECTORY,
                    MediaType.CHANNEL,
                    can_expand=True,
                    thumbnail="https://p1.music.126.net/kMuXXbwHbduHpLYDmHXrlA==/109951168152833223.jpg",
                )
            ]
        else:
            account = self.runtime.account.nickname or str(self.runtime.account.uid)
            children = [
                self._entry("每日推荐歌曲", MY_DAILY, MediaClass.TRACK, MediaType.TRACK, True),
                self._entry("每日推荐歌单", MY_RECOMMEND, MediaClass.PLAYLIST, MediaType.PLAYLIST, True),
                self._entry("我喜欢的音乐", MY_ILIKE, MediaClass.PLAYLIST, MediaType.PLAYLIST, True),
                self._entry("我的歌单", MY_CREATED, MediaClass.DIRECTORY, MediaType.CHANNEL, True),
                self._entry("我的云盘", MY_CLOUD, MediaClass.PLAYLIST, MediaType.PLAYLIST, True),
                self._entry("我的电台", MY_RADIO, MediaClass.DIRECTORY, MediaType.CHANNEL, True),
                self._entry("我的歌手", MY_ARTIST, MediaClass.DIRECTORY, MediaType.CHANNEL, True),
                self._entry(
                    f"账号：{account}（可重新扫码）",
                    f"{MY_LOGIN}?action=menu",
                    MediaClass.DIRECTORY,
                    MediaType.CHANNEL,
                    True,
                    thumbnail=self.runtime.account.avatar or None,
                ),
            ]
        return _node(
            title or "我的音乐",
            content_id,
            MediaClass.DIRECTORY,
            MediaType.CHANNEL,
            can_expand=True,
            children=children,
        )

    def _entry(
        self,
        title: str,
        path: str,
        media_class: str,
        media_type: str,
        can_play: bool = False,
        *,
        thumbnail: str | None = None,
    ) -> BrowseMedia:
        return _node(
            title,
            f"{path}{'&' if '?' in path else '?'}title={quote(title)}",
            media_class,
            media_type,
            can_play=can_play,
            can_expand=True,
            thumbnail=thumbnail,
        )

    async def _toplist(self, content_id: str, title: str) -> BrowseMedia:
        collections = await self.client.async_toplist()
        return self._collections_node(title or "排行榜", content_id, collections)

    async def _user_playlists(self, content_id: str, title: str) -> BrowseMedia:
        uid = self._require_uid()
        collections = await self.client.async_user_playlists(uid)
        return self._collections_node(title or "我的歌单", content_id, collections)

    async def _user_radios(self, content_id: str, title: str) -> BrowseMedia:
        collections = await self.client.async_dj_sublist()
        return self._collections_node(title or "我的电台", content_id, collections)

    async def _user_artists(self, content_id: str, title: str) -> BrowseMedia:
        collections = await self.client.async_artist_sublist()
        return self._collections_node(title or "我的歌手", content_id, collections)

    async def _liked_songs(self) -> list[Song]:
        uid = self._require_uid()
        playlist_id = await self.client.async_liked_playlist_id(uid)
        if playlist_id is None:
            return []
        return await self.client.async_playlist_songs(playlist_id)

    def _collections_node(
        self, title: str, content_id: str, collections: list[Collection]
    ) -> BrowseMedia:
        children = [
            self._collection_node(item)
            for item in collections
            if item.id
        ]
        return _node(
            title,
            content_id,
            MediaClass.DIRECTORY,
            MediaType.CHANNEL,
            can_expand=True,
            children=children,
        )

    def _collection_node(self, item: Collection) -> BrowseMedia:
        if item.kind == "artist":
            path = ARTIST_PLAYLIST
            media_class = MediaClass.ARTIST
            media_type = MediaType.ARTIST
        elif item.kind == "radio":
            path = RADIO_PLAYLIST
            media_class = MediaClass.PLAYLIST
            media_type = MediaType.PLAYLIST
        elif item.kind == "album":
            path = ALBUM
            media_class = MediaClass.ALBUM
            media_type = MediaType.ALBUM
        else:
            path = PLAYLIST
            media_class = MediaClass.PLAYLIST
            media_type = MediaType.PLAYLIST

        return _node(
            item.name or str(item.id),
            f"{path}?title={quote(item.name or '')}&id={item.id}",
            media_class,
            media_type,
            can_play=False,
            can_expand=True,
            thumbnail=self.runtime.cover_url(item.cover),
        )

    def _songs_node(
        self, title: str, content_id: str, songs: list[Song], *, can_play: bool = False
    ) -> BrowseMedia:
        children = [
            self._song_node(song, f"{content_id}&index={index}")
            for index, song in enumerate(songs)
        ]
        return _node(
            title,
            content_id,
            MediaClass.PLAYLIST,
            MediaType.PLAYLIST,
            can_play=can_play,
            can_expand=bool(children),
            children=children,
        )

    def _song_node(self, song: Song, content_id: str) -> BrowseMedia:
        title = song.name or "未知曲目"
        if song.artist:
            title = f"{title} - {song.artist}"
        return _node(
            title,
            content_id,
            MediaClass.TRACK,
            MediaType.TRACK,
            can_play=True,
            thumbnail=self.runtime.cover_url(song.cover),
        )

    def _queue_node(
        self, media_player: "MediaPlayerEntity", content_id: str, title: str
    ) -> BrowseMedia:
        queue: list[Song] = list(getattr(media_player, "queue", []) or [])
        children = [
            self._song_node(song, f"{LOCAL_QUEUE}?title={quote('播放队列')}&index={index}")
            for index, song in enumerate(queue)
        ]
        return _node(
            (title or "播放队列") + f"（{len(queue)} 首）",
            content_id,
            MediaClass.PLAYLIST,
            MediaType.PLAYLIST,
            can_expand=bool(children),
            children=children,
        )

    # ------------------------------------------------------------------
    # 搜索
    # ------------------------------------------------------------------

    async def _search(
        self, content_id: str, query: dict[str, list[str]], title: str
    ) -> BrowseMedia:
        keyword = self._q(query, "kv")
        if not keyword:
            keywords = await self.client.async_hot_keywords()
            children = [
                _node(
                    word,
                    f"{SEARCH}?title={quote(word)}&kv={quote(word)}",
                    MediaClass.DIRECTORY,
                    MediaType.CHANNEL,
                    can_expand=True,
                )
                for word in keywords
            ]
            return _node(
                title or "热门搜索",
                content_id,
                MediaClass.DIRECTORY,
                MediaType.CHANNEL,
                can_expand=True,
                children=children,
            )

        songs = await self.client.async_search_songs(keyword, limit=20)
        quoted = quote(keyword)
        children = [
            _node(
                "歌手",
                f"{PROTOCOL}search/artists?title={quote('歌手')}&kv={quoted}",
                MediaClass.ARTIST,
                MediaType.ARTIST,
                can_expand=True,
            ),
            _node(
                "歌单",
                f"{PROTOCOL}search/playlists?title={quote('歌单')}&kv={quoted}",
                MediaClass.PLAYLIST,
                MediaType.PLAYLIST,
                can_expand=True,
            ),
            _node(
                "电台",
                f"{PROTOCOL}search/radios?title={quote('电台')}&kv={quoted}",
                MediaClass.PLAYLIST,
                MediaType.PLAYLIST,
                can_expand=True,
            ),
        ]
        children.extend(
            self._song_node(song, f"{content_id}&index={index}")
            for index, song in enumerate(songs)
        )
        return _node(
            f"搜索：{keyword}",
            content_id,
            MediaClass.DIRECTORY,
            MediaType.CHANNEL,
            can_play=False,
            can_expand=True,
            children=children,
        )

    # ------------------------------------------------------------------
    # 扫码登录
    # ------------------------------------------------------------------

    async def _login_node(
        self, content_id: str, query: dict[str, list[str]], title: str
    ) -> BrowseMedia:
        action = self._q(query, "action") or "menu"

        if action == "login":
            key = self._q(query, "id") or ""
            result = await self.client.async_qr_check(key)
            code = int(result.get("code") or 0)
            message = result.get("message") or "未知结果"
            if code == 803:
                account = result.get("account") or await self.client.async_account()
                await self.runtime.async_set_account(account)
                self.runtime.qr.update(key=None, time=0.0, url="")
                running = f"{message}，返回「我的音乐」即可使用"
            else:
                running = f"{message}，点击返回重试"
            return _node(
                running,
                content_id,
                MediaClass.DIRECTORY,
                MediaType.CHANNEL,
                can_expand=False,
            )

        qr = self.runtime.qr
        now = time.time()
        if not qr.get("key") or now - float(qr.get("time") or 0) > 300:
            key = await self.client.async_qr_key()
            url = f"https://music.163.com/login?codekey={key}"
            qr.update(key=key, time=now, url=url)

        image = QR_IMAGE_URL.format(quote(str(qr["url"]), safe=""))
        check_id = f"{MY_LOGIN}?action=login&id={qr['key']}&title={quote('检查登录')}"
        return _node(
            title or "用网易云APP扫码，然后点“检查登录”",
            content_id,
            MediaClass.DIRECTORY,
            MediaType.CHANNEL,
            can_expand=True,
            children=[
                _node(
                    "检查登录",
                    check_id,
                    MediaClass.DIRECTORY,
                    MediaType.CHANNEL,
                    can_expand=True,
                    thumbnail=image,
                )
            ],
            thumbnail=image,
        )

    # ------------------------------------------------------------------
    # 小工具
    # ------------------------------------------------------------------

    def _require_uid(self) -> int:
        if not self.runtime.logged_in:
            raise LoginRequired("请先在「我的音乐 → 扫码登录」里登录网易云账号")
        assert self.runtime.account is not None
        return self.runtime.account.uid

    @staticmethod
    def _q(query: dict[str, list[str]], key: str) -> Any:
        values = query.get(key)
        return values[0] if values else None
