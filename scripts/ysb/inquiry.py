# -*- coding: utf-8 -*-
"""询价编排：并发查询、按序落表、行规整。

设计约束：
  - 查询可并发；落表必须按品种顺序 + 页内顺序依次归位（不并行写）
  - 每个品种独立 client，翻页游标显式传递，绝不共享实例状态
  - 错误逐条收集，绝不静默变成空行
"""
from __future__ import annotations

import time
from concurrent.futures import ThreadPoolExecutor, as_completed

from .client import make_client
from .errors import error_kind
from .price import origin_price, step_price_text

__all__ = [
    "CORE_COLUMNS", "CORE_COLUMNS_CN",
    "APPEND_COLUMNS", "APPEND_COLUMNS_CN",
    "ALL_COLUMNS", "normalize_row", "fetch_one", "batch_inquiry_ex",
]

# ── 核心表 26 列（与 v1 逐字一致，顺序不可改）───────────────────────────
CORE_COLUMNS = [
    "spider_batch", "variety", "searchkey", "rank_in_page", "page",
    "wholesaleid", "drugname", "manufacturer", "provider", "specification",
    "brand", "price_display", "price_origin", "price_discount", "price_step",
    "valid_date", "promotion_type", "tag_text", "detail_code",
    "detail_approval", "detail_expireDate", "detail_prodDate",
    "detail_medicare_code", "detail_medicare_type", "detail_midPack",
    "detail_wholePack",
]

# 表头中文命名规则：凡用户单独指定过、且与前端实证名不同的字段，两个名字都写，用 / 分隔。
# 这三列属于 26 列基线，改动即为基线修订（见 取值实证/02_决策记录.md 既定决策），
# 列名与列序仍然不变，只改表头文案。
CORE_COLUMNS_CN = {
    "spider_batch": "采集批次号", "variety": "品种", "searchkey": "搜索词",
    "rank_in_page": "页内序号", "page": "页码", "wholesaleid": "批发商品ID",
    "drugname": "商品名", "manufacturer": "厂家",
    "provider": "店铺名称/商家名称",
    "specification": "商品规格/包装规格",
    "brand": "品牌",
    "price_display": "挂网价(元)/当前价(元)",
    "price_origin": "原价", "price_discount": "折后价", "price_step": "阶梯价",
    "valid_date": "有效期", "promotion_type": "活动类型", "tag_text": "标签",
    "detail_code": "详情状态码", "detail_approval": "批准文号(详情)",
    "detail_expireDate": "有效期至(详情)", "detail_prodDate": "生产日期(详情)",
    "detail_medicare_code": "医保代码(详情)", "detail_medicare_type": "医保类型(详情)",
    "detail_midPack": "中包装(详情)", "detail_wholePack": "整件装(详情)",
}

# ── v2 追加列（只增不改，追加在末尾）───────────────────────────────────
# query_num / total_page / sort 是搜索响应的**响应级字段**，不是行字段。
# 早先它们被整块丢弃，导致拿到导出表后无法回答「这品种全站共多少条、样本占多大比例」。
APPEND_COLUMNS = [
    "structure", "detail_price", "detail_old_price",
    "detail_promotionalPrice", "detail_disPriceInfo", "captured_at",
    "query_num", "total_page", "sort", "active_buttons",
]

APPEND_COLUMNS_CN = {
    "structure": "价格结构",
    "detail_price": "挂网价(详情)",
    "detail_old_price": "原价(详情)",
    "detail_promotionalPrice": "促销价(详情)",
    "detail_disPriceInfo": "折后信息(详情)",
    "captured_at": "采集时间",
    "query_num": "命中商品总数",
    "total_page": "总页数",
    "sort": "排序方式",
    "active_buttons": "本批筛选条件",
}

ALL_COLUMNS = CORE_COLUMNS + APPEND_COLUMNS
_ALL_CN = {**CORE_COLUMNS_CN, **APPEND_COLUMNS_CN}

# 详情里要落到列的字段（detail 前缀由下方循环生成）
_DETAIL_FIELDS = ("price", "old_price", "promotionalPrice", "disPriceInfo",
                  "expireDate", "prodDate", "midPack", "wholePack")


