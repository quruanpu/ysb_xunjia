# -*- coding: utf-8 -*-
"""询价编排测试：行规整、并发隔离、落表顺序、详情错误分流。"""
from __future__ import annotations

import pytest

from ysb import inquiry
from ysb.errors import AuthRequired, CaptchaRequired

TOKEN = "CP2/0cQEIAEqBTEzLjUyMgX/////BzoFMTMuNTI6BTEzLjUyQh"


class FakeClient:
    """只提供 price_view 的假客户端。"""

    def price_view(self, row):
        from ysb.price import PriceDecoder
        return PriceDecoder().decode_row(row)


ROW = {
    "wholesaleid": "W1",
    "drugname": "样本药",
    "manufacturer": "某厂",
    "abbreviation": "某商家",
    "provider_name": "",
    "brand": "某牌",
    "specification": "10g*9袋",
    "priceToken": TOKEN,
    "valid_date": "2027-01",
    "promotion_type": "拼团",
    "tagList": [{"word": "包邮"}],
    "wsTags": ["溯源码", "包邮"],
    "joinCarMap": {"validDate": "2027-02"},
}


def test_normalize_row_core_columns():
    out = inquiry.normalize_row(ROW, "品种", "搜索词", 2, 5, FakeClient())
    assert out["variety"] == "品种"
    assert out["searchkey"] == "搜索词"
    assert out["page"] == 2
    assert out["rank_in_page"] == 5
    assert out["wholesaleid"] == "W1"
    assert out["provider"] == "某商家", "provider_name 为空时应回退 abbreviation"


def test_uniq_str_and_real_stepcnt():
    assert inquiry._uniq_str(["22.29", "22.38", "22.29"]) == ["22.29", "22.38"]
    assert inquiry._uniq_str([]) == []
    # INT_MAX 哨兵被过滤
    assert inquiry._real_stepcnt({"joinCarMap": {"stepCnt": [2, 2147483647]}}, None) == [2]
    assert inquiry._real_stepcnt({"joinCarMap": {"stepCnt": [2147483647]}}, None) == []
    # 搜索行无、详情兜底
    det = {"data": {"joinCarMap": {"stepCnt": [3]}}}
    assert inquiry._real_stepcnt({"joinCarMap": {}}, det) == [3]


def test_normalize_row_step_tiers():
    out = inquiry.normalize_row(ROW, "品种", "搜索词", 1, 1, FakeClient())
    # 阶梯价逐档（去重）+ 门槛，独立于塌缩的 price_step
    assert isinstance(out["step_tiers"], list) and out["step_tiers"]
    assert isinstance(out["step_thresholds"], list)
    # price_step 仍是旧的「~」格式，保持向后兼容
    assert "~" not in "".join(out["step_tiers"])  # 逐档列不含区间符
    # 有真实门槛时，门槛列反映之
    row2 = dict(ROW)
    row2["joinCarMap"] = {"stepCnt": [2, 2147483647]}
    out2 = inquiry.normalize_row(row2, "品种", "搜索词", 1, 1, FakeClient())
    assert out2["step_thresholds"] == [2]
    assert out["price_display"] == "13.52"
    assert out["price_step"] == "13.52"
    assert out["valid_date"] == "2027-01"
    assert out["structure"] == "B密文"
    assert out["captured_at"]
    assert out["_raw"] is ROW


def test_normalize_row_tags_deduped():
    out = inquiry.normalize_row(ROW, "v", "s", 1, 1, FakeClient())
    assert out["tag_text"] == "包邮|溯源码"


def test_normalize_row_valid_date_fallback():
    row = dict(ROW)
    row.pop("valid_date")
    out = inquiry.normalize_row(row, "v", "s", 1, 1, FakeClient())
    assert out["valid_date"] == "2027-02"


def test_normalize_row_detail_fields_present():
    """D-7：详情价格字段必须落到行上（v1 彻底丢失）。"""
    detail = {"ok": True, "code": "40001", "data": {
        "price": "21.50", "old_price": "25.00",
        "promotionalPrice": "19.90", "disPriceInfo": {"disPrice": "14.85"},
        "expireDate": "2028-01", "prodDate": "2026-01",
        "midPack": 10, "wholePack": 100,
        "druginfo": {"approval": "Z42021920", "medicareCode": "X123甲", "medicare": 1},
    }}
    out = inquiry.normalize_row(ROW, "v", "s", 1, 1, FakeClient(), detail)
    assert out["detail_code"] == "40001"
    assert out["detail_price"] == "21.50"
    assert out["detail_old_price"] == "25.00"
    assert out["detail_promotionalPrice"] == "19.90"
    assert out["detail_disPriceInfo"] == {"disPrice": "14.85"}
    assert out["detail_approval"] == "Z42021920"
    assert out["detail_medicare_code"] == "X123甲"
    assert out["detail_medicare_type"] == "医保甲"


