# -*- coding: utf-8 -*-
"""加解密与签名的向量测试。"""
from __future__ import annotations

import base64
import gzip
import json

import pytest
from cryptography.hazmat.primitives.ciphers import Cipher, algorithms, modes

from ysb import config
from ysb.crypto import aes_key, decrypt_response, make_o, pkcs7_pad, pkcs7_strip
from ysb.errors import AuthRequired, CaptchaRequired, ConfigError


def test_aes_key_derivation():
    assert aes_key(config.SEED_REQ_O) == b"1AA00F7BB06A4E25"
    assert aes_key(config.SEED_RESP) == b"69091A0C978D8060"
    assert aes_key(config.SEED_PRICE) == b"D9BA088CC2B8B5C2"
    assert len(aes_key(config.SEED_REQ_O)) == 16


def test_make_o_is_aes_block_base64():
    o = make_o(1700000000000)
    raw = base64.b64decode(o)
    assert len(raw) % 16 == 0
    assert len(raw) >= 16


def test_make_o_is_deterministic_for_same_ms():
    assert make_o(1700000000000) == make_o(1700000000000)
    assert make_o(1700000000000) != make_o(1700000000001)


def test_pkcs7_roundtrip():
    for n in (0, 1, 15, 16, 17, 33):
        data = b"x" * n
        padded = pkcs7_pad(data)
        assert len(padded) % 16 == 0
        body, valid = pkcs7_strip(padded)
        assert valid and body == data


def _encrypt_response(payload: dict, code: str = "40001") -> str:
    gz = gzip.compress(json.dumps(payload).encode())
    enc = Cipher(algorithms.AES(aes_key(config.SEED_RESP)), modes.ECB()).encryptor()
    ct = enc.update(pkcs7_pad(gz)) + enc.finalize()
    return json.dumps({"code": code, "message": "",
                       "data": {"i": True, "o": base64.b64encode(ct).decode()}})


def test_decrypt_response_roundtrip():
    payload = {"wholesales": [{"wholesaleid": "1"}], "totalPage": 7}
    obj, plain = decrypt_response(_encrypt_response(payload))
    assert obj["code"] == "40001"
    assert plain == payload


def test_decrypt_response_unencrypted_branch():
    body = json.dumps({"code": "40001", "data": {"wholesales": []}})
    _, plain = decrypt_response(body)
    assert plain == {"wholesales": []}


@pytest.mark.parametrize("code,exc", [
    ("40003", ConfigError),
    ("40050", ConfigError),
    ("40020", AuthRequired),
    ("40060", CaptchaRequired),
])
def test_decrypt_response_raises_structured(code, exc):
    with pytest.raises(exc) as ei:
        decrypt_response(json.dumps({"code": code, "message": "x"}))
    assert ei.value.code == code


def test_unknown_code_falls_back_to_api_error():
    from ysb.errors import ApiError
    with pytest.raises(ApiError) as ei:
        decrypt_response(json.dumps({"code": "50000", "message": "boom"}))
    assert ei.value.code == "50000"
