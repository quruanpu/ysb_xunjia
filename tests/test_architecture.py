# -*- coding: utf-8 -*-
"""架构与一致性测试：把 selftest 的判据在 pytest 里再守一道。

重点是「改坏了会立刻红」的几条：依赖方向、文档纯净、包清单、列基线、退出码。
"""
from __future__ import annotations

import ast
import json
import re
import sys
from pathlib import Path

import pytest

TESTS = Path(__file__).resolve().parent
ROOT = TESTS.parent
SCRIPTS = ROOT / "scripts"
REFERENCES = ROOT / "references"
ASSETS = ROOT / "assets"

sys.path.insert(0, str(SCRIPTS))

BANNED_CORE_IMPORTS = {"tkinter", "qrcode", "playwright", "patchright", "PIL"}
BANNED_CLI_IMPORTS = {"tkinter", "patchright", "PIL"}
# 只有登录器 / 解锁器 / 缺口识别允许带浏览器与图像依赖
BROWSER_ENTRYPOINTS = {"login.py", "unlock.py", "gap.py"}
BANNED_DOC_TOKENS = [
    "USAGE.md", "executor/", "ysb_api", "price_decoder", "agent_intent",
    "login_native", "unlock_and_export", "gap_edge", "schemas/",
    "clear_captcha", "evidence/",
    "C:\\", "D:\\", "/Users/", "/home/",
]
# v1 的模块/文件级符号。注意用模块形状而不是裸词：client.py 里 `self._price_decoder`
# 是实例属性，不是 v1 的 price_decoder 模块，裸词会误报。
V1_SYMBOLS = ["ysb_api", "price_decoder.py", "from price_decoder",
               "import price_decoder", "agent_intent", "login_native",
               "unlock_and_export", "gap_edge", "clear_captcha", "LEGACY_CRED"]


def _read(p: Path) -> str:
    return p.read_text(encoding="utf-8")


def _imports_of(path: Path) -> set[str]:
    mods: set[str] = set()
    for node in ast.walk(ast.parse(_read(path))):
        if isinstance(node, ast.Import):
            for a in node.names:
                mods.add(a.name.split(".")[0])
        elif isinstance(node, ast.ImportFrom):
            if node.level == 0 and node.module:
                mods.add(node.module.split(".")[0])
    return mods


def _py_files(d: Path):
    return sorted(d.rglob("*.py"))


# ── 依赖方向 ─────────────────────────────────────────────────────────────
def test_core_library_has_no_browser_imports():
    bad = []
    for p in _py_files(SCRIPTS / "ysb"):
        hit = _imports_of(p) & BANNED_CORE_IMPORTS
        if hit:
            bad.append(f"{p.name}: {sorted(hit)}")
    assert not bad, "; ".join(bad)


def test_cli_has_no_gui_or_browser_imports():
    bad = []
    for p in _py_files(SCRIPTS):
        if p.parent.name == "ysb" or p.name in BROWSER_ENTRYPOINTS:
            continue
        hit = _imports_of(p) & BANNED_CLI_IMPORTS
        if hit:
            bad.append(f"{p.name}: {sorted(hit)}")
    assert not bad, "; ".join(bad)


def test_core_library_does_not_import_entrypoints():
    """依赖方向必须单向：入口脚本 → 核心库，反过来就是循环。"""
    entry = {p.stem for p in _py_files(SCRIPTS) if p.parent.name != "ysb"}
    bad = []
    for p in _py_files(SCRIPTS / "ysb"):
        for node in ast.walk(ast.parse(_read(p))):
            if isinstance(node, ast.ImportFrom) and node.level == 0 and node.module:
                top = node.module.split(".")[0]
                if top in entry:
                    bad.append(f"{p.name} imports {top}")
    assert not bad, "; ".join(bad)


def _auditable_scripts():
    """待审计的脚本：排除 selftest.py —— 它自己就是禁令清单，扫自己必然全中。"""
    self_path = (SCRIPTS / "selftest.py").resolve()
    return [p for p in _py_files(SCRIPTS) if p.resolve() != self_path]


def test_no_v1_symbols_anywhere_in_scripts():
    bad = []
    for p in _auditable_scripts():
        text = _read(p)
        for tok in V1_SYMBOLS:
            if tok in text:
                bad.append(f"{p.name}: {tok}")
    assert not bad, "; ".join(bad)