def _provider_name(row: dict) -> str:
    """provider_name 常空，展示用 abbreviation。"""
    return str(row.get("provider_name") or row.get("abbreviation") or "")


_STEP_NO_LIMIT = 2147483647  # joinCarMap.stepCnt 的「无更高档」哨兵(INT_MAX)


def _uniq_str(vals) -> list:
    """去重保序的字符串列表，用于阶梯价各档价格。"""
    out: list[str] = []
    for x in vals or []:
        s = str(x)
        if s and s not in out:
            out.append(s)
    return out


def _real_stepcnt(row: dict, detail: dict | None) -> list:
    """阶梯价数量门槛（满几件），来自 joinCarMap.stepCnt，过滤 INT_MAX 哨兵。
    搜索行优先，缺失时回退详情。返回均为正整数列表（升序）。"""
    sc = None
    for src in (row, (detail or {}).get("data") or {}):
        jm = (src or {}).get("joinCarMap") or {}
        if jm.get("stepCnt"):
            sc = jm["stepCnt"]
            break
    out: list[int] = []
    for c in sc or []:
        try:
            n = int(c)
        except (TypeError, ValueError):
            continue
        if 0 < n < _STEP_NO_LIMIT and n not in out:
            out.append(n)
    return sorted(out)


def _tags(row: dict) -> str:
    """合并五个标签源，取其中的文字字段，去重后用 | 连接。"""
    parts: list[str] = []
    for key in ("tagList", "wsTags", "excellentTags", "wholesaleLabelList", "globuyLables"):
        v = row.get(key)
        if not v:
            continue
        if isinstance(v, list):
            for it in v:
                if isinstance(it, dict):
                    for k in ("word", "labelName", "name", "text"):
                        if it.get(k):
                            parts.append(str(it[k]))
                            break
                elif isinstance(it, str):
                    parts.append(it)
    return "|".join(dict.fromkeys(parts))


def normalize_row(row: dict, variety: str, searchkey: str, page: int, rank: int,
                  client, detail: dict | None = None,
                  captured_at: str | None = None,
                  query_meta: dict | None = None) -> dict:
    """把一条原始 wholesales 行规整为可读列，并保留全字段。

    query_meta: {"query_num":…, "total_page":…, "sort":…} —— 搜索响应的页面级字段，
    按行冗余写入，使单条记录自带「本次查询共命中多少 / 几页 / 按什么排」。
    """
    pv = client.price_view(row)
    pft = pv.get("price_from_token") or {}
    meta = query_meta or {}
    out = {
        "variety": variety,
        "searchkey": searchkey,
        "page": page,
        "rank_in_page": rank,
        "wholesaleid": row.get("wholesaleid"),
        "drugname": row.get("drugname"),
        "manufacturer": row.get("manufacturer"),
        "provider": _provider_name(row),
        "specification": row.get("specification"),
        "brand": row.get("brand"),
        "price_display": pv.get("display_price"),
        # 划线价常为 "0.00"，必须显式判空后回退基础价，否则会把 0.00 当原价导出
        "price_origin": origin_price(pft),
        # 权威折后价 = priceToken field8；field9/field15 是阶梯最低价/辅助价，不是折后价
        "price_discount": (pv.get("discount_from_token") or {}).get("discount") or "",
        "price_step": step_price_text(pft.get("step")),
        # 阶梯价逐档展开（不塌缩）：pft['step'] = priceToken field7 各档价格；
        # 数量门槛来自 joinCarMap.stepCnt（哨兵 2147483647=无真实档，过滤掉）。
        "step_tiers": _uniq_str(pft.get("step") or []),
        "step_thresholds": _real_stepcnt(row, detail),
        "valid_date": row.get("valid_date") or (row.get("joinCarMap") or {}).get("validDate"),
        "promotion_type": row.get("promotion_type") or row.get("activitytype"),
        "tag_text": _tags(row),
        "detail_code": (detail or {}).get("code", ""),
        "structure": pv.get("structure"),
        "captured_at": captured_at or time.strftime("%Y-%m-%d %H:%M:%S"),
        "query_num": meta.get("query_num"),
        "total_page": meta.get("total_page"),
        "sort": meta.get("sort") or "",
        "active_buttons": meta.get("active_buttons") or "",
        "_raw": row,     # 全字段保真：嵌套值保留完整原始 JSON
    }
    if detail and detail.get("ok"):
        d = detail.get("data") or {}
        for k in _DETAIL_FIELDS:
            out[f"detail_{k}"] = d.get(k)
        di = d.get("druginfo") or {}
        out["detail_approval"] = di.get("approval")
        code = str(di.get("medicareCode") or "")
        out["detail_medicare_code"] = code or None
        tail = code[-1:] if code else ""
        if code or di.get("medicare"):
            out["detail_medicare_type"] = ("医保" + tail) if tail in ("甲", "乙") else "医保"
        else:
            out["detail_medicare_type"] = None
        # 详情响应有 120+ 个顶层字段，核心表只挑了 12 个。
        # 把完整详情 data 留在 _detail_raw，由导出层写进「详情全字段」表，
        # 避免其余字段被静默丢弃（详情接口受风控节流，事后补取代价高）。
        out["_detail_raw"] = d
    return out