def test_normalize_row_detail_40004_leaves_empty():
    detail = {"ok": False, "code": "40004", "data": {}}
    out = inquiry.normalize_row(ROW, "v", "s", 1, 1, FakeClient(), detail)
    assert out["detail_code"] == "40004"
    assert "detail_price" not in out
    assert out["price_display"] == "13.52", "详情缺失时价格回退列表行"


def test_normalize_row_medicare_fallback():
    detail = {"ok": True, "code": "40001", "data": {
        "druginfo": {"medicareCode": "X999", "medicare": 1}}}
    out = inquiry.normalize_row(ROW, "v", "s", 1, 1, FakeClient(), detail)
    assert out["detail_medicare_type"] == "医保"


# ── P0-B：响应级（页面）字段必须随行落表 ──────────────────────────────
def test_normalize_row_writes_query_meta():
    out = inquiry.normalize_row(ROW, "品种", "搜索词", 1, 1, FakeClient(),
                                query_meta={"query_num": 1477, "total_page": 26,
                                            "sort": "销量"})
    assert out["query_num"] == 1477
    assert out["total_page"] == 26
    assert out["sort"] == "销量"


def test_normalize_row_without_meta_is_harmless():
    out = inquiry.normalize_row(ROW, "品种", "搜索词", 1, 1, FakeClient())
    assert out["query_num"] is None
    assert out["total_page"] is None
    assert out["sort"] == ""


def test_fetch_one_returns_query_num_and_sort():
    class _C:
        def search(self, keyword, page=1, pagesize=60, sort="默认", buttons=None,
                   button_list=None, first_search=None, state_value=None):
            return {"wholesales": [{"wholesaleid": "1"}], "totalPage": 4,
                    "queryNum": 1828, "stateValue": "SV"}

    res = inquiry.fetch_one(_C(), "波依定", "波依定", pages=1, sort="销量")
    assert res["query_num"] == 1828
    assert res["total_page"] == 4
    assert res["sort"] == "销量"


def test_fetch_one_query_num_stays_first_page_value():
    """queryNum 服务端每页会小幅浮动，固定取首屏，保证同品种内一致。"""
    seq = iter([1507, 1489, 1505])

    class _C:
        def search(self, keyword, page=1, pagesize=60, sort="默认", buttons=None,
                   button_list=None, first_search=None, state_value=None):
            return {"wholesales": [{"wholesaleid": str(page)}], "totalPage": 9,
                    "queryNum": next(seq)}

    res = inquiry.fetch_one(_C(), "三金片", "三金片", pages=3)
    assert res["query_num"] == 1507


def test_batch_rows_carry_meta(monkeypatch):
    def fake_fetch_one(client, variety, searchkey, pages=1, pagesize=60,
                       sort="默认", buttons=None, button_list=None):
        return {"variety": variety, "searchkey": searchkey,
                "rows": [{"raw": dict(ROW), "page": 1, "rank": 1}],
                "total_page": 26, "state_value": "", "query_num": 1507,
                "sort": sort, "button_list": []}

    monkeypatch.setattr(inquiry, "fetch_one", fake_fetch_one)
    _patch_make_client(monkeypatch)
    res = inquiry.batch_inquiry_ex([{"variety": "三金片"}], workers=1, sort="销量")
    r = res["rows"][0]
    assert r["query_num"] == 1507 and r["total_page"] == 26 and r["sort"] == "销量"


def test_column_definitions():
    assert len(inquiry.CORE_COLUMNS) == 26
    assert len(inquiry.APPEND_COLUMNS) == 10
    assert inquiry.ALL_COLUMNS == inquiry.CORE_COLUMNS + inquiry.APPEND_COLUMNS
    assert set(inquiry.CORE_COLUMNS_CN) == set(inquiry.CORE_COLUMNS)
    assert set(inquiry.APPEND_COLUMNS_CN) == set(inquiry.APPEND_COLUMNS)


def test_fetch_one_signature_has_no_dead_param():
    """D-6：with_detail 死参数已删除。"""
    import inspect
    assert "with_detail" not in inspect.signature(inquiry.fetch_one).parameters


