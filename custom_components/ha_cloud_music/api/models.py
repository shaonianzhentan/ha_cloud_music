"""与 Home Assistant 解耦的网易云数据模型。"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any

DEFAULT_COVER = "https://p1.music.126.net/6nuYK0CVBFE3aslWtsmCkQ==/109951165472872790.jpg"

# 网易云搜索类型
SEARCH_SONG = 1
SEARCH_ALBUM = 10
SEARCH_ARTIST = 100
SEARCH_PLAYLIST = 1000
SEARCH_DJRADIO = 1009

# 歌曲来源（已统一为网易云，B 站只在播放时做兜底，不作为曲目来源）
SOURCE_NETEASE = "netease"


def _artist_names(raw: Any) -> list[str]:
    names: list[str] = []
    for item in raw or []:
        name = item.get("name") if isinstance(item, dict) else str(item or "")
        if name:
            names.append(name)
    return names


@dataclass(slots=True)
class Song:
    """一首可播放的曲目。"""

    id: int | str
    name: str
    artists: list[str] = field(default_factory=list)
    album: str = ""
    duration: int = 0  # 毫秒
    cover: str = ""
    fee: int = 0
    source: str = SOURCE_NETEASE
    direct_url: str = ""

    @property
    def artist(self) -> str:
        return " / ".join(self.artists)

    @property
    def duration_s(self) -> int:
        return round(self.duration / 1000) if self.duration else 0

    def to_dict(self) -> dict[str, Any]:
        return {
            "id": self.id,
            "name": self.name,
            "artists": self.artists,
            "album": self.album,
            "duration": self.duration,
            "cover": self.cover,
            "source": self.source,
        }

    @classmethod
    def from_api(cls, item: dict[str, Any], source: str = SOURCE_NETEASE) -> "Song":
        album_raw = item.get("al") or item.get("album") or {}
        if isinstance(album_raw, dict):
            album_name = album_raw.get("name") or ""
            cover = album_raw.get("picUrl") or ""
        else:
            album_name = str(album_raw or "")
            cover = ""
        return cls(
            id=item.get("id"),
            name=item.get("name") or item.get("mainTitle") or item.get("title") or "",
            artists=_artist_names(item.get("ar") or item.get("artists")),
            album=album_name,
            duration=int(item.get("dt") or item.get("duration") or 0),
            cover=cover or DEFAULT_COVER,
            fee=int(item.get("fee") or 0),
            source=source,
        )


@dataclass(slots=True)
class Collection:
    """歌单 / 电台 / 歌手 / 专辑这类可展开的集合。"""

    id: int | str
    name: str
    cover: str = ""
    creator: str = ""
    description: str = ""
    kind: str = "playlist"  # playlist / radio / artist / album
    track_count: int = 0

    @classmethod
    def from_playlist(cls, item: dict[str, Any]) -> "Collection":
        creator = (item.get("creator") or {}).get("nickname") or ""
        return cls(
            id=item.get("id"),
            name=item.get("name") or "",
            cover=item.get("coverImgUrl") or item.get("picUrl") or "",
            creator=creator,
            description=item.get("description") or "",
            kind="playlist",
            track_count=int(item.get("trackCount") or 0),
        )

    @classmethod
    def from_radio(cls, item: dict[str, Any]) -> "Collection":
        dj = item.get("dj") or {}
        return cls(
            id=item.get("id"),
            name=item.get("name") or "",
            cover=item.get("picUrl") or "",
            creator=dj.get("nickname") or "",
            description=dj.get("signature") or item.get("desc") or "",
            kind="radio",
            track_count=int(item.get("programCount") or 0),
        )

    @classmethod
    def from_artist(cls, item: dict[str, Any]) -> "Collection":
        return cls(
            id=item.get("id"),
            name=item.get("name") or "",
            cover=item.get("picUrl") or "",
            kind="artist",
            track_count=int(item.get("albumSize") or 0),
        )

    @classmethod
    def from_album(cls, item: dict[str, Any]) -> "Collection":
        return cls(
            id=item.get("id"),
            name=item.get("name") or "",
            cover=item.get("picUrl") or "",
            creator=(item.get("artist") or {}).get("name") or "",
            kind="album",
            track_count=int(item.get("size") or 0),
        )


@dataclass(slots=True)
class Account:
    uid: int
    nickname: str = ""
    avatar: str = ""
    vip_type: int = 0

    @classmethod
    def from_api(cls, account: dict[str, Any], profile: dict[str, Any] | None = None) -> "Account":
        profile = profile or {}
        return cls(
            uid=int(account.get("id") or profile.get("userId") or 0),
            nickname=profile.get("nickname") or account.get("userName") or "",
            avatar=profile.get("avatarUrl") or "",
            vip_type=int(profile.get("vipType") or account.get("vipType") or 0),
        )


@dataclass(slots=True)
class StreamInfo:
    """``/song/url/v1`` 的结果。"""

    url: str
    fee: int = 0
    trial: bool = False
    br: int = 0
    size: int = 0
    type: str = ""
    level: str = ""

    @classmethod
    def from_api(cls, item: dict[str, Any]) -> "StreamInfo":
        return cls(
            url=item.get("url") or "",
            fee=int(item.get("fee") or 0),
            trial=item.get("freeTrialInfo") is not None,
            br=int(item.get("br") or 0),
            size=int(item.get("size") or 0),
            type=item.get("type") or "",
            level=item.get("level") or "",
        )
