# -*- coding: utf-8 -*-
"""后台编排测试：实例隔离、解锁命令、结果新鲜度、重试预算、退出码、压测。

全部离线：item_executor / unlock_runner 均为桩函数，不发网络请求、不启浏览器。
"""
from __future__ import annotations

import json
import os
import subprocess
import sys
import threading
import time
from pathlib import Path

import pytest

from ysb import batch, config
from ysb.errors import AuthRequired, CaptchaRequired

TOKEN = "CP2/0cQEIAEqBTEzLjUyMgX/////BzoFMTMuNTI6BTEzLjUyQh"


def _raw(wid="W1"):
    return {"wholesaleid": wid, "drugname": "样本", "priceToken": TOKEN}


class FakeClient:
    def price_view(self, row):
        from ysb.price import PriceDecoder
        return PriceDecoder().decode_row(row)

    def detail(self, wid):
        return {"ok": True, "code": "40001", "data": {"price": "1.00"}}


@pytest.fixture
def patch_client(monkeypatch):
    monkeypatch.setattr(batch, "make_client", lambda path=None: FakeClient())
    monkeypatch.setattr(batch.inquiry, "make_client", lambda path=None: FakeClient())


# ── 实例隔离 ─────────────────────────────────────────────────────────────
def test_build_instances_single_keeps_base_dirs():
    cfgs = batch.build_instances(1, credential="/tmp/c.json",
                                 profile_base="/tmp/prof", runtime_base="/tmp/rt")
    assert len(cfgs) == 1
    # 路径统一 resolve 成绝对路径，单实例不加实例后缀
    assert Path(cfgs[0].profile_dir) == Path("/tmp/prof").resolve()
    assert Path(cfgs[0].runtime_dir) == Path("/tmp/rt").resolve()
    assert cfgs[0].port == config.PORT_BASE


def test_build_instances_multi_isolates():
    cfgs = batch.build_instances(3, credential="/tmp/c.json",
                                 profile_base="/tmp/prof", runtime_base="/tmp/rt")
    assert [c.port for c in cfgs] == [config.PORT_BASE,
                                      config.PORT_BASE + 1,
                                      config.PORT_BASE + 2]
    assert len({c.profile_dir for c in cfgs}) == 3
    assert len({c.runtime_dir for c in cfgs}) == 3
    for i, c in enumerate(cfgs):
        assert c.profile_dir.endswith(f"_{i}")
        assert c.runtime_dir.endswith(f"instance_{i}")


def test_build_instances_rejects_zero():
    with pytest.raises(ValueError):
        batch.build_instances(0)


def test_build_instances_credentials_count():
    with pytest.raises(ValueError):
        batch.build_instances(3, credentials="/a.json,/b.json")
    cfgs = batch.build_instances(2, credentials="/a.json")
    assert len({c.cred_path for c in cfgs}) == 1, "单凭证应复制给所有实例"
    cfgs = batch.build_instances(2, credentials="/a.json,/b.json")
    assert len({c.cred_path for c in cfgs}) == 2


# ── 解锁命令 ─────────────────────────────────────────────────────────────
def test_unlock_cmd_has_required_params():
    cfg = batch.build_instances(1, credential="/tmp/c.json")[0]
    cmd = batch._unlock_cmd(cfg)
    assert cmd[0].endswith("python.exe") or "python" in cmd[0]
    assert str(batch.UNLOCK_SCRIPT) in cmd
    for flag in ("--profile-dir", "--port", "--runtime-dir",
                 "--credential", "--sync-credential", "--login-timeout"):
        assert flag in cmd, f"缺少 {flag}"
    assert "--headless" not in cmd
    assert "--store-id" not in cmd


def test_unlock_cmd_passes_store_when_set():
    cfg = batch.build_instances(1, credential="/tmp/c.json",
                               store_id=123, store_title="门店", address="地址",
                               user="u", headless=True)[0]
    cmd = batch._unlock_cmd(cfg)
    assert "--headless" in cmd
    assert cmd[cmd.index("--store-id") + 1] == "123"
    assert cmd[cmd.index("--store-title") + 1] == "门店"
    assert cmd[cmd.index("--address") + 1] == "地址"
    assert cmd[cmd.index("--user") + 1] == "u"