def fetch_one(client, variety: str, searchkey: str, pages: int = 1,
              pagesize: int = 60, sort: str = "默认",
              buttons=None, button_list=None) -> dict:
    """单个品种查询。client 必须由调用方为本任务独立创建。

    使用局部游标显式传 state_value，绝不读写共享实例状态。
    返回该品种全部原始行（按页/页内顺序）。
    """
    rows: list[dict] = []
    cursor = ""
    total_page = 1
    query_num = None
    for page in range(1, pages + 1):
        data = client.search(searchkey, page=page, pagesize=pagesize, sort=sort,
                             first_search=(page == 1),
                             buttons=buttons, button_list=button_list,
                             state_value=(cursor or None))
        ws = data.get("wholesales") or []
        if data.get("stateValue"):
            cursor = data["stateValue"]
        total_page = int(data.get("totalPage") or 1)
        # queryNum 服务端每次可能微幅浮动，固定取首屏值，保证同一品种内一致
        if query_num is None and data.get("queryNum") is not None:
            query_num = int(data["queryNum"])
        for rank, w in enumerate(ws, 1):
            rows.append({"raw": w, "page": page, "rank": rank})
        if not ws or page >= total_page or page >= pages:
            break
    return {"variety": variety, "searchkey": searchkey, "rows": rows,
            "total_page": total_page, "state_value": cursor, "query_num": query_num,
            "sort": sort,
            "button_list": button_list or []}


