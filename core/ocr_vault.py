from __future__ import annotations

import ctypes
from ctypes import wintypes
import os
import struct
from typing import Dict, Mapping, Tuple

VAULT_MAGIC = b"IVOCR001"
VAULT_VERSION = 1
NONCE_LEN = 12
TAG_LEN = 16
KEY_LEN = 32

_BCRYPT_AUTHENTICATED_CIPHER_MODE_INFO_VERSION = 1
_BCRYPT_CHAINING_MODE = "ChainingMode"
_BCRYPT_CHAIN_MODE_GCM = "ChainingModeGCM"
_BCRYPT_AES_ALGORITHM = "AES"


class _BCRYPT_AUTHENTICATED_CIPHER_MODE_INFO(ctypes.Structure):
    _fields_ = [
        ("cbSize", wintypes.ULONG),
        ("dwInfoVersion", wintypes.ULONG),
        ("pbNonce", ctypes.c_void_p),
        ("cbNonce", wintypes.ULONG),
        ("pbAuthData", ctypes.c_void_p),
        ("cbAuthData", wintypes.ULONG),
        ("pbTag", ctypes.c_void_p),
        ("cbTag", wintypes.ULONG),
        ("pbMacContext", ctypes.c_void_p),
        ("cbMacContext", wintypes.ULONG),
        ("cbAAD", wintypes.ULONG),
        ("cbData", ctypes.c_ulonglong),
        ("dwFlags", wintypes.ULONG),
    ]


_BCRYPT_LIB = None


def _get_bcrypt():
    global _BCRYPT_LIB
    if _BCRYPT_LIB is not None:
        return _BCRYPT_LIB
    lib = ctypes.WinDLL("bcrypt.dll")

    lib.BCryptOpenAlgorithmProvider.argtypes = [
        ctypes.POINTER(ctypes.c_void_p),
        wintypes.LPCWSTR,
        wintypes.LPCWSTR,
        wintypes.ULONG,
    ]
    lib.BCryptOpenAlgorithmProvider.restype = ctypes.c_long

    lib.BCryptCloseAlgorithmProvider.argtypes = [ctypes.c_void_p, wintypes.ULONG]
    lib.BCryptCloseAlgorithmProvider.restype = ctypes.c_long

    lib.BCryptSetProperty.argtypes = [
        ctypes.c_void_p,
        wintypes.LPCWSTR,
        ctypes.c_void_p,
        wintypes.ULONG,
        wintypes.ULONG,
    ]
    lib.BCryptSetProperty.restype = ctypes.c_long

    lib.BCryptGenerateSymmetricKey.argtypes = [
        ctypes.c_void_p,
        ctypes.POINTER(ctypes.c_void_p),
        ctypes.c_void_p,
        wintypes.ULONG,
        ctypes.c_void_p,
        wintypes.ULONG,
        wintypes.ULONG,
    ]
    lib.BCryptGenerateSymmetricKey.restype = ctypes.c_long

    lib.BCryptDestroyKey.argtypes = [ctypes.c_void_p]
    lib.BCryptDestroyKey.restype = ctypes.c_long

    lib.BCryptEncrypt.argtypes = [
        ctypes.c_void_p,
        ctypes.c_void_p,
        wintypes.ULONG,
        ctypes.c_void_p,
        ctypes.c_void_p,
        wintypes.ULONG,
        ctypes.c_void_p,
        wintypes.ULONG,
        ctypes.POINTER(wintypes.ULONG),
        wintypes.ULONG,
    ]
    lib.BCryptEncrypt.restype = ctypes.c_long

    lib.BCryptDecrypt.argtypes = [
        ctypes.c_void_p,
        ctypes.c_void_p,
        wintypes.ULONG,
        ctypes.c_void_p,
        ctypes.c_void_p,
        wintypes.ULONG,
        ctypes.c_void_p,
        wintypes.ULONG,
        ctypes.POINTER(wintypes.ULONG),
        wintypes.ULONG,
    ]
    lib.BCryptDecrypt.restype = ctypes.c_long

    _BCRYPT_LIB = lib
    return lib


def _check_status(status: int, op: str) -> None:
    if status != 0:
        raise ValueError(f"BCrypt {op} failed with NTSTATUS 0x{status & 0xFFFFFFFF:08X}")


