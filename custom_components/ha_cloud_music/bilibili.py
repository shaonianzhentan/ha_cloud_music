"""哔哩哔哩兜底音源。

网易云这条路走不通时（非会员、会员过期、版权下架）用它补一首能播的音频：
搜索「歌名 歌手」→ 取第一条结果 → 解析音轨 → 交给集成代理播放。

实现沿用 Media Hub（``custom_components/media_hub/music``）里已经跑通的做法：
- 搜索走 ``x/web-interface/wbi/search/type``（要 wbi 签名，参数不能带 ``page_size``）；
- 取音轨走新的 ``x/player/playurl``，**移动端 UA** + ``fnval=4048``，返回 DASH 里
  30280/30232/30216 三档音频；拿不到再退回 ``platform=html5`` 的 mp4；
- DASH 每条音轨都有 ``baseUrl`` 与 ``backupUrl``，``upos`` 节点比 ``mcdn`` 稳，优先试；
- B 站直链要求 ``Referer: https://www.bilibili.com/``，且常把 Content-Type 报成
  ``application/octet-stream``，所以只能由集成代理转发，不能 302 给播放器。
"""

from __future__ import annotations

import asyncio
import hashlib
import logging
import re
import time
from dataclasses import dataclass, field
from typing import Any
from urllib.parse import quote

import aiohttp

_LOGGER = logging.getLogger(__name__)

API = "https://api.bilibili.com"
NAV_URL = f"{API}/x/web-interface/nav"
SPI_URL = f"{API}/x/frontend/finger/spi"
SEARCH_URL = f"{API}/x/web-interface/wbi/search/type"
SEARCH_ALL_URL = f"{API}/x/web-interface/search/all/v2"
VIEW_URL = f"{API}/x/web-interface/view"
PLAYURL_URL = f"{API}/x/player/playurl"

# 移动端 web UA：``x/player/playurl`` 在移动 UA 下才会给 DASH 音频
MOBILE_UA = (
    "Mozilla/5.0 (iPhone; CPU iPhone OS 9_3_2 like Mac OS X) "
    "AppleWebKit/601.1.46 (KHTML, like Gecko) Version/9.0 Mobile/13F69 Safari/601.1"
)
DESKTOP_UA = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/122.0.0.0 Safari/537.36"
)

API_HEADERS = {
    "User-Agent": DESKTOP_UA,
    "Referer": "https://www.bilibili.com/",
    "Origin": "https://www.bilibili.com",
    "Accept": "application/json, text/plain, */*",
}
MOBILE_HEADERS = {
    "User-Agent": MOBILE_UA,
    "Referer": "https://m.bilibili.com/",
    "Origin": "https://m.bilibili.com",
    "Accept": "application/json, text/plain, */*",
}

# 拉音轨直链时必须带的头，缺 Referer 会 403
STREAM_HEADERS = {
    "User-Agent": MOBILE_UA,
    "Referer": "https://www.bilibili.com/",
    "Origin": "https://www.bilibili.com",
}

# dash 音频 id，从高到低：30280=192k，30232=132k，30216=64k
AUDIO_QUALITY_ORDER = (30280, 30232, 30216)
AUDIO_QUALITY_LABEL = {30280: "192k", 30232: "132k", 30216: "64k"}

# wbi 签名的固定混淆表
_MIXIN_TABLE = (
    46, 47, 18, 2, 53, 8, 23, 32, 15, 50, 10, 31, 58, 3, 45, 35, 27, 43, 5, 49,
    33, 9, 42, 19, 29, 28, 14, 39, 12, 38, 41, 13, 37, 48, 7, 16, 24, 55, 40, 61,
    26, 17, 0, 1, 60, 51, 30, 4, 22, 25, 54, 21, 56, 59, 6, 63, 57, 62, 11, 36,
    20, 34, 44, 52,
)

_TAG_RE = re.compile(r"<[^>]+>")
_NON_WORD_RE = re.compile(r"[\s\-_·・.,，。!！?？:：'\"()（）\[\]【】/\\|]+")