def test_unlock_cmd_matches_unlock_script_options():
    """batch 组装的参数必须与 scripts/unlock.py 实际支持的参数一致。"""
    import re
    src = Path(batch.UNLOCK_SCRIPT).read_text(encoding="utf-8")
    supported = set(re.findall(r"""add_argument\(\s*["'](--[A-Za-z0-9][A-Za-z0-9-]*)["']""", src))
    cfg = batch.build_instances(1, credential="/tmp/c.json", store_id=1,
                               store_title="t", address="a", user="u", headless=True)[0]
    used = {a for a in batch._unlock_cmd(cfg) if a.startswith("--")}
    assert used <= supported, f"batch 用了 unlock.py 不支持的参数: {used - supported}"


# ── D-10：结果文件新鲜度 ─────────────────────────────────────────────────
class _Proc:
    returncode = 0
    stdout = ""
    stderr = ""


def test_unlock_subprocess_clears_stale_result(tmp_path, monkeypatch):
    rt = tmp_path / "rt"
    rt.mkdir()
    stale = rt / "unlock_result.json"
    stale.write_text(json.dumps({"verdict": {"ok": True}}), encoding="utf-8")

    cfg = batch.build_instances(1, credential="/tmp/c.json",
                               runtime_base=str(rt))[0]
    monkeypatch.setattr(batch.subprocess, "run", lambda *a, **kw: _Proc())

    res = batch.unlock_subprocess(cfg)
    assert res["ok"] is False, "子进程未写结果时，残留的旧 ok=true 不得被当成本次成功"
    assert not stale.exists()


def test_unlock_subprocess_reads_fresh_result(tmp_path, monkeypatch):
    rt = tmp_path / "rt"
    rt.mkdir()
    cfg = batch.build_instances(1, credential="/tmp/c.json",
                               runtime_base=str(rt))[0]

    def fake_run(cmd, **kw):
        (rt / "unlock_result.json").write_text(
            json.dumps({"verdict": {"ok": True, "reason": None}}), encoding="utf-8")
        return _Proc()

    monkeypatch.setattr(batch.subprocess, "run", fake_run)
    res = batch.unlock_subprocess(cfg)
    assert res["ok"] is True
    assert res["verdict"]["ok"] is True


def test_unlock_subprocess_timeout(tmp_path, monkeypatch):
    cfg = batch.build_instances(1, credential="/tmp/c.json",
                               runtime_base=str(tmp_path))[0]

    def boom(*a, **kw):
        raise subprocess.TimeoutExpired(cmd="x", timeout=1)

    monkeypatch.setattr(batch.subprocess, "run", boom)
    res = batch.unlock_subprocess(cfg)
    assert res["ok"] is False and res["error"] == "unlock_timeout"


def test_unlock_subprocess_launch_failure(tmp_path, monkeypatch):
    cfg = batch.build_instances(1, credential="/tmp/c.json",
                               runtime_base=str(tmp_path))[0]

    def boom(*a, **kw):
        raise OSError("no such file")

    monkeypatch.setattr(batch.subprocess, "run", boom)
    res = batch.unlock_subprocess(cfg)
    assert res["ok"] is False and res["error"].startswith("unlock_launch_failed")


# ── P9-C：缺依赖 / 未产出结果时必须给可操作原因，不能让上层报 unknown ────
def test_unlock_subprocess_env_missing_hint(tmp_path, monkeypatch):
    cfg = batch.build_instances(1, credential="/tmp/c.json",
                               runtime_base=str(tmp_path))[0]

    class _P:
        returncode = 2
        stdout = ""
        stderr = "风控解锁不可用：缺少 patchright 依赖。"

    monkeypatch.setattr(batch.subprocess, "run", lambda *a, **kw: _P())
    res = batch.unlock_subprocess(cfg)
    assert res["ok"] is False
    assert "patchright" in res["error"]
    assert "pip install" in res["error"]


