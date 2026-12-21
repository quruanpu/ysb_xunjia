# -*- coding: utf-8 -*-
"""导出 xlsx：核心表 + 搜索行全字段保真表 + 详情全字段表 + 详情说明书表 + 派生业务字段表。

核心表列定义来自 inquiry.ALL_COLUMNS（26 基线列 + 追加列）。
「全字段保真」只覆盖**搜索响应行**的原始键；详情响应是独立接口的独立数据，
单独落在「详情全字段」表，两者不要混为一谈。
「详情说明书」把 druginfo 嵌套块内服务端带中文标签的文本字段摊平成带名列
（清单见 assets/detail_manual_fields.json）。
「派生业务字段」把搜索行里券/库存/限购/标签命中等业务字段提成标量或『是/空』列
（清单见 assets/derived_fields.json），只依赖搜索行，详情被风控时照常产出。
全字段表的中文表头来自 assets 下的两个字段字典：
  field_dictionary.json        服务端字段字典（593 条）
  field_dictionary_extra.json  结构 A 明文价键的中文名（主字典未登记的部分）
查不到中文时退回英文字段名 —— 字典中有 35 条 cn 为空，这是不可避免的。
"""
from __future__ import annotations

import json
import time
from pathlib import Path

from .inquiry import ALL_COLUMNS, CORE_COLUMNS_CN, APPEND_COLUMNS_CN

__all__ = ["export_xlsx", "field_cn_map", "detail_cn_map", "frontend_overrides",
           "manual_columns", "derived_columns", "header"]
SKILL_ROOT = Path(__file__).resolve().parents[2]
ASSETS = SKILL_ROOT / "assets"

_ALL_CN = {**CORE_COLUMNS_CN, **APPEND_COLUMNS_CN}


