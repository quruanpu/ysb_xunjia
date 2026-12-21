# -*- coding: utf-8 -*-
"""D1：会话导出的跨域名同名 cookie 去重（域优先级，与遍历顺序无关）。"""
from __future__ import annotations
import pytest

pytest.importorskip("patchright")  # unlock.py 缺 patchright 时 import 即 SystemExit
import importlib
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
unlock = importlib.import_module("unlock")


class _Ctx:
    def __init__(self, cookies):
        self._c = cookies

    def cookies(self):
        return list(self._c)


def test_dedup_picks_dian_token_regardless_of_order():
    dian = {"name": "Token", "value": "NEW", "domain": "dian.ysbang.cn"}
    broad = {"name": "Token", "value": "OLD", "domain": ".ysbang.cn"}
    for order in ([dian, broad], [broad, dian]):
        out = {c["name"]: c["value"] for c in unlock._dedup_ysbang_cookies(_Ctx(order))}
        assert out["Token"] == "NEW", f"应取 dian 域新 Token，顺序={order}"


def test_dedup_keeps_other_cookies_and_filters_foreign_domains():
    ctx = _Ctx([
        {"name": "Token", "value": "N", "domain": "dian.ysbang.cn"},
        {"name": "rcfp", "value": "R", "domain": ".ysbang.cn"},
        {"name": "evil", "value": "X", "domain": "not-ysbang.com"},
    ])
    got = {c["name"]: c["value"] for c in unlock._dedup_ysbang_cookies(ctx)}
    assert got == {"Token": "N", "rcfp": "R"}, "应过滤非 ysbang 域、保留其余"


def test_dedup_single_token_unaffected():
    ctx = _Ctx([{"name": "Token", "value": "ONLY", "domain": ".ysbang.cn"}])
    assert unlock._dedup_ysbang_cookies(ctx) == [{"name": "Token", "value": "ONLY"}]