class _SearchClient:
    def __init__(self, pages):
        self.pages = pages
        self.calls = []

    def search(self, keyword, page=1, pagesize=60, sort="默认", buttons=None,
               button_list=None, first_search=None, state_value=None):
        self.calls.append({"page": page, "state_value": state_value,
                           "first_search": first_search})
        data = self.pages.get(page, {"wholesales": [], "totalPage": 1})
        return data


def test_fetch_one_uses_local_cursor():
    c = _SearchClient({
        1: {"wholesales": [{"wholesaleid": "1"}], "stateValue": "SV1", "totalPage": 3},
        2: {"wholesales": [{"wholesaleid": "2"}], "stateValue": "SV2", "totalPage": 3},
    })
    res = inquiry.fetch_one(c, "品种", "搜索词", pages=2)
    assert len(res["rows"]) == 2
    assert res["rows"][0]["page"] == 1 and res["rows"][0]["rank"] == 1
    assert res["rows"][1]["page"] == 2 and res["rows"][1]["rank"] == 1
    assert c.calls[0]["state_value"] is None
    assert c.calls[1]["state_value"] == "SV1", "翻页必须沿用上一页游标"


def test_fetch_one_stops_at_total_page():
    c = _SearchClient({1: {"wholesales": [{"wholesaleid": "1"}], "totalPage": 1}})
    res = inquiry.fetch_one(c, "v", "s", pages=10)
    assert len(res["rows"]) == 1
    assert len(c.calls) == 1


def test_fetch_one_stops_on_empty_page():
    c = _SearchClient({1: {"wholesales": [{"wholesaleid": "1"}], "totalPage": 9},
                       2: {"wholesales": [], "totalPage": 9}})
    res = inquiry.fetch_one(c, "v", "s", pages=5)
    assert len(res["rows"]) == 1


# ── 批量编排 ─────────────────────────────────────────────────────────────
class _BatchClient(FakeClient):
    pass


def _patch_make_client(monkeypatch, detail_map=None, search_rows=None,
                       raise_on=None):
    created = []

    def fake_make_client(path=None):
        c = _BatchClient()
        created.append(c)
        return c

    monkeypatch.setattr(inquiry, "make_client", fake_make_client)
    return created


def test_batch_preserves_item_order(monkeypatch):
    def fake_fetch_one(client, variety, searchkey, pages=1, pagesize=60,
                       sort="默认", buttons=None, button_list=None):
        return {"variety": variety, "searchkey": searchkey,
                "rows": [{"raw": dict(ROW, wholesaleid=f"W-{variety}"),
                          "page": 1, "rank": 1}],
                "total_page": 1, "state_value": "", "button_list": []}

    monkeypatch.setattr(inquiry, "fetch_one", fake_fetch_one)
    _patch_make_client(monkeypatch)
    res = inquiry.batch_inquiry_ex(
        [{"variety": "A"}, {"variety": "B"}, {"variety": "C"}], workers=3)
    assert [r["variety"] for r in res["rows"]] == ["A", "B", "C"]
    assert res["stats"]["partial"] is False


def test_batch_collects_errors_without_dropping_rows(monkeypatch):
    def fake_fetch_one(client, variety, searchkey, pages=1, pagesize=60,
                       sort="默认", buttons=None, button_list=None):
        if variety == "B":
            raise CaptchaRequired("40060", "风控")
        return {"variety": variety, "searchkey": searchkey,
                "rows": [{"raw": dict(ROW, wholesaleid=f"W-{variety}"),
                          "page": 1, "rank": 1}],
                "total_page": 1, "state_value": "", "button_list": []}

    monkeypatch.setattr(inquiry, "fetch_one", fake_fetch_one)
    _patch_make_client(monkeypatch)
    res = inquiry.batch_inquiry_ex(
        [{"variety": "A"}, {"variety": "B"}, {"variety": "C"}], workers=3)
    assert [r["variety"] for r in res["rows"]] == ["A", "C"]
    assert len(res["errors"]) == 1
    assert res["errors"][0]["kind"] == "captcha"
    assert res["errors"][0]["line"] == 2
    assert res["stats"]["partial"] is True


def test_batch_error_kind_uses_structured_code(monkeypatch):
    """D-13：搜索词里含 40060 不得被误判为风控。"""
    def fake_fetch_one(client, variety, searchkey, pages=1, pagesize=60,
                       sort="默认", buttons=None, button_list=None):
        raise RuntimeError("搜索词 40060 感冒灵 查询失败")

    monkeypatch.setattr(inquiry, "fetch_one", fake_fetch_one)
    _patch_make_client(monkeypatch)
    res = inquiry.batch_inquiry_ex([{"variety": "40060 感冒灵"}], workers=1)
    assert res["errors"][0]["kind"] == "error"


