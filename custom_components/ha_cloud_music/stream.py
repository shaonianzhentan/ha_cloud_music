"""HTTP 视图：签名播放地址 + 可选代理转发。"""

from __future__ import annotations

import asyncio
import logging

import aiohttp
from aiohttp import web
from homeassistant.components.http import HomeAssistantView
from homeassistant.helpers.aiohttp_client import async_get_clientsession

from .api import NeteaseError
from .api.client import USER_AGENT
from .const import DOMAIN, STREAM_PATH

_LOGGER = logging.getLogger(__name__)

_PROXY_HEADERS = {
    "User-Agent": USER_AGENT,
    "Referer": "https://music.163.com/",
    "Accept": "*/*",
}

_PASS_HEADERS = (
    "Content-Type",
    "Content-Length",
    "Content-Range",
    "Accept-Ranges",
    "Cache-Control",
)


class CloudMusicStreamView(HomeAssistantView):
    """``/api/ha_cloud_music/stream?t=签名``。

    播放器（尤其是投屏 / DLNA）通常不能带 HA 的鉴权头，所以这里用 HMAC
    签名做访问控制：地址里只放歌曲信息与过期时间，真正的上游直链每次请求
    现取，避免网易云签名过期。

    B 站音轨必须带 ``Referer``，且 Content-Type 常是 ``application/octet-stream``，
    因此这类地址不 302，一律由这里代理转发。
    """

    url = STREAM_PATH
    name = f"api:{DOMAIN}:stream"
    requires_auth = False

    async def get(self, request: web.Request) -> web.StreamResponse:
        hass = request.app["hass"]
        runtime = hass.data.get(DOMAIN)
        if runtime is None:
            return web.Response(status=503, text="云音乐尚未加载")

        payload = runtime.verify_token(request.query.get("t"))
        if payload is None:
            return web.Response(status=403, text="播放地址无效或已过期")

        try:
            target = await runtime.async_stream_target(payload)
        except NeteaseError as err:
            _LOGGER.debug("解析播放地址失败：%s", err)
            return web.Response(status=404, text=str(err))

        force_proxy = (
            target.proxy
            or bool(payload.get("p"))
            or request.query.get("mode") == "proxy"
        )
        if force_proxy:
            return await _proxy_stream(hass, request, target)
        raise web.HTTPFound(target.url)


def _audio_content_type(value: str | None) -> str:
    """B 站直链常报 octet-stream，播放器会当成文件下载，这里纠正成音频。"""
    if not value:
        return "audio/mp4"
    base = value.split(";")[0].strip().lower()
    if base in ("application/octet-stream", "binary/octet-stream"):
        return "audio/mp4"
    return value


async def _proxy_stream(hass, request: web.Request, target) -> web.StreamResponse:
    session = async_get_clientsession(hass)
    headers = dict(target.headers or _PROXY_HEADERS)
    range_header = request.headers.get("Range")
    if range_header:
        headers["Range"] = range_header

    try:
        upstream = await session.get(
            target.url, headers=headers, timeout=aiohttp.ClientTimeout(total=60)
        )
    except aiohttp.ClientError as err:
        return web.Response(status=502, text=f"上游请求失败：{err}")

    if upstream.status not in (200, 206):
        text = await upstream.text()
        upstream.release()
        return web.Response(status=502, text=f"上游返回 {upstream.status}: {text[:120]}")

    response = web.StreamResponse(status=upstream.status)
    for header in _PASS_HEADERS:
        if header in upstream.headers:
            response.headers[header] = upstream.headers[header]
    response.headers["Content-Type"] = _audio_content_type(
        upstream.headers.get("Content-Type")
    )
    if "Accept-Ranges" not in response.headers:
        response.headers["Accept-Ranges"] = "bytes"

    await response.prepare(request)
    try:
        async for chunk in upstream.content.iter_chunked(64 * 1024):
            await response.write(chunk)
        await response.write_eof()
    except (ConnectionResetError, asyncio.CancelledError):
        # 播放器拖进度条或主动断开，不算错误
        pass
    finally:
        upstream.release()
    return response
