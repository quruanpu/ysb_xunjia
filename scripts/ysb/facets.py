# -*- coding: utf-8 -*-
"""口语 → 参数：取权威候选 + 模糊匹配 + 生成 buttonList。

候选值一律取自 getSearchFiltersForPc 实时下发，零猜测。
口语常夹带地名与店铺后缀（「重庆央拓」→「央拓医药」），匹配做归一化 + 精确优先，
避免「10g*9袋」误配「10g*9袋(精装)」。

铁律：多 provider 同时传进一个 buttonList 会被服务端去重漏数据，
必须分商家单独查再并集 —— 因此本模块返回的是「多个」button_list。
"""
from __future__ import annotations

import re

from . import config

__all__ = ["get_facets_for", "fuzzy_match", "build_button_lists", "resolve"]

# 归一化时剔除的噪声词：地名前缀、店铺/公司后缀。
_NOISE = [
    "重庆", "广东", "北京", "上海", "广州", "深圳", "湖南", "河南", "山东", "四川",
    "浙江", "江苏", "湖北", "河北", "福建", "陕西", "江西", "安徽", "广西", "云南",
    "旗舰店", "大药房", "药房", "医药", "药业", "药行", "商贸", "科技", "有限公司",
    "股份", "集团", "公司", "店", "铺",
]


def _norm(s) -> str:
    """归一化：去空白、括号补充说明、噪声词，转小写。"""
    s = str(s or "").strip().lower()
    s = re.sub(r"[（(\[【].*?[)）\]】]", "", s)     # 123易购[安通医药] → 123易购
    for w in _NOISE:
        s = s.replace(w.lower(), "")
    return re.sub(r"[\s\-_·、,，.]+", "", s)


def get_facets_for(c, kw: str) -> list:
    """按关键词取候选（明文直调，无需解密）。返回 flattenFilters 列表。"""
    p = dict(c.base)
    p.update({"o": c.signed_o(), "page": 1, "searchkey": kw,
              "token": c.body_token, "firstSearch": True, "sort": "默认"})
    r = c.s.post(config.ORIGIN + config.EP_FILTERS, json=p,
                 headers=c.headers, timeout=config.TIMEOUT_FILTERS)
    d = r.json()
    return d.get("flattenFilters") or (d.get("data") or {}).get("flattenFilters", []) or []


def fuzzy_match(facets: list, category_key: str, user_names) -> dict:
    """用户口语名 → 候选 (name, value)。返回 {用户名: [(候选名, 候选值), ...]}。

    四级优先级，仅当高一级无命中才降级；同级多命中全部保留：
      1. 原文完全相等
      2. 原文双向包含
      3. 归一化后完全相等
      4. 归一化后双向包含
    """
    pool: list = []
    for f in facets or []:
        if f.get("categoryKey") == category_key:
            pool = f.get("list") or []
            break

    out: dict[str, list] = {}
    for u in user_names or []:
        u = (u or "").strip()
        if not u:
            continue
        un = _norm(u)
        levels: list[list] = [[], [], [], []]
        for it in pool:
            name = str(it.get("name", ""))
            nn = _norm(name)
            pair = (name, it.get("value"))
            if u == name:
                levels[0].append(pair)
            elif u in name or name in u:
                levels[1].append(pair)
            elif un and nn and un == nn:
                levels[2].append(pair)
            elif un and nn and (un in nn or nn in un):
                levels[3].append(pair)
        out[u] = next((lv for lv in levels if lv), [])
    return out


def build_button_lists(matched: dict, category_key: str) -> list[list[dict]]:
    """把匹配结果拆成「多个」button_list，每个只含一个候选值。

    返回 [[{'key':..., 'valueStatus':[{'status':1,'value':...}]}], ...]
    调用方必须逐个查询再并集，不能把多个拼进同一个请求。
    """
    lists: list[list[dict]] = []
    for hits in (matched or {}).values():
        for _name, value in hits:
            lists.append([{"key": category_key,
                           "valueStatus": [{"status": 1, "value": value}]}])
    return lists


def resolve(c, keyword: str, category_key: str, names, exact: bool = False) -> dict:
    """CLI 用的完整解析：取候选 → 匹配 → 拆成多个 button_list。

    exact=True 时只接受原文完全相等（用于 --provider-exact 这类精确指定）。

    返回：
      {
        'lists':      [[...], ...]   可直接传给 search(button_list=...) 的多个列表
        'matched':    {用户名: [候选名, ...]}
        'unmatched':  [未命中的用户名]
        'ambiguous':  {用户名: [候选名, ...]}   命中多个，需用户精确指定
        'candidates': [该维度全部候选名]         供报错时展示
      }
    """
    # CLI 的 --providers/--factories/--specs 是逗号分隔字符串。不拆分会退化成
    # 「按字符遍历」（"央拓医药" → 央/拓/医/药 四个用户名），组合数直接爆炸。
    if isinstance(names, str):
        names = [x.strip() for x in names.split(",") if x.strip()]

    facets = get_facets_for(c, keyword)
    pool: list = []
    for f in facets:
        if f.get("categoryKey") == category_key:
            pool = f.get("list") or []
            break

    if exact:
        names = list(names or [])
        matched = {}
        for u in names:
            u = (u or "").strip()
            if not u:
                continue
            matched[u] = [(str(it.get("name", "")), it.get("value"))
                          for it in pool if str(it.get("name", "")) == u]
    else:
        matched = fuzzy_match(facets, category_key, names)

    unmatched = [u for u, hits in matched.items() if not hits]
    ambiguous = {u: [n for n, _ in hits] for u, hits in matched.items() if len(hits) > 1}
    return {
        "lists": build_button_lists(matched, category_key),
        "matched": {u: [n for n, _ in hits] for u, hits in matched.items() if hits},
        "unmatched": unmatched,
        "ambiguous": ambiguous,
        "candidates": [str(it.get("name", "")) for it in pool],
    }
