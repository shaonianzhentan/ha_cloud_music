"""网易云客户端异常。"""

from __future__ import annotations


class NeteaseError(Exception):
    """接口或网络错误。"""

    def __init__(self, message: str, code: int | None = None) -> None:
        super().__init__(message)
        self.message = message
        self.code = code

    def __str__(self) -> str:  # pragma: no cover - 仅用于日志
        if self.code is None:
            return self.message
        return f"{self.message}（code={self.code}）"


class LoginRequired(NeteaseError):
    """该操作需要登录。"""

    def __init__(self, message: str = "需要登录网易云账号") -> None:
        super().__init__(message, 301)


class ApiError(NeteaseError):
    """服务端返回了非成功 code。"""


class LoginFailed(NeteaseError):
    """账号密码 / 验证码登录失败。"""
