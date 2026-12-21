# -*- coding: utf-8 -*-
"""导出测试：列顺序、中文表头、结构化值、输出路径语义。"""
from __future__ import annotations

import json
from pathlib import Path

import pytest

from ysb import config
from ysb.export import (detail_cn_map, export_xlsx, field_cn_map,
                        frontend_overrides, header, manual_columns, derived_columns)
from ysb.inquiry import ALL_COLUMNS, APPEND_COLUMNS_CN, CORE_COLUMNS_CN

openpyxl = pytest.importorskip("openpyxl")

TOKEN = "CP2/0cQEIAEqBTEzLjUyMgX/////BzoFMTMuNTI6BTEzLjUyQh"


def _row(**over):
    base = {
        "spider_batch": 1, "variety": "品种", "searchkey": "搜索词",
        "rank_in_page": 1, "page": 1, "wholesaleid": "W1",
        "drugname": "样本药", "manufacturer": "某厂", "provider": "某商家",
        "specification": "10g*9袋", "brand": "某牌",
        "price_display": "13.52", "price_origin": "13.52",
        "price_discount": "", "price_step": "13.52",
        "valid_date": "2027-01", "promotion_type": "拼团", "tag_text": "包邮",
        "detail_code": "40001", "detail_approval": "Z42021920",
        "detail_expireDate": "2028-01", "detail_prodDate": "2026-01",
        "detail_medicare_code": "X1甲", "detail_medicare_type": "医保甲",
        "detail_midPack": 10, "detail_wholePack": 100,
        "structure": "B密文", "detail_price": "21.50",
        "detail_old_price": "25.00", "detail_promotionalPrice": "19.90",
        "detail_disPriceInfo": {"disPrice": "14.85"},
        "captured_at": "2026-12-18 10:00:00",
        "_raw": {"wholesaleid": "W1", "drugname": "样本药",
                 "priceToken": TOKEN, "joinCarMap": {"validDate": "2027-02"}},
    }
    base.update(over)
    return base


def test_header_prefers_chinese():
    assert header("drugname", {"drugname": "商品名"}) == "商品名"


def test_header_falls_back_to_english():
    assert header("unknown_field", {}) == "unknown_field"


def test_field_cn_map_strips_prefix():
    fcn = field_cn_map()
    assert fcn.get("drugname")
    assert not any(k.startswith("wholesales[].") for k in fcn)


def test_extra_dictionary_covers_structure_a_price_keys():
    """D-8：9 个结构 A 明文价键必须有中文表头。"""
    fcn = field_cn_map()
    missing = [k for k in config.PLAIN_PRICE_FIELDS if not fcn.get(k)]
    assert not missing, f"缺中文表头: {missing}"


def test_export_writes_four_sheets_without_detail(tmp_path):
    """无详情但有搜索行：核心/全字段/详情全字段/派生业务字段 四张，详情说明书不出现。"""
    out = export_xlsx([_row(), _row(wholesaleid="W2", variety="品种2")],
                      tmp_path / "a.xlsx")
    assert openpyxl.load_workbook(out).sheetnames == [
        "询价核心表", "全字段保真", "详情全字段", "派生业务字段"]


def test_core_sheet_header_matches_columns(tmp_path):
    out = export_xlsx([_row()], tmp_path / "a.xlsx")
    ws = openpyxl.load_workbook(out)["询价核心表"]
    cn = {**CORE_COLUMNS_CN, **APPEND_COLUMNS_CN}
    assert [c.value for c in ws[1]] == [cn[k] for k in ALL_COLUMNS]
    assert ws.max_column == 36


def test_core_sheet_row_values(tmp_path):
    out = export_xlsx([_row()], tmp_path / "a.xlsx")
    ws = openpyxl.load_workbook(out)["询价核心表"]
    values = [c.value for c in ws[2]]
    row = dict(zip(ALL_COLUMNS, values))
    assert row["wholesaleid"] == "W1"
    assert row["price_display"] == "13.52"
    assert row["detail_price"] == "21.50"