class BilibiliError(Exception):
    """B 站接口异常。"""


def _clean_title(text: str) -> str:
    return _TAG_RE.sub("", text or "").strip()


def _normalize(text: str) -> str:
    return _NON_WORD_RE.sub("", (text or "").lower())


def _duration_of(item: dict[str, Any]) -> int:
    raw = item.get("duration")
    if isinstance(raw, int):
        return raw
    parts = str(raw or "").split(":")
    try:
        total = 0
        for part in parts:
            total = total * 60 + int(part)
        return total
    except ValueError:
        return 0


def _fix_cover(url: str) -> str:
    if not url:
        return ""
    if url.startswith("//"):
        return f"https:{url}"
    if url.startswith("http://"):
        return f"https://{url[7:]}"
    return url


@dataclass(slots=True)
class BilibiliAudio:
    """解析好的一条可播音频。"""

    urls: list[str]
    bvid: str
    cid: int
    title: str
    author: str
    duration: int
    quality: str = "auto"
    cover: str = ""

    @property
    def url(self) -> str:
        return self.urls[0] if self.urls else ""


@dataclass(slots=True)
class _Keys:
    img: str = ""
    sub: str = ""
    at: float = field(default=0.0)


class BilibiliClient:
    """复用 HA 的 aiohttp 会话，自己维护 buvid3 与 wbi 密钥。"""

    def __init__(self, cache_ttl: int = 1500) -> None:
        self.cookie = ""  # 可选：登录后的 Cookie，能提高音质和搜索完整度
        self._buvid3 = ""
        self._keys = _Keys()
        self._cache: dict[str, tuple[float, BilibiliAudio]] = {}
        self._cache_ttl = cache_ttl
        # 搜索有短时频控：连续请求可能返回 code=0 但结果为空，留一次重试间隔
        self._last_search = 0.0

    # ------------------------------------------------------------------
    # 基础请求
    # ------------------------------------------------------------------

    def _headers(self, mobile: bool = False, referer: str | None = None) -> dict[str, str]:
        headers = dict(MOBILE_HEADERS if mobile else API_HEADERS)
        if referer:
            headers["Referer"] = referer
        cookies = []
        if self._buvid3:
            cookies.append(f"buvid3={self._buvid3}")
        if self.cookie:
            cookies.append(self.cookie.strip().rstrip(";"))
        if cookies:
            headers["Cookie"] = "; ".join(cookies)
        return headers

    async def _get_json(
        self,
        session: aiohttp.ClientSession,
        url: str,
        params: dict[str, Any] | None = None,
        *,
        mobile: bool = False,
        referer: str | None = None,
    ) -> dict[str, Any]:
        try:
            async with session.get(
                url,
                params=params,
                headers=self._headers(mobile, referer),
                timeout=aiohttp.ClientTimeout(total=15),
            ) as response:
                if response.status >= 400:
                    raise BilibiliError(f"B 站返回 HTTP {response.status}")
                data = await response.json(content_type=None)
        except aiohttp.ClientError as err:
            raise BilibiliError(f"请求 B 站失败：{err}") from err
        except ValueError as err:
            raise BilibiliError("B 站返回了非 JSON 内容") from err
        if not isinstance(data, dict):
            raise BilibiliError("B 站返回结构异常")
        return data

    async def _ensure_buvid(self, session: aiohttp.ClientSession) -> None:
        if self._buvid3 or self.cookie:
            return
        try:
            data = await self._get_json(session, SPI_URL)
        except BilibiliError:
            return
        b3 = (data.get("data") or {}).get("b_3") or ""
        if b3:
            self._buvid3 = b3

    async def _ensure_keys(self, session: aiohttp.ClientSession) -> tuple[str, str]:
        now = time.time()
        if self._keys.img and now - self._keys.at < 3600:
            return self._keys.img, self._keys.sub
        data = await self._get_json(session, NAV_URL)
        wbi = (data.get("data") or {}).get("wbi_img") or {}
        img = str(wbi.get("img_url") or "")
        sub = str(wbi.get("sub_url") or "")
        img_key = img.rsplit("/", 1)[-1].split(".")[0]
        sub_key = sub.rsplit("/", 1)[-1].split(".")[0]
        if not img_key or not sub_key:
            raise BilibiliError("获取 B 站 wbi 密钥失败")
        self._keys = _Keys(img_key, sub_key, now)
        return img_key, sub_key

    @staticmethod
    def _mixin_key(img_key: str, sub_key: str) -> str:
        raw = img_key + sub_key
        return "".join(raw[i] for i in _MIXIN_TABLE if i < len(raw))[:32]

    def _sign(self, params: dict[str, Any], mixin: str) -> dict[str, Any]:
        signed = {**params, "wts": int(time.time())}
        for key, value in signed.items():
            signed[key] = "".join(ch for ch in str(value) if ch not in "!'()*")
        pairs = "&".join(
            f"{quote(str(k), safe='')}={quote(str(v), safe='')}"
            for k, v in sorted(signed.items())
        )
        signed["w_rid"] = hashlib.md5((pairs + mixin).encode()).hexdigest()
        return signed

    # ------------------------------------------------------------------
    # 搜索
    # ------------------------------------------------------------------

    async def _search_once(
        self, session: aiohttp.ClientSession, keyword: str, use_all: bool
    ) -> list[dict[str, Any]]:
        img_key, sub_key = await self._ensure_keys(session)
        params = self._sign(
            {"search_type": "video", "keyword": keyword, "page": 1},
            self._mixin_key(img_key, sub_key),
        )
        data = await self._get_json(
            session, SEARCH_ALL_URL if use_all else SEARCH_URL, params
        )
        code = int(data.get("code") or 0)
        if code != 0:
            raise BilibiliError(f"B 站搜索失败：{data.get('message') or code}")
        payload = data.get("data") or {}
        if use_all:
            items: list[dict[str, Any]] = []
            for block in payload.get("result") or []:
                if block.get("result_type") == "video":
                    items.extend(block.get("data") or [])
            return [item for item in items if item.get("bvid")]
        return [item for item in payload.get("result") or [] if item.get("bvid")]

    async def search(
        self, session: aiohttp.ClientSession, keyword: str
    ) -> list[dict[str, Any]]:
        """搜索视频；被频控静默拒绝时退避重试，再退回 all/v2。"""
        await self._ensure_buvid(session)

        for attempt in range(3):
            gap = time.time() - self._last_search
            if gap < 1.2:
                await asyncio.sleep(1.2 - gap)
            self._last_search = time.time()

            for use_all in (False, True) if attempt == 2 else (False,):
                try:
                    items = await self._search_once(session, keyword, use_all)
                except BilibiliError as err:
                    _LOGGER.debug("B 站搜索失败（第 %s 次）：%s", attempt + 1, err)
                    items = []
                if items:
                    return items
            _LOGGER.debug("B 站搜索空结果，重试 %s 次：%s", attempt + 1, keyword)
        return []

    # ------------------------------------------------------------------
    # 音轨
    # ------------------------------------------------------------------

    @staticmethod
    def _pick_audio(audios: list[dict[str, Any]]) -> dict[str, Any]:
        """按 192k/132k/64k 顺序挑，挑不到取带宽最高的。"""
        for quality in AUDIO_QUALITY_ORDER:
            for audio in audios:
                if int(audio.get("id") or 0) == quality:
                    return audio
        return max(audios, key=lambda row: int(row.get("bandwidth") or 0))

    async def _audio_urls(
        self, session: aiohttp.ClientSession, bvid: str, cid: int
    ) -> tuple[list[str], str]:
        base = {"bvid": bvid, "cid": cid}

        # 1) DASH：纯音频，最高 192k
        data = await self._get_json(
            session,
            PLAYURL_URL,
            {**base, "fnval": 4048, "fnver": 0, "fourk": 1},
            mobile=True,
        )
        if int(data.get("code") or 0) == 0:
            dash = (data.get("data") or {}).get("dash") or {}
            audios = [
                row
                for row in dash.get("audio") or []
                if row.get("baseUrl") or row.get("base_url")
            ]
            if audios:
                picked = self._pick_audio(audios)
                urls = [picked.get("baseUrl") or picked.get("base_url") or ""]
                for backup in picked.get("backupUrl") or picked.get("backup_url") or []:
                    if backup:
                        urls.append(backup)
                urls = [url for url in urls if url]
                if urls:
                    # upos 节点比 mcdn 稳，优先试
                    urls.sort(key=lambda url: 0 if "upos" in url else 1)
                    quality = AUDIO_QUALITY_LABEL.get(int(picked.get("id") or 0), "auto")
                    return urls, quality

        # 2) 兜底：html5 的 mp4，里面也带音轨
        data = await self._get_json(
            session,
            PLAYURL_URL,
            {**base, "platform": "html5", "high_quality": 1},
            mobile=True,
        )
        if int(data.get("code") or 0) != 0:
            raise BilibiliError(f"B 站取播放地址失败：{data.get('message')}")
        durl = (data.get("data") or {}).get("durl") or []
        urls = [row.get("url") for row in durl if row.get("url")]
        if not urls:
            raise BilibiliError("B 站没有返回可用音轨")
        return urls, "mp4"

    async def _pick_result(
        self, session: aiohttp.ClientSession, keyword: str, expect_duration: int
    ) -> dict[str, Any] | None:
        results = await self.search(session, keyword)
        if not results:
            return None

        name = _normalize(keyword)
        for item in results:
            title = _normalize(_clean_title(item.get("title") or ""))
            duration = _duration_of(item)
            fits_time = (
                not expect_duration
                or not duration
                or abs(duration - expect_duration) <= max(20, expect_duration // 6)
            )
            if (not name or name in title) and fits_time:
                return item
        # 用户要求「取第一条结果的音轨」：都不合适时直接用搜索第一条
        return results[0]

    async def resolve(
        self,
        session: aiohttp.ClientSession,
        keyword: str,
        *,
        expect_duration: int = 0,
        cache_key: str = "",
    ) -> BilibiliAudio | None:
        """搜索第一条合适的结果并解析出音频直链。"""
        if cache_key:
            cached = self._cache.get(cache_key)
            if cached and cached[0] > time.time():
                return cached[1]

        picked = await self._pick_result(session, keyword, expect_duration)
        if not picked:
            return None

        bvid = picked.get("bvid") or ""
        view = await self._get_json(
            session,
            VIEW_URL,
            {"bvid": bvid},
            referer=f"https://www.bilibili.com/video/{bvid}",
        )
        if int(view.get("code") or 0) != 0:
            raise BilibiliError(f"B 站视频信息获取失败：{view.get('message')}")
        info = view.get("data") or {}
        cid = int(info.get("cid") or 0)
        if not cid:
            pages = info.get("pages") or []
            cid = int(pages[0].get("cid") or 0) if pages else 0
        if not cid:
            raise BilibiliError("B 站视频缺少 cid")

        urls, quality = await self._audio_urls(session, bvid, cid)
        audio = BilibiliAudio(
            urls=urls,
            bvid=bvid,
            cid=cid,
            title=_clean_title(picked.get("title") or ""),
            author=picked.get("author") or "",
            duration=_duration_of(picked) or int(
                info.get("duration") or 0
            ),
            quality=quality,
            cover=_fix_cover(picked.get("pic") or info.get("pic") or ""),
        )
        if cache_key:
            self._cache[cache_key] = (time.time() + self._cache_ttl, audio)
            self._trim()
        _LOGGER.debug("B 站兜底成功：%s → %s（%s）", keyword, audio.title, quality)
        return audio

    def _trim(self) -> None:
        if len(self._cache) <= 300:
            return
        now = time.time()
        for key in [k for k, v in self._cache.items() if v[0] < now]:
            self._cache.pop(key, None)

    def clear(self) -> None:
        self._cache.clear()

    @staticmethod
    def search_keyword(name: str, artist: str) -> str:
        return f"{name} {artist}".strip() if artist else name