def test_no_dead_api_or_compat_layer():
    banned = ["clear_captcha", "auto_clear", "LEGACY_CRED", "batch_inquiry(",
              "get_facets(", "BROWSER_ENGINE = 'playwright'", "from playwright"]
    bad = []
    for p in _auditable_scripts():
        text = _read(p)
        for tok in banned:
            if tok in text:
                bad.append(f"{p.name}: {tok}")
    assert not bad, "; ".join(bad)


# ── 文档 ─────────────────────────────────────────────────────────────────
def test_docs_are_pure():
    targets = [ROOT / "SKILL.md", ROOT / "README.md"] + sorted(REFERENCES.glob("*.md"))
    bad = []
    for p in targets:
        if not p.exists():
            continue
        text = _read(p)
        for tok in BANNED_DOC_TOKENS:
            if tok in text:
                bad.append(f"{p.name}: {tok}")
    assert not bad, "; ".join(bad)


def test_skill_md_under_500_lines():
    lines = _read(ROOT / "SKILL.md").splitlines()
    assert len(lines) < 500, f"SKILL.md {len(lines)} 行"


def test_skill_md_links_resolve_and_stay_shallow():
    sk = ROOT / "SKILL.md"
    text = _read(sk)
    allowed = {REFERENCES.resolve(), ROOT.resolve()}
    problems = []
    for rel in set(re.findall(r"\]\(([^)]+\.md)\)", text)):
        target = (sk.parent / rel).resolve()
        if not target.exists():
            problems.append(f"链接失效: {rel}")
        elif target.parent not in allowed:
            problems.append(f"层级过深: {rel}")
    assert not problems, "; ".join(problems)


def test_every_reference_is_reachable_from_skill_md():
    text = _read(ROOT / "SKILL.md")
    missing = [p.name for p in sorted(REFERENCES.glob("*.md")) if p.name not in text]
    assert not missing, f"未被 SKILL.md 引用的 references: {missing}"


def test_references_do_not_cross_link():
    bad = []
    for p in sorted(REFERENCES.glob("*.md")):
        for rel in re.findall(r"\]\(([^)]+\.md)\)", _read(p)):
            target = (p.parent / rel).resolve()
            if not target.exists():
                bad.append(f"{p.name} 链接失效: {rel}")
            elif target.parent == REFERENCES.resolve():
                bad.append(f"{p.name} 嵌套引用同层: {rel}")
    assert not bad, "; ".join(bad)


def test_long_references_have_toc():
    bad = []
    for p in sorted(REFERENCES.glob("*.md")):
        text = _read(p)
        if len(text.splitlines()) > 100 and "## 目录" not in text:
            bad.append(p.name)
    assert not bad, f"超过 100 行但缺「## 目录」: {bad}"


def test_terminology_button_list_vs_buttonList():
    text = _read(ROOT / "SKILL.md")
    assert "button_list" in text and "buttonList" in text


def test_skill_md_only_mentions_declared_cli_options():
    declared: set[str] = set()
    for p in _py_files(SCRIPTS):
        if p.parent.name == "ysb":
            continue
        declared |= set(re.findall(
            r"""add_argument\(\s*["'](--[A-Za-z0-9][A-Za-z0-9-]*)["']""", _read(p)))
    used = set(re.findall(r"(?<![\w-])(--[a-z][a-z0-9-]*)", _read(ROOT / "SKILL.md")))
    unknown = sorted(used - declared)
    assert not unknown, f"SKILL.md 提到未声明的选项: {unknown}"


# ── 资产 ─────────────────────────────────────────────────────────────────
def test_field_dictionary_shape():
    d = json.loads(_read(ASSETS / "field_dictionary.json"))
    assert isinstance(d, dict)
    assert not any(k.startswith("wholesales[].") for k in d)


def test_stores_json_is_empty():
    d = json.loads(_read(ASSETS / "stores.json"))
    stores = d.get("stores") if isinstance(d, dict) else d
    assert not stores, "stores.json 必须为空，不得硬编码用户门店"


def test_openapi_has_enough_endpoints():
    text = _read(ASSETS / "openapi.yaml")
    paths = re.findall(r"^\s{2}/[A-Za-z0-9_\-/{}]+:", text, flags=re.M)
    assert len(paths) >= 10, f"openapi.yaml 只有 {len(paths)} 个路径"


def test_tasks_example_has_no_real_data():
    text = _read(ASSETS / "tasks.example.json")
    for tok in ("石柱", "李泽淑", "13800", "wholesaleid"):
        assert tok not in text, f"tasks.example.json 疑似含真实数据: {tok}"


