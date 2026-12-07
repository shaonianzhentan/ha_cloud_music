"""内置网易云音乐 API。"""

from .client import QUALITY_LEVELS, NeteaseClient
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

__all__ = [
    "QUALITY_LEVELS",
    "NeteaseClient",
    "NeteaseError",
    "ApiError",
    "LoginRequired",
    "LoginFailed",
    "Account",
    "Collection",
    "Song",
    "StreamInfo",
    "DEFAULT_COVER",
    "SEARCH_SONG",
    "SEARCH_ARTIST",
    "SEARCH_PLAYLIST",
    "SEARCH_DJRADIO",
    "SEARCH_ALBUM",
]
