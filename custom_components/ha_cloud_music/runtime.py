"""集成运行时：客户端、登录态、播放链接签名。"""

from __future__ import annotations

import asyncio
import base64
import hashlib
import hmac
import json
import logging
import secrets
import time
from dataclasses import dataclass, field
from typing import Any

import aiohttp
from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant
from homeassistant.helpers.network import get_url
from homeassistant.helpers.storage import Store

from . import bilibili
from .api import Account, NeteaseClient, NeteaseError, Song
from .api.models import SOURCE_NETEASE
from .browse import CloudMusicBrowser
from .bilibili import BilibiliClient
from .const import (
    CONF_BILIBILI_FALLBACK,
    CONF_PROXY,
    CONF_QUALITY,
    DEFAULT_BILIBILI_FALLBACK,
    DEFAULT_PROXY,
    DEFAULT_QUALITY,
    STORAGE_AUTH,
    STORAGE_SECRET,
    STREAM_PATH,
    STREAM_TOKEN_TTL,
)

_LOGGER = logging.getLogger(__name__)


@dataclass(slots=True)
class StreamTarget:
    """一次播放要用的上游地址，以及是否需要集成代理。"""

    url: str
    headers: dict[str, str] = field(default_factory=dict)
    proxy: bool = False
    source: str = SOURCE_NETEASE
    title: str = ""
    duration: int = 0  # 毫秒

    def to_dict(self) -> dict[str, Any]:
        return {
            "url": self.url,
            "source": self.source,
            "title": self.title,
            "duration": self.duration,
        }