def test_unlock_subprocess_no_result_reports_error(tmp_path, monkeypatch):
    cfg = batch.build_instances(1, credential="/tmp/c.json",
                               runtime_base=str(tmp_path))[0]

    class _P:
        returncode = 1
        stdout = ""
        stderr = "boom"

    monkeypatch.setattr(batch.subprocess, "run", lambda *a, **kw: _P())
    res = batch.unlock_subprocess(cfg)
    assert res["ok"] is False
    assert res.get("error"), "未产出结果时必须给 error，否则上层只能报 unknown"
    assert "returncode=1" in res["error"]


def test_unlock_script_missing_patchright_gives_install_hint():
    """缺 patchright 时 unlock.py 必须给安装指引并以退出码 2 结束。"""
    import textwrap
    code = textwrap.dedent('''
        import os, runpy, sys
        sys.modules["patchright"] = None
        sys.argv = ["unlock.py", "--help"]
        try:
            runpy.run_path(os.environ["UNLOCK_SCRIPT"], run_name="__main__")
        except SystemExit as exc:
            print("EXITCODE", exc.code)
    ''')
    env = dict(os.environ)
    env["UNLOCK_SCRIPT"] = str(batch.UNLOCK_SCRIPT)
    env["PYTHONIOENCODING"] = "utf-8"
    r = subprocess.run([sys.executable, "-B", "-c", code], capture_output=True,
                       text=True, encoding="utf-8", errors="replace",
                       env=env, timeout=120)
    assert "pip install patchright" in r.stderr, r.stderr[-400:]
    assert "EXITCODE 2" in r.stdout, r.stdout[-200:]


# ── 任务文件 ─────────────────────────────────────────────────────────────
def test_load_tasks_object_form(tmp_path):
    p = tmp_path / "t.json"
    p.write_text(json.dumps({
        "items": [{"variety": "A", "pages": 2, "sort": "销量"},
                  "B",
                  {"keyword": "C"}],
        "pages": 1, "with_detail": True, "workers": 8,
    }), encoding="utf-8")
    items, defaults = batch.load_tasks(p)
    assert [i["variety"] for i in items] == ["A", "B", "C"]
    assert items[0]["pages"] == 2 and items[0]["sort"] == "销量"
    assert defaults["with_detail"] is True and defaults["workers"] == 8


def test_load_tasks_bare_array(tmp_path):
    p = tmp_path / "t.json"
    p.write_text(json.dumps(["A", "B"]), encoding="utf-8")
    items, defaults = batch.load_tasks(p)
    assert [i["variety"] for i in items] == ["A", "B"]
    assert defaults == {}


def test_load_tasks_rejects_missing_variety(tmp_path):
    p = tmp_path / "t.json"
    p.write_text(json.dumps({"items": [{"foo": 1}]}), encoding="utf-8")
    with pytest.raises(ValueError):
        batch.load_tasks(p)


def test_load_tasks_tolerates_bom(tmp_path):
    p = tmp_path / "t.json"
    p.write_text(json.dumps({"items": ["A"]}), encoding="utf-8-sig")
    assert batch.load_tasks(p)[0][0]["variety"] == "A"


# ── process_instance ─────────────────────────────────────────────────────
def _cfg(tmp_path, **kw):
    return batch.build_instances(1, credential="/tmp/c.json",
                                 runtime_base=str(tmp_path), **kw)[0]


def _ok_executor(wid_prefix=""):
    def ex(cfg, it, defaults):
        return {"variety": it["variety"], "searchkey": it["variety"],
                "rows": [{"raw": _raw(f"{wid_prefix}{it['variety']}"),
                          "page": 1, "rank": 1}],
                "total_page": 1, "state_value": "", "button_list": []}
    return ex


