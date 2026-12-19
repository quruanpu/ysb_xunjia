# -*- coding: utf-8 -*-
"""多实例隔离测试。

分两层：
1) 离线层（默认跑）：3 个实例的 profile / 端口 / runtime 目录互不重叠，
   解锁结果与状态文件各写各的，跨实例不串。
2) 浏览器层（需 YSB_BROWSER_TEST=1）：用 patchright 同时拉起 3 个 Edge 持久化
   上下文，验证 user_data_dir 与调试端口互不干扰。P9 隔离实测时显式开启。
"""
from __future__ import annotations

import json
import os
import subprocess
import sys
import threading
from pathlib import Path

import pytest

from ysb import batch, config

N = 3


class _Proc:
    returncode = 0
    stdout = ""
    stderr = ""


# ── 离线层 ───────────────────────────────────────────────────────────────
def test_three_instances_fully_disjoint(tmp_path):
    cfgs = batch.build_instances(N, credential="/tmp/c.json",
                                 profile_base=str(tmp_path / "prof"),
                                 runtime_base=str(tmp_path / "rt"))
    assert len(cfgs) == N
    assert len({c.profile_dir for c in cfgs}) == N
    assert len({c.runtime_dir for c in cfgs}) == N
    assert len({c.port for c in cfgs}) == N
    # 端口连续且不与基线冲突
    assert [c.port for c in cfgs] == [config.PORT_BASE + i for i in range(N)]
    # 目录互不包含
    for a in cfgs:
        for b in cfgs:
            if a.index != b.index:
                assert not Path(a.runtime_dir).is_relative_to(Path(b.runtime_dir))


def test_unlock_results_do_not_cross_write(tmp_path, monkeypatch):
    cfgs = batch.build_instances(N, credential="/tmp/c.json",
                                 runtime_base=str(tmp_path))

    def fake_run(cmd, **kw):
        rt = Path(cmd[cmd.index("--runtime-dir") + 1])
        rt.mkdir(parents=True, exist_ok=True)
        idx = int(str(rt).rsplit("instance_", 1)[1])
        (rt / "unlock_result.json").write_text(
            json.dumps({"verdict": {"ok": True, "instance": idx}}), encoding="utf-8")
        return _Proc()

    monkeypatch.setattr(batch.subprocess, "run", fake_run)
    results = [batch.unlock_subprocess(c) for c in cfgs]
    for i, r in enumerate(results):
        assert r["ok"] is True
        assert r["verdict"]["instance"] == i, "实例读到了别人的解锁结果"


def test_concurrent_unlock_writes_stay_isolated(tmp_path, monkeypatch):
    cfgs = batch.build_instances(N, credential="/tmp/c.json",
                                 runtime_base=str(tmp_path))
    barrier = threading.Barrier(N)

    def fake_run(cmd, **kw):
        rt = Path(cmd[cmd.index("--runtime-dir") + 1])
        rt.mkdir(parents=True, exist_ok=True)
        idx = int(str(rt).rsplit("instance_", 1)[1])
        barrier.wait(timeout=10)          # 强制三路真正并发
        (rt / "unlock_result.json").write_text(
            json.dumps({"verdict": {"ok": True, "instance": idx}}), encoding="utf-8")
        return _Proc()

    monkeypatch.setattr(batch.subprocess, "run", fake_run)
    out: dict[int, dict] = {}

    def work(c):
        out[c.index] = batch.unlock_subprocess(c)

    ts = [threading.Thread(target=work, args=(c,)) for c in cfgs]
    for t in ts:
        t.start()
    for t in ts:
        t.join(timeout=30)

    assert len(out) == N
    for i, r in out.items():
        assert r["verdict"]["instance"] == i


def test_stale_result_cleared_per_instance(tmp_path, monkeypatch):
    """D-10：某个实例的残留结果不得影响另一个实例。"""
    cfgs = batch.build_instances(N, credential="/tmp/c.json",
                                 runtime_base=str(tmp_path))
    for c in cfgs:
        rt = Path(c.runtime_dir)
        rt.mkdir(parents=True, exist_ok=True)
        (rt / "unlock_result.json").write_text(
            json.dumps({"verdict": {"ok": True}}), encoding="utf-8")

    monkeypatch.setattr(batch.subprocess, "run", lambda *a, **kw: _Proc())
    for c in cfgs:
        assert batch.unlock_subprocess(c)["ok"] is False
        assert not (Path(c.runtime_dir) / "unlock_result.json").exists()