class CloudMusicRuntime:
    """一个配置条目的全部状态；卸载时关闭自己的 aiohttp 会话。"""

    def __init__(self, hass: HomeAssistant, entry: ConfigEntry) -> None:
        self.hass = hass
        self.entry = entry
        self.session: aiohttp.ClientSession | None = None
        self.client: NeteaseClient | None = None
        self.account: Account | None = None
        self.bilibili = BilibiliClient()
        self.browser = CloudMusicBrowser(self)
        self.qr: dict[str, Any] = {"key": None, "time": 0.0, "url": ""}
        self._auth_store = Store(hass, 1, STORAGE_AUTH)
        self._secret_store = Store(hass, 1, STORAGE_SECRET)
        self._secret = b""
        self._save_lock = asyncio.Lock()
        self._base_url = ""

    # ------------------------------------------------------------------
    # 生命周期
    # ------------------------------------------------------------------

    async def async_setup(self) -> None:
        auth = await self._auth_store.async_load() or {}
        secret_b64 = await self._secret_store.async_load()
        if not secret_b64:
            secret_b64 = base64.b64encode(secrets.token_bytes(32)).decode()
            await self._secret_store.async_save(secret_b64)
        self._secret = base64.b64decode(secret_b64)

        self._base_url = self._resolve_base_url()

        self.session = aiohttp.ClientSession(
            cookie_jar=aiohttp.DummyCookieJar(),
            timeout=aiohttp.ClientTimeout(total=20),
        )
        self.client = NeteaseClient(
            self.session,
            auth.get("cookies") or {},
            quality=self.quality,
            on_cookies=self._async_persist_cookies,
        )

        profile = auth.get("account") or {}
        if profile.get("uid"):
            self.account = Account(
                uid=int(profile["uid"]),
                nickname=profile.get("nickname") or "",
                avatar=profile.get("avatar") or "",
                vip_type=int(profile.get("vip_type") or 0),
            )

        if self.client.cookies.get("MUSIC_U"):
            try:
                account = await asyncio.wait_for(self.client.async_account(), timeout=12)
            except (NeteaseError, asyncio.TimeoutError) as err:
                _LOGGER.debug("校验网易云登录态失败：%s", err)
            else:
                if account is not None:
                    self.account = account
                else:
                    _LOGGER.info("网易云登录态已失效，请在集成选项里重新登录")
                    self.account = None

    async def async_close(self) -> None:
        if self.session is not None:
            await self.session.close()
            self.session = None

    # ------------------------------------------------------------------
    # 配置 / 登录态
    # ------------------------------------------------------------------

    @property
    def quality(self) -> str:
        return self.entry.options.get(CONF_QUALITY) or DEFAULT_QUALITY

    @property
    def proxy(self) -> bool:
        return bool(self.entry.options.get(CONF_PROXY, DEFAULT_PROXY))

    @property
    def logged_in(self) -> bool:
        return self.account is not None

    def _resolve_base_url(self) -> str:
        for kwargs in ({"prefer_external": True}, {"allow_internal": True, "allow_external": False}):
            try:
                return get_url(self.hass, **kwargs).rstrip("/")
            except Exception:  # NoURLAvailableError 等
                continue
        return ""

    async def _async_persist_cookies(self, cookies: dict[str, str]) -> None:
        await self._async_save_auth()

    async def _async_save_auth(self) -> None:
        if self.client is None:
            return
        account = None
        if self.account is not None:
            account = {
                "uid": self.account.uid,
                "nickname": self.account.nickname,
                "avatar": self.account.avatar,
                "vip_type": self.account.vip_type,
            }
        async with self._save_lock:
            await self._auth_store.async_save(
                {"cookies": self.client.cookies, "account": account}
            )

    async def async_set_account(self, account: Account | None) -> None:
        self.account = account
        await self._async_save_auth()

    async def async_login_cellphone(self, phone: str, password: str) -> Account:
        assert self.client is not None
        account = await self.client.async_login_cellphone(phone, password)
        await self.async_set_account(account)
        return account

    async def async_login_email(self, email: str, password: str) -> Account:
        assert self.client is not None
        account = await self.client.async_login_email(email, password)
        await self.async_set_account(account)
        return account

    async def async_login_cookie(self, cookie: str) -> Account:
        assert self.client is not None
        account = await self.client.async_login_cookie(cookie)
        await self.async_set_account(account)
        return account

    async def async_logout(self) -> None:
        if self.client is not None:
            await self.client.async_logout()
        await self.async_set_account(None)

    # ------------------------------------------------------------------
    # 播放链接
    # ------------------------------------------------------------------

    def cover_url(self, url: str | None, size: int = 200) -> str | None:
        if not url:
            return None
        if url.startswith("//"):
            url = f"https:{url}"
        elif url.startswith("http://"):
            url = f"https://{url[7:]}"
        if "music.126.net" in url and "?" not in url:
            return f"{url}?param={size}y{size}"
        return url

    async def async_direct_url(self, song: Song) -> str:
        """取上游可播放直链（含 B 站兜底）。"""
        target = await self.async_play_target(song)
        return target.url

    def stream_url(self, song: Song, level: str | None = None, proxy: bool = False) -> str:
        """给播放器用的本地签名地址；拿不到 HA 地址时退回上游直链。"""
        if song.direct_url and not self._base_url:
            return song.direct_url
        if not self._base_url:
            return ""
        token = self._sign_token(
            {
                "i": str(song.id),
                "n": song.name,
                "a": song.artist,
                "d": song.duration,
                "q": level or self.quality,
                "x": int(time.time()) + STREAM_TOKEN_TTL,
                "p": 1 if (proxy or self.proxy) else 0,
            }
        )
        return f"{self._base_url}{STREAM_PATH}?t={token}"

    async def async_song_url(self, song: Song) -> str:
        """播放器拿到的地址；有 HA 外部地址时一律走签名代理入口。"""
        url = self.stream_url(song)
        if url:
            return url
        return await self.async_direct_url(song)

    # ------------------------------------------------------------------
    # 取链分流：会员走网易云，其余用 B 站兜底
    # ------------------------------------------------------------------

    @property
    def is_vip(self) -> bool:
        """网易云账号当前是否有效会员。"""
        return bool(self.account is not None and self.account.vip_type > 0)

    @property
    def bilibili_fallback(self) -> bool:
        return bool(
            self.entry.options.get(
                CONF_BILIBILI_FALLBACK, DEFAULT_BILIBILI_FALLBACK
            )
        )

    async def _netease_target(self, song_id: int | str, level: str | None) -> StreamTarget | None:
        """网易云直链；拿不到完整音轨（无版权 / 只给试听片）时返回 None。"""
        assert self.client is not None
        try:
            info = await self.client.async_song_url(song_id, level=level)
        except NeteaseError as err:
            _LOGGER.debug("网易云取链失败 %s：%s", song_id, err)
        else:
            if info.url and not info.trial:
                return StreamTarget(url=info.url)
            if info.trial:
                _LOGGER.debug("歌曲 %s 只返回试听片，改用 B 站兜底", song_id)
        # 云盘上传的曲目 id 与外链 id 不同，再试一次映射
        url = await self.client.async_cloud_song_url(song_id)
        if url:
            return StreamTarget(url=url, proxy=True)
        return None

    async def _bilibili_target(
        self, name: str, artist: str, duration_ms: int, cache_key: str
    ) -> StreamTarget:
        """B 站搜索兜底：取第一条结果的音轨，强制走集成代理（需要带 Referer）。"""
        keyword = bilibili.BilibiliClient.search_keyword(name, artist)
        assert self.session is not None
        audio = await self.bilibili.resolve(
            self.session,
            keyword,
            expect_duration=round(duration_ms / 1000) if duration_ms else 0,
            cache_key=cache_key,
        )
        if audio is None or not audio.url:
            raise NeteaseError("网易云与哔哩哔哩都没有找到可播放的音轨")
        _LOGGER.debug("B 站兜底命中：%s → %s", keyword, audio.title)
        return StreamTarget(
            url=audio.url,
            headers=dict(bilibili.STREAM_HEADERS),
            proxy=True,
            source="bilibili",
            title=audio.title,
            duration=audio.duration * 1000,
        )

    async def async_play_target(
        self, song: Song, level: str | None = None
    ) -> StreamTarget:
        """按账号身份和取链结果决定这次播放用哪个源。

        - 会员：网易云正常取链，失败（版权下架等）再兜底；
        - 非会员：网易云的免费曲目照常播，会员曲目只会返试听片，同样兜底。
        """
        if song.direct_url:
            return StreamTarget(url=song.direct_url)
        if song.source != SOURCE_NETEASE:
            raise NeteaseError("该曲目没有可用的播放地址")

        target = await self._netease_target(song.id, level)
        if target is not None:
            return target
        if not self.bilibili_fallback:
            raise NeteaseError("这首歌需要会员或没有版权")
        return await self._bilibili_target(
            song.name, song.artist, song.duration, cache_key=f"bili:{song.id}"
        )

    async def async_stream_target(self, payload: dict[str, Any]) -> StreamTarget:
        """代理视图按签名里的歌曲信息现取一次链接。"""
        song = Song(
            id=payload.get("i"),
            name=str(payload.get("n") or ""),
            artists=[payload["a"]] if payload.get("a") else [],
            duration=int(payload.get("d") or 0),
        )
        return await self.async_play_target(song, level=str(payload.get("q") or self.quality))

    # ------------------------------------------------------------------
    # 签名
    # ------------------------------------------------------------------

    def _sign_token(self, payload: dict[str, Any]) -> str:
        body = json.dumps(payload, separators=(",", ":")).encode()
        signature = hmac.new(self._secret, body, hashlib.sha256).digest()[:16]
        return f"{_b64(body)}.{_b64(signature)}"

    def verify_token(self, token: str | None) -> dict[str, Any] | None:
        if not token or "." not in token:
            return None
        body_b64, sig_b64 = token.split(".", 1)
        try:
            body = _unb64(body_b64)
            signature = _unb64(sig_b64)
        except ValueError:
            return None
        expected = hmac.new(self._secret, body, hashlib.sha256).digest()[:16]
        if not hmac.compare_digest(signature, expected):
            return None
        try:
            payload = json.loads(body)
        except ValueError:
            return None
        if not isinstance(payload, dict):
            return None
        try:
            expired = int(payload.get("x") or 0) < time.time()
        except (TypeError, ValueError):
            expired = True
        if expired:
            return None
        return payload


def _b64(data: bytes) -> str:
    return base64.urlsafe_b64encode(data).rstrip(b"=").decode()


def _unb64(data: str) -> bytes:
    padding = "=" * (-len(data) % 4)
    return base64.urlsafe_b64decode(data + padding)