def test_batch_marks_needs_login_on_auth(monkeypatch):
    def fake_fetch_one(client, variety, searchkey, pages=1, pagesize=60,
                       sort="默认", buttons=None, button_list=None):
        raise AuthRequired("40020", "需登录")
    monkeypatch.setattr(inquiry, "fetch_one", fake_fetch_one)
    _patch_make_client(monkeypatch)
    res = inquiry.batch_inquiry_ex([{"variety": "A"}], workers=1)
    assert res["stats"]["needs_login"] is True
    assert res["errors"][0]["kind"] == "auth"


def test_batch_detail_40004_counted_not_error(monkeypatch):
    def fake_fetch_one(client, variety, searchkey, pages=1, pagesize=60,
                       sort="默认", buttons=None, button_list=None):
        return {"variety": variety, "searchkey": searchkey,
                "rows": [{"raw": dict(ROW), "page": 1, "rank": 1}],
                "total_page": 1, "state_value": "", "button_list": []}

    class _DetailClient(_BatchClient):
        def detail(self, wid):
            return {"ok": False, "code": "40004", "message": "未开始", "data": {}}

    monkeypatch.setattr(inquiry, "fetch_one", fake_fetch_one)
    monkeypatch.setattr(inquiry, "make_client", lambda path=None: _DetailClient())
    res = inquiry.batch_inquiry_ex([{"variety": "A"}], workers=1, with_detail=True)
    assert res["stats"]["detail"]["not_started"] == 1
    assert res["errors"] == []
    assert res["stats"]["partial"] is False


def test_batch_threads_active_buttons(monkeypatch):
    """报告42 K 组：请求 button_list 必须透传到行级『本批筛选条件』末列。"""
    def fake_fetch_one(client, variety, searchkey, pages=1, pagesize=60,
                       sort="默认", buttons=None, button_list=None):
        return {"variety": variety, "searchkey": searchkey,
                "rows": [{"raw": dict(ROW, wholesaleid=f"W-{variety}"),
                          "page": 1, "rank": 1}],
                "total_page": 1, "state_value": "", "query_num": 100,
                "button_list": button_list or []}

    monkeypatch.setattr(inquiry, "fetch_one", fake_fetch_one)
    _patch_make_client(monkeypatch)
    res = inquiry.batch_inquiry_ex(
        [{"variety": "A", "button_list": ["省内发货", {"name": "1盒起购"}]}],
        workers=1)
    assert res["rows"][0]["active_buttons"] == "省内发货、1盒起购"
    # 无勾选时为空串，不报错
    res2 = inquiry.batch_inquiry_ex([{"variety": "B"}], workers=1)
    assert res2["rows"][0]["active_buttons"] == ""


def test_active_buttons_is_last_column():
    from ysb.inquiry import ALL_COLUMNS
    assert ALL_COLUMNS[-1] == "active_buttons"
    assert inquiry.APPEND_COLUMNS_CN["active_buttons"] == "本批筛选条件"


def test_batch_detail_40020_sets_needs_login(monkeypatch):
    """D-12：详情阶段的登录失效必须上报，不能静默。"""
    def fake_fetch_one(client, variety, searchkey, pages=1, pagesize=60,
                       sort="默认", buttons=None, button_list=None):
        return {"variety": variety, "searchkey": searchkey,
                "rows": [{"raw": dict(ROW), "page": 1, "rank": 1}],
                "total_page": 1, "state_value": "", "button_list": []}

    class _DetailClient(_BatchClient):
        def detail(self, wid):
            return {"ok": False, "code": "40020", "message": "需登录", "data": {}}

    monkeypatch.setattr(inquiry, "fetch_one", fake_fetch_one)
    monkeypatch.setattr(inquiry, "make_client", lambda path=None: _DetailClient())
    res = inquiry.batch_inquiry_ex([{"variety": "A"}], workers=1, with_detail=True)
    assert res["stats"]["needs_login"] is True
    assert any(e["kind"] == "auth" for e in res["errors"])


