"""内置网易云音乐客户端。

对应原来外挂的 ``NeteaseCloudMusicApi`` 服务：所有接口都在进程内直接请求
``music.163.com``，不再需要单独部署 Node 服务。

- 匿名接口走网页版 ``/api/*``（搜索、歌单、歌手、电台、榜单、云盘）
- 需要身份的接口走 ``/weapi/*``（登录、每日推荐、歌曲直链）
- cookie 自己维护，不依赖 aiohttp 的全局 CookieJar，便于持久化到 HA
"""

from __future__ import annotations

import asyncio
import json
import time
from typing import Any, Awaitable, Callable, Iterable

import aiohttp

from . import crypto
from .errors import ApiError, LoginFailed, LoginRequired, NeteaseError
from .models import (
    DEFAULT_COVER,
    SEARCH_ALBUM,
    SEARCH_ARTIST,
    SEARCH_DJRADIO,
    SEARCH_PLAYLIST,
    SEARCH_SONG,
    Account,
    Collection,
    Song,
    StreamInfo,
)

BASE_URL = "https://music.163.com"

USER_AGENT = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/122.0.0.0 Safari/537.36"
)

QUALITY_LEVELS = {
    "standard": "标准",
    "higher": "较高",
    "exhigh": "极高",
    "lossless": "无损",
    "hires": "Hi-Res",
}

_ACCOUNT_OK = (200,)