def test_dict_value_serialized_as_json(tmp_path):
    out = export_xlsx([_row()], tmp_path / "a.xlsx")
    ws = openpyxl.load_workbook(out)["询价核心表"]
    row = dict(zip(ALL_COLUMNS, [c.value for c in ws[2]]))
    assert json.loads(row["detail_disPriceInfo"]) == {"disPrice": "14.85"}


def test_spider_batch_defaults_to_row_index(tmp_path):
    r = _row()
    r.pop("spider_batch")
    out = export_xlsx([r, r], tmp_path / "a.xlsx")
    ws = openpyxl.load_workbook(out)["询价核心表"]
    assert ws.cell(2, 1).value == 1
    assert ws.cell(3, 1).value == 2


def test_full_sheet_uses_union_of_raw_keys(tmp_path):
    r1 = _row()
    r2 = _row(wholesaleid="W2")
    r2["_raw"] = dict(r1["_raw"], extraField="X")
    out = export_xlsx([r1, r2], tmp_path / "a.xlsx")
    ws = openpyxl.load_workbook(out)["全字段保真"]
    headers = [c.value for c in ws[1]]
    assert headers[0] == "品种" and headers[1] == "批发商品ID"
    assert len(headers) == 2 + len(r2["_raw"])
    # 第一个出现的行没有 extraField，留空
    assert ws.cell(2, len(headers)).value in (None, "")


def test_full_sheet_nested_value_serialized(tmp_path):
    out = export_xlsx([_row()], tmp_path / "a.xlsx")
    ws = openpyxl.load_workbook(out)["全字段保真"]
    headers = [c.value for c in ws[1]]
    # 全字段表头是中文（查不到才退回英文），用字段字典反查
    cn_name = field_cn_map().get("joinCarMap", "joinCarMap")
    idx = headers.index(cn_name)
    assert json.loads(ws.cell(2, idx + 1).value) == {"validDate": "2027-02"}


def test_out_path_directory_generates_timestamp_name(tmp_path):
    out = export_xlsx([_row()], tmp_path)
    p = Path(out)
    assert p.parent == tmp_path
    assert p.name.startswith("ysb_inquiry_") and p.suffix == ".xlsx"


def test_out_path_trailing_slash_is_directory(tmp_path):
    out = export_xlsx([_row()], str(tmp_path) + "/")
    assert Path(out).parent == tmp_path


def test_out_path_creates_parent_dirs(tmp_path):
    target = tmp_path / "deep" / "nested" / "a.xlsx"
    out = export_xlsx([_row()], target)
    assert Path(out).exists()


def test_out_path_bare_name_gets_xlsx_suffix(tmp_path):
    """D5：传入无扩展名的文件名，应自动补 .xlsx 且能被 openpyxl 读取。"""
    bare = tmp_path / "report"          # 无后缀、非目录、不以斜杠结尾
    out = export_xlsx([_row()], bare)
    assert out.endswith(".xlsx") and Path(out).exists()
    wb = openpyxl.load_workbook(out)
    assert wb.sheetnames[0] == "询价核心表"


def test_export_empty_rows(tmp_path):
    out = export_xlsx([], tmp_path / "a.xlsx")
    wb = openpyxl.load_workbook(out)
    assert wb["询价核心表"].max_row == 1     # 只有表头
    assert wb["全字段保真"].max_row == 1
    assert wb["详情全字段"].max_row == 1


# ── P0-A：详情全字段表 ────────────────────────────────────────────────
DETAIL = {
    "price": "21.50", "old_price": "25.00", "promotionalPrice": "19.90",
    "disPriceInfo": {"disPrice": "14.85"}, "expireDate": "2028-01",
    "prodDate": "2026-01", "midPack": 10, "wholePack": 100,
    "druginfo": {"approval": "Z42021920", "medicareCode": "X123甲", "medicare": 1},
    # 以下都是核心表 12 列没取、过去会被静默丢弃的字段
    "chainPrice": "20.80", "priceWithoutTax": "19.03", "have_invoice": True,
    "recommendedRetailPrice": "32.00", "wholesaleCashBack": "1.20",
    "minamount": 2, "unit": "盒", "imageurl": "https://img/x.jpg",
    "saleinfo": {"num": 88, "count": 3}, "tcmProdPlace": "广西桂林",
}


