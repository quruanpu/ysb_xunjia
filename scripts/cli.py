#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""药师帮询价技能 · 命令行入口（Agent 唯一调用面，纯 HTTP，不调浏览器）。

子命令：
  status   只读检查凭证状态（不联网、不弹窗）
  plan     口语 → 参数计划（取权威候选，零猜测）
  search   单页搜索（支持商家/厂家/规格/快捷标签筛选）
  detail   单商品详情
  price    单商品价格视图（--token 可离线解价）
  export   批量询价 + 全字段导出（多商家自动分查再并集）
  store    切换 / 列出 / 新增采购药店
  probe    纯 HTTP 连通性探测

退出码：0 成功 / 1 参数或业务错误 / 3 部分失败 / 4 需重新登录
"""
from __future__ import annotations

import argparse
import itertools
import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

from ysb import config                                    # noqa: E402
from ysb.client import make_client                        # noqa: E402
from ysb.credential import status as credential_status    # noqa: E402
from ysb.errors import CredentialError, YsbError, error_kind   # noqa: E402
from ysb import facets as F                               # noqa: E402

SKILL_ROOT = Path(__file__).resolve().parent.parent
STORES_PATH = SKILL_ROOT / "assets" / "stores.json"
MAX_FILTER_COMBOS = 20     # 多维度笛卡尔积上限，防止组合爆炸


class _Parser(argparse.ArgumentParser):
    """把 argparse 默认的退出码 2 改为 1，与本技能的退出码约定统一。"""

    def error(self, message):
        self.print_usage(sys.stderr)
        self.exit(1, f"{self.prog}: 参数错误: {message}\n")


def _dump(obj) -> None:
    print(json.dumps(obj, ensure_ascii=False, indent=2, default=str))


def _fail(msg: str, **extra) -> None:
    _dump({"ok": False, "error": msg, **extra})
    raise SystemExit(1)


def _captcha_hint() -> str:
    """40060 的处置指引，按「卡在哪一侧」给不同做法。

    unlock.py 靠连续搜索撞滑块，只解得开**搜索**侧；详情侧是另一道门槛
    （线上走 getPreferenceDetail 其他版本 / 前置行为验证），滑块过了详情仍可能 40060。
    详情被锁时改用 --no-detail：挂网价/折后价/阶梯价取自列表行 priceToken，不受影响。
    """
    return ("40060 风控：先用 `cli.py probe --keyword <词> --detail` 判断卡在哪一侧。"
            "若是 search 侧被锁，运行 python scripts/unlock.py 放行后重跑（批量请带 --store-id），"
            "或改用后台编排自动解锁重试；"
            "若只有 detail 侧被锁，unlock.py 解不开它，请改用 --no-detail。")


def _require_keyword(kw: str, what: str = "关键词") -> str:
    """空 / 纯空白关键词必须直接报错。

    服务端对空 searchkey 不报错，而是返回全站商品（实测 queryNum 约 1300 万），
    静默拉回全站既慢又毫无意义。乱码等「查不到」的情况不算参数错误，
    走正常的无命中分支。
    """
    k = (kw or "").strip()
    if not k:
        _fail(f"{what}不能为空（空搜索词会让服务端返回全站商品）")
    return k


# ── 门店映射 ─────────────────────────────────────────────────────────────
def _load_stores() -> list[dict]:
    try:
        data = json.loads(STORES_PATH.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return []
    stores = data.get("stores") if isinstance(data, dict) else data
    return [s for s in (stores or []) if isinstance(s, dict) and s.get("storeId")]


def _save_stores(stores: list[dict]) -> None:
    STORES_PATH.parent.mkdir(parents=True, exist_ok=True)
    tmp = STORES_PATH.with_name(STORES_PATH.name + ".tmp")
    tmp.write_text(json.dumps({"stores": stores}, ensure_ascii=False, indent=2) + "\n",
                   encoding="utf-8")
    tmp.replace(STORES_PATH)


# ── 筛选解析 ─────────────────────────────────────────────────────────────
def _resolve_dims(c, keyword: str, args) -> tuple[list[list[dict]], list[dict], dict | None]:
    """把 --provider/--factory/--spec 解析成 buttonList 组合。

    返回 (组合列表, 快捷标签, 错误信息或 None)。
    每个组合是一个可直接传给 search(button_list=...) 的列表。
    同一维度命中多个候选时必须拆成多次查询（服务端会按维度去重漏数据）。
    """
    dims: list[list[dict]] = []
    for cat, loose, exact in (
        ("provider", getattr(args, "provider", None), getattr(args, "provider_exact", None)),
        ("factory", getattr(args, "factory", None), getattr(args, "factory_exact", None)),
        ("spec", getattr(args, "spec", None), getattr(args, "spec_exact", None)),
    ):
        names = list(exact or []) or list(loose or [])
        if not names:
            continue
        r = F.resolve(c, keyword, cat, names, exact=bool(exact))
        if r["unmatched"]:
            return [], [], {"error": f"{cat} 维度未匹配到候选: {r['unmatched']}",
                            "candidates": r["candidates"]}
        if r["ambiguous"]:
            return [], [], {"error": f"{cat} 维度匹配到多个候选，请用 --{cat}-exact 指定全名",
                            "ambiguous": r["ambiguous"], "candidates": r["candidates"]}
        dims.append([bl[0] for bl in r["lists"]])

    combos: list[list[dict]] = [list(x) for x in itertools.product(*dims)] if dims else [[]]
    if len(combos) > MAX_FILTER_COMBOS:
        return [], [], {"error": f"筛选组合数 {len(combos)} 超过上限 {MAX_FILTER_COMBOS}，"
                                 "请减少筛选维度或改用精确指定"}

    buttons = [{"key": k, "valueStatus": [{"status": 1, "value": v}]}
               for k, v in (getattr(args, "button", None) or [])]
    return combos, buttons, None


def _add_filter_args(p) -> None:
    p.add_argument("--provider", action="append", metavar="简称",
                   help="商家简称（自动匹配候选全名）")
    p.add_argument("--provider-exact", action="append", metavar="全名",
                   help="商家全名（精确匹配，不做模糊）")
    p.add_argument("--factory", action="append", metavar="简称", help="厂家简称")
    p.add_argument("--factory-exact", action="append", metavar="全名", help="厂家全名")
    p.add_argument("--spec", action="append", metavar="规格", help="规格（如 10g*9袋）")
    p.add_argument("--spec-exact", action="append", metavar="全名", help="规格全名")
    p.add_argument("--button", action="append", nargs=2, metavar=("KEY", "VALUE"),
                   help="快捷标签，值须取自响应 buttons[]，如 --button freeShipping 0")


# ── 子命令 ───────────────────────────────────────────────────────────────
def cmd_status(args):
    _dump(credential_status(args.credential))


def cmd_plan(args):
    kw = _require_keyword(args.keyword, "plan 关键词")
    c = make_client(args.credential)
    facets = F.get_facets_for(c, kw)
    cats = {}
    for f in facets:
        k = f.get("categoryKey")
        if k:
            cats[k] = [it.get("name") for it in (f.get("list") or [])][:20]
    plan = {
        "keyword": kw,
        "sort": args.sort,
        "candidate_categories": list(cats.keys()),
        "candidates_preview": cats,
        "hint": "候选 value 原样取用，不要自己拼；同一维度命中多个候选时必须分查再并集。",
    }
    for cat, names, exact in (("provider", args.providers, None),
                              ("factory", args.factories, None),
                              ("spec", args.specs, None)):
        if not names:
            continue
        r = F.resolve(c, kw, cat, names, exact=bool(exact))
        plan[f"{cat}_matches"] = r["matched"]
        if r["unmatched"]:
            plan[f"{cat}_unmatched"] = r["unmatched"]
        if r["ambiguous"]:
            plan[f"{cat}_ambiguous"] = r["ambiguous"]
        plan[f"{cat}_query_count"] = len(r["lists"])
    _dump(plan)


def cmd_search(args):
    kw = _require_keyword(args.keyword, "搜索词")
    c = make_client(args.credential)
    combos, buttons, err = _resolve_dims(c, kw, args)
    if err:
        _fail(err.pop("error"), **err)
    if len(combos) > 1:
        _fail(f"search 单次查询只接受一个筛选组合，当前命中 {len(combos)} 个。"
              "请用 --provider-exact 精确指定，或改用 export 自动分查再并集。",
              combos=len(combos))
    data = c.search(kw, page=args.page, pagesize=args.pagesize,
                    sort=args.sort, buttons=buttons, button_list=combos[0])
    rows = data.get("wholesales") or []
    _dump({"queryNum": data.get("queryNum"), "totalPage": data.get("totalPage"),
           "page": args.page, "count": len(rows),
           "buttons": data.get("buttons"),
           "rows": rows[:args.limit] if args.limit else rows})


def cmd_detail(args):
    """取商品详情。

    风控/鉴权类返回必须以非零退出码结束，否则调用方只看退出码会把
    「一个字段都没拿到」当成成功。
    """
    res = make_client(args.credential).detail(args.wholesaleid)
    _dump(res)
    if res.get("kind") == "auth":
        raise SystemExit(4)
    if res.get("kind") == "captcha":
        raise SystemExit(3)


def cmd_price(args):
    c = make_client(args.credential)
    if args.token:
        _dump(c.price_view({"priceToken": args.token}))
        return
    if not args.wholesaleid:
        _fail("需提供 wholesaleid 或 --token")
    data = c.search(args.wholesaleid, page=1, pagesize=60)
    hit = next((w for w in (data.get("wholesales") or [])
                if str(w.get("wholesaleid")) == str(args.wholesaleid)), None)
    if not hit:
        _fail(f"未在搜索结果中定位 wholesaleid={args.wholesaleid}",
              alternatives=[
                  "该商品可能不在当前会话门店的搜索结果中",
                  "改用 `detail <wholesaleid>` 取详情，其中含明文价格",
                  "改用 `export \"<商品名>\"` 批量导出后从表中查价",
                  "若已有 priceToken，直接 `price --token <token>` 离线解价",
              ])
    _dump(c.price_view(hit))


def cmd_export(args):
    from ysb.export import export_xlsx
    from ysb.inquiry import batch_inquiry_ex

    keywords = [k.strip() for k in args.keywords.split(",") if k.strip()]
    if not keywords:
        _fail("keywords 不能为空")

    c = make_client(args.credential)
    items: list[dict] = []
    split_note = None
    for kw in keywords:
        combos, buttons, err = _resolve_dims(c, kw, args)
        if err:
            _fail(f"关键词「{kw}」{err.pop('error')}", keyword=kw, **err)
        if len(combos) > 1:
            split_note = (f"筛选命中 {len(combos)} 个组合，已按组合拆分查询再并集"
                          "（服务端对同维度多值会去重漏数据）")
        for bl in combos:
            items.append({"variety": kw, "searchkey": kw,
                          "buttons": buttons, "button_list": bl})

    result = batch_inquiry_ex(items, pages=args.pages, pagesize=args.pagesize,
                              sort=args.sort, workers=args.workers,
                              with_detail=not args.no_detail,
                              cred_path=args.credential)
    rows = result["rows"]
    if len(items) > len(keywords):
        # 多组合并集：同一品种下按 wholesaleid 去重，保留首次出现
        seen: set = set()
        deduped = []
        for r in rows:
            key = (r.get("variety"), str(r.get("wholesaleid")))
            if key in seen:
                continue
            seen.add(key)
            deduped.append(r)
        rows = deduped

    out = args.out or str(SKILL_ROOT / ".runtime" / "output" / "inquiry.xlsx")
    path = export_xlsx(rows, out)
    payload = {
        "ok": not result["stats"]["partial"],
        "rows": len(rows),
        "output": path,
        "stats": result["stats"],
        "errors": result["errors"],
    }
    if split_note:
        payload["split_note"] = split_note
    if result["errors"]:
        kinds = {e["kind"] for e in result["errors"]}
        hints = []
        if "captcha" in kinds:
            hints.append(_captcha_hint())
        if "auth" in kinds:
            hints.append("40020 登录失效：运行 python scripts/login.py --reuse 扫码后重跑")
        if hints:
            payload["recovery_hint"] = hints
        payload["failed_lines"] = sorted({e["line"] for e in result["errors"] if e.get("line")})
    _dump(payload)
    if result["stats"].get("needs_login"):
        raise SystemExit(4)
    if result["errors"]:
        raise SystemExit(3)     # 部分失败：非零退出，禁止被当成「成功导出」


def cmd_store(args):
    if args.add:
        sid, name = args.add
        try:
            sid = int(sid)
        except ValueError:
            _fail(f"storeId 必须是整数: {sid}")
        stores = _load_stores()
        hit = next((s for s in stores if int(s["storeId"]) == sid), None)
        entry = {"storeId": sid, "name": name}
        if args.address:
            entry["address"] = args.address
        if hit:
            hit.update(entry)
            action = "updated"
        else:
            stores.append(entry)
            action = "added"
        _save_stores(stores)
        _dump({"ok": True, "action": action, "store": entry, "total": len(stores)})
        return

    if args.list:
        stores = _load_stores()
        _dump({"known_stores": stores,
               "hint": ("未配置门店时用当前登录账号的默认门店。"
                        "新增：python scripts/cli.py store --add <storeId> \"<门店名>\"")})
        return

    if not args.store_id:
        _fail("需提供目标 storeId，或用 --list 查看已配置门店，或用 --add 新增")

    stores = {int(s["storeId"]): s for s in _load_stores()}
    try:
        sid = int(args.store_id)
    except ValueError:
        _fail(f"storeId 必须是整数: {args.store_id}")
    known = stores.get(sid, {})
    title = args.title or known.get("name")
    address = args.address or known.get("address")
    si = {"storeId": sid}
    if title:
        si["storeTitle"] = title
    if address:
        si["address"] = address
    _dump(make_client(args.credential).switch_store(sid, store_info=si,
                                                    user_name=args.user))


def cmd_probe(args):
    kw = _require_keyword(args.keyword, "probe 关键词")
    c = make_client(args.credential)
    report: dict = {}
    try:
        d = c.search(kw, page=1, pagesize=2)
        ws = d.get("wholesales") or []
        report["search"] = {"ok": bool(ws), "count": len(ws),
                            "queryNum": d.get("queryNum")}
        if ws:
            pv = c.price_view(ws[0])
            report["price"] = {"ok": bool(pv.get("display_price")),
                               "value": pv.get("display_price"),
                               "structure": pv.get("structure")}
            wid = ws[0].get("wholesaleid")
            if wid and args.detail:
                det = c.detail(wid)
                report["detail"] = {"ok": det["ok"], "code": det["code"]}
    except Exception as exc:
        report["error"] = str(exc)[:300]
    _dump(report)


# ── 参数解析 ─────────────────────────────────────────────────────────────
def build_parser() -> argparse.ArgumentParser:
    ap = _Parser(prog="ysb-inquiry", description="药师帮询价（纯 HTTP）")
    ap.add_argument("--credential", help="凭证路径（默认凭证位）")
    sub = ap.add_subparsers(dest="cmd", required=True)

    sub.add_parser("status", help="只读凭证状态").set_defaults(func=cmd_status)

    p = sub.add_parser("plan", help="口语→参数计划")
    p.add_argument("keyword")
    p.add_argument("--sort", default="默认", choices=list(config.SORTS))
    p.add_argument("--providers", help="逗号分隔的商家简称")
    p.add_argument("--factories", help="逗号分隔的厂家简称")
    p.add_argument("--specs", help="逗号分隔的规格")
    p.set_defaults(func=cmd_plan)

    p = sub.add_parser("search", help="单页搜索")
    p.add_argument("keyword")
    p.add_argument("--sort", default="默认", choices=list(config.SORTS))
    p.add_argument("--page", type=int, default=1)
    p.add_argument("--pagesize", type=int, default=60)
    p.add_argument("--limit", type=int, default=0, help="只输出前 N 行，0 为全部")
    _add_filter_args(p)
    p.set_defaults(func=cmd_search)

    p = sub.add_parser("detail", help="商品详情")
    p.add_argument("wholesaleid")
    p.set_defaults(func=cmd_detail)

    p = sub.add_parser("price", help="价格视图")
    p.add_argument("wholesaleid", nargs="?")
    p.add_argument("--token", help="直接解 priceToken（离线，无需网络）")
    p.set_defaults(func=cmd_price)

    p = sub.add_parser("export", help="批量询价 + 全字段导出")
    p.add_argument("keywords", help="逗号分隔的搜索词")
    p.add_argument("--pages", type=int, default=3)
    p.add_argument("--pagesize", type=int, default=60)
    p.add_argument("--sort", default="默认", choices=list(config.SORTS))
    p.add_argument("--workers", type=int, default=5)
    p.add_argument("--out", help="输出文件或目录（默认 .runtime/output/inquiry.xlsx）")
    p.add_argument("--no-detail", action="store_true", help="跳过详情补抓（更快）")
    _add_filter_args(p)
    p.set_defaults(func=cmd_export)

    p = sub.add_parser("store", help="切换 / 列出 / 新增采购药店")
    p.add_argument("store_id", nargs="?", help="目标 storeId（整数）")
    p.add_argument("--list", action="store_true", help="列出已配置门店")
    p.add_argument("--add", nargs=2, metavar=("STOREID", "NAME"), help="新增或更新门店映射")
    p.add_argument("--title", help="目标药店名（写入 storeInfo.storeTitle）")
    p.add_argument("--address", help="目标药店地址")
    p.add_argument("--user", help="切换账号名")
    p.set_defaults(func=cmd_store)

    p = sub.add_parser("probe", help="纯 HTTP 连通探测")
    p.add_argument("--keyword", default="波依定")
    p.add_argument("--detail", action="store_true", help="同时探测详情接口")
    p.set_defaults(func=cmd_probe)
    return ap


def main(argv=None) -> int:
    args = build_parser().parse_args(argv)
    try:
        args.func(args)
    except CredentialError as exc:
        _dump({"ok": False, "error": str(exc),
               "recovery_hint": "运行 python scripts/login.py --reuse 扫码登录"})
        return 4
    except YsbError as exc:
        # 风控/鉴权类服务端错误必须走结构化输出与非零退出码，
        # 否则 search/plan/detail 会把 Python traceback 直接甩给调用方。
        payload = {"ok": False, "error": str(exc), "code": exc.code,
                   "kind": error_kind(exc)}
        if exc.code == "40020":
            payload["recovery_hint"] = "运行 python scripts/login.py --reuse 重新扫码登录"
            _dump(payload)
            return 4
        if exc.code == "40060":
            payload["recovery_hint"] = _captcha_hint()
            _dump(payload)
            return 3
        _dump(payload)
        return 1
    except SystemExit as exc:
        return int(exc.code or 0)
    return 0


if __name__ == "__main__":
    sys.exit(main())