class NeteaseClient:
    """一个账号一个实例；cookie 变化时回调 ``on_cookies`` 便于落盘。"""

    def __init__(
        self,
        session: aiohttp.ClientSession,
        cookies: dict[str, str] | None = None,
        *,
        quality: str = "exhigh",
        on_cookies: Callable[[dict[str, str]], Awaitable[None]] | None = None,
    ) -> None:
        self._session = session
        self.cookies: dict[str, str] = dict(cookies or {})
        self.quality = quality if quality in QUALITY_LEVELS else "exhigh"
        self._on_cookies = on_cookies
        self._cloud_cache: tuple[float, dict[str, int]] = (0.0, {})
        self._lock = asyncio.Lock()

    # ------------------------------------------------------------------
    # 基础请求
    # ------------------------------------------------------------------

    def _headers(self) -> dict[str, str]:
        headers = {
            "User-Agent": USER_AGENT,
            "Referer": f"{BASE_URL}/",
            "Origin": BASE_URL,
            "Accept": "*/*",
        }
        if self.cookies:
            headers["Cookie"] = "; ".join(f"{k}={v}" for k, v in self.cookies.items())
        return headers

    async def _absorb_cookies(self, response: aiohttp.ClientResponse) -> None:
        try:
            items = response.cookies.items()
        except Exception:  # 个别畸形 Set-Cookie 不该影响主流程
            return
        changed = False
        for key, morsel in items:
            value = morsel.value
            if value and self.cookies.get(key) != value:
                self.cookies[key] = value
                changed = True
        if changed and self._on_cookies is not None:
            await self._on_cookies(self.cookies)

    async def _request(
        self,
        method: str,
        path: str,
        *,
        params: dict[str, Any] | None = None,
        data: dict[str, Any] | None = None,
        encrypted: str | None = None,
    ) -> dict[str, Any]:
        url = f"{BASE_URL}{path}"
        form: dict[str, Any] | None = None
        if encrypted == "weapi":
            payload = dict(data or {})
            csrf = self.cookies.get("__csrf")
            if csrf:
                payload.setdefault("csrf_token", csrf)
            form = crypto.weapi(payload)
        elif encrypted == "eapi":
            form = crypto.eapi(path, dict(data or {}))
        elif data is not None:
            form = data

        try:
            async with self._session.request(
                method,
                url,
                params=params,
                data=form,
                headers=self._headers(),
                timeout=aiohttp.ClientTimeout(total=20),
                allow_redirects=True,
            ) as response:
                await self._absorb_cookies(response)
                text = await response.text()
                status = response.status
        except asyncio.TimeoutError as err:
            raise NeteaseError("请求网易云超时") from err
        except aiohttp.ClientError as err:
            raise NeteaseError(f"请求网易云失败：{err}") from err

        if status >= 400:
            raise NeteaseError(f"网易云返回 HTTP {status}", status)
        try:
            result = json.loads(text)
        except ValueError as err:
            raise NeteaseError(f"网易云返回了非 JSON 内容：{text[:80]}") from err
        if not isinstance(result, dict):
            raise NeteaseError("网易云返回结构异常")
        return result

    async def _get(self, path: str, **params: Any) -> dict[str, Any]:
        return await self._request("GET", path, params={k: v for k, v in params.items() if v is not None})

    async def _post(self, path: str, data: dict[str, Any]) -> dict[str, Any]:
        return await self._request("POST", path, data=data)

    async def _weapi(self, path: str, data: dict[str, Any]) -> dict[str, Any]:
        return await self._request("POST", path, data=data, encrypted="weapi")

    @staticmethod
    def _ensure(data: dict[str, Any], *, ok: Iterable[int] = _ACCOUNT_OK) -> dict[str, Any]:
        code = data.get("code")
        if code is None:
            return data
        if int(code) in ok:
            return data
        message = data.get("message") or data.get("msg") or "接口返回失败"
        if int(code) in (301, 302):
            raise LoginRequired(message)
        raise ApiError(message, int(code))

    # ------------------------------------------------------------------
    # 登录 / 账号
    # ------------------------------------------------------------------

    async def async_account(self) -> Account | None:
        data = await self._get("/api/nuser/account/get")
        if data.get("code") not in (200, None):
            return None
        account = data.get("account")
        if not account:
            return None
        return Account.from_api(account, data.get("profile"))

    async def async_login_cellphone(
        self, phone: str, password: str, countrycode: str = "86"
    ) -> Account:
        data = await self._weapi(
            "/weapi/login/cellphone",
            {
                "phone": phone.strip(),
                "countrycode": countrycode.strip() or "86",
                "password": crypto.md5(password),
                "rememberLogin": "true",
            },
        )
        _ensure_login(data, "手机号或密码不正确")
        account = await self.async_account()
        if account is None:
            account = Account(uid=int(data.get("account", {}).get("id") or 0))
        return account

    async def async_login_email(self, email: str, password: str) -> Account:
        data = await self._weapi(
            "/weapi/login",
            {
                "username": email.strip(),
                "password": crypto.md5(password),
                "rememberLogin": "true",
            },
        )
        _ensure_login(data, "邮箱或密码不正确")
        account = await self.async_account()
        if account is None:
            account = Account(uid=int(data.get("account", {}).get("id") or 0))
        return account

    async def async_login_cookie(self, cookie: str) -> Account:
        parsed = _parse_cookie(cookie)
        if not parsed.get("MUSIC_U"):
            raise LoginFailed("Cookie 里缺少 MUSIC_U")
        self.cookies.update(parsed)
        account = await self.async_account()
        if account is None:
            raise LoginFailed("Cookie 已失效，请重新获取")
        if self._on_cookies is not None:
            await self._on_cookies(self.cookies)
        return account

    async def async_logout(self) -> None:
        try:
            await self._get("/api/logout")
        except NeteaseError:
            pass
        self.cookies.clear()
        if self._on_cookies is not None:
            await self._on_cookies(self.cookies)

    async def async_qr_key(self) -> str:
        data = await self._weapi("/weapi/login/qrcode/unikey", {"type": 1})
        self._ensure(data)
        key = data.get("unikey")
        if not key:
            raise ApiError("获取登录二维码失败")
        return str(key)

    async def async_qr_check(self, key: str) -> dict[str, Any]:
        """返回 ``{"code": 801/802/800/803, "message": ...}``。"""
        data = await self._weapi(
            "/weapi/login/qrcode/client/login", {"key": key, "type": 1}
        )
        code = int(data.get("code") or 0)
        if code == 803:
            account = await self.async_account()
            if account is not None:
                data["account"] = account
        return data

    # ------------------------------------------------------------------
    # 搜索
    # ------------------------------------------------------------------

    async def async_search_raw(
        self, keyword: str, search_type: int = SEARCH_SONG, limit: int = 30, offset: int = 0
    ) -> dict[str, Any]:
        data = await self._post(
            "/api/search/get",
            {
                "s": keyword,
                "type": search_type,
                "limit": limit,
                "offset": offset,
            },
        )
        self._ensure(data)
        return data

    async def async_search_songs(
        self, keyword: str, limit: int = 30, offset: int = 0
    ) -> list[Song]:
        data = await self.async_search_raw(keyword, SEARCH_SONG, limit, offset)
        items = ((data.get("result") or {}).get("songs")) or []
        songs = [Song.from_api(item) for item in items if item.get("id")]
        return await self._enrich(songs)

    async def async_search_artists(self, keyword: str, limit: int = 20) -> list[Collection]:
        data = await self.async_search_raw(keyword, SEARCH_ARTIST, limit)
        return [
            Collection.from_artist(item)
            for item in ((data.get("result") or {}).get("artists")) or []
        ]

    async def async_search_playlists(self, keyword: str, limit: int = 20) -> list[Collection]:
        data = await self.async_search_raw(keyword, SEARCH_PLAYLIST, limit)
        return [
            Collection.from_playlist(item)
            for item in ((data.get("result") or {}).get("playlists")) or []
        ]

    async def async_search_radios(self, keyword: str, limit: int = 20) -> list[Collection]:
        data = await self.async_search_raw(keyword, SEARCH_DJRADIO, limit)
        return [
            Collection.from_radio(item)
            for item in ((data.get("result") or {}).get("djRadios")) or []
        ]

    async def async_search_albums(self, keyword: str, limit: int = 20) -> list[Collection]:
        data = await self.async_search_raw(keyword, SEARCH_ALBUM, limit)
        return [
            Collection.from_album(item)
            for item in ((data.get("result") or {}).get("albums")) or []
        ]

    async def async_hot_keywords(self) -> list[str]:
        try:
            data = await self._get("/api/hotsearchlist/get")
        except NeteaseError:
            return []
        rows = data.get("data") or []
        return [str(row.get("searchWord")) for row in rows if row.get("searchWord")]

    async def _enrich(self, songs: list[Song]) -> list[Song]:
        """搜索结果经常缺封面/专辑，批量补一次 song/detail。"""
        ids = [song.id for song in songs if song.cover in ("", DEFAULT_COVER)]
        if not ids:
            return songs
        try:
            details = await self.async_song_detail(ids)
        except NeteaseError:
            return songs
        for song in songs:
            detail = details.get(str(song.id))
            if not detail:
                continue
            fresh = Song.from_api(detail)
            song.name = song.name or fresh.name
            song.artists = song.artists or fresh.artists
            song.album = song.album or fresh.album
            song.duration = song.duration or fresh.duration
            song.cover = fresh.cover or song.cover
        return songs

    # ------------------------------------------------------------------
    # 曲目
    # ------------------------------------------------------------------

    async def async_song_detail(self, ids: Iterable[int | str]) -> dict[str, dict[str, Any]]:
        joined = ",".join(str(i) for i in ids)
        data = await self._get("/api/song/detail", ids=f"[{joined}]")
        self._ensure(data)
        return {str(item.get("id")): item for item in data.get("songs") or []}

    async def async_song_url(
        self, song_id: int | str, level: str | None = None
    ) -> StreamInfo:
        """取播放直链；优先 weapi（登录后能拿到更高音质）。"""
        quality = level or self.quality
        try:
            data = await self._weapi(
                "/weapi/song/enhance/player/url/v1",
                {
                    "ids": f"[{song_id}]",
                    "level": quality,
                    "encodeType": "flac",
                },
            )
            rows = data.get("data") or []
            if rows:
                info = StreamInfo.from_api(rows[0])
                if info.url:
                    return info
        except NeteaseError:
            pass

        data = await self._get(
            "/api/song/enhance/player/url",
            id=song_id,
            ids=f"[{song_id}]",
            br=320000,
        )
        self._ensure(data)
        rows = data.get("data") or []
        if not rows:
            raise ApiError("没有拿到播放地址")
        info = StreamInfo.from_api(rows[0])
        if not info.url:
            raise ApiError("这首歌需要会员或没有版权", info.fee or -110)
        return info

    async def async_cloud_song_url(self, song_id: int | str) -> str | None:
        """音乐云盘上传的曲目，id 与外链 id 不同，需要映射。"""
        mapping = await self._cloud_mapping()
        real_id = mapping.get(str(song_id))
        if not real_id:
            return None
        try:
            info = await self.async_song_url(real_id)
        except NeteaseError:
            return None
        return info.url or None

    async def _cloud_mapping(self) -> dict[str, int]:
        now = time.monotonic()
        cached_at, mapping = self._cloud_cache
        if mapping and now - cached_at < 300:
            return mapping
        data = await self._get("/api/user/cloud", limit=500, offset=0)
        self._ensure(data)
        result: dict[str, int] = {}
        for item in data.get("data") or []:
            sid = item.get("songId")
            real = item.get("simpleSong", {}).get("id")
            if sid and real:
                result[str(sid)] = int(real)
        self._cloud_cache = (now, result)
        return result

    # ------------------------------------------------------------------
    # 歌单 / 专辑 / 歌手 / 电台 / 榜单
    # ------------------------------------------------------------------

    async def async_playlist_detail(self, playlist_id: int | str) -> dict[str, Any]:
        data = await self._get("/api/v6/playlist/detail", id=playlist_id, n=1000)
        self._ensure(data)
        return data.get("playlist") or {}

    async def async_playlist_songs(self, playlist_id: int | str) -> list[Song]:
        try:
            data = await self._get(
                "/api/playlist/track/all", id=playlist_id, limit=1000, offset=0
            )
            self._ensure(data)
            items = data.get("songs") or []
        except NeteaseError:
            items = []
        if not items:
            playlist = await self.async_playlist_detail(playlist_id)
            items = playlist.get("tracks") or []
        return [Song.from_api(item) for item in items if item.get("id")]

    async def async_album_songs(self, album_id: int | str) -> list[Song]:
        data = await self._get("/api/album", id=album_id)
        self._ensure(data)
        return [Song.from_api(item) for item in data.get("songs") or []]

    async def async_artist_songs(self, artist_id: int | str) -> list[Song]:
        data = await self._get("/api/artists", id=artist_id)
        self._ensure(data)
        items = data.get("hotSongs") or []
        artist = (data.get("artist") or {}).get("picUrl") or ""
        songs = [Song.from_api(item) for item in items if item.get("id")]
        if artist:
            for song in songs:
                song.cover = artist
        return songs

    async def async_dj_programs(self, radio_id: int | str, limit: int = 200) -> list[Song]:
        data = await self._get("/api/dj/program", rid=radio_id, limit=limit, offset=0)
        self._ensure(data)
        songs: list[Song] = []
        for program in data.get("programs") or []:
            main = program.get("mainSong") or {}
            song = Song.from_api(main)
            song.album = (program.get("dj") or {}).get("brand") or song.album
            song.cover = program.get("coverUrl") or song.cover
            if song.id:
                songs.append(song)
        return songs

    async def async_user_playlists(self, uid: int | str) -> list[Collection]:
        data = await self._get("/api/user/playlist", uid=uid, limit=1000, offset=0)
        self._ensure(data)
        return [Collection.from_playlist(item) for item in data.get("playlist") or []]

    async def async_user_cloud(self) -> list[Song]:
        data = await self._get("/api/user/cloud", limit=500, offset=0)
        self._ensure(data)
        songs: list[Song] = []
        for item in data.get("data") or []:
            simple = item.get("simpleSong") or {}
            song = Song.from_api(simple) if simple else Song(id=item.get("songId"), name="")
            song.id = item.get("songId") or song.id
            song.album = song.album or item.get("album") or ""
            if song.id:
                songs.append(song)
        return songs

    async def async_dj_sublist(self) -> list[Collection]:
        data = await self._get("/api/dj/sublist")
        self._ensure(data)
        return [Collection.from_radio(item) for item in data.get("djRadios") or []]

    async def async_artist_sublist(self) -> list[Collection]:
        data = await self._get("/api/artist/sublist")
        self._ensure(data)
        return [Collection.from_artist(item) for item in data.get("data") or []]

    async def async_toplist(self) -> list[Collection]:
        data = await self._get("/api/toplist")
        self._ensure(data)
        return [Collection.from_playlist(item) for item in data.get("list") or []]

    async def async_recommend_songs(self) -> list[Song]:
        data = await self._weapi(
            "/weapi/v3/discovery/recommend/songs",
            {"limit": 30, "offset": 0, "total": True},
        )
        self._ensure(data)
        items = (data.get("data") or {}).get("dailySongs") or []
        return [Song.from_api(item) for item in items if item.get("id")]

    async def async_recommend_resources(self) -> list[Collection]:
        data = await self._weapi("/weapi/v1/discovery/recommend/resource", {})
        self._ensure(data)
        return [Collection.from_playlist(item) for item in data.get("recommend") or []]

    async def async_liked_playlist_id(self, uid: int | str) -> int | None:
        playlists = await self.async_user_playlists(uid)
        return int(playlists[0].id) if playlists else None


def _ensure_login(data: dict[str, Any], message: str) -> None:
    """登录接口失败时统一抛 LoginFailed，方便配置流程区分。"""
    code = data.get("code")
    if code is not None and int(code) != 200:
        text = data.get("message") or data.get("msg") or message
        raise LoginFailed(str(text), int(code))


def _parse_cookie(cookie: str) -> dict[str, str]:
    result: dict[str, str] = {}
    ignored = {"path", "domain", "expires", "max-age", "secure", "httponly", "samesite"}
    for part in cookie.replace("\n", ";").split(";"):
        part = part.strip()
        if not part or "=" not in part:
            continue
        key, value = part.split("=", 1)
        key = key.strip()
        if key.lower() in ignored:
            continue
        if key.lower() == "cookie":
            result.update(_parse_cookie(value))
            continue
        if key:
            result[key] = value.strip()
    return result