def _detail_row(**over):
    r = _row(**over)
    r["_detail_raw"] = dict(DETAIL)
    return r


def test_detail_sheet_keeps_fields_dropped_by_core(tmp_path):
    """核心表只落 12 个详情字段，其余必须能在详情表里找到。"""
    out = export_xlsx([_detail_row()], tmp_path / "a.xlsx")
    ws = openpyxl.load_workbook(out)["详情全字段"]
    headers = [str(c.value) for c in ws[1]]
    for k, cn in (("chainPrice", None), ("priceWithoutTax", None),
                  ("have_invoice", None), ("recommendedRetailPrice", None),
                  ("wholesaleCashBack", None), ("tcmProdPlace", None)):
        name = detail_cn_map().get(k) or k
        assert name in headers, f"详情字段 {k} 仍未保留"


def test_detail_sheet_identity_columns(tmp_path):
    out = export_xlsx([_detail_row(wholesaleid="W9", variety="某品种")],
                      tmp_path / "a.xlsx")
    ws = openpyxl.load_workbook(out)["详情全字段"]
    headers = [c.value for c in ws[1]]
    assert headers[0] == "品种" and headers[1] == "批发商品ID"
    assert ws.cell(2, 1).value == "某品种"
    assert ws.cell(2, 2).value == "W9"


def test_detail_sheet_nested_value_as_json(tmp_path):
    out = export_xlsx([_detail_row()], tmp_path / "a.xlsx")
    wb = openpyxl.load_workbook(out)
    ws = wb["详情全字段"]
    headers = [str(c.value) for c in ws[1]]
    idx = headers.index(detail_cn_map().get("saleinfo") or "saleinfo")
    assert json.loads(ws.cell(2, idx + 1).value) == {"num": 88, "count": 3}


def test_detail_sheet_headers_unique(tmp_path):
    out = export_xlsx([_detail_row()], tmp_path / "a.xlsx")
    ws = openpyxl.load_workbook(out)["详情全字段"]
    headers = [c.value for c in ws[1]]
    assert len(headers) == len(set(headers)), "详情表表头不得重名"


def test_detail_sheet_only_includes_rows_with_detail(tmp_path):
    """详情失败（40004/40060）的行不该混进详情表。"""
    out = export_xlsx([_detail_row(wholesaleid="W1"), _row(wholesaleid="W2")],
                      tmp_path / "a.xlsx")
    ws = openpyxl.load_workbook(out)["详情全字段"]
    assert ws.max_row == 2          # 表头 + 1 行


def test_no_detail_export_still_has_empty_detail_sheet(tmp_path):
    """--no-detail 时详情表存在但只有表头，不能报错。"""
    out = export_xlsx([_row()], tmp_path / "a.xlsx")
    wb = openpyxl.load_workbook(out)
    assert wb["详情全字段"].max_row == 1


def test_detail_cn_map_top_level_only():
    m = detail_cn_map()
    assert m, "详情中文表头映射不应为空"
    assert "price" in m or "chainPrice" in m
    assert not any("[]" in k or "." in k for k in m), "只应收录顶层字段"


# ── P1：前端实证层 ────────────────────────────────────────────────────
def _frontend_asset() -> dict:
    import json
    from pathlib import Path
    from ysb import config
    p = Path(config.__file__).resolve().parents[2] / "assets" / "field_dictionary_frontend.json"
    return json.loads(p.read_text(encoding="utf-8"))


def test_frontend_asset_every_entry_has_evidence_and_grade():
    raw = _frontend_asset()
    for k, v in raw.items():
        if k == "_meta":
            continue
        assert v.get("cn"), f"{k} 缺 cn"
        assert v.get("evidence"), f"{k} 缺 evidence（无出处的名字不得进本层）"
        assert v.get("grade") in ("A", "B", "V", "N", "X"), f"{k} 等级非法"


