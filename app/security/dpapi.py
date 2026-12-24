"""本地敏感数据保护（代理账号 / 密码）。

优先使用 Windows DPAPI（CryptProtectData，绑定当前用户），密文仅能在本机、
本用户下解密，避免明文落库。若 DPAPI 不可用（非 Windows 环境），退化为
基于本机标识派生的弱加密（前缀 `weak:v1:`）并在日志中告警，绝不静默降级。
"""
from __future__ import annotations

import base64
import ctypes
import ctypes.wintypes as wt
import hashlib
import logging
import os
import platform

logger = logging.getLogger(__name__)

DPAPI_PREFIX = "dpapi:v1:"
WEAK_PREFIX = "weak:v1:"
_ENTROPY = b"MultiRegionDownloader.vault.v1"
_WARNED = False


class _Blob(ctypes.Structure):
    _fields_ = [("cbData", wt.DWORD), ("pbData", ctypes.POINTER(ctypes.c_char))]


def _to_blob(data: bytes) -> _Blob:
    buf = ctypes.create_string_buffer(data, len(data))
    return _Blob(len(data), ctypes.cast(buf, ctypes.POINTER(ctypes.c_char))), buf


def _dpapi_available() -> bool:
    return os.name == "nt" and hasattr(ctypes, "windll")


def _dpapi_protect(data: bytes) -> bytes:
    crypt32 = ctypes.windll.crypt32
    kernel32 = ctypes.windll.kernel32
    blob_in, _buf_in = _to_blob(data)
    blob_entropy, _buf_ent = _to_blob(_ENTROPY)
    blob_out = _Blob()
    ok = crypt32.CryptProtectData(
        ctypes.byref(blob_in), "mrd-secret", ctypes.byref(blob_entropy),
        None, None, 0x1, ctypes.byref(blob_out),  # CRYPTPROTECT_UI_FORBIDDEN
    )
    if not ok:
        raise OSError(ctypes.get_last_error(), "CryptProtectData 失败")
    try:
        return ctypes.string_at(blob_out.pbData, blob_out.cbData)
    finally:
        kernel32.LocalFree(blob_out.pbData)


def _dpapi_unprotect(data: bytes) -> bytes:
    crypt32 = ctypes.windll.crypt32
    kernel32 = ctypes.windll.kernel32
    blob_in, _buf_in = _to_blob(data)
    blob_entropy, _buf_ent = _to_blob(_ENTROPY)
    blob_out = _Blob()
    ok = crypt32.CryptUnprotectData(
        ctypes.byref(blob_in), None, ctypes.byref(blob_entropy),
        None, None, 0x1, ctypes.byref(blob_out),
    )
    if not ok:
        raise OSError(ctypes.get_last_error(), "CryptUnprotectData 失败")
    try:
        return ctypes.string_at(blob_out.pbData, blob_out.cbData)
    finally:
        kernel32.LocalFree(blob_out.pbData)


def _keystream(length: int, salt: bytes) -> bytes:
    machine = f"{platform.node()}|{os.environ.get('USERNAME', '')}|{os.environ.get('USERDOMAIN', '')}"
    key = hashlib.pbkdf2_hmac("sha256", machine.encode(), salt, 20000)
    out = bytearray()
    counter = 0
    while len(out) < length:
        out.extend(hashlib.sha256(key + counter.to_bytes(4, "big")).digest())
        counter += 1
    return bytes(out[:length])


def _weak_protect(data: bytes) -> bytes:
    salt = os.urandom(16)
    return salt + bytes(a ^ b for a, b in zip(data, _keystream(len(data), salt)))


def _weak_unprotect(data: bytes) -> bytes:
    salt, payload = data[:16], data[16:]
    return bytes(a ^ b for a, b in zip(payload, _keystream(len(payload), salt)))


def protect_text(text: str | None) -> str | None:
    if not text:
        return None
    raw = text.encode("utf-8")
    if _dpapi_available():
        try:
            return DPAPI_PREFIX + base64.b64encode(_dpapi_protect(raw)).decode("ascii")
        except Exception:
            logger.exception("DPAPI 加密失败，降级为弱加密")
    global _WARNED
    if not _WARNED:
        logger.warning("当前环境不支持 Windows DPAPI，敏感数据使用弱加密保存")
        _WARNED = True
    return WEAK_PREFIX + base64.b64encode(_weak_protect(raw)).decode("ascii")


def unprotect_text(token: str | None) -> str | None:
    if not token:
        return None
    try:
        if token.startswith(DPAPI_PREFIX):
            return _dpapi_unprotect(base64.b64decode(token[len(DPAPI_PREFIX):])).decode("utf-8")
        if token.startswith(WEAK_PREFIX):
            return _weak_unprotect(base64.b64decode(token[len(WEAK_PREFIX):])).decode("utf-8")
    except Exception:
        logger.error("敏感数据解密失败（可能由其它机器或用户写入）")
        return None
    # 兼容历史明文数据
    return token


def is_protected(token: str | None) -> bool:
    return bool(token) and (token.startswith(DPAPI_PREFIX) or token.startswith(WEAK_PREFIX))