def test_batch_detail_error_is_locatable(monkeypatch):
    """P10-A：详情错误必须带 line/variety/searchkey，否则 Agent 不知道该重跑哪个词。"""
    def fake_fetch_one(client, variety, searchkey, pages=1, pagesize=60,
                       sort="默认", buttons=None, button_list=None):
        return {"variety": variety, "searchkey": searchkey,
                "rows": [{"raw": dict(ROW, wholesaleid="W-JIA"), "page": 1, "rank": 1}],
                "total_page": 1, "state_value": "", "button_list": []}

    class _CaptchaDetail(_BatchClient):
        def detail(self, wid):
            return {"ok": False, "code": "40060", "message": "需要前端行为验证", "data": {}}

    monkeypatch.setattr(inquiry, "fetch_one", fake_fetch_one)
    monkeypatch.setattr(inquiry, "make_client", lambda path=None: _CaptchaDetail())
    res = inquiry.batch_inquiry_ex(
        [{"variety": "三金片", "searchkey": "三金片"}], workers=1, with_detail=True)
    assert res["errors"], "详情风控必须留下错误条目"
    e = res["errors"][0]
    assert e["variety"] == "三金片", "错误条目要能定位品种"
    assert e["searchkey"] == "三金片"
    assert e["line"] == 1
    assert e["wholesaleid"] == "W-JIA"
    assert e["kind"] == "captcha"
    assert res["stats"]["partial"] is True


def test_batch_detail_error_searchkey_falls_back_to_variety(monkeypatch):
    """searchkey 缺省时应回退成品种名，不能留空。"""
    def fake_fetch_one(client, variety, searchkey, pages=1, pagesize=60,
                       sort="默认", buttons=None, button_list=None):
        return {"variety": variety, "searchkey": "",
                "rows": [{"raw": dict(ROW, wholesaleid="W-YI"), "page": 1, "rank": 1}],
                "total_page": 1, "state_value": "", "button_list": []}

    class _CaptchaDetail(_BatchClient):
        def detail(self, wid):
            return {"ok": False, "code": "40060", "message": "风控", "data": {}}

    monkeypatch.setattr(inquiry, "fetch_one", fake_fetch_one)
    monkeypatch.setattr(inquiry, "make_client", lambda path=None: _CaptchaDetail())
    res = inquiry.batch_inquiry_ex([{"variety": "布洛芬"}], workers=1, with_detail=True)
    assert res["errors"][0]["searchkey"] == "布洛芬"


def test_batch_detail_40020_error_is_locatable(monkeypatch):
    def fake_fetch_one(client, variety, searchkey, pages=1, pagesize=60,
                       sort="默认", buttons=None, button_list=None):
        return {"variety": variety, "searchkey": searchkey,
                "rows": [{"raw": dict(ROW, wholesaleid="W-BING"), "page": 1, "rank": 1}],
                "total_page": 1, "state_value": "", "button_list": []}

    class _AuthDetail(_BatchClient):
        def detail(self, wid):
            return {"ok": False, "code": "40020", "message": "需登录", "data": {}}

    monkeypatch.setattr(inquiry, "fetch_one", fake_fetch_one)
    monkeypatch.setattr(inquiry, "make_client", lambda path=None: _AuthDetail())
    res = inquiry.batch_inquiry_ex([{"variety": "感冒灵"}], workers=1, with_detail=True)
    e = [x for x in res["errors"] if x["kind"] == "auth"][0]
    assert e["variety"] == "感冒灵" and e["line"] == 1


def test_batch_detail_uses_independent_client_per_request(monkeypatch):
    """D-5：详情并发不得共享同一个 client/Session。"""
    created = []

    def fake_fetch_one(client, variety, searchkey, pages=1, pagesize=60,
                       sort="默认", buttons=None, button_list=None):
        return {"variety": variety, "searchkey": searchkey,
                "rows": [{"raw": dict(ROW, wholesaleid=f"W{i}"), "page": 1, "rank": i + 1}
                         for i in range(6)],
                "total_page": 1, "state_value": "", "button_list": []}

    class _DetailClient(_BatchClient):
        def detail(self, wid):
            return {"ok": True, "code": "40001", "data": {"price": "1.00"}}

    def fake_make_client(path=None):
        c = _DetailClient()
        created.append(c)
        return c

    monkeypatch.setattr(inquiry, "fetch_one", fake_fetch_one)
    monkeypatch.setattr(inquiry, "make_client", fake_make_client)
    inquiry.batch_inquiry_ex([{"variety": "A"}], workers=3, with_detail=True)
    # 1 个查询 client + 1 个规整 client + 6 个详情 client
    assert len(created) >= 8, f"详情请求应各用独立 client，实际创建 {len(created)} 个"