def test_n_grade_must_declare_inference_basis():
    """N 级（构词命名）必须写明推断依据，且不得伪装成界面原文。"""
    raw = _frontend_asset()
    for k, v in raw.items():
        if k == "_meta" or v.get("grade") != "N":
            continue
        assert v.get("basis"), f"{k} 是 N 级却没写推断依据"
        assert "界面原文" not in v.get("basis", "") or "非界面原文" in v.get("evidence", "")


def test_disputed_entries_are_not_adopted_as_headers():
    """X 级（被取值否证/语义未定）不得覆盖表头，必须退回主字典现名。"""
    raw = _frontend_asset()
    x_keys = [k for k, v in raw.items()
              if k != "_meta" and v.get("grade") == "X"]
    assert x_keys, "审计发现的争议项应保留在案"
    ov = frontend_overrides()
    for k in x_keys:
        assert k not in ov, f"争议项 {k} 不应被采纳为表头"


def test_audit_found_no_fake_value_samples():
    """V 级的 value_sample 必须是真实观测值，不能是 (bool)/(URL)/(文本) 这类占位描述。"""
    raw = _frontend_asset()
    for k, v in raw.items():
        if k == "_meta" or v.get("grade") != "V":
            continue
        s = str(v.get("value_sample", ""))
        assert not (s.startswith("(") and s.endswith(")")), \
            f"{k} 的样本值是占位描述 {s!r}，应降级为 N"


def test_frontend_overrides_present():
    ov = frontend_overrides()
    assert len(ov) >= 10, f"前端实证条目过少：{len(ov)}"
    assert ov.get("tagList") == "商品标签"
    assert ov.get("excellentTags") == "优质服务标签"


def test_value_evidence_entries_carry_sample():
    """V 级（取值实证）必须附样本值，否则与凭空猜测无法区分。"""
    raw = _frontend_asset()
    v_items = {k: v for k, v in raw.items()
               if k != "_meta" and v.get("grade") == "V"}
    assert v_items, "应有取值实证条目"
    for k, v in v_items.items():
        assert v.get("value_sample"), f"{k} 是 V 级但没有样本值佐证"


def test_dual_name_entries_use_slash_separator():
    """用户指定名与实证名不同时，按规则用 / 并列。"""
    ov = frontend_overrides()
    dual = {k: v for k, v in ov.items() if "/" in v}
    assert dual, "应存在双名条目"
    for k, v in dual.items():
        left, right = v.split("/", 1)
        assert left and right, f"{k} 双名格式不合法: {v}"


def test_value_evidence_fixes_mislabelled_fields():
    """原表头与取值矛盾的，必须已修正。"""
    fcn = field_cn_map()
    assert "密文" in fcn["priceToken"] or "令牌" in fcn["priceToken"], \
        f"priceToken 值是 protobuf 密文，表头不该只写「价格」：{fcn['priceToken']}"
    assert "密文" in fcn["disPrice"], f"disPrice 是密文：{fcn['disPrice']}"
    assert fcn["wholesaleLabel"] != "批发", "wholesaleLabel 实为标签对象"
    assert fcn["fastDeliveryDesc"] == "发货时效", "应覆盖直译「描述」"
    assert fcn["max_amount"] == "限购", \
        "max_amount 已由 DOM 值反查定论为限购（卡片『限购』数字 100% 落在该字段）"
    assert fcn["valid_date"] == "有效期", \
        "卡片实测文案是『有效期』，主字典『有效日期』为偏差方，此处协调统一"
    assert fcn["wsTags"] != "标签", "wsTags 应区别于泛称「标签」"


