"""OS-native secret encryption for .env API keys (Windows DPAPI via ctypes, zero extra deps)."""

from __future__ import annotations

import base64
import ctypes
import sys
from ctypes import wintypes

DPAPI_PREFIX = "ENC_DPAPI:"
_ENTROPY = b"AIWORK.SecretStore.v1"
_CRYPTPROTECT_UI_FORBIDDEN = 0x01


class _DATA_BLOB(ctypes.Structure):
    _fields_ = [
        ("cbData", wintypes.DWORD),
        ("pbData", ctypes.POINTER(ctypes.c_char)),
    ]


def is_encrypted_secret(value: str) -> bool:
    return (value or "").strip().startswith(DPAPI_PREFIX)


def _dpapi_protect(raw: bytes) -> bytes:
    crypt32 = ctypes.windll.crypt32
    kernel32 = ctypes.windll.kernel32

    in_buf = ctypes.create_string_buffer(raw, len(raw))
    in_blob = _DATA_BLOB(len(raw), ctypes.cast(in_buf, ctypes.POINTER(ctypes.c_char)))

    ent_buf = ctypes.create_string_buffer(_ENTROPY, len(_ENTROPY))
    ent_blob = _DATA_BLOB(len(_ENTROPY), ctypes.cast(ent_buf, ctypes.POINTER(ctypes.c_char)))

    out_blob = _DATA_BLOB()
    ok = crypt32.CryptProtectData(
        ctypes.byref(in_blob),
        "AIWORK",
        ctypes.byref(ent_blob),
        None,
        None,
        _CRYPTPROTECT_UI_FORBIDDEN,
        ctypes.byref(out_blob),
    )
    if not ok:
        raise OSError("Windows DPAPI CryptProtectData failed")
    try:
        return ctypes.string_at(out_blob.pbData, out_blob.cbData)
    finally:
        kernel32.LocalFree(out_blob.pbData)


def _dpapi_unprotect(cipher: bytes) -> bytes:
    crypt32 = ctypes.windll.crypt32
    kernel32 = ctypes.windll.kernel32

    in_buf = ctypes.create_string_buffer(cipher, len(cipher))
    in_blob = _DATA_BLOB(len(cipher), ctypes.cast(in_buf, ctypes.POINTER(ctypes.c_char)))

    ent_buf = ctypes.create_string_buffer(_ENTROPY, len(_ENTROPY))
    ent_blob = _DATA_BLOB(len(_ENTROPY), ctypes.cast(ent_buf, ctypes.POINTER(ctypes.c_char)))

    out_blob = _DATA_BLOB()
    ok = crypt32.CryptUnprotectData(
        ctypes.byref(in_blob),
        None,
        ctypes.byref(ent_blob),
        None,
        None,
        _CRYPTPROTECT_UI_FORBIDDEN,
        ctypes.byref(out_blob),
    )
    if not ok:
        raise OSError("Windows DPAPI CryptUnprotectData failed")
    try:
        return ctypes.string_at(out_blob.pbData, out_blob.cbData)
    finally:
        kernel32.LocalFree(out_blob.pbData)


def encrypt_secret(plaintext: str) -> str:
    """Encrypt a secret string using Windows DPAPI so .env never stores plaintext API keys."""
    clean = (plaintext or "").replace("\r", "").replace("\n", "").strip()
    if not clean:
        return ""
    if is_encrypted_secret(clean):
        return clean
    if sys.platform == "win32":
        try:
            cipher = _dpapi_protect(clean.encode("utf-8"))
            b64 = base64.b64encode(cipher).decode("ascii")
            return f"{DPAPI_PREFIX}{b64}"
        except Exception:
            pass
    return clean


def decrypt_secret(stored: str) -> str:
    """Decrypt a DPAPI-protected secret; transparently passes through legacy plaintext values."""
    clean = (stored or "").strip()
    if not clean:
        return ""
    if not is_encrypted_secret(clean):
        return clean
    if sys.platform != "win32":
        return ""
    try:
        b64 = clean[len(DPAPI_PREFIX) :].strip()
        cipher = base64.b64decode(b64.encode("ascii"))
        return _dpapi_unprotect(cipher).decode("utf-8")
    except Exception:
        # Encrypted on a different Windows user/machine or corrupted -> fail closed (empty key)
        return ""
