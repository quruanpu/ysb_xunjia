# -*- coding: utf-8 -*-
"""口语 → 参数测试，含 D-15（同维度多值必须拆分）。"""
from __future__ import annotations

from ysb.facets import _norm, build_button_lists, fuzzy_match, resolve

FACETS = [
    {"categoryKey": "provider", "list": [
        {"name": "央拓医药", "value": '{"id":1}'},
        {"name": "央拓医药(重庆)", "value": '{"id":2}'},
        {"name": "重庆央拓大药房", "value": '{"id":3}'},
        {"name": "济民可信", "value": '{"id":4}'},
    ]},
    {"categoryKey": "spec", "list": [
        {"name": "10g*9袋", "value": '{"spec":"10g*9袋","num":9}'},
        {"name": "10g*9袋(精装)", "value": '{"spec":"10g*9袋(精装)","num":9}'},
    ]},
]


def test_norm_strips_noise():
    assert _norm("重庆央拓大药房") == "央拓"
    assert _norm("央拓医药") == "央拓"
    assert _norm("123易购[安通医药]") == "123易购"
    assert _norm("  A-B_C  ") == "abc"


def test_fuzzy_match_exact_wins():
    m = fuzzy_match(FACETS, "provider", ["央拓医药"])
    assert [n for n, _ in m["央拓医药"]] == ["央拓医药"]


def test_fuzzy_match_normalized_level():
    m = fuzzy_match(FACETS, "provider", ["重庆央拓"])
    names = [n for n, _ in m["重庆央拓"]]
    assert names, "归一化后应命中"
    assert all("央拓" in n for n in names)


def test_fuzzy_match_no_hit():
    m = fuzzy_match(FACETS, "provider", ["不存在的商家"])
    assert m["不存在的商家"] == []


def test_fuzzy_match_spec_avoids_false_positive():
    m = fuzzy_match(FACETS, "spec", ["10g*9袋"])
    assert [n for n, _ in m["10g*9袋"]] == ["10g*9袋"]


def test_fuzzy_match_unknown_category():
    assert fuzzy_match(FACETS, "factory", ["任意"]) == {"任意": []}


# ── D-15：同维度多值必须拆成多个 button_list ────────────────────────────
def test_build_button_lists_splits_per_candidate():
    matched = fuzzy_match(FACETS, "provider", ["重庆央拓"])
    lists = build_button_lists(matched, "provider")
    assert len(lists) == len(matched["重庆央拓"])
    for bl in lists:
        assert len(bl) == 1, "每个 button_list 只能含一个候选值"
        assert bl[0]["key"] == "provider"
        assert bl[0]["valueStatus"][0]["status"] == 1


def test_build_button_lists_empty():
    assert build_button_lists({}, "provider") == []
    assert build_button_lists({"x": []}, "provider") == []


class _FakeClient:
    def __init__(self, facets):
        self._facets = facets
        self.base = {}
        self.body_token = "t"
        self.headers = {}
        self.s = self

    def signed_o(self):
        return "o"

    def post(self, url, json=None, headers=None, timeout=None):
        return self

    def json(self):
        return {"flattenFilters": self._facets}


def test_resolve_reports_ambiguous():
    r = resolve(_FakeClient(FACETS), "词", "provider", ["央拓"])
    assert r["ambiguous"], "「央拓」应命中多个候选"
    assert "央拓医药" in r["candidates"]


def test_resolve_exact_mode():
    r = resolve(_FakeClient(FACETS), "词", "provider", ["央拓医药"], exact=True)
    assert not r["ambiguous"]
    assert r["matched"] == {"央拓医药": ["央拓医药"]}
    assert len(r["lists"]) == 1


def test_resolve_reports_unmatched():
    r = resolve(_FakeClient(FACETS), "词", "provider", ["查无此店"])
    assert r["unmatched"] == ["查无此店"]
    assert r["lists"] == []


def test_resolve_candidates_listed():
    r = resolve(_FakeClient(FACETS), "词", "spec", ["10g*9袋"], exact=True)
    assert "10g*9袋(精装)" in r["candidates"]


# ── P9-A：--providers 是逗号串，不能退化成按字符遍历 ────────────────────
def test_resolve_splits_comma_string():
    """CLI 的 --providers 传的是字符串；不拆分会被 fuzzy_match 按字符遍历。"""
    r = resolve(_FakeClient(FACETS), "词", "provider", "央拓医药,济民可信")
    assert sorted(r["matched"]) == ["央拓医药", "济民可信"]
    assert len(r["lists"]) == 2
    assert r["unmatched"] == []


def test_resolve_single_name_string_not_split_into_chars():
    """回归：「央拓医药」曾被拆成 央/拓/医/药 四个用户名，组合数爆炸到 423。"""
    r = resolve(_FakeClient(FACETS), "词", "provider", "央拓医药")
    assert list(r["matched"]) == ["央拓医药"], "单个名字不得被按字符拆开"
    assert len(r["lists"]) == 1


def test_resolve_comma_string_ignores_blank_segments():
    r = resolve(_FakeClient(FACETS), "词", "provider", "央拓医药,,  ,济民可信")
    assert sorted(r["matched"]) == ["央拓医药", "济民可信"]


def test_resolve_exact_mode_also_splits_comma_string():
    r = resolve(_FakeClient(FACETS), "词", "provider", "央拓医药,济民可信", exact=True)
    assert sorted(r["matched"]) == ["央拓医药", "济民可信"]