def test_frontend_overrides_never_redefine_core_columns():
    """实证层不得给核心列换叫法；只允许把字典名协调成与核心表头一致。"""
    from ysb.inquiry import CORE_COLUMNS
    clash = [k for k in set(frontend_overrides()) & set(CORE_COLUMNS)
             if frontend_overrides()[k] != CORE_COLUMNS_CN[k]]
    assert not clash, f"实证层给核心列改了叫法: {sorted(clash)}"
    # 协调型覆盖必须确实等于核心表头
    for k in set(frontend_overrides()) & set(CORE_COLUMNS):
        assert frontend_overrides()[k] == CORE_COLUMNS_CN[k]


def test_frontend_overrides_no_duplicate_concept_names():
    """实证层给的新名不应与核心/追加表头重名（避免同概念两个叫法）。"""
    from ysb.inquiry import CORE_COLUMNS_CN, APPEND_COLUMNS_CN
    frozen = set(CORE_COLUMNS_CN.values()) | set(APPEND_COLUMNS_CN.values())
    ov = frontend_overrides()
    clash = {k: v for k, v in ov.items()
             if v in frozen and CORE_COLUMNS_CN.get(k) != v}
    assert not clash, f"与其他冻结表头重名: {clash}"


def test_frontend_layer_overrides_literal_translation():
    """优先级：主字典直译 < extra < 前端实证。"""
    fcn = field_cn_map()
    assert fcn["tagList"] == "商品标签", "前端实证应覆盖直译「标签」"
    assert fcn["excellentTags"] == "优质服务标签"
    assert fcn["wholesaleLabel"] != "批发", "wholesaleLabel 实为标签对象"


def test_frontend_layer_fills_previously_english_headers():
    """原先 cn 为空、表头退回英文的字段，现在应有中文。"""
    dcn = detail_cn_map()
    for k in ("midPack", "wholePack", "unitedAssess", "providername"):
        assert dcn.get(k), f"{k} 仍未拿到中文表头"


def test_taglist_and_excellenttags_no_longer_collide(tmp_path):
    """这两个字段原先都叫「标签」，是 Sheet2 重名表头的来源之一。"""
    raw = {"tagList": [{"word": "x"}], "excellentTags": [{"name": "y"}]}
    row = {"variety": "v", "wholesaleid": "W1", "_raw": raw}
    out = export_xlsx([row], tmp_path / "a.xlsx")
    ws = openpyxl.load_workbook(out).worksheets[1]
    headers = [str(c.value) for c in ws[1]]
    assert "商品标签" in headers and "优质服务标签" in headers
    assert headers.count("标签") <= 1, "重名应已被实证层消解"


# ── P9-D：Sheet2 表头必须唯一 ───────────────────────────────────────────
def _cn_groups() -> dict[str, list[str]]:
    """字段字典里按中文名分组：{中文名: [英文字段名, ...]}。"""
    by_cn: dict[str, list[str]] = {}
    for k, v in field_cn_map().items():
        by_cn.setdefault(v, []).append(k)
    return by_cn


def _duplicate_cn_keys() -> list[str]:
    """共用同一个中文名的字段（抽样观测 组）。"""
    return [k for ks in _cn_groups().values() if len(ks) > 1 for k in ks]


def test_dictionary_really_has_duplicate_cn_names():
    """前提断言：字典确实存在重名，否则本组用例失去意义。"""
    assert _duplicate_cn_keys(), "字段字典里应存在共用中文名的字段"


def _dup_row():
    return {"variety": "v", "wholesaleid": "W1",
            "_raw": {k: f"v-{k}" for k in _duplicate_cn_keys()}}


def test_full_sheet_headers_are_unique(tmp_path):
    out = export_xlsx([_dup_row()], tmp_path / "a.xlsx")
    ws = openpyxl.load_workbook(out).worksheets[1]
    headers = [str(c.value) for c in ws[1]]
    assert len(headers) == len(set(headers)), "按表头名建字典会静默丢列"


def test_first_occurrence_keeps_plain_cn_name(tmp_path):
    """首个出现的保留纯中文名 —— 保证 v1 ⊆ v2 的键集合比较仍然成立。"""
    out = export_xlsx([_dup_row()], tmp_path / "a.xlsx")
    ws = openpyxl.load_workbook(out).worksheets[1]
    headers = [str(c.value) for c in ws[1]]
    for cn in _cn_groups():
        if len(_cn_groups()[cn]) > 1:
            assert cn in headers, f"重名组 {cn} 的纯中文名不应消失"


