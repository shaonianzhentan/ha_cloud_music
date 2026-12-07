"""云音乐集成常量。"""

from __future__ import annotations

from homeassistant.const import Platform

DOMAIN = "ha_cloud_music"
NAME = "云音乐"

PLATFORMS = [Platform.MEDIA_PLAYER]

CONF_MEDIA_PLAYERS = "media_player"
CONF_QUALITY = "quality"
CONF_PROXY = "proxy"

DEFAULT_QUALITY = "exhigh"
DEFAULT_PROXY = False

# 非会员 / 网易云拿不到完整音轨时，用 B 站搜索兜底
CONF_BILIBILI_FALLBACK = "bilibili_fallback"
DEFAULT_BILIBILI_FALLBACK = True

QUALITY_OPTIONS: dict[str, str] = {
    "standard": "标准（128k）",
    "higher": "较高（192k）",
    "exhigh": "极高（320k）",
    "lossless": "无损",
    "hires": "Hi-Res",
}

STORAGE_AUTH = f"{DOMAIN}.auth"
STORAGE_SECRET = f"{DOMAIN}.secret"

STREAM_PATH = "/api/ha_cloud_music/stream"
STREAM_TOKEN_TTL = 24 * 60 * 60

# 二维码登录图片渲染（只负责把登录 URL 画成二维码，与音乐服务无关）
QR_IMAGE_URL = "https://api.qrserver.com/v1/create-qr-code/?size=260x260&margin=8&data={}"

# weapi 二维码登录状态码
QR_STATUS_EXPIRED = 800
QR_STATUS_WAIT_SCAN = 801
QR_STATUS_WAIT_CONFIRM = 802
QR_STATUS_OK = 803
# 二维码有效期（秒），过期后重新生成
QR_TTL = 300

ATTR_TARGET = "target_player"
ATTR_QUEUE_INDEX = "queue_index"
ATTR_QUEUE_LENGTH = "queue_length"