def _open_aes_gcm_key(key: bytes):
    if len(key) != KEY_LEN:
        raise ValueError(f"AES-256 key must be {KEY_LEN} bytes, got {len(key)}")
    lib = _get_bcrypt()
    h_alg = ctypes.c_void_p()
    h_key = ctypes.c_void_p()
    _check_status(
        lib.BCryptOpenAlgorithmProvider(ctypes.byref(h_alg), _BCRYPT_AES_ALGORITHM, None, 0),
        "OpenAlgorithmProvider",
    )
    try:
        mode_buf = ctypes.create_unicode_buffer(_BCRYPT_CHAIN_MODE_GCM)
        _check_status(
            lib.BCryptSetProperty(
                h_alg,
                _BCRYPT_CHAINING_MODE,
                mode_buf,
                ctypes.sizeof(mode_buf),
                0,
            ),
            "SetProperty(ChainingModeGCM)",
        )
        key_buf = (ctypes.c_ubyte * len(key)).from_buffer_copy(key)
        _check_status(
            lib.BCryptGenerateSymmetricKey(
                h_alg,
                ctypes.byref(h_key),
                None,
                0,
                key_buf,
                len(key),
                0,
            ),
            "GenerateSymmetricKey",
        )
        return lib, h_alg, h_key
    except Exception:
        if h_key.value:
            lib.BCryptDestroyKey(h_key)
        if h_alg.value:
            lib.BCryptCloseAlgorithmProvider(h_alg, 0)
        raise


def aes_gcm_encrypt(
    key: bytes,
    nonce: bytes,
    plaintext: bytes | bytearray,
    aad: bytes = b"",
) -> Tuple[bytes, bytes]:
    if len(nonce) != NONCE_LEN:
        raise ValueError(f"AES-GCM nonce must be {NONCE_LEN} bytes, got {len(nonce)}")
    lib, h_alg, h_key = _open_aes_gcm_key(key)
    try:
        nonce_buf = (ctypes.c_ubyte * NONCE_LEN).from_buffer_copy(nonce)
        tag_buf = (ctypes.c_ubyte * TAG_LEN)()
        aad_buf = (ctypes.c_ubyte * len(aad)).from_buffer_copy(aad) if aad else None

        auth_info = _BCRYPT_AUTHENTICATED_CIPHER_MODE_INFO()
        auth_info.cbSize = ctypes.sizeof(_BCRYPT_AUTHENTICATED_CIPHER_MODE_INFO)
        auth_info.dwInfoVersion = _BCRYPT_AUTHENTICATED_CIPHER_MODE_INFO_VERSION
        auth_info.pbNonce = ctypes.addressof(nonce_buf)
        auth_info.cbNonce = NONCE_LEN
        if aad_buf is not None:
            auth_info.pbAuthData = ctypes.addressof(aad_buf)
            auth_info.cbAuthData = len(aad)
        auth_info.pbTag = ctypes.addressof(tag_buf)
        auth_info.cbTag = TAG_LEN

        pt_len = len(plaintext)
        if pt_len:
            in_buf = (ctypes.c_ubyte * pt_len).from_buffer_copy(plaintext)
            out_buf = (ctypes.c_ubyte * pt_len)()
            in_ptr = ctypes.addressof(in_buf)
            out_ptr = ctypes.addressof(out_buf)
        else:
            in_buf = out_buf = None
            in_ptr = out_ptr = None

        cb_result = wintypes.ULONG(0)
        _check_status(
            lib.BCryptEncrypt(
                h_key,
                in_ptr,
                pt_len,
                ctypes.byref(auth_info),
                None,
                0,
                out_ptr,
                pt_len,
                ctypes.byref(cb_result),
                0,
            ),
            "Encrypt",
        )
        ct = bytes(out_buf)[: cb_result.value] if out_buf is not None else b""
        return ct, bytes(tag_buf)
    finally:
        lib.BCryptDestroyKey(h_key)
        lib.BCryptCloseAlgorithmProvider(h_alg, 0)