def test_later_duplicates_carry_english_key(tmp_path):
    out = export_xlsx([_dup_row()], tmp_path / "a.xlsx")
    ws = openpyxl.load_workbook(out).worksheets[1]
    headers = [str(c.value) for c in ws[1]]
    keys = set(_duplicate_cn_keys())
    suffixed = [h for h in headers if h.endswith(")")]
    assert suffixed, "撞名的后续表头应带英文字段名"
    for h in suffixed:
        assert h[h.rindex("(") + 1:-1] in keys, f"后缀不是真实字段名: {h}"


def test_fixed_columns_keep_plain_names(tmp_path):
    out = export_xlsx([_row()], tmp_path / "a.xlsx")
    ws = openpyxl.load_workbook(out).worksheets[1]
    headers = [str(c.value) for c in ws[1]]
    assert headers[0] == "品种" and headers[1] == "批发商品ID"


# ── Sheet4：详情说明书（druginfo 摊平） ────────────────────────────────
MANUAL_DETAIL = {
    "price": "22.29",
    "recommendedRetailPrice": "25.00",
    "disPriceInfo": {"priceTitle": "商品采购价"},
    "druginfo": {
        "drugname": "三金片", "commonName": "三金片", "manufacturer": "桂林三金药业",
        "specification": "0.32g*54片", "approval": "国药准字Z45021645",
        "medicareCode": "ZA16FAS0058", "component": "金樱根、菝葜",
        "indication": "清热解毒", "routeid": "口服", "adverse_reactions": "偶见皮疹",
        "contraind": "尚不明确", "guidemess": "忌辛辣", "otcContent": "OTC",
    },
}


def _manual_row(**over):
    r = _row(**over)
    r["_detail_raw"] = dict(MANUAL_DETAIL)
    return r


def test_manual_sheet_absent_without_detail(tmp_path):
    """没有详情数据时不应出现说明书表；但派生业务字段表只靠搜索行，仍在。"""
    out = export_xlsx([_row()], tmp_path / "a.xlsx")
    assert openpyxl.load_workbook(out).sheetnames == [
        "询价核心表", "全字段保真", "详情全字段", "派生业务字段"]


def test_manual_sheet_present_with_detail(tmp_path):
    out = export_xlsx([_manual_row()], tmp_path / "a.xlsx")
    assert "详情说明书" in openpyxl.load_workbook(out).sheetnames


def test_manual_sheet_headers_are_graded_chinese(tmp_path):
    """说明书表头 = 品种/批发商品ID + 清单里的中文名（去重后）。"""
    out = export_xlsx([_manual_row()], tmp_path / "a.xlsx")
    ws = openpyxl.load_workbook(out)["详情说明书"]
    headers = [str(c.value) for c in ws[1]]
    assert headers[0] == "品种" and headers[1] == "批发商品ID"
    want = {c["cn"] for c in manual_columns()}
    assert want.issubset(set(h.split(" (")[0] for h in headers[2:]))


def test_manual_sheet_extracts_druginfo_values(tmp_path):
    out = export_xlsx([_manual_row(wholesaleid="W7", variety="三金片")], tmp_path / "a.xlsx")
    ws = openpyxl.load_workbook(out)["详情说明书"]
    headers = [str(c.value) for c in ws[1]]
    row = dict(zip(headers, [c.value for c in ws[2]]))
    assert row["批准文号"] == "国药准字Z45021645"
    assert row["生产厂家"] == "桂林三金药业"
    assert row["商品名称/通用名"] == "三金片"
    assert row["商品采购价口径"] == "商品采购价"


def test_manual_sheet_no_generic_name_column(tmp_path):
    """C1/C4：commonName 与 drugname 恒等、无独立服务端 title，
    不单设『通用名』列——按用户双名规则并入『商品名称/通用名』一列。"""
    cols = manual_columns()
    cns = {c["cn"] for c in cols}
    assert "通用名" not in cns
    assert "商品名称/通用名" in cns
    assert not any(c["path"] == "druginfo.commonName" for c in cols)