def test_process_instance_happy_path(tmp_path, patch_client):
    cfg = _cfg(tmp_path)
    res = batch.process_instance(cfg, [(0, {"variety": "A"})], {},
                                 item_executor=_ok_executor())
    assert len(res["rows"]) == 1
    assert res["errors"] == []
    assert res["needs_login"] is False
    assert res["unlock_attempts"] == 0


def test_process_instance_retries_only_failed_items(tmp_path, patch_client):
    cfg = _cfg(tmp_path)
    calls = {"n": 0}
    failed_once = {"A"}

    def ex(cfg, it, defaults):
        if it["variety"] in failed_once:
            failed_once.discard(it["variety"])
            raise CaptchaRequired("40060", "风控")
        return {"variety": it["variety"], "searchkey": it["variety"],
                "rows": [{"raw": _raw(it["variety"]), "page": 1, "rank": 1}],
                "total_page": 1, "state_value": "", "button_list": []}

    unlock_calls = []

    def runner(c):
        unlock_calls.append(1)
        return {"ok": True, "verdict": {"ok": True}}

    res = batch.process_instance(cfg, [(0, {"variety": "A"}), (1, {"variety": "B"})],
                                 {}, item_executor=ex, unlock_runner=runner)
    assert len(unlock_calls) == 1
    assert len(res["rows"]) == 2, "解锁后只重试失败品种，最终两行都应成功"
    assert res["unlock_attempts"] == 1


def test_process_instance_unlock_budget_is_instance_level(tmp_path, patch_client):
    """D-11：预算实例级累计，用尽后不再解锁。"""
    cfg = _cfg(tmp_path)
    unlock_calls = []

    def ex(cfg, it, defaults):
        raise CaptchaRequired("40060", "风控")

    def runner(c):
        unlock_calls.append(1)
        return {"ok": True, "verdict": {"ok": True}}

    res = batch.process_instance(cfg, [(0, {"variety": "A"})], {},
                                 item_executor=ex, unlock_runner=runner,
                                 max_unlock_retries=2)
    assert len(unlock_calls) == 2, "实例级预算为 2，不随轮次重置"
    assert res["errors"][0]["error"] == "unlock_retry_exhausted"


def test_process_instance_records_unlock_failure_reason(tmp_path, patch_client):
    cfg = _cfg(tmp_path)

    def ex(cfg, it, defaults):
        raise CaptchaRequired("40060", "风控")

    def runner(c):
        return {"ok": False, "verdict": {"ok": False, "reason": "no_40060"}}

    res = batch.process_instance(cfg, [(0, {"variety": "A"})], {},
                                 item_executor=ex, unlock_runner=runner)
    assert res["errors"][0]["kind"] == "captcha"
    assert "no_40060" in res["errors"][0]["error"]


def test_process_instance_auth_not_retried(tmp_path, patch_client):
    cfg = _cfg(tmp_path)
    unlock_calls = []

    def ex(cfg, it, defaults):
        raise AuthRequired("40020", "需登录")

    res = batch.process_instance(cfg, [(0, {"variety": "A"})], {},
                                 item_executor=ex,
                                 unlock_runner=lambda c: unlock_calls.append(1))
    assert res["needs_login"] is True
    assert res["errors"][0]["kind"] == "auth"
    assert unlock_calls == [], "40020 不得触发解锁"


def test_process_instance_network_retry(tmp_path, patch_client):
    cfg = _cfg(tmp_path)
    attempts = {"n": 0}

    def ex(cfg, it, defaults):
        attempts["n"] += 1
        if attempts["n"] < 3:
            raise RuntimeError("connection reset")
        return {"variety": "A", "searchkey": "A",
                "rows": [{"raw": _raw(), "page": 1, "rank": 1}],
                "total_page": 1, "state_value": "", "button_list": []}

    res = batch.process_instance(cfg, [(0, {"variety": "A"})], {},
                                 item_executor=ex, network_retries=2)
    assert attempts["n"] == 3
    assert res["errors"] == []


