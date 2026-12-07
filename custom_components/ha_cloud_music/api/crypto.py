"""网易云音乐 weapi / eapi 加密。

网易云网页端所有带身份的请求都走 ``/weapi``：AES-CBC 两次，再用 RSA
把随机密钥加密成 ``encSecKey``。``/eapi`` 则是 AES-ECB 单次加密，这里一并
实现，留给以后补接口用。

只依赖 ``cryptography``（Home Assistant 自带依赖），不引入 pycryptodome。
"""

from __future__ import annotations

import base64
import hashlib
import json
import secrets
from typing import Any

from cryptography.hazmat.primitives.ciphers import Cipher, algorithms, modes

PRESET_KEY = b"0CoJUm6Qyw8W8jud"
IV = b"0102030405060708"
PUBLIC_KEY = "010001"
MODULUS = (
    "00e0b509f6259df8642dbc35662901477df22677ec152b5ff68ace615bb7b725152b3ab17a"
    "876aea8a5aa76d2e417629ec4ee341f56135fccf695280104e0312ecbda92557c93870114a"
    "f6c9d05c4f7f0c3685b7a46bee255932575cce10b424d813cfe4875d3e82047b97ddef5274"
    "1d546b8e289dc6935b3ece0462db0a22b8e7"
)
EAPI_KEY = b"e82ckenh8dichen8"
EAPI_SEPARATOR = "-36cd479b6b5-"
_BASE62 = "abcdefghijklmnopqrstuvwxyzABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789"


def _pad(data: bytes) -> bytes:
    """PKCS#7 填充到 16 字节整数倍。"""
    padding = 16 - len(data) % 16
    return data + bytes([padding]) * padding


def _aes_cbc_base64(text: bytes, key: bytes) -> str:
    encryptor = Cipher(algorithms.AES(key), modes.CBC(IV)).encryptor()
    body = encryptor.update(_pad(text)) + encryptor.finalize()
    return base64.b64encode(body).decode()


def _aes_ecb_hex(text: bytes, key: bytes) -> str:
    encryptor = Cipher(algorithms.AES(key), modes.ECB()).encryptor()
    body = encryptor.update(_pad(text)) + encryptor.finalize()
    return body.hex().upper()


def rsa_encrypt(text: str) -> str:
    """按网易云的约定做裸 RSA：文本反转后当作大整数做模幂。"""
    message = int(text[::-1].encode().hex(), 16)
    encrypted = pow(message, int(PUBLIC_KEY, 16), int(MODULUS, 16))
    return f"{encrypted:x}".zfill(256)


def _dump(data: dict[str, Any]) -> bytes:
    return json.dumps(data, ensure_ascii=False, separators=(",", ":")).encode()


def weapi(data: dict[str, Any]) -> dict[str, str]:
    """返回可直接作为表单提交的 ``params`` / ``encSecKey``。"""
    secret_key = "".join(secrets.choice(_BASE62) for _ in range(16))
    first = _aes_cbc_base64(_dump(data), PRESET_KEY)
    params = _aes_cbc_base64(first.encode(), secret_key.encode())
    return {"params": params, "encSecKey": rsa_encrypt(secret_key)}


def eapi(path: str, data: dict[str, Any]) -> dict[str, str]:
    """返回 eapi 表单参数；``path`` 传 ``/api/xxx`` 形式。"""
    text = json.dumps(data, ensure_ascii=False, separators=(",", ":"))
    digest = hashlib.md5(f"nobody{path}use{text}md5forencrypt".encode()).hexdigest()
    payload = f"{path}{EAPI_SEPARATOR}{text}{EAPI_SEPARATOR}{digest}"
    return {"params": _aes_ecb_hex(payload.encode(), EAPI_KEY)}


def md5(text: str) -> str:
    return hashlib.md5(text.encode()).hexdigest()
