"""云音乐集成入口。"""

from __future__ import annotations

import logging

from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant
import homeassistant.helpers.config_validation as cv

from .const import DOMAIN, PLATFORMS
from .stream import CloudMusicStreamView
from .runtime import CloudMusicRuntime

_LOGGER = logging.getLogger(__name__)

CONFIG_SCHEMA = cv.deprecated(DOMAIN)

# 已经废弃、需要从配置里清掉的键：外部服务地址、第三方音源 Cookie
_OBSOLETE_KEYS = ("url", "ximalaya_cookie")


async def async_setup(hass: HomeAssistant, config: dict) -> bool:
    # 视图全局注册一次；配置条目重载时不会重复注册
    try:
        hass.http.register_view(CloudMusicStreamView())
    except (ValueError, RuntimeError):  # 已注册
        pass
    return True


async def async_setup_entry(hass: HomeAssistant, entry: ConfigEntry) -> bool:
    runtime = CloudMusicRuntime(hass, entry)
    try:
        await runtime.async_setup()
        hass.data[DOMAIN] = runtime
        entry.runtime_data = runtime
        await hass.config_entries.async_forward_entry_setups(entry, PLATFORMS)
    except Exception:
        await runtime.async_close()
        raise

    entry.async_on_unload(entry.add_update_listener(_async_update_listener))
    return True


async def async_unload_entry(hass: HomeAssistant, entry: ConfigEntry) -> bool:
    unloaded = await hass.config_entries.async_unload_platforms(entry, PLATFORMS)
    if unloaded:
        runtime: CloudMusicRuntime | None = hass.data.pop(DOMAIN, None)
        if runtime is not None:
            await runtime.async_close()
    return unloaded


async def async_migrate_entry(hass: HomeAssistant, entry: ConfigEntry) -> bool:
    """v4 起不再需要外部 NeteaseCloudMusicApi 地址；v5 起清掉第三方音源配置。"""
    if entry.version >= 5:
        return True

    data = {
        key: value for key, value in entry.data.items() if key not in _OBSOLETE_KEYS
    }
    options = {
        key: value
        for key, value in entry.options.items()
        if key not in _OBSOLETE_KEYS
    }
    # 旧版把播放器/音质放在 data 里，新版统一读 options
    for key, value in data.items():
        options.setdefault(key, value)
    hass.config_entries.async_update_entry(
        entry, data={}, options=options, version=5
    )
    _LOGGER.info("云音乐配置已迁移到内置服务与单一音源（v5）")
    return True


async def _async_update_listener(hass: HomeAssistant, entry: ConfigEntry) -> None:
    await hass.config_entries.async_reload(entry.entry_id)