def test_shared_credential_serializes_across_instances(tmp_path, monkeypatch):
    """同凭证的多实例解锁必须串行，避免互相顶掉会话。"""
    cfgs = batch.build_instances(N, credential="/tmp/c.json",
                                 runtime_base=str(tmp_path))
    active = {"n": 0}
    peak = {"n": 0}
    guard = threading.Lock()

    def fake_run(cmd, **kw):
        with guard:
            active["n"] += 1
            peak["n"] = max(peak["n"], active["n"])
        try:
            import time
            time.sleep(0.05)
            rt = Path(cmd[cmd.index("--runtime-dir") + 1])
            rt.mkdir(parents=True, exist_ok=True)
            (rt / "unlock_result.json").write_text(
                json.dumps({"verdict": {"ok": True}}), encoding="utf-8")
            return _Proc()
        finally:
            with guard:
                active["n"] -= 1

    monkeypatch.setattr(batch.subprocess, "run", fake_run)

    def lock_and_unlock(cfg):
        with batch._cred_lock(cfg.cred_path):
            return batch.unlock_subprocess(cfg)

    ts = [threading.Thread(target=lock_and_unlock, args=(c,)) for c in cfgs]
    for t in ts:
        t.start()
    for t in ts:
        t.join(timeout=30)
    assert peak["n"] == 1, f"同凭证解锁出现并发，峰值 {peak['n']}"


def test_instance_credential_isolation(tmp_path):
    cfgs = batch.build_instances(2, credentials="/tmp/a.json,/tmp/b.json",
                                 runtime_base=str(tmp_path))
    assert cfgs[0].cred_path != cfgs[1].cred_path
    assert len({batch._cred_lock(c.cred_path) for c in cfgs}) == 2


def test_pipeline_rows_carry_no_instance_leak(tmp_path, monkeypatch):
    """多实例汇总后，行上不应残留实例内部字段。"""
    monkeypatch.setattr(batch, "make_client", lambda path=None: None)
    monkeypatch.setattr(batch.inquiry, "make_client", lambda path=None: None)

    from ysb.price import PriceDecoder

    class _C:
        def price_view(self, row):
            return PriceDecoder().decode_row(row)

    monkeypatch.setattr(batch, "make_client", lambda path=None: _C())
    monkeypatch.setattr(batch.inquiry, "make_client", lambda path=None: _C())

    def ex(cfg, it, defaults):
        return {"variety": it["variety"], "searchkey": it["variety"],
                "rows": [{"raw": {"wholesaleid": f"W{cfg.index}-{it['variety']}",
                                  "priceToken": "CP2/0cQEIAEqBTEzLjUyMgX/////"
                                                "BzoFMTMuNTI6BTEzLjUyQh"},
                          "page": 1, "rank": 1}],
                "total_page": 1, "state_value": "", "button_list": []}

    items = [{"variety": f"V{i}"} for i in range(6)]
    cfgs = batch.build_instances(N, credential="/tmp/c.json",
                                 runtime_base=str(tmp_path))
    report = batch.run_pipeline(items, cfgs, {}, workers=2, item_executor=ex)
    assert len(report["rows"]) == 6
    for r in report["rows"]:
        assert "instance" not in r
        assert "_raw" in r


# ── 浏览器层 ─────────────────────────────────────────────────────────────
@pytest.mark.skipif(os.environ.get("YSB_BROWSER_TEST") != "1",
                    reason="浏览器隔离实测较慢，需 YSB_BROWSER_TEST=1 显式开启（P9）")
def test_three_edge_contexts_isolated(tmp_path):
    """同时拉起 3 个 Edge 持久化上下文，验证 user_data_dir / 端口互不干扰。"""
    from patchright.sync_api import sync_playwright

    cfgs = batch.build_instances(N, credential="/tmp/c.json",
                                 profile_base=str(tmp_path / "prof"),
                                 runtime_base=str(tmp_path / "rt"))
    errors: list[str] = []
    done = threading.Barrier(N)

    def launch(cfg):
        try:
            with sync_playwright() as p:
                ctx = p.chromium.launch_persistent_context(
                    user_data_dir=cfg.profile_dir,
                    channel="msedge",
                    headless=True,
                    args=[f"--remote-debugging-port={cfg.port}",
                          "--no-first-run", "--disable-extensions"],
                )
                page = ctx.pages[0] if ctx.pages else ctx.new_page()
                page.goto("about:blank")
                page.evaluate("() => { window.localStorage.setItem('k', "
                              f"'{cfg.index}'); }}")
                got = page.evaluate("() => window.localStorage.getItem('k')")
                if got != str(cfg.index):
                    errors.append(f"instance {cfg.index} 读到了 {got}")
                ctx.close()
        except Exception as exc:                      # noqa: BLE001
            errors.append(f"instance {cfg.index}: {type(exc).__name__}: {exc}")
        finally:
            try:
                done.wait(timeout=60)
            except threading.BrokenBarrierError:
                pass

    ts = [threading.Thread(target=launch, args=(c,)) for c in cfgs]
    for t in ts:
        t.start()
    for t in ts:
        t.join(timeout=120)

    assert not errors, "; ".join(errors)
    for c in cfgs:
        assert Path(c.profile_dir).exists(), f"instance {c.index} 的 profile 未落盘"