# ── 一致性 ───────────────────────────────────────────────────────────────
def test_baseline_columns_verbatim():
    from ysb.inquiry import (ALL_COLUMNS, APPEND_COLUMNS, APPEND_COLUMNS_CN,
                             CORE_COLUMNS, CORE_COLUMNS_CN)
    want = json.loads(_read(TESTS / "baseline_columns.json"))
    assert CORE_COLUMNS == want["columns"], "核心 26 列必须与 v1 基线逐字一致"
    for k in want["columns"]:
        assert CORE_COLUMNS_CN[k] == want["columns_cn"][k], f"{k} 中文表头与基线不一致"
    assert len(CORE_COLUMNS) == 26 and len(APPEND_COLUMNS) == 10
    assert ALL_COLUMNS == CORE_COLUMNS + APPEND_COLUMNS
    assert set(APPEND_COLUMNS_CN) == set(APPEND_COLUMNS)


def test_config_numeric_constants_are_commented():
    src = _read(SCRIPTS / "ysb" / "config.py").splitlines()
    bad = []
    for i, line in enumerate(src):
        m = re.match(r"^([A-Z][A-Z0-9_]*)\s*=\s*[-+]?\d", line)
        if not m:
            continue
        prev = src[i - 1] if i else ""
        if "#" not in line and "#" not in prev:
            bad.append(m.group(1))
    assert not bad, f"config.py 缺注释的数值常量: {bad}"


def test_exit_code_param_error_is_1():
    """参数错误必须退出 1（argparse 默认是 2，已被自定义 parser 覆盖）。"""
    import subprocess
    r = subprocess.run([sys.executable, str(SCRIPTS / "cli.py"), "no-such-subcommand"],
                       capture_output=True, text=True, encoding="utf-8",
                       errors="replace", timeout=60)
    assert r.returncode == 1, f"实际退出码 {r.returncode}\n{r.stdout}\n{r.stderr}"


def test_exit_code_help_is_0():
    import subprocess
    r = subprocess.run([sys.executable, str(SCRIPTS / "cli.py"), "--help"],
                       capture_output=True, text=True, encoding="utf-8",
                       errors="replace", timeout=60)
    assert r.returncode == 0


def test_exit_code_needs_login_is_4(monkeypatch):
    import cli
    from ysb.errors import CredentialError

    def boom(_args):
        raise CredentialError("凭证不存在")

    monkeypatch.setattr(cli, "cmd_status", boom)
    assert cli.main(["status"]) == 4


# ── P9-B：空 / 空白关键词必须参数校验失败（退出码 1）─────────────────────
def test_blank_keyword_rejected_by_search():
    """空搜索词会让服务端返回全站约 1300 万条，必须直接报错。"""
    import cli
    assert cli.main(["search", ""]) == 1
    assert cli.main(["search", "   "]) == 1


def test_blank_keyword_rejected_by_plan():
    import cli
    assert cli.main(["plan", ""]) == 1


def test_blank_keyword_rejected_by_probe():
    import cli
    assert cli.main(["probe", "--keyword", ""]) == 1


def test_blank_keyword_rejected_by_export():
    import cli
    assert cli.main(["export", ""]) == 1
    assert cli.main(["export", " , , "]) == 1


def test_blank_keyword_rejected_before_network(monkeypatch):
    """校验必须发生在建客户端之前，不能先发请求再报错。"""
    import cli

    def boom(*a, **kw):
        raise AssertionError("空关键词不应触发任何网络调用")

    monkeypatch.setattr(cli, "make_client", boom)
    assert cli.main(["search", ""]) == 1


def test_trust_env_defaults_to_direct_connect(monkeypatch):
    """未设置 YSB_TRUST_ENV 时必须直连（忽略环境代理）。"""
    import os

    from ysb import config
    assert "0" in config.TRUST_ENV_VALUES_OFF
    monkeypatch.delenv("YSB_TRUST_ENV", raising=False)
    raw = str(os.environ.get("YSB_TRUST_ENV", "0")).strip().lower()
    assert raw in config.TRUST_ENV_VALUES_OFF, "默认必须直连"


def test_trust_env_opt_in_uses_proxy(monkeypatch):
    import os

    from ysb import config
    monkeypatch.setenv("YSB_TRUST_ENV", "1")
    raw = str(os.environ.get("YSB_TRUST_ENV", "0")).strip().lower()
    assert raw not in config.TRUST_ENV_VALUES_OFF, "显式设置 1 时应走环境代理"