def batch_inquiry_ex(items: list[dict], *, pages: int = 1, pagesize: int = 60,
                     sort: str = "默认", workers: int = 5,
                     with_detail: bool = False,
                     cred_path: str | None = None) -> dict:
    """批量询价。返回 {"rows", "errors", "stats"}。

    items 每项支持：variety（必）、searchkey / sort / pages / pagesize /
    buttons / button_list（可选，均可覆盖顶层默认值）。

    详情阶段每个请求用独立 client，避免并发共享 requests.Session。
    详情返回 40020 / 40060 会记入 errors（可行动），40004 只计数（真实业务状态）。
    """
    captured_at = time.strftime("%Y-%m-%d %H:%M:%S")
    results: dict[int, dict] = {}
    errors: list[dict] = []

    # 1) 并发查询：每个品种独立 client，翻页游标完全隔离
    with ThreadPoolExecutor(max_workers=max(1, int(workers))) as ex:
        futs = {}
        for i, it in enumerate(items):
            variety = it["variety"]
            searchkey = it.get("searchkey") or variety
            one = make_client(cred_path)
            futs[ex.submit(
                fetch_one, one, variety, searchkey,
                int(it.get("pages", pages)), int(it.get("pagesize", pagesize)),
                it.get("sort", sort),
                it.get("buttons"), it.get("button_list"),
            )] = i
        for fut in as_completed(futs):
            i = futs[fut]
            it = items[i]
            try:
                results[i] = fut.result()
            except Exception as exc:
                errors.append({
                    "line": i + 1,
                    "variety": it["variety"],
                    "searchkey": it.get("searchkey") or it["variety"],
                    "kind": error_kind(exc),
                    "error": str(exc)[:300],
                })
                results[i] = {"rows": [], "variety": it["variety"],
                              "searchkey": it.get("searchkey") or it["variety"]}

    # 2) 详情按 wholesaleid 去重补抓
    detail_map: dict[str, dict] = {}
    detail_stats = {"uniq": 0, "ok": 0, "not_started": 0, "failed": 0}
    if with_detail:
        uniq: list = []
        seen: set = set()
        # wholesaleid -> (行号, 品种, 搜索词)。详情错误必须能回溯到是哪个品种哪一行，
        # 否则 Agent 拿到一条 40060 也不知道该重跑哪个词。
        wid_meta: dict[str, tuple] = {}
        for i, r in results.items():
            it = items[i]
            variety = it["variety"]
            searchkey = r.get("searchkey") or it.get("searchkey") or variety
            for rec in r.get("rows", []):
                wid = rec["raw"].get("wholesaleid")
                if wid is None:
                    continue
                key = str(wid)
                wid_meta.setdefault(key, (i + 1, variety, searchkey))
                if key not in seen:
                    seen.add(key)
                    uniq.append(wid)
        detail_stats["uniq"] = len(uniq)

        def _get(wid):
            # 每个详情请求独立 client/Session，避免并发共享 requests.Session
            try:
                return wid, make_client(cred_path).detail(wid)
            except Exception as exc:
                return wid, {"ok": False, "code": "ERR", "message": str(exc)[:200]}

        if uniq:
            with ThreadPoolExecutor(max_workers=max(1, int(workers))) as ex:
                for wid, det in ex.map(_get, uniq):
                    detail_map[str(wid)] = det
                    code = str(det.get("code", ""))
                    if det.get("ok"):
                        detail_stats["ok"] += 1
                    elif code == "40004":
                        detail_stats["not_started"] += 1    # 真实业务状态，不算错
                    else:
                        detail_stats["failed"] += 1
                        if code in ("40020", "40060"):
                            ln, vt, sk = wid_meta.get(str(wid), (0, "", ""))
                            errors.append({
                                "line": ln,
                                "variety": vt,
                                "searchkey": sk,
                                "wholesaleid": str(wid),
                                "kind": "auth" if code == "40020" else "captcha",
                                "error": f"详情返回 {code}: {str(det.get('message', ''))[:200]}",
                            })

    # 3) 按序落表：严格按 items 顺序 + 品种内页/页内顺序
    norm_client = make_client(cred_path)     # price_view 纯本地，仅用于解码
    out: list[dict] = []
    for i, it in enumerate(items):
        r = results.get(i, {"rows": []})
        blist = r.get("button_list") or []
        # 把筛选按钮归一为可读串：每项可能是字符串或 {name/label} 结构
        names = []
        for b in blist:
            if isinstance(b, dict):
                names.append(str(b.get("name") or b.get("label") or b.get("value") or ""))
            elif b:
                names.append(str(b))
        meta = {"query_num": r.get("query_num"),
                "total_page": r.get("total_page"),
                "sort": r.get("sort") or it.get("sort") or sort,
                "active_buttons": "、".join(n for n in names if n)}
        for rec in r["rows"]:
            wid = str(rec["raw"].get("wholesaleid"))
            out.append(normalize_row(rec["raw"], it["variety"],
                                     r.get("searchkey") or it["variety"],
                                     rec["page"], rec["rank"], norm_client,
                                     detail_map.get(wid), captured_at, meta))

    needs_login = any(e.get("kind") == "auth" for e in errors)
    stats = {
        "items": len(items),
        "rows": len(out),
        "partial": bool(errors),
        "errors": len(errors),
        "needs_login": needs_login,
        "detail": detail_stats,
    }
    return {"rows": out, "errors": errors, "stats": stats}