def test_manual_sheet_skips_rows_with_no_hit(tmp_path):
    """druginfo 全空的详情行不进说明书表，避免制造噪声空行。"""
    empty = _row(wholesaleid="W8")
    empty["_detail_raw"] = {"price": "1.0", "druginfo": {}}
    out = export_xlsx([_manual_row(wholesaleid="W7"), empty], tmp_path / "a.xlsx")
    ws = openpyxl.load_workbook(out)["详情说明书"]
    assert ws.max_row == 2          # 表头 + 仅 W7 一行


def test_manual_columns_well_formed_and_unique():
    """清单本身：每列有中文名、路径、等级与出处；中文名列不重复。"""
    cols = manual_columns()
    assert len(cols) >= 8
    for c in cols:
        assert c.get("evidence"), f"列缺出处: {c['cn']}"
        assert c.get("grade") in ("A", "B", "V", "N", "P"), f"列等级非法: {c}"
    cns = [c["cn"] for c in cols]
    assert len(cns) == len(set(cns)), "说明书列中文名重复"
    # 路径不得指向核心列同名歧义：说明书是详情侧，禁止直接复用被冻结的核心英文列名当路径叶子
    assert all("." in c["path"] or c["path"] not in ALL_COLUMNS for c in cols)


# ── Sheet5：派生业务字段（业务规范全都补，取自搜索行） ───────────────────
DERIVED_RAW = {
    "wholesaleid": "W1", "minamount": 1, "max_amount": 20,
    "joinCarMap": {"stockAvailable": 16090, "stockStatus": "有货"},
    "orderAmountPlus": "4614", "purchased": True,
    "freeshippingDesc": {"texts": [{"text": "199免邮"}]},
    "couponDisInfoItemListNew": [
        {"couponTypeName": "商家优惠券", "couponNote": "满2盒则98折", "minusPrice": "0.74"}],
    "tagList": [{"word": "国家医保"}, {"word": "开票快"}],
    "excellentTags": [{"name": "发货快"}, {"name": "顺丰"}],
    "wsTags": [{"word": "京东快递"}],
}


def _derived_row(**over):
    r = _row(**over)
    r["_raw"] = dict(DERIVED_RAW)
    return r


def test_derived_sheet_present_without_detail(tmp_path):
    """派生表只依赖搜索行，无详情也必须出现。"""
    out = export_xlsx([_derived_row()], tmp_path / "a.xlsx")
    assert "派生业务字段" in openpyxl.load_workbook(out).sheetnames


def test_derived_sheet_value_columns(tmp_path):
    out = export_xlsx([_derived_row()], tmp_path / "a.xlsx")
    ws = openpyxl.load_workbook(out)["派生业务字段"]
    hdr = [c.value for c in ws[1]]
    row = dict(zip(hdr, [c.value for c in ws[2]]))
    assert row["库存"] == 16090
    assert row["库存状态"] == "有货"
    assert row["限购数量"] == 20
    assert row["券面额(元)"] == "0.74"
    assert row["券类型"] == "商家优惠券"


def test_derived_sheet_tag_flags(tmp_path):
    out = export_xlsx([_derived_row()], tmp_path / "a.xlsx")
    ws = openpyxl.load_workbook(out)["派生业务字段"]
    hdr = [c.value for c in ws[1]]
    row = dict(zip(hdr, [c.value for c in ws[2]]))
    for k in ("国家医保", "开票快", "发货快", "顺丰", "京东", "买过的店", "1盒起购", "拼团包邮"):
        assert row[k] == "是", f"{k} 应命中"