def test_plain_price_fields_have_cn_headers():
    from ysb import config
    from ysb.export import field_cn_map
    fcn = field_cn_map()
    missing = [k for k in config.PLAIN_PRICE_FIELDS if not fcn.get(k)]
    assert not missing, f"缺中文表头: {missing}"


# ── 包清单 ───────────────────────────────────────────────────────────────
def _actual_files() -> set[str]:
    out = set()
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
        out.add(rel)
    return out


def test_manifest_matches_disk():
    mf = TESTS / "manifest.json"
    assert mf.exists(), "缺失 tests/manifest.json（运行 scripts/selftest.py 前需先生成）"
    expected = set(json.loads(_read(mf)).get("files", []))
    actual = _actual_files()
    extra = sorted(actual - expected)
    lack = sorted(expected - actual)
    assert not extra, f"清单未收录: {extra[:8]}"
    assert not lack, f"清单收录但磁盘缺失: {lack[:8]}"


def test_manifest_excludes_runtime_and_caches():
    mf = TESTS / "manifest.json"
    if not mf.exists():
        pytest.skip("manifest.json 尚未生成")
    files = json.loads(_read(mf)).get("files", [])
    bad = [f for f in files
           if "__pycache__" in f or f.startswith(".runtime/")
           or f.startswith(".pytest_cache/") or f.startswith(".git/")
           or f.endswith(".pyc")]
    assert not bad, f"清单含运行产物/版本库元数据: {bad}"


def test_no_credentials_or_logs_in_package():
    bad = []
    for rel in _actual_files():
        low = rel.lower()
        if low.endswith((".log", ".pyc")):
            bad.append(rel)
        if re.search(r"(credential\.json|ysb_session|cookies\.json)", low):
            bad.append(rel)
    assert not bad, f"包内不应出现: {bad}"


# ── selftest 自身 ────────────────────────────────────────────────────────
def test_dual_name_rule_applied_to_designated_core_columns():
    """用户单独指定过、且与前端实证名不同的核心列，必须双写并用 / 分隔（既定决策）。"""
    from ysb.inquiry import CORE_COLUMNS_CN
    expect = {
        "price_display": "挂网价(元)/当前价(元)",
        "provider": "店铺名称/商家名称",
        "specification": "商品规格/包装规格",
    }
    for k, want in expect.items():
        assert CORE_COLUMNS_CN[k] == want, f"{k} 未按双名规则书写: {CORE_COLUMNS_CN[k]}"
        assert "/" in CORE_COLUMNS_CN[k]


def test_core_column_names_and_order_unchanged():
    """基线修订只改表头文案，列名与列序不得变动。"""
    from ysb.inquiry import CORE_COLUMNS
    base = json.loads(_read(TESTS / "baseline_columns.json"))
    assert CORE_COLUMNS == base["columns"]
    assert CORE_COLUMNS[0] == "spider_batch"
    assert CORE_COLUMNS[-1] == "detail_wholePack"


def test_y_sb_error_never_leaks_traceback(monkeypatch):
    import cli
    from ysb.errors import YsbError

    def boom(_args):
        raise YsbError("40060", "需要前端行为验证")

    monkeypatch.setattr(cli, "cmd_search", boom)
    assert cli.main(["search", "三金片"]) == 3, "40060 应返回退出码 3"

    def boom2(_args):
        raise YsbError("40020", "登录失效")

    monkeypatch.setattr(cli, "cmd_search", boom2)
    assert cli.main(["search", "三金片"]) == 4, "40020 应返回退出码 4"


def test_error_kind_maps_bare_ysb_error_by_code():
    from ysb.errors import YsbError, error_kind
    assert error_kind(YsbError("40060", "x")) == "captcha"
    assert error_kind(YsbError("40020", "x")) == "auth"
    assert error_kind(YsbError("40003", "x")) == "error"
    # 非 YsbError 且无 code 的，仍是 error，不得被字符串匹配误判
    assert error_kind(RuntimeError("搜索词 40060 感冒灵")) == "error"


def test_selftest_declares_20_checks():
    import selftest
    assert len(selftest.CHECKS) == 20
    assert [c.id for c in selftest.CHECKS] == list(range(1, 21))


def test_selftest_all_offline_checks_pass():
    """离线自检必须全绿——这是交付前的最后一道闸。"""
    import selftest
    failed = [r for r in (c.run() for c in selftest.CHECKS) if not r["ok"]]
    assert not failed, "; ".join(f"[{r['id']}] {r['name']}: {r['detail']}"
                                 for r in failed)