def aes_gcm_decrypt(
    key: bytes,
    nonce: bytes,
    ciphertext: bytes | bytearray,
    tag: bytes,
    aad: bytes = b"",
) -> bytearray:
    if len(nonce) != NONCE_LEN:
        raise ValueError(f"AES-GCM nonce must be {NONCE_LEN} bytes, got {len(nonce)}")
    if len(tag) != TAG_LEN:
        raise ValueError(f"AES-GCM tag must be {TAG_LEN} bytes, got {len(tag)}")
    lib, h_alg, h_key = _open_aes_gcm_key(key)
    try:
        nonce_buf = (ctypes.c_ubyte * NONCE_LEN).from_buffer_copy(nonce)
        tag_buf = (ctypes.c_ubyte * TAG_LEN).from_buffer_copy(tag)
        aad_buf = (ctypes.c_ubyte * len(aad)).from_buffer_copy(aad) if aad else None

        auth_info = _BCRYPT_AUTHENTICATED_CIPHER_MODE_INFO()
        auth_info.cbSize = ctypes.sizeof(_BCRYPT_AUTHENTICATED_CIPHER_MODE_INFO)
        auth_info.dwInfoVersion = _BCRYPT_AUTHENTICATED_CIPHER_MODE_INFO_VERSION
        auth_info.pbNonce = ctypes.addressof(nonce_buf)
        auth_info.cbNonce = NONCE_LEN
        if aad_buf is not None:
            auth_info.pbAuthData = ctypes.addressof(aad_buf)
            auth_info.cbAuthData = len(aad)
        auth_info.pbTag = ctypes.addressof(tag_buf)
        auth_info.cbTag = TAG_LEN

        ct_len = len(ciphertext)
        if ct_len:
            in_buf = (ctypes.c_ubyte * ct_len).from_buffer_copy(ciphertext)
            out_buf = (ctypes.c_ubyte * ct_len)()
            in_ptr = ctypes.addressof(in_buf)
            out_ptr = ctypes.addressof(out_buf)
        else:
            in_buf = out_buf = None
            in_ptr = out_ptr = None

        cb_result = wintypes.ULONG(0)
        _check_status(
            lib.BCryptDecrypt(
                h_key,
                in_ptr,
                ct_len,
                ctypes.byref(auth_info),
                None,
                0,
                out_ptr,
                ct_len,
                ctypes.byref(cb_result),
                0,
            ),
            "Decrypt",
        )
        if out_buf is None:
            return bytearray()
        result = bytearray(memoryview(out_buf)[: cb_result.value])
        ctypes.memset(out_ptr, 0, ct_len)
        return result
    finally:
        lib.BCryptDestroyKey(h_key)
        lib.BCryptCloseAlgorithmProvider(h_alg, 0)


def zero_bytearray(buf: bytearray) -> None:
    if not buf:
        return
    c_buf = (ctypes.c_char * len(buf)).from_buffer(buf)
    ctypes.memset(ctypes.addressof(c_buf), 0, len(buf))


def pack_vault_bytes(entries: Mapping[str, bytes], key: bytes, nonce: bytes | None = None) -> bytes:
    parts = [struct.pack("<I", len(entries))]
    for name, payload in entries.items():
        name_b = name.encode("utf-8")
        parts.append(struct.pack("<H", len(name_b)))
        parts.append(name_b)
        parts.append(struct.pack("<I", len(payload)))
        parts.append(payload)
    plain = b"".join(parts)
    use_nonce = nonce if nonce is not None else os.urandom(NONCE_LEN)
    header = VAULT_MAGIC + bytes([VAULT_VERSION]) + use_nonce
    ciphertext, tag = aes_gcm_encrypt(key, use_nonce, plain, aad=header)
    return header + tag + ciphertext


def unpack_vault_bytes(blob: bytes, key: bytes) -> Dict[str, bytearray]:
    header_len = len(VAULT_MAGIC) + 1 + NONCE_LEN
    min_len = header_len + TAG_LEN
    if len(blob) < min_len:
        raise ValueError("加密模型资产文件损坏或长度不足")
    header = blob[:header_len]
    if header[: len(VAULT_MAGIC)] != VAULT_MAGIC:
        raise ValueError("加密模型资产文件标识不匹配")
    version = header[len(VAULT_MAGIC)]
    if version != VAULT_VERSION:
        raise ValueError(f"不支持的模型资产版本: {version}")
    nonce = header[len(VAULT_MAGIC) + 1 : header_len]
    tag = blob[header_len : header_len + TAG_LEN]
    ciphertext = blob[header_len + TAG_LEN :]

    plain = aes_gcm_decrypt(key, nonce, ciphertext, tag, aad=header)
    try:
        mv = memoryview(plain)
        pos = 0
        if len(mv) < 4:
            raise ValueError("模型资产载荷格式异常")
        (count,) = struct.unpack_from("<I", mv, pos)
        pos += 4
        result: Dict[str, bytearray] = {}
        for _ in range(count):
            if pos + 2 > len(mv):
                raise ValueError("模型资产条目名称长度越界")
            (name_len,) = struct.unpack_from("<H", mv, pos)
            pos += 2
            if pos + name_len + 4 > len(mv):
                raise ValueError("模型资产条目数据越界")
            name = bytes(mv[pos : pos + name_len]).decode("utf-8")
            pos += name_len
            (data_len,) = struct.unpack_from("<I", mv, pos)
            pos += 4
            if pos + data_len > len(mv):
                raise ValueError(f"模型资产条目 {name} 载荷截断")
            result[name] = bytearray(mv[pos : pos + data_len])
            pos += data_len
        if pos != len(mv):
            raise ValueError("模型资产载荷存在多余尾部数据")
        return result
    finally:
        zero_bytearray(plain)
