#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""离线自检：把「技能包是否完好」变成可执行的判据。

    python scripts/selftest.py                 全量离线自检
    python scripts/selftest.py --quick         只跑核心向量（1~5）
    python scripts/selftest.py --arch          只跑架构与文档审计（8~18）
    python scripts/selftest.py --online        在线冒烟（需有效凭证，默认不跑）
    python scripts/selftest.py --package-check <zip>   打包安全扫描

退出码：0 全部通过 / 1 有失败项
"""
from __future__ import annotations

import argparse
import ast
import json
import re
import sys
import zipfile
from collections import Counter
from pathlib import Path

SCRIPTS = Path(__file__).resolve().parent
ROOT = SCRIPTS.parent
sys.path.insert(0, str(SCRIPTS))

ASSETS = ROOT / "assets"
REFERENCES = ROOT / "references"
TESTS = ROOT / "tests"

# 文档中禁止出现的词：v1 遗留符号/路径、绝对路径、取证元数据目录
BANNED_DOC_TOKENS = [
    "USAGE.md", "executor/", "ysb_api", "price_decoder", "agent_intent",
    "login_native", "unlock_and_export", "gap_edge", "schemas/",
    "clear_captcha", "evidence/",
    "C:\\", "D:\\", "/Users/", "/home/",
    # §1.2 包外证据引用 / §1.1 开发态叙事（技能包不得引用工作区外部文件或过程记录）
    "字段分析", "报告区", "学习专区", "任务专区", "验收表", "对照表B",
    "_label_audit", "_value_audit", "_r42", "_step_", "deobf_app",
    "Leyao_BotSkill", ".workbuddy", "fix_session",
]

# 架构审计：核心库禁止 import 的模块
BANNED_CORE_IMPORTS = {"tkinter", "qrcode", "playwright", "patchright", "PIL"}
# CLI 禁止 import 的模块（登录器/解锁器才需要）
BANNED_CLI_IMPORTS = {"tkinter", "patchright", "PIL"}


class Check:
    def __init__(self, cid, name, fn, group):
        self.id, self.name, self.fn, self.group = cid, name, fn, group

    def run(self) -> dict:
        try:
            ok, detail = self.fn()
        except Exception as exc:
            ok, detail = False, f"检查执行异常: {type(exc).__name__}: {exc}"
        return {"id": self.id, "name": self.name, "ok": bool(ok),
                "detail": detail, "group": self.group}


# ── 工具 ─────────────────────────────────────────────────────────────────
def _read(p: Path) -> str:
    return p.read_text(encoding="utf-8")


def _py_files(d: Path):
    return sorted(d.rglob("*.py"))


def _imports_of(path: Path) -> set[str]:
    """取一个 py 文件里所有 import 的顶层模块名。"""
    mods: set[str] = set()
    tree = ast.parse(_read(path))
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for a in node.names:
                mods.add(a.name.split(".")[0])
        elif isinstance(node, ast.ImportFrom):
            if node.level == 0 and node.module:
                mods.add(node.module.split(".")[0])
    return mods


def _all_cli_options() -> set[str]:
    """从所有入口脚本源码里抽出 add_argument 声明的选项名。"""
    opts: set[str] = set()
    for p in _py_files(SCRIPTS):
        if p.parent.name == "ysb":
            continue
        # 入口脚本里单双引号都有人用（unlock.py 用单引号），两种都要认
        for m in re.finditer(r"""add_argument\(\s*["'](--[A-Za-z0-9][A-Za-z0-9-]*)["']""",
                             _read(p)):
            opts.add(m.group(1))
    return opts


# ── 1~5 核心向量 ─────────────────────────────────────────────────────────
def c_import():
    import ysb
    return True, f"ysb {ysb.__version__}，核心列 {len(ysb.CORE_COLUMNS)}+{len(ysb.APPEND_COLUMNS)}"


def c_make_o():
    import base64
    from ysb.crypto import make_o
    o = make_o(1700000000000)
    raw = base64.b64decode(o)
    return len(raw) % 16 == 0 and len(raw) >= 16, f"o={o[:24]}... 解码 {len(raw)} 字节"


def c_decrypt_roundtrip():
    import base64
    import gzip
    import json as _json
    from cryptography.hazmat.primitives.ciphers import Cipher, algorithms, modes
    from ysb import config
    from ysb.crypto import aes_key, decrypt_response, pkcs7_pad
    payload = _json.dumps({"wholesales": [{"wholesaleid": "1"}], "totalPage": 3})
    gz = gzip.compress(payload.encode())
    enc = Cipher(algorithms.AES(aes_key(config.SEED_RESP)), modes.ECB()).encryptor()
    ct = enc.update(pkcs7_pad(gz)) + enc.finalize()
    body = _json.dumps({"code": "40001", "data": {"i": True,
                                                  "o": base64.b64encode(ct).decode()}})
    _, plain = decrypt_response(body)
    ok = plain.get("totalPage") == 3 and plain["wholesales"][0]["wholesaleid"] == "1"
    return ok, f"解密还原 totalPage={plain.get('totalPage')}"


def c_price_token():
    from ysb.price import PriceDecoder
    pft = PriceDecoder.price_from_token(
        "CP2/0cQEIAEqBTEzLjUyMgX/////BzoFMTMuNTI6BTEzLjUyQh")
    return pft["base"] == "13.52", f"base={pft['base']} step={pft['step']}"


def c_goods_price():
    from ysb.price import PriceDecoder
    res = PriceDecoder().self_test()
    bad = [n for n, ok, _ in res if not ok]
    return not bad, ("4/4 通过" if not bad else f"失败: {bad}")


# ── 6~7 资产 ─────────────────────────────────────────────────────────────
def c_field_dict():
    p = ASSETS / "field_dictionary.json"
    if not p.exists():
        return False, f"缺失 {p.name}"
    d = json.loads(_read(p))
    meta = d.get("_meta", {})
    groups = meta.get("groups", {})
    total = sum(groups.values()) if groups else 0
    leaked = []
    for g, entries in d.items():
        if g == "_meta" or not isinstance(entries, dict):
            continue
        for path, m in entries.items():
            if isinstance(m, dict) and ({"evidence", "seen_in", "samples"} & set(m)):
                leaked.append(f"{g}.{path}")
    ok = (meta.get("server_field_count") == 591
          and meta.get("frontend_computed_count") == 2
          and meta.get("total_entries") == 593
          and total == 593 and not leaked)
    return ok, (f"server={meta.get('server_field_count')} "
                f"frontend={meta.get('frontend_computed_count')} "
                f"total={meta.get('total_entries')} groups_sum={total} "
                f"取证元数据泄漏={len(leaked)}")


def c_openapi():
    p = ASSETS / "openapi.yaml"
    if not p.exists():
        return False, f"缺失 {p.name}"
    paths = re.findall(r"^  /([^:\s]+):", _read(p), re.M)
    return len(paths) >= 10, f"{len(paths)} 个 path"


# ── 8~11 架构与文档 ──────────────────────────────────────────────────────
def c_core_isolation():
    bad = []
    for p in _py_files(SCRIPTS / "ysb"):
        hit = _imports_of(p) & BANNED_CORE_IMPORTS
        if hit:
            bad.append(f"{p.name}: {sorted(hit)}")
    return not bad, ("核心库无浏览器/登录器依赖" if not bad else "; ".join(bad))


def c_cli_isolation():
    p = SCRIPTS / "cli.py"
    hit = _imports_of(p) & BANNED_CLI_IMPORTS
    return not hit, ("CLI 无 tkinter/patchright/PIL 依赖" if not hit else f"{sorted(hit)}")


def c_doc_purity():
    import re
    files = ([ROOT / "SKILL.md", ROOT / "README.md", ROOT / "CHANGELOG.md"]
             + sorted(REFERENCES.glob("*.md")) + sorted(ASSETS.glob("*.json"))
             + sorted((ROOT / "version").glob("*.md")))
    bad = []
    ext_re = re.compile(r"报告\s?\d{2}|DEC-\d+")
    for p in files:
        if not p.exists():
            continue
        text = _read(p)
        for tok in BANNED_DOC_TOKENS:
            if tok in text:
                bad.append(f"{p.name}: {tok}")
        m = ext_re.search(text)
        if m:
            bad.append(f"{p.name}: {m.group(0)}")
    return not bad, ("文档/数据无外部引用与开发态叙事" if not bad else "; ".join(bad[:8]))


def c_skill_structure():
    sk = ROOT / "SKILL.md"
    if not sk.exists():
        return False, "缺失 SKILL.md"
    text = _read(sk)
    lines = text.splitlines()
    problems = []
    if len(lines) >= 500:
        problems.append(f"SKILL.md {len(lines)} 行，超过 500 行上限")
    # 引用只深一层：SKILL.md 直接链接到 references/ 下的文件（或根目录的说明文档），
    # references 之间不得互相嵌套链接 —— 模型可能只读到链上的第一层，嵌套会导致读不全。
    linked = set(re.findall(r"\]\(([^)]+\.md)\)", text))
    allowed_parents = {REFERENCES.resolve(), ROOT.resolve()}
    for rel in linked:
        target = (sk.parent / rel).resolve()
        if not target.exists():
            problems.append(f"SKILL.md 链接失效: {rel}")
        elif target.parent not in allowed_parents:
            problems.append(f"SKILL.md 链接层级过深: {rel}")
    for p in sorted(REFERENCES.glob("*.md")):
        if p.name not in text:
            problems.append(f"references/{p.name} 未被 SKILL.md 引用")
        for rel in re.findall(r"\]\(([^)]+\.md)\)", _read(p)):
            if not (p.parent / rel).exists():
                problems.append(f"references/{p.name} 链接失效: {rel}")
            elif (p.parent / rel).resolve().parent == REFERENCES.resolve():
                problems.append(f"references/{p.name} 嵌套引用同层文件: {rel}")
        if len(_read(p).splitlines()) > 100 and "## 目录" not in _read(p):
            problems.append(f"references/{p.name} 超过 100 行但缺「## 目录」")
    return not problems, (f"SKILL.md {len(lines)} 行，结构正常" if not problems
                          else "; ".join(problems[:6]))


def c_no_dead_api():
    banned = ["clear_captcha", "auto_clear", "LEGACY_CRED", "batch_inquiry(",
              "get_facets(", "BROWSER_ENGINE = 'playwright'", "from playwright"]
    bad = []
    for p in _py_files(SCRIPTS):
        # 本文件就是禁令清单本身，扫描自己必然全中
        if p.resolve() == Path(__file__).resolve():
            continue
        text = _read(p)
        for tok in banned:
            if tok in text:
                bad.append(f"{p.name}: {tok}")
    return not bad, ("无死 API / 兼容层" if not bad else "; ".join(bad))


def _package_files() -> list[str]:
    """包内应交付的文件（相对 ROOT 的 posix 路径），排除运行产物与缓存。"""
    out: list[str] = []
    for p in ROOT.rglob("*"):
        if not p.is_file():
            continue
        rel = p.relative_to(ROOT).as_posix()
        if ("__pycache__" in rel or rel.startswith(".runtime/")
                or rel.startswith(".pytest_cache/") or rel.startswith(".git/")
                or rel.endswith(".pyc")):
            continue
        if rel == "tests/manifest.json":
            continue
        out.append(rel)
    return sorted(out)


def write_manifest() -> tuple[bool, str]:
    files = _package_files()
    (TESTS / "manifest.json").write_text(
        json.dumps({"files": files}, ensure_ascii=False, indent=2) + "\n",
        encoding="utf-8")
    return True, f"已写入 tests/manifest.json（{len(files)} 个文件）"


def c_manifest():
    mf = TESTS / "manifest.json"
    if not mf.exists():
        return False, "缺失 tests/manifest.json"
    expected = set(json.loads(_read(mf)).get("files", []))
    actual = set(_package_files())
    extra = sorted(actual - expected)
    lack = sorted(expected - actual)
    return not extra and not lack, (f"{len(actual)} 个文件，与清单一致" if not extra and not lack
                                    else f"多出 {extra[:5]} 缺少 {lack[:5]}")


# ── 13~18 一致性 ─────────────────────────────────────────────────────────
def c_baseline_columns():
    bp = TESTS / "baseline_columns.json"
    if not bp.exists():
        return False, "缺失 tests/baseline_columns.json"
    from ysb.inquiry import CORE_COLUMNS, CORE_COLUMNS_CN
    base = json.loads(_read(bp))
    want = base.get("columns", [])
    want_cn = base.get("columns_cn", {})
    problems = []
    if list(CORE_COLUMNS) != list(want):
        problems.append(f"列名/顺序不一致: 期望 {want} 实际 {CORE_COLUMNS}")
    for k in want:
        if CORE_COLUMNS_CN.get(k) != want_cn.get(k):
            problems.append(f"{k} 中文表头不一致")
    return not problems, (f"{len(want)} 列与基线逐字一致" if not problems
                          else "; ".join(problems[:4]))


def c_extra_price_headers():
    from ysb import config
    from ysb.export import field_cn_map
    fcn = field_cn_map()
    missing = [k for k in config.PLAIN_PRICE_FIELDS if not fcn.get(k)]
    return not missing, ("结构 A 的 9 个价键均有中文表头" if not missing
                         else f"缺中文表头: {missing}")


def c_stores_empty():
    p = ASSETS / "stores.json"
    if not p.exists():
        return False, f"缺失 {p.name}"
    d = json.loads(_read(p))
    stores = d.get("stores") if isinstance(d, dict) else d
    return not stores, f"stores={len(stores or [])}（必须为空，不硬编码用户门店）"


def c_magic_comments():
    p = SCRIPTS / "ysb" / "config.py"
    src = _read(p).splitlines()
    bad = []
    for i, line in enumerate(src):
        m = re.match(r"^([A-Z][A-Z0-9_]*)\s*=\s*[-+]?\d", line)
        if not m:
            continue
        prev = src[i - 1] if i else ""
        if "#" not in line and "#" not in prev:
            bad.append(m.group(1))
    return not bad, ("config.py 每个数值常量都有注释" if not bad
                     else f"缺注释: {bad}")


def c_terminology():
    sk = ROOT / "SKILL.md"
    if not sk.exists():
        return False, "缺失 SKILL.md"
    text = _read(sk)
    has = "button_list" in text and "buttonList" in text
    return has, ("SKILL.md 区分了 Python 参数 button_list 与 HTTP 键 buttonList"
                 if has else "SKILL.md 未说明 button_list / buttonList 的区别")


def c_cli_options():
    sk = ROOT / "SKILL.md"
    if not sk.exists():
        return False, "缺失 SKILL.md"
    declared = _all_cli_options()
    used = set(re.findall(r"(?<![\w-])(--[a-z][a-z0-9-]*)", _read(sk)))
    unknown = sorted(u for u in used if u not in declared)
    return not unknown, (f"SKILL.md 用到的 {len(used)} 个选项均在脚本中声明"
                         if not unknown else f"SKILL.md 提到未声明的选项: {unknown}")


def c_frontend_layer():
    """表头实证层：每条都要有出处与等级，且不得覆盖核心列名或撞冻结表头。

    等级：A=服务端 title / 前端 bundle 白纸黑字；B=UI/DOM 逐项实测；
    V=取值实证（由真实抓包值反证表头是否说错内容，必须附样本值）。
    """
    from ysb.inquiry import CORE_COLUMNS, CORE_COLUMNS_CN, APPEND_COLUMNS_CN
    p = ASSETS / "field_dictionary_frontend.json"
    if not p.exists():
        return False, "缺失 assets/field_dictionary_frontend.json"
    raw = json.loads(_read(p))
    entries = {k: v for k, v in raw.items() if k != "_meta"}
    if len(entries) < 5:
        return False, f"实证条目过少（{len(entries)}）"
    grades = ("A", "B", "V", "N", "X")
    bad_evidence = [k for k, v in entries.items()
                    if not (isinstance(v, dict) and v.get("cn")
                            and v.get("evidence") and v.get("grade") in grades)]
    if bad_evidence:
        return False, f"缺出处或等级: {bad_evidence[:5]}"
    # V 级必须附真实观测值；N 级必须写明推断依据。否则与凭空猜测无法区分。
    no_sample = [k for k, v in entries.items()
                 if v.get("grade") == "V" and not v.get("value_sample")]
    if no_sample:
        return False, f"V 级缺真实样本值（应降级为 N）: {no_sample[:5]}"
    no_basis = [k for k, v in entries.items()
                if v.get("grade") == "N" and not v.get("basis")]
    if no_basis:
        return False, f"N 级缺推断依据: {no_basis[:5]}"
    # 默认不得覆盖核心列名；例外：新值恰等于该列核心表头（协调统一，不是制造分歧）
    hit_keys = []
    for k in set(entries) & set(CORE_COLUMNS):
        if entries[k].get("cn") != CORE_COLUMNS_CN.get(k):
            hit_keys.append(k)
    if hit_keys:
        return False, f"覆盖了核心列名且改了叫法（会造成同概念两个表头）: {sorted(hit_keys)}"
    frozen_cn = set(CORE_COLUMNS_CN.values()) | set(APPEND_COLUMNS_CN.values())
    # 协调型覆盖（新值 == 该核心列自己的表头）不算撞名
    collide = {v["cn"] for k, v in entries.items()
               if v["cn"] in frozen_cn and CORE_COLUMNS_CN.get(k) != v["cn"]}
    if collide:
        return False, f"新表头与其他冻结表头重名: {sorted(collide)}"
    g = Counter(v["grade"] for v in entries.values())
    adopted = g.get("A", 0) + g.get("B", 0) + g.get("V", 0) + g.get("N", 0)
    return True, (f"{len(entries)} 条实证表头（A:{g.get('A',0)} B:{g.get('B',0)} "
                  f"V:{g.get('V',0)} N:{g.get('N',0)} X:{g.get('X',0)}），"
                  f"采纳 {adopted} 条、争议挂起 {g.get('X',0)} 条，"
                  f"未触碰核心列名与冻结表头")


CHECKS = [
    Check(1, "模块导入", c_import, "core"),
    Check(2, "make_o 签名格式", c_make_o, "core"),
    Check(3, "响应解密往返", c_decrypt_roundtrip, "core"),
    Check(4, "priceToken 向量 13.52", c_price_token, "core"),
    Check(5, "goodsPrice 向量与结构识别", c_goods_price, "core"),
    Check(6, "字段字典 591/2/593 且无取证元数据", c_field_dict, "asset"),
    Check(7, "OpenAPI 端点 >= 10", c_openapi, "asset"),
    Check(8, "核心库隔离（禁浏览器/登录器 import）", c_core_isolation, "arch"),
    Check(9, "CLI 隔离（禁 tkinter/patchright/PIL）", c_cli_isolation, "arch"),
    Check(10, "文档纯净（无 v1 遗留符号与绝对路径）", c_doc_purity, "arch"),
    Check(11, "SKILL.md 结构（<500 行 / 引用一层 / TOC）", c_skill_structure, "arch"),
    Check(12, "无死 API 与兼容层", c_no_dead_api, "arch"),
    Check(13, "包文件清单一致", c_manifest, "arch"),
    Check(14, "核心表 26 列与基线逐字一致", c_baseline_columns, "consistency"),
    Check(15, "结构 A 价键有中文表头", c_extra_price_headers, "consistency"),
    Check(16, "stores.json 为空", c_stores_empty, "consistency"),
    Check(17, "config 数值常量均有注释", c_magic_comments, "consistency"),
    Check(18, "术语一致性（button_list / buttonList）", c_terminology, "consistency"),
    Check(19, "SKILL.md 提到的 CLI 选项均已声明", c_cli_options, "consistency"),
    Check(20, "前端实证表头层（出处 / 不越界）", c_frontend_layer, "consistency"),
]


# ── 在线冒烟 ─────────────────────────────────────────────────────────────
def online_smoke() -> tuple[bool, str]:
    from ysb.client import make_client
    from ysb.errors import YsbError
    from ysb.facets import get_facets_for
    notes = []
    try:
        c = make_client()
        d = c.search("波依定", page=1, pagesize=5)
        ws = d.get("wholesales") or []
        notes.append(f"搜索 {len(ws)} 行")
        if not ws:
            return False, "; ".join(notes)
        pv = c.price_view(ws[0])
        notes.append(f"价格 {pv.get('display_price')} ({pv.get('structure')})")
        facets = get_facets_for(c, "波依定")
        notes.append(f"候选维度 {len(facets)}")
        ids = {}
        for s in ("默认", "月店数", "销量"):
            ids[s] = [w.get("wholesaleid") for w in
                      (c.search("波依定", page=1, pagesize=5, sort=s).get("wholesales") or [])]
        notes.append(f"排序三值互异={len({tuple(v) for v in ids.values()}) == 3}")
        p1 = {w.get("wholesaleid") for w in (c.search("波依定", page=1, pagesize=5,
                                                      first_search=True).get("wholesales") or [])}
        p2 = {w.get("wholesaleid") for w in (c.search("波依定", page=2, pagesize=5,
                                                      first_search=False).get("wholesales") or [])}
        notes.append(f"翻页无交集={not (p1 & p2)}")
        det = c.detail(ws[0].get("wholesaleid"))
        notes.append(f"详情 code={det['code']}（40004 为真实业务状态）")
        return True, "; ".join(notes)
    except YsbError as exc:
        return False, f"{exc}; 已完成: {'; '.join(notes)}"
    except Exception as exc:
        return False, f"{type(exc).__name__}: {exc}; 已完成: {'; '.join(notes)}"


# ── 打包扫描 ─────────────────────────────────────────────────────────────
def package_check(zip_path: str) -> tuple[bool, str]:
    """打包安全扫描：凭证数据、运行产物、用户专属路径、门店数据。

    规则按真实风险面设定，避免把源码本身误判成泄露：
      - 凭证只拦**数据文件**（.json/.txt/.db 等），名为 credential.py 的源码模块是正常的
      - 绝对路径：文档一律禁用（可移植性）；代码只禁用户专属路径（C:\\Users\\、/home/ 等），
        因为探测系统安装位置（如 Edge 的 Program Files 路径）是工具必需功能
      - 审计器自身（selftest.py / tests/）定义了禁令字面量，扫描时排除，避免自指误报
    """
    auditors = {"selftest.py"}
    user_path_tokens = ("C:\\Users\\", "C:/Users/", "/Users/", "/home/")
    doc_path_tokens = ("C:\\", "D:\\", "/Users/", "/home/")
    problems = []
    with zipfile.ZipFile(zip_path) as z:
        names = z.namelist()
        for n in names:
            low = n.lower()
            base = low.rsplit("/", 1)[-1]
            if "__pycache__" in low or low.endswith((".pyc", ".log")):
                problems.append(f"不应打包: {n}")
            if ".runtime/" in low or ".pytest_cache/" in low:
                problems.append(f"运行产物不应打包: {n}")
            if base.endswith((".json", ".txt", ".db", ".sqlite", ".csv")) and \
                    re.search(r"(credential|ysb_session|cookies)", base):
                problems.append(f"疑似凭证数据文件: {n}")
        for n in names:
            if not n.endswith((".md", ".json", ".yaml", ".yml", ".txt", ".py")):
                continue
            base = n.lower().rsplit("/", 1)[-1]
            in_tests = "/tests/" in n.lower() or n.lower().startswith("tests/")
            if base in auditors or in_tests:
                continue
            try:
                text = z.read(n).decode("utf-8")
            except (UnicodeDecodeError, KeyError):
                continue
            # 源码里写 "C:\\Users\\x" 是常见形式，不归一化就能绕过检查
            flat = text.replace("\\\\", "\\")
            tokens = doc_path_tokens if n.endswith(".md") else user_path_tokens
            for tok in tokens:
                if tok in text or tok in flat:
                    problems.append(f"{n} 含绝对路径 {tok}")
        for n in names:
            if n.endswith("assets/stores.json"):
                try:
                    d = json.loads(z.read(n).decode("utf-8"))
                except (UnicodeDecodeError, KeyError, json.JSONDecodeError):
                    continue
                stores = d.get("stores") if isinstance(d, dict) else d
                if stores:
                    problems.append("assets/stores.json 非空（会泄露用户门店）")
    return not problems, (f"{len(names)} 个条目，无敏感内容" if not problems
                          else "; ".join(problems[:8]))


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description="药师帮询价技能 · 自检")
    ap.add_argument("--quick", action="store_true", help="只跑核心向量")
    ap.add_argument("--arch", action="store_true", help="只跑架构与一致性审计")
    ap.add_argument("--online", action="store_true", help="在线冒烟（需有效凭证）")
    ap.add_argument("--package-check", metavar="ZIP", help="扫描打包文件")
    ap.add_argument("--write-manifest", action="store_true",
                    help="重新生成 tests/manifest.json（增删文件后必须先跑）")
    ap.add_argument("--json", action="store_true", help="只输出 JSON")
    args = ap.parse_args(argv)

    if args.write_manifest:
        ok, detail = write_manifest()
        print(json.dumps({"ok": ok, "detail": detail}, ensure_ascii=False, indent=2))
        return 0 if ok else 1

    if args.package_check:
        ok, detail = package_check(args.package_check)
        print(json.dumps({"ok": ok, "detail": detail}, ensure_ascii=False, indent=2))
        return 0 if ok else 1

    if args.online:
        ok, detail = online_smoke()
        print(json.dumps({"ok": ok, "detail": detail}, ensure_ascii=False, indent=2))
        return 0 if ok else 1

    if args.quick:
        checks = [c for c in CHECKS if c.group == "core"]
    elif args.arch:
        checks = [c for c in CHECKS if c.group in ("arch", "consistency")]
    else:
        checks = CHECKS

    results = [c.run() for c in checks]
    failed = [r for r in results if not r["ok"]]

    if args.json:
        print(json.dumps({"ok": not failed, "passed": len(results) - len(failed),
                          "total": len(results), "results": results},
                         ensure_ascii=False, indent=2))
    else:
        for r in results:
            print(f"[{'OK  ' if r['ok'] else 'FAIL'}] {r['id']:>2}. {r['name']}")
            print(f"        {r['detail']}")
        print()
        print(f"自检 {len(results) - len(failed)}/{len(results)} 通过"
              + ("" if not failed else f"，失败: {[r['id'] for r in failed]}"))
    return 0 if not failed else 1


if __name__ == "__main__":
    sys.exit(main())
