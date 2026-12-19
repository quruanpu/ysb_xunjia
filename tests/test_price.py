# -*- coding: utf-8 -*-
"""价格解码测试，含 D-4（划线价 0.00）与导出价格口径。"""
from __future__ import annotations

import pytest

from ysb import config
from ysb.price import PriceDecoder, origin_price, step_price_text

TOKEN_13_52 = "CP2/0cQEIAEqBTEzLjUyMgX/////BzoFMTMuNTI6BTEzLjUyQh"
CIPHER_KENG = "B0WCbonvehOcL1JnX+8MAw=="


def test_self_test_all_pass():
    res = PriceDecoder().self_test()
    assert len(res) == 4
    assert all(ok for _n, ok, _v in res), res


def test_decode_price_token_fields():
    f = PriceDecoder.decode_price_token(TOKEN_13_52)
    assert f[5] == ["13.52"]
    assert f[7] == ["13.52", "13.52"]


def test_price_from_token():
    pft = PriceDecoder.price_from_token(TOKEN_13_52)
    assert pft["base"] == "13.52"
    assert pft["step"] == ["13.52", "13.52"]
    assert pft["min"] is None and pft["dash"] is None and pft["aux"] is None


def test_decode_price_token_tolerates_garbage():
    for bad in ("", None, "!!!", "AAAA", "CP2/0cQ"):
        assert PriceDecoder.decode_price_token(bad) == {}


def test_discount_from_token_absent():
    d = PriceDecoder.discount_from_token(TOKEN_13_52)
    assert d["discount"] is None
    assert d["source"] == "token.field8(无)"


def test_goods_price_decrypt_is_reversible():
    d = PriceDecoder()
    assert d.decrypt_cipher(CIPHER_KENG) == "坑命囹"


def test_decrypt_cipher_passthrough_for_plaintext():
    d = PriceDecoder()
    assert d.decrypt_cipher("折后约¥14.85") == "折后约¥14.85"
    assert d.decrypt_cipher("") == ""
    assert d.decrypt_cipher("short") == "short"


def test_structure_a_detected():
    row = {"price": 81.00, "stepPrice": [81, 79.9], "minprice": 79.90}
    v = PriceDecoder().decode_row(row)
    assert v["structure"] == "A明文"
    assert v["display_price"] == 81.00


def test_structure_b_uses_token():
    row = {"priceToken": TOKEN_13_52}
    v = PriceDecoder().decode_row(row)
    assert v["structure"] == "B密文"
    assert v["display_price"] == "13.52"


# ── D-4：划线价 0.00 不能当原价 ──────────────────────────────────────────
@pytest.mark.parametrize("dash,expected", [
    ("0.00", "13.52"),     # 核心缺陷：字符串 "0.00" 是真值，旧实现会直接导出
    ("0", "13.52"),
    ("0.0", "13.52"),
    ("", "13.52"),
    (None, "13.52"),
    ("21.50", "21.50"),    # 有真实划线价时用它
])
def test_origin_price_excludes_empty_dash(dash, expected):
    pft = {"dash": dash, "base": "13.52"}
    assert origin_price(pft) == expected


def test_origin_price_empty_when_no_base():
    assert origin_price({"dash": "0.00", "base": None}) == ""


# ── 阶梯价 ───────────────────────────────────────────────────────────────
@pytest.mark.parametrize("steps,expected", [
    ([], ""),
    (["13.52"], "13.52"),
    (["13.52", "13.52"], "13.52"),          # 去重后单档
    (["13.52", "12.00"], "12.0~13.52"),     # 多档显示区间
    (["13.52", "abc"], "13.52"),            # 非数字档被忽略后只剩一档
])
def test_step_price_text(steps, expected):
    assert step_price_text(steps) == expected


def test_plain_price_fields_cover_structure_a():
    assert "price" in config.PLAIN_PRICE_FIELDS
    assert len(config.PLAIN_PRICE_FIELDS) == 9