def test_derived_sheet_negative(tmp_path):
    """不含标签/起购的行，对应布尔列应为空，值列为 None。"""
    r = _row(wholesaleid="W2")
    r["_raw"] = {"wholesaleid": "W2", "minamount": 5, "tagList": []}
    out = export_xlsx([r], tmp_path / "a.xlsx")
    ws = openpyxl.load_workbook(out)["派生业务字段"]
    hdr = [c.value for c in ws[1]]
    row = dict(zip(hdr, [c.value for c in ws[2]]))
    assert row["国家医保"] != "是"
    assert row["1盒起购"] != "是"        # minamount=5
    assert row["买过的店"] != "是"


def test_derived_columns_well_formed():
    cols = derived_columns()
    assert len(cols) >= 10
    cns = [c["cn"] for c in cols]
    assert len(cns) == len(set(cns)), "派生列中文名重复"
    for c in cols:
        assert c["type"] in ("value", "list_any", "truthy", "eq", "present", "boolyn", "list_item"), f"类型非法: {c}"
        assert c.get("evidence")
        assert c.get("grade") in ("A", "B", "V", "N"), f"派生列不得用 P/X: {c['cn']}"
        assert c.get("source") in ("search", "detail", "row")


def test_derived_detail_columns(tmp_path):
    """详情来源列：有 _detail_raw 才判定，无详情时留空，不把『无数据』标成『否』。"""
    # 行1：抓到详情，旗舰店=true
    r1 = _row(wholesaleid="W1")
    r1["_raw"] = {"wholesaleid": "W1"}
    r1["_detail_raw"] = {"isFlagShipStore": True, "asktype": "央拓>泌尿>石淋通",
                         "wholesaletime": "2026年12月2日 2027年1月19日",
                         "alreadyInware": "9647", "saleinfo": {"count": "0件"}}
    # 行2：没抓详情
    r2 = _row(wholesaleid="W2")
    r2["_raw"] = {"wholesaleid": "W2"}
    out = export_xlsx([r1, r2], tmp_path / "a.xlsx")
    ws = openpyxl.load_workbook(out)["派生业务字段"]
    hdr = [c.value for c in ws[1]]
    a = dict(zip(hdr, [c.value for c in ws[2]]))
    b = dict(zip(hdr, [c.value for c in ws[3]]))
    assert a["是否旗舰店"] == "是"
    assert a["商品分类路径"] == "央拓>泌尿>石淋通"
    assert a["店铺上架种数"] == "9647"
    assert b["是否旗舰店"] in (None, "")       # 无详情不得显示为『否』
    assert b["商品分类路径"] in (None, "")


def _tier_row(tiers, thresholds, wid="W3"):
    r = _row(wholesaleid=wid)
    r["_raw"] = {"wholesaleid": wid}
    r["step_tiers"] = list(tiers)
    r["step_thresholds"] = list(thresholds)
    return r


def test_derived_step_ladder_columns(tmp_path):
    """阶梯价逐档列：多档不再塌缩，门槛单独成列。"""
    r = _tier_row(["22.29", "22.38"], [2])
    out = export_xlsx([r], tmp_path / "a.xlsx")
    ws = openpyxl.load_workbook(out)["派生业务字段"]
    hdr = [c.value for c in ws[1]]
    row = dict(zip(hdr, [c.value for c in ws[2]]))
    assert row["阶梯价1档"] == "22.29"
    assert row["阶梯价2档"] == "22.38"
    assert row["阶梯门槛(件)"] == "2"
    # 高档位无值应为空，不是 None 串
    assert row["阶梯价3档"] in (None, "")


def test_derived_single_tier_no_fake_threshold(tmp_path):
    """单一价（无真实门槛）：门槛列为空，不被 INT_MAX 哨兵污染。"""
    r = _tier_row(["10.5", "10.5"], [])  # step_tiers 去重后只剩一个、门槛无真实值
    out = export_xlsx([r], tmp_path / "a.xlsx")
    ws = openpyxl.load_workbook(out)["派生业务字段"]
    hdr = [c.value for c in ws[1]]
    row = dict(zip(hdr, [c.value for c in ws[2]]))
    assert row["阶梯价1档"] == "10.5"
    assert row["阶梯门槛(件)"] in (None, "")


