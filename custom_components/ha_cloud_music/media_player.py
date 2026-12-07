"""把云音乐播放队列代理到一个真实播放器实体。"""

from __future__ import annotations

import logging
import random
import time
from datetime import timedelta

from homeassistant.components import media_source
from homeassistant.components.media_player import (
    MediaPlayerDeviceClass,
    MediaPlayerEntity,
    MediaPlayerEntityFeature,
    async_process_play_media_url,
)
from homeassistant.config_entries import ConfigEntry
from homeassistant.const import (
    STATE_IDLE,
    STATE_OFF,
    STATE_PAUSED,
    STATE_PLAYING,
)
from homeassistant.core import HomeAssistant, callback
from homeassistant.helpers.entity_platform import AddEntitiesCallback
from homeassistant.helpers.event import (
    async_track_state_change_event,
    async_track_time_interval,
)
from homeassistant.util import dt as dt_util

from .api import Song
from .const import (
    ATTR_QUEUE_INDEX,
    ATTR_QUEUE_LENGTH,
    ATTR_TARGET,
    CONF_MEDIA_PLAYERS,
    DOMAIN,
    NAME,
)
from .runtime import CloudMusicRuntime

_LOGGER = logging.getLogger(__name__)

SUPPORT_FEATURES = (
    MediaPlayerEntityFeature.VOLUME_STEP
    | MediaPlayerEntityFeature.VOLUME_MUTE
    | MediaPlayerEntityFeature.VOLUME_SET
    | MediaPlayerEntityFeature.PLAY_MEDIA
    | MediaPlayerEntityFeature.PLAY
    | MediaPlayerEntityFeature.PAUSE
    | MediaPlayerEntityFeature.STOP
    | MediaPlayerEntityFeature.PREVIOUS_TRACK
    | MediaPlayerEntityFeature.NEXT_TRACK
    | MediaPlayerEntityFeature.BROWSE_MEDIA
    | MediaPlayerEntityFeature.SEEK
    | MediaPlayerEntityFeature.CLEAR_PLAYLIST
    | MediaPlayerEntityFeature.SHUFFLE_SET
    | MediaPlayerEntityFeature.REPEAT_SET
)

# 目标播放器切换曲目时经常短暂 idle，命令后 3 秒内不判定“播完”
_COMMAND_GRACE = 3.0


async def async_setup_entry(
    hass: HomeAssistant,
    entry: ConfigEntry,
    async_add_entities: AddEntitiesCallback,
) -> None:
    runtime: CloudMusicRuntime = entry.runtime_data
    targets = entry.options.get(CONF_MEDIA_PLAYERS) or []
    if isinstance(targets, str):
        targets = [targets]
    async_add_entities(
        [CloudMusicMediaPlayer(runtime, target) for target in targets], True
    )