def test_process_instance_detail_40020_sets_needs_login(tmp_path, patch_client, monkeypatch):
    """D-12 + P10-A：详情阶段登录失效必须上报，且错误条目要能定位品种。"""
    cfg = _cfg(tmp_path)

    class _AuthDetailClient(FakeClient):
        def detail(self, wid):
            return {"ok": False, "code": "40020", "message": "需登录", "data": {}}

    monkeypatch.setattr(batch, "make_client", lambda path=None: _AuthDetailClient())

    res = batch.process_instance(cfg, [(0, {"variety": "三金片", "searchkey": "三金片"})],
                                 {"with_detail": True},
                                 item_executor=_ok_executor(wid_prefix=""),
                                 unlock_runner=lambda c: {"ok": True})
    assert res["needs_login"] is True
    auth = [e for e in res["errors"] if e["kind"] == "auth"]
    assert auth, "详情 40020 必须写 errors"
    assert auth[0]["variety"] == "三金片", "错误条目要能定位品种"
    assert auth[0]["line"] == 1


def test_process_instance_detail_giveup_records_errors(tmp_path, monkeypatch):
    """P10-A：详情 40060 解锁放弃后必须写 errors —— 否则把数据缺失伪装成成功导出。"""
    cfg = _cfg(tmp_path)

    class _CaptchaDetailClient(FakeClient):
        def detail(self, wid):
            return {"ok": False, "code": "40060", "message": "需要前端行为验证", "data": {}}

    monkeypatch.setattr(batch, "make_client",
                        lambda path=None: _CaptchaDetailClient())

    res = batch.process_instance(
        cfg, [(0, {"variety": "三金片", "searchkey": "三金片"})],
        {"with_detail": True},
        item_executor=_ok_executor(),
        unlock_runner=lambda c: {"ok": False, "verdict": {"reason": "no_40060"}},
        max_unlock_retries=1)

    det = [e for e in res["errors"] if e.get("wholesaleid")]
    assert det, "详情解锁放弃必须留下可定位的错误条目"
    assert all(e["variety"] == "三金片" for e in det)
    assert all(e["line"] == 1 for e in det)
    assert all(e["kind"] == "captcha" and e["unlock_ok"] is False for e in det)
    assert res["errors"], "详情全丢时 partial 必须为真（不得伪装成功）"


def test_cred_lock_is_per_path():
    a = batch._cred_lock("/tmp/a.json")
    b = batch._cred_lock("/tmp/a.json")
    c = batch._cred_lock("/tmp/b.json")
    assert a is b
    assert a is not c


# ── run_pipeline ─────────────────────────────────────────────────────────
def test_run_pipeline_preserves_original_order(tmp_path, patch_client):
    items = [{"variety": f"V{i}"} for i in range(10)]
    cfgs = batch.build_instances(3, credential="/tmp/c.json",
                                 runtime_base=str(tmp_path))
    report = batch.run_pipeline(items, cfgs, {}, workers=2,
                                item_executor=_ok_executor())
    assert [r["variety"] for r in report["rows"]] == [f"V{i}" for i in range(10)]
    assert report["stats"]["instances"] == 3
    assert report["stats"]["partial"] is False


def test_run_pipeline_round_robin_sharding(tmp_path, patch_client):
    items = [{"variety": f"V{i}"} for i in range(6)]
    cfgs = batch.build_instances(3, credential="/tmp/c.json",
                                 runtime_base=str(tmp_path))
    seen = []

    def ex(cfg, it, defaults):
        seen.append((cfg.index, it["variety"]))
        return {"variety": it["variety"], "searchkey": it["variety"],
                "rows": [], "total_page": 1, "state_value": "", "button_list": []}

    batch.run_pipeline(items, cfgs, {}, workers=1, item_executor=ex)
    by_instance = {}
    for idx, v in seen:
        by_instance.setdefault(idx, []).append(v)
    assert by_instance[0] == ["V0", "V3"]
    assert by_instance[1] == ["V1", "V4"]
    assert by_instance[2] == ["V2", "V5"]


