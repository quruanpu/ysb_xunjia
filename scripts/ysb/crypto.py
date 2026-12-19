# -*- coding: utf-8 -*-
"""加解密与请求签名。

派生规则（前端源码 _0x3b0528）：
    key = MD5(seed).hexdigest()[:16].upper()  →  16 字节 ASCII，作 AES-128 密钥

请求体不加密，只带 o 签名字段；搜索响应 data.o 是 AES-128-ECB + gzip。
"""
from __future__ import annotations

import base64
import hashlib
import json
import time
import zlib

from cryptography.hazmat.primitives.ciphers import Cipher, algorithms, modes

from . import config
from .errors import raise_for_code

__all__ = ["aes_key", "pkcs7_pad", "pkcs7_strip", "make_o", "decrypt_response"]


def aes_key(seed: str) -> bytes:
    """MD5 十六进制前 16 字符转大写，作为 16 字节 ASCII 的 AES-128 密钥。"""
    return hashlib.md5(seed.encode()).hexdigest()[:16].upper().encode("utf-8")


def pkcs7_pad(data: bytes) -> bytes:
    pad = 16 - len(data) % 16
    return data + bytes([pad]) * pad


def pkcs7_strip(raw: bytes) -> tuple[bytes, bool]:
    """剥离 PKCS#7 padding，返回 (明文, padding 是否有效)。"""
    if not raw:
        return raw, False
    pad = raw[-1]
    valid = 1 <= pad <= 16 and raw[-pad:] == bytes([pad]) * pad
    return (raw[:-pad] if valid else raw), valid


def make_o(ms: int | None = None) -> str:
    """生成请求签名字段 o。

    o = base64(AES-128-ECB(key_req, PKCS7(str(毫秒时间戳))))
    服务端只校验 base64/AES 格式合法，不校验内容。
    """
    ms = ms if ms is not None else int(time.time() * 1000)
    enc = Cipher(algorithms.AES(aes_key(config.SEED_REQ_O)), modes.ECB()).encryptor()
    return base64.b64encode(enc.update(pkcs7_pad(str(ms).encode())) + enc.finalize()).decode()


def decrypt_response(body_text: str) -> tuple[dict, dict]:
    """解密搜索响应，返回 (原始响应对象, 明文 data)。

    非 40001 时按 code 抛出结构化异常；data.i 为假时表示未加密，直接返回。
    """
    obj = json.loads(body_text)
    raise_for_code(obj.get("code"), obj.get("message", ""), raw=obj)
    d = obj.get("data") or {}
    if not d.get("i"):
        return obj, d
    dec = Cipher(algorithms.AES(aes_key(config.SEED_RESP)), modes.ECB()).decryptor()
    raw = dec.update(base64.b64decode(d["o"])) + dec.finalize()
    plain = zlib.decompress(raw, 31).decode("utf-8")   # 31 = gzip windowBits
    return obj, json.loads(plain)