def _load_json(name: str) -> dict:
    p = ASSETS / name
    try:
        return json.loads(p.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return {}


def frontend_overrides() -> dict:
    """有实证支撑的中文表头：{字段名: 中文}。

    只采纳 A（服务端 title / bundle）/ B（UI DOM 实测）/ V（真实取值观测）/ N（构词命名，
    仅用于消除同层撞名）四级。**X（争议项，已被取值否证或语义未定）一律排除**，
    让其沿用主字典现名，不用一个可疑的名字去覆盖。
    """
    raw = _load_json("field_dictionary_frontend.json")
    out: dict[str, str] = {}
    for k, v in raw.items():
        if k == "_meta" or not isinstance(v, dict):
            continue
        if v.get("grade") == "X" or not v.get("cn"):
            continue
        out[k] = v["cn"]
    return out


def field_cn_map() -> dict:
    """全字段表的中文表头映射：{字段名: 中文}。

    主字典的键形如 wholesales[].xxx，这里剥掉前缀只留字段名。
    extra 字典直接是 {字段名: 中文}，用于补登主字典未登记的结构 A 价键。
    最后套上前端实证层——它的优先级最高，会覆盖直译出来的名字。
    """
    out: dict[str, str] = {}
    lw = _load_json("field_dictionary.json").get("list_wholesales", {})
    for path, meta in lw.items():
        if isinstance(meta, dict) and path.startswith("wholesales[].") and meta.get("cn"):
            out[path[len("wholesales[]."):]] = meta["cn"]
    for k, v in (_load_json("field_dictionary_extra.json") or {}).items():
        if isinstance(v, str) and v:
            out.setdefault(k, v)
    out.update(frontend_overrides())
    return out


def header(en: str, cn_map: dict) -> str:
    """表头优先中文，字典无译名时退回英文原字段名。"""
    return cn_map.get(en) or en


def detail_cn_map() -> dict:
    """详情页字段的中文表头映射：{detail 顶层字段名: 中文}。

    字典 detail 分组的键形如 detail.xxx / detail.xxx[].yyy，这里只取单个点号
    的顶层字段，嵌套内容作为 JSON 串留在父列里（与全字段表同一口径）。
    """
    out: dict[str, str] = {}
    dd = _load_json("field_dictionary.json").get("detail", {})
    for path, meta in dd.items():
        if not isinstance(meta, dict) or not meta.get("cn"):
            continue
        key = path[len("detail."):] if path.startswith("detail.") else path
        if "[]" in key or "." in key:        # 只要顶层字段
            continue
        out.setdefault(key, meta["cn"])
    out.update(frontend_overrides())
    return out


def _unique_headers(pairs: list[tuple[str, str]]) -> list[str]:
    """生成不重名的表头，pairs 为 [(英文字段名, 显示名), ...]。

    字段字典里有 7 组不同字段共用同一个中文名（标签 / 价格 / 商家ID / 时间 /
    步长 / 批发 / 数量·金额）。直接写重名表头，消费方按表头名建字典会静默丢列。

    首个出现的保留纯中文名，其余撞名的补上英文字段名区分 —— 这样表头唯一，
    同时纯中文名一个都不少（v1 ⊆ v2 的键集合比较仍然成立）。
    核心表不走这里（26 列基线必须逐字一致）。
    """
    seen: set[str] = set()
    out: list[str] = []
    for key, name in pairs:
        if name in seen:
            out.append(f"{name} ({key})")
        else:
            seen.add(name)
            out.append(name)
    return out


def _cell(v):
    """把 dict/list 转成 JSON 字符串，避免写入 xlsx 时丢失结构。"""
    return json.dumps(v, ensure_ascii=False) if isinstance(v, (dict, list)) else v


def manual_columns() -> list[dict]:
    """详情说明书表的列清单（来自 assets/detail_manual_fields.json）。"""
    spec = _load_json("detail_manual_fields.json")
    cols = spec.get("columns") if isinstance(spec, dict) else None
    return [c for c in (cols or []) if isinstance(c, dict) and c.get("cn") and c.get("path")]


def _resolve(data: dict, dotted: str):
    """按点路径取嵌套标量，支持列表下标；任一节点缺失返回 None。"""
    cur = data
    for part in dotted.split("."):
        if isinstance(cur, dict):
            cur = cur.get(part)
        elif isinstance(cur, list) and part.isdigit():
            i = int(part)
            cur = cur[i] if 0 <= i < len(cur) else None
        else:
            return None
    return cur


def derived_columns() -> list[dict]:
    """派生业务字段表（Sheet5）的列清单（来自 assets/derived_fields.json）。"""
    spec = _load_json("derived_fields.json")
    cols = spec.get("columns") if isinstance(spec, dict) else None
    return [c for c in (cols or []) if isinstance(c, dict) and c.get("cn") and c.get("type")]


_EMPTY = (None, "", [], {})


def _derive_value(row: dict, col: dict):
    """按列规则从一行算出单元格值（搜索行取 _raw，详情取 _detail_raw）。"""
    # 按列来源取底数据：search→_raw，detail→_detail_raw（缺详情则该列直接留空，不回退搜索行以免同名串味）
    if col.get("source") == "row":
        src = row
    elif col.get("source", "search") == "detail":
        src = row.get("_detail_raw")
        if not isinstance(src, dict):
            return ""
    else:
        src = row.get("_raw") if isinstance(row.get("_raw"), dict) else {}
    t = col.get("type")
    if t == "value":
        return _resolve(src, col["path"])
    if t == "list_item":
        lst = src.get(col["field"]) if isinstance(src, dict) else None
        lst = lst or []
        if col.get("join"):
            return col["join"].join(str(x) for x in lst)
        i = col.get("index", 0)
        return lst[i] if 0 <= i < len(lst) else ""
    if t == "present":
        v = _resolve(src, col["path"])
        return "是" if v not in _EMPTY else ""
    if t == "eq":
        v = _resolve(src, col["path"])
        try:
            hit = (v == col.get("equals")) or (str(v) == str(col.get("equals")))
        except Exception:
            hit = False
        return "是" if hit else ""
    if t == "truthy":
        v = _resolve(src, col["path"])
        tr = {str(x).lower() for x in col.get("truthy_values", ["true", "1"])}
        return "是" if str(v).lower() in tr else ""
    if t == "boolyn":
        # 字段存在时输出 是/否；不存在（如未抓详情）输出空串，避免把『无数据』误标成『否』
        if col["path"] not in src:
            return ""
        v = _resolve(src, col["path"])
        if isinstance(v, bool):
            return "是" if v else "否"
        tr = {str(x).lower() for x in col.get("truthy_values", ["true", "1"])}
        return "是" if str(v).lower() in tr else ("否" if v not in _EMPTY else "")
    if t == "list_any":
        paths = col.get("paths") or [col.get("path")]
        fields = col.get("fields") or ([col["field"]] if col.get("field") else [])
        keys = col.get("contains") or []
        for p in paths:
            lst = _resolve(src, p)
            if not isinstance(lst, list):
                continue
            for item in lst:
                if not isinstance(item, dict):
                    continue
                for f in fields:
                    val = item.get(f)
                    if isinstance(val, str) and any(k and k in val for k in keys):
                        return "是"
        return ""
    return None



def export_xlsx(rows: list[dict], out_path: str | Path) -> str:
    """导出五张工作表（核心表 / 搜索行全字段保真 / 详情全字段 / 详情说明书 / 派生业务字段），返回实际写出的文件路径。

    out_path 可以是完整文件名，也可以是目录（或以 / 结尾的路径）；
    给目录时自动生成带时间戳的 ysb_inquiry_<时间戳>.xlsx；给无扩展名的文件名时自动补 .xlsx。
    """
    from openpyxl import Workbook
    from openpyxl.styles import Font

    out_path = Path(out_path)
    if out_path.is_dir() or str(out_path).endswith(("/", "\\")):
        out_path.mkdir(parents=True, exist_ok=True)
        out_path = out_path / f"ysb_inquiry_{time.strftime('%Y%m%d_%H%M%S')}.xlsx"
    elif out_path.suffix == "":
        # 无扩展名时补 .xlsx，避免写出无后缀文件（D5）
        out_path = out_path.with_suffix(".xlsx")
    out_path.parent.mkdir(parents=True, exist_ok=True)

    wb = Workbook()

    # ── Sheet1 核心表 ──
    ws = wb.active
    ws.title = "询价核心表"
    ws.append([header(k, _ALL_CN) for k in ALL_COLUMNS])
    for c in ws[1]:
        c.font = Font(bold=True)
    for i, r in enumerate(rows, 1):
        ws.append([_cell(r.get("spider_batch") or i),
                   *[_cell(r.get(k, "")) for k in ALL_COLUMNS[1:]]])

    # ── Sheet2 全字段保真 ──
    ws2 = wb.create_sheet("全字段保真")
    all_keys: list[str] = []
    for r in rows:
        for k in r.get("_raw", {}):
            if k not in all_keys:
                all_keys.append(k)
    fcn = field_cn_map()
    ws2.append(_unique_headers(
        [("variety", header("variety", _ALL_CN)),
         ("wholesaleid", header("wholesaleid", _ALL_CN))]
        + [(k, header(k, fcn)) for k in all_keys]))
    for c in ws2[1]:
        c.font = Font(bold=True)
    for r in rows:
        raw = r.get("_raw", {})
        ws2.append([r.get("variety"), r.get("wholesaleid"),
                    *[_cell(raw.get(k)) for k in all_keys]])

    # ── Sheet3 详情全字段 ──
    # 详情接口返回 120+ 顶层字段，核心表只落 12 列，其余原本被静默丢弃。
    # 这里按「实际拿到过详情数据」的行，把完整 detail.data 摊平保留。
    detail_rows = [r for r in rows if isinstance(r.get("_detail_raw"), dict)]
    ws3 = wb.create_sheet("详情全字段")
    dkeys: list[str] = []
    for r in detail_rows:
        for k in r["_detail_raw"]:
            if k not in dkeys:
                dkeys.append(k)
    dcn = detail_cn_map()
    ws3.append(_unique_headers(
        [("variety", header("variety", _ALL_CN)),
         ("wholesaleid", header("wholesaleid", _ALL_CN))]
        + [(k, header(k, dcn)) for k in dkeys]))
    for c in ws3[1]:
        c.font = Font(bold=True)
    for r in detail_rows:
        d = r["_detail_raw"]
        ws3.append([r.get("variety"), r.get("wholesaleid"),
                    *[_cell(d.get(k)) for k in dkeys]])

    # ── Sheet4 详情说明书 ──
    # druginfo 的说明书正文在 Sheet3 里挤成 JSON 块，不可读不可筛。
    # 按 A 级证据清单把这些文本字段摊平成带名列；无任何命中的行不进本表。
    mcols = manual_columns()
    if mcols and detail_rows:
        ws4 = wb.create_sheet("详情说明书")
        ws4.append(_unique_headers(
            [("variety", header("variety", _ALL_CN)),
             ("wholesaleid", header("wholesaleid", _ALL_CN))]
            + [(c["path"], c["cn"]) for c in mcols]))
        for c in ws4[1]:
            c.font = Font(bold=True)
        for r in detail_rows:
            d = r["_detail_raw"]
            vals = [_resolve(d, c["path"]) for c in mcols]
            if all(v in (None, "", []) for v in vals):
                continue
            ws4.append([r.get("variety"), r.get("wholesaleid"),
                        *[_cell(v) for v in vals]])

    # ── Sheet5 派生业务字段 ──
    # 业务规范要求『全都补』的券/库存/限购/标签命中等，散落在搜索行的
    # joinCarMap / couponDisInfoItemListNew / tagList / excellentTags 里，
    # Sheet2 只塞 JSON 块。本表提成标量或『是/空』判定列，只依赖搜索行。
    dcols = derived_columns()
    data_rows = [r for r in rows if isinstance(r.get("_raw"), dict)]
    if dcols and data_rows:
        ws5 = wb.create_sheet("派生业务字段")
        ws5.append(_unique_headers(
            [("variety", header("variety", _ALL_CN)),
             ("wholesaleid", header("wholesaleid", _ALL_CN))]
            + [(c["path"] if c.get("path") else c.get("paths", [""])[0] if c.get("paths") else c["cn"],
                c["cn"]) for c in dcols]))
        for c in ws5[1]:
            c.font = Font(bold=True)
        for r in data_rows:
            ws5.append([r.get("variety"), r.get("wholesaleid"),
                        *[_cell(_derive_value(r, c)) for c in dcols]])

    wb.save(out_path)
    return str(out_path)