def test_run_pipeline_stats_unlock_attempts_consistent(tmp_path, patch_client):
    """D-11 附带：stats.unlock_attempts 口径与实际解锁次数一致。"""
    # 2 个品种 + 2 个实例 → 每个实例各分到 1 个品种
    items = [{"variety": "A"}, {"variety": "B"}]
    cfgs = batch.build_instances(2, credential="/tmp/c.json",
                                 runtime_base=str(tmp_path))

    def ex(cfg, it, defaults):
        raise CaptchaRequired("40060", "风控")

    report = batch.run_pipeline(items, cfgs, {}, workers=1, item_executor=ex,
                                unlock_runner=lambda c: {"ok": False,
                                                         "verdict": {"reason": "x"}},
                                max_unlock_retries=2)
    assert report["stats"]["unlock_attempts"] == len(report["unlock_logs"])
    # 解锁失败即终止本实例重试，不会耗尽预算：每实例恰好 1 次
    assert report["stats"]["unlock_attempts"] == 2
    assert all(e["error"].startswith("unlock_failed") for e in report["errors"])


def test_run_pipeline_needs_login_propagates(tmp_path, patch_client):
    items = [{"variety": "A"}]
    cfgs = batch.build_instances(1, credential="/tmp/c.json",
                                 runtime_base=str(tmp_path))

    def ex(cfg, it, defaults):
        raise AuthRequired("40020", "x")

    report = batch.run_pipeline(items, cfgs, {}, workers=1, item_executor=ex)
    assert report["needs_login"] is True
    assert report["stats"]["needs_login"] is True


def test_run_pipeline_rejects_no_instances():
    with pytest.raises(ValueError):
        batch.run_pipeline([], [], {})


# ── 压测 ─────────────────────────────────────────────────────────────────
def test_stress_200_items_4_instances(tmp_path, patch_client):
    items = [{"variety": f"V{i}"} for i in range(200)]
    cfgs = batch.build_instances(4, credential="/tmp/c.json",
                                 runtime_base=str(tmp_path))
    t0 = time.time()
    report = batch.run_pipeline(items, cfgs, {}, workers=4,
                                item_executor=_ok_executor())
    assert report["stats"]["items"] == 200
    assert report["stats"]["rows"] == 200
    assert report["stats"]["errors"] == 0
    assert [r["variety"] for r in report["rows"]] == [f"V{i}" for i in range(200)]
    assert time.time() - t0 < 60


def test_stress_1000_items_6_instances(tmp_path, patch_client):
    items = [{"variety": f"V{i}"} for i in range(1000)]
    cfgs = batch.build_instances(6, credential="/tmp/c.json",
                                 runtime_base=str(tmp_path))
    report = batch.run_pipeline(items, cfgs, {}, workers=6,
                                item_executor=_ok_executor())
    assert report["stats"]["rows"] == 1000
    assert report["stats"]["errors"] == 0


def test_concurrent_cred_lock_serializes(tmp_path, patch_client):
    """同凭证解锁必须串行。"""
    cfg = _cfg(tmp_path)
    order = []
    active = {"n": 0}
    guard = threading.Lock()

    def runner(c):
        with guard:
            active["n"] += 1
            assert active["n"] == 1, "同凭证解锁出现并发"
        order.append("start")
        time.sleep(0.02)
        order.append("end")
        with guard:
            active["n"] -= 1
        return {"ok": True, "verdict": {"ok": True}}

    def ex(cfg, it, defaults):
        raise CaptchaRequired("40060", "x")

    threads = [
        threading.Thread(target=batch.process_instance,
                         args=(cfg, [(i, {"variety": f"V{i}"})], {}),
                         kwargs={"item_executor": ex, "unlock_runner": runner,
                                 "max_unlock_retries": 1})
        for i in range(4)
    ]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    assert order.count("start") == order.count("end")