class CloudMusicMediaPlayer(MediaPlayerEntity):
    """不是独立声卡，只是把 URL 转交给用户选的播放器。"""

    _attr_should_poll = False
    _attr_has_entity_name = False
    _attr_media_image_remotely_accessible = True
    _attr_device_class = MediaPlayerDeviceClass.SPEAKER

    def __init__(self, runtime: CloudMusicRuntime, target: str) -> None:
        self._runtime = runtime
        self._target = target
        self._attr_name = f"{NAME} {target.split('.')[-1]}"
        self._attr_unique_id = f"{DOMAIN}_{target}"
        self._attr_supported_features = SUPPORT_FEATURES
        self._attr_state = STATE_IDLE
        self._attr_repeat = "off"
        self._attr_shuffle = False
        self._attr_volume_level = 1.0
        self._attr_is_volume_muted = False
        self._attr_media_position = 0
        self._attr_media_position_updated_at = dt_util.utcnow()
        self._attr_media_duration = 0

        self.queue: list[Song] = []
        self.queue_index = -1

        self._advancing = False
        self._command_at = 0.0
        self._last_write_position = -1

    # ------------------------------------------------------------------
    # 生命周期
    # ------------------------------------------------------------------

    async def async_added_to_hass(self) -> None:
        self.async_on_remove(
            async_track_state_change_event(
                self.hass, [self._target], self._handle_target_event
            )
        )
        self.async_on_remove(
            async_track_time_interval(
                self.hass, self._tick, timedelta(seconds=2)
            )
        )

    @property
    def device_info(self):
        return {
            "identifiers": {(DOMAIN, self._target)},
            "name": self.name,
            "manufacturer": "云音乐",
            "model": "CloudMusic Proxy",
            "sw_version": "2026.12",
        }

    @property
    def extra_state_attributes(self):
        return {
            ATTR_TARGET: self._target,
            ATTR_QUEUE_INDEX: self.queue_index,
            ATTR_QUEUE_LENGTH: len(self.queue),
        }

    @property
    def target_state(self):
        return self.hass.states.get(self._target)

    # ------------------------------------------------------------------
    # 浏览 / 播放
    # ------------------------------------------------------------------

    async def async_browse_media(
        self, media_content_type: str | None = None, media_content_id: str | None = None
    ):
        return await self._runtime.browser.async_browse(
            self, media_content_type, media_content_id
        )

    async def async_play_media(
        self, media_type: str, media_id: str, **kwargs
    ) -> None:
        if media_source.is_media_source_id(media_id):
            item = await media_source.async_resolve_media(
                self.hass, media_id, self.entity_id
            )
            url = async_process_play_media_url(self.hass, item.url)
            self.queue = []
            self.queue_index = -1
            self._attr_media_content_id = url
            self._attr_state = STATE_PLAYING
            self.async_write_ha_state()
            await self._call(
                "play_media",
                {
                    "media_content_id": url,
                    "media_content_type": item.mime_type or media_type or "music",
                },
            )
            return

        if media_id.startswith(("http://", "https://")):
            self.queue = []
            self.queue_index = -1
            self._attr_media_content_id = media_id
            self._attr_state = STATE_PLAYING
            self.async_write_ha_state()
            await self._call(
                "play_media",
                {"media_content_id": media_id, "media_content_type": media_type or "music"},
            )
            return

        request = await self._runtime.browser.async_resolve(self, media_id)
        if request is None or not request.songs:
            raise ValueError(f"无法识别要播放的内容：{media_id}")

        self.queue = request.songs
        await self._play_index(request.index)

    async def _play_index(self, index: int) -> None:
        if not self.queue:
            return
        index = max(0, min(index, len(self.queue) - 1))
        song = self.queue[index]

        try:
            url = await self._runtime.async_song_url(song)
        except Exception as err:  # noqa: BLE001 - 交给 HA 日志和界面提示
            _LOGGER.warning("获取播放地址失败 %s - %s：%s", song.name, song.artist, err)
            self._attr_state = STATE_IDLE
            self.async_write_ha_state()
            raise

        self._advancing = True
        self._command_at = time.monotonic()
        self.queue_index = index
        self._attr_media_title = song.name
        self._attr_media_artist = song.artist or None
        self._attr_media_album_name = song.album or None
        self._attr_media_image_url = self._runtime.cover_url(song.cover)
        self._attr_media_duration = song.duration_s or 0
        self._attr_media_position = 0
        self._attr_media_position_updated_at = dt_util.utcnow()
        self._attr_media_content_id = url
        self._attr_state = STATE_PLAYING
        self._last_write_position = 0
        self.async_write_ha_state()

        try:
            await self._call(
                "play_media",
                {"media_content_id": url, "media_content_type": "music"},
            )
        finally:
            self._advancing = False

    # ------------------------------------------------------------------
    # 播放控制
    # ------------------------------------------------------------------

    async def async_media_play(self) -> None:
        self._attr_state = STATE_PLAYING
        self.async_write_ha_state()
        await self._call("media_play")

    async def async_media_pause(self) -> None:
        self._attr_state = STATE_PAUSED
        self.async_write_ha_state()
        await self._call("media_pause")

    async def async_media_stop(self) -> None:
        self._attr_state = STATE_IDLE
        self.async_write_ha_state()
        await self._call("media_stop")

    async def async_media_next_track(self) -> None:
        if not self.queue:
            return
        if self._attr_shuffle and len(self.queue) > 1:
            choices = [i for i in range(len(self.queue)) if i != self.queue_index]
            await self._play_index(random.choice(choices))
            return
        next_index = self.queue_index + 1
        if next_index >= len(self.queue):
            if self._attr_repeat != "all":
                await self.async_media_stop()
                return
            next_index = 0
        await self._play_index(next_index)

    async def async_media_previous_track(self) -> None:
        if not self.queue:
            return
        if self._attr_shuffle and len(self.queue) > 1:
            choices = [i for i in range(len(self.queue)) if i != self.queue_index]
            await self._play_index(random.choice(choices))
            return
        prev_index = self.queue_index - 1
        if prev_index < 0:
            prev_index = len(self.queue) - 1
        await self._play_index(prev_index)

    async def async_set_shuffle(self, shuffle: bool) -> None:
        self._attr_shuffle = shuffle
        self.async_write_ha_state()

    async def async_set_repeat(self, repeat: str) -> None:
        self._attr_repeat = repeat
        self.async_write_ha_state()

    async def async_clear_playlist(self) -> None:
        self.queue = []
        self.queue_index = -1
        self._attr_media_title = None
        self._attr_media_artist = None
        self._attr_media_album_name = None
        self._attr_media_image_url = None
        self._attr_media_content_id = None
        self._attr_state = STATE_IDLE
        self.async_write_ha_state()

    async def async_media_seek(self, position: float) -> None:
        self._attr_media_position = int(position)
        self._attr_media_position_updated_at = dt_util.utcnow()
        self.async_write_ha_state()
        await self._call("media_seek", {"seek_position": position})

    # ------------------------------------------------------------------
    # 音量
    # ------------------------------------------------------------------

    async def async_set_volume_level(self, volume: float) -> None:
        self._attr_volume_level = volume
        self.async_write_ha_state()
        await self._call("volume_set", {"volume_level": volume})

    async def async_volume_up(self) -> None:
        await self._call("volume_up")

    async def async_volume_down(self) -> None:
        await self._call("volume_down")

    async def async_mute_volume(self, mute: bool) -> None:
        self._attr_is_volume_muted = mute
        self.async_write_ha_state()
        await self._call("volume_mute", {"is_volume_muted": mute})

    # ------------------------------------------------------------------
    # 目标播放器状态
    # ------------------------------------------------------------------

    @callback
    def _handle_target_event(self, event) -> None:
        old_state = event.data.get("old_state")
        new_state = event.data.get("new_state")
        if new_state is None:
            return

        if (
            old_state is not None
            and old_state.state == STATE_PLAYING
            and new_state.state in (STATE_IDLE, STATE_OFF)
            and self._attr_state == STATE_PLAYING
        ):
            self.hass.async_create_task(self._handle_track_end())

        if new_state.state == STATE_PAUSED and self._attr_state == STATE_PLAYING:
            self._attr_state = STATE_PAUSED
            self.async_write_ha_state()
        elif (
            new_state.state == STATE_PLAYING
            and self._attr_state == STATE_PAUSED
            and self.queue
        ):
            self._attr_state = STATE_PLAYING
            self.async_write_ha_state()

    async def _tick(self, _now) -> None:
        if self._attr_state != STATE_PLAYING:
            return
        state = self.target_state
        if state is None:
            return

        attrs = state.attributes
        duration = attrs.get("media_duration")
        position = attrs.get("media_position")
        changed = False

        volume = attrs.get("volume_level")
        if volume is not None and volume != self._attr_volume_level:
            self._attr_volume_level = volume
            changed = True
        muted = attrs.get("is_volume_muted")
        if muted is not None and muted != self._attr_is_volume_muted:
            self._attr_is_volume_muted = muted
            changed = True

        if duration:
            duration = int(duration)
            if duration != self._attr_media_duration:
                self._attr_media_duration = duration
                changed = True
        if position is not None:
            position = int(position)
            if position != self._last_write_position:
                self._attr_media_position = position
                self._attr_media_position_updated_at = dt_util.utcnow()
                self._last_write_position = position
                changed = True

        if changed:
            self.async_write_ha_state()

        if duration and position is not None and duration > 0 and position >= duration - 1:
            await self._handle_track_end()

    async def _handle_track_end(self) -> None:
        if self._advancing or not self.queue:
            return
        if time.monotonic() - self._command_at < _COMMAND_GRACE:
            return

        self._advancing = True
        try:
            if self._attr_repeat == "one":
                await self._play_index(self.queue_index)
                return
            next_index = self.queue_index + 1
            if next_index < len(self.queue):
                await self._play_index(next_index)
            elif self._attr_repeat == "all":
                await self._play_index(0)
            else:
                self._attr_state = STATE_IDLE
                self._attr_media_position = 0
                self.async_write_ha_state()
        finally:
            self._advancing = False

    # ------------------------------------------------------------------
    # 服务调用
    # ------------------------------------------------------------------

    async def _call(self, service: str, data: dict | None = None) -> None:
        if self.target_state is None:
            _LOGGER.warning("目标播放器 %s 不存在", self._target)
            return
        await self.hass.services.async_call(
            "media_player",
            service,
            {"entity_id": self._target, **(data or {})},
            blocking=False,
        )
