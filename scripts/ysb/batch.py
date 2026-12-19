# -*- coding: utf-8 -*-
"""后台批处理编排：并发询价 + 40060 自动解锁重试 + 多实例隔离。

设计约束：
  - 询价全程纯 HTTP；风控解锁只通过 subprocess 调 scripts/unlock.py
  - 多实例各自独立 credential / profile_dir / CDP port / runtime_dir，
    避免 profile 锁、端口、状态文件与切店会话互相污染
  - 40060 → 调解锁工具 → 只重试失败品种；40020 → 不重试，标记 needs_login
  - 解锁重试预算是实例级累计（不随轮次重置），避免放大风控触发面
  - 结果按原始任务顺序归位；报告不含任何 cookie/token 明文
"""
from __future__ import annotations

import argparse
import json
import os
import subprocess
import sys
import threading
import time
from concurrent.futures import ThreadPoolExecutor, as_completed
from dataclasses import dataclass
from pathlib import Path

from . import config
from .client import make_client
from .credential import default_path as default_credential_path
from .errors import error_kind
from . import inquiry

__all__ = [
    "InstanceConfig", "build_instances", "unlock_subprocess",
    "process_instance", "load_tasks", "run_pipeline", "main",
]

SKILL_ROOT = Path(__file__).resolve().parents[2]
UNLOCK_SCRIPT = SKILL_ROOT / "scripts" / "unlock.py"


@dataclass
class InstanceConfig:
    index: int
    cred_path: str
    profile_dir: str
    port: int
    runtime_dir: str
    headless: bool = False
    login_timeout: int = config.LOGIN_TIMEOUT_WORKER
    unlock_timeout: int = config.UNLOCK_TIMEOUT
    store_id: int | None = None
    store_title: str | None = None
    address: str | None = None
    user: str | None = None


def build_instances(n: int, credential: str | None = None,
                    credentials: str | None = None, *,
                    profile_base: str | None = None,
                    port_base: int = config.PORT_BASE,
                    runtime_base: str | None = None,
                    headless: bool = False,
                    login_timeout: int = config.LOGIN_TIMEOUT_WORKER,
                    unlock_timeout: int = config.UNLOCK_TIMEOUT,
                    store_id: int | None = None, store_title: str | None = None,
                    address: str | None = None,
                    user: str | None = None) -> list[InstanceConfig]:
    """生成多实例配置。不联网、不启动浏览器。"""
    if n < 1:
        raise ValueError("instances 必须 >= 1")
    base_cred = credential or str(default_credential_path())
    if credentials:
        creds = [x.strip() for x in credentials.split(",") if x.strip()]
        if len(creds) == 1:
            creds = creds * n
    else:
        creds = [base_cred] * n
    if len(creds) != n:
        raise ValueError("credentials 数量必须为 1 或等于 instances")

    temp = os.environ.get("TEMP") or os.environ.get("TMP") or "/tmp"
    prof_base = profile_base or os.path.join(temp, "ysb_captcha_unlock_edge")
    rt_base = Path(runtime_base) if runtime_base else (SKILL_ROOT / ".runtime" / "workers")

    out: list[InstanceConfig] = []
    for i in range(n):
        # 单实例沿用默认目录；多实例加后缀强制隔离（避免 profile 锁与状态文件互相覆盖）
        profile_dir = prof_base if n == 1 else f"{prof_base}_{i}"
        runtime_dir = (rt_base / f"instance_{i}") if n > 1 else rt_base
        out.append(InstanceConfig(
            index=i,
            cred_path=os.path.abspath(creds[i]),
            profile_dir=os.path.abspath(profile_dir),
            port=int(port_base) + i,
            # runtime_dir 同样取绝对路径：unlock.py 是子进程，驱动器相对路径会随 CWD 漂移
            runtime_dir=os.path.abspath(str(runtime_dir)),
            headless=bool(headless),
            login_timeout=int(login_timeout),
            unlock_timeout=int(unlock_timeout),
            store_id=store_id, store_title=store_title,
            address=address, user=user,
        ))
    return out


def _unlock_cmd(cfg: InstanceConfig) -> list[str]:
    cmd = [
        sys.executable, str(UNLOCK_SCRIPT),
        "--profile-dir", cfg.profile_dir,
        "--port", str(cfg.port),
        "--runtime-dir", cfg.runtime_dir,
        "--credential", cfg.cred_path,
        "--sync-credential", cfg.cred_path,
        "--login-timeout", str(cfg.login_timeout),
    ]
    if cfg.headless:
        cmd.append("--headless")
    if cfg.store_id is not None:
        # 批量场景必须透传目标店，否则放行后会话店铺可能与任务不一致，价格口径全错
        cmd += ["--store-id", str(cfg.store_id)]
        if cfg.store_title:
            cmd += ["--store-title", cfg.store_title]
        if cfg.address:
            cmd += ["--address", cfg.address]
        if cfg.user:
            cmd += ["--user", cfg.user]
    return cmd


def unlock_subprocess(cfg: InstanceConfig, timeout: int | None = None) -> dict:
    """运行一次风控解锁子进程。返回 ok / verdict / log。

    运行前删除上一次的 unlock_result.json：否则子进程若在写出结果前就崩溃或超时，
    残留的旧 ok=true 会被误当成本次解锁成功。
    """
    rt = Path(cfg.runtime_dir)
    rt.mkdir(parents=True, exist_ok=True)
    res_path = rt / "unlock_result.json"
    try:
        res_path.unlink()
    except FileNotFoundError:
        pass
    except OSError:
        pass

    cmd = _unlock_cmd(cfg)
    log_path = rt / "unlock_runner.log"
    env = dict(os.environ)
    env["PYTHONIOENCODING"] = "utf-8"
    t0 = time.time()
    try:
        proc = subprocess.run(cmd, capture_output=True, text=True, encoding="utf-8",
                              errors="replace",
                              timeout=timeout or cfg.unlock_timeout, env=env)
        log = (proc.stdout or "") + "\n" + (proc.stderr or "")
        log_path.write_text(log[-12000:], encoding="utf-8", errors="replace")
    except subprocess.TimeoutExpired as exc:
        txt = (exc.stdout or "") + "\n" + (exc.stderr or "")
        if isinstance(txt, bytes):
            txt = txt.decode("utf-8", "replace")
        log_path.write_text(txt[-12000:], encoding="utf-8", errors="replace")
        return {"ok": False, "error": "unlock_timeout",
                "elapsed": round(time.time() - t0, 2), "log": str(log_path)}
    except Exception as exc:
        return {"ok": False, "error": f"unlock_launch_failed: {str(exc)[:160]}",
                "elapsed": round(time.time() - t0, 2), "log": str(log_path)}

    verdict: dict = {}
    try:
        verdict = json.loads(res_path.read_text(encoding="utf-8")).get("verdict") or {}
    except (OSError, json.JSONDecodeError):
        pass
    ok = bool(verdict.get("ok"))
    res = {"ok": ok, "returncode": proc.returncode, "verdict": verdict,
           "elapsed": round(time.time() - t0, 2), "log": str(log_path)}
    if not ok:
        # 不给 error 字段的话，process_instance 只能报 "unknown"，用户无从下手。
        res["error"] = (
            "解锁环境缺失（退出码 2）：通常缺 patchright/pillow 或系统 Edge；"
            "安装：pip install patchright pillow"
            if proc.returncode == 2 else
            f"解锁子进程未写出结果（returncode={proc.returncode}），"
            f"详见 {log_path.name}")
    return res


# 同一凭证文件的风控解锁串行（多实例共享同一凭证时避免会话/文件竞态）。
# 注意：这是进程内锁，多进程部署时不覆盖。
_CRED_LOCKS: dict[str, threading.Lock] = {}
_CRED_LOCKS_GUARD = threading.Lock()


def _cred_lock(cred_path: str) -> threading.Lock:
    key = os.path.abspath(cred_path)
    with _CRED_LOCKS_GUARD:
        return _CRED_LOCKS.setdefault(key, threading.Lock())


def _default_item_executor(cfg: InstanceConfig, it: dict, defaults: dict) -> dict:
    c = make_client(cfg.cred_path)
    return inquiry.fetch_one(
        c, it["variety"], it.get("searchkey") or it["variety"],
        pages=int(it.get("pages", defaults.get("pages", 1))),
        pagesize=int(it.get("pagesize", defaults.get("pagesize", 60))),
        sort=it.get("sort", defaults.get("sort", "默认")),
        buttons=it.get("buttons", defaults.get("buttons")),
        button_list=it.get("button_list", defaults.get("button_list")),
    )


def _run_details(cfg: InstanceConfig, wids: list, workers: int) -> dict:
    """并发抓详情。每个请求独立 client/Session，避免并发共享 requests.Session。"""
    if not wids:
        return {}

    def one(wid):
        try:
            return wid, make_client(cfg.cred_path).detail(wid)
        except Exception as exc:
            return wid, {"ok": False, "code": "ERR", "message": str(exc)[:200]}

    out: dict[str, dict] = {}
    with ThreadPoolExecutor(max_workers=max(1, int(workers))) as ex:
        for wid, det in ex.map(one, wids):
            out[str(wid)] = det
    return out


def process_instance(cfg: InstanceConfig, indexed_items: list[tuple[int, dict]],
                     defaults: dict, *, workers: int = 4,
                     max_unlock_retries: int = config.MAX_UNLOCK_RETRIES,
                     network_retries: int = config.NETWORK_RETRIES,
                     unlock_runner=None, item_executor=None, logger=None) -> dict:
    """处理分配给一个实例的品种：并发 HTTP → 40060 自动解锁重试 → 详情 → 规整。"""
    runner = unlock_runner or unlock_subprocess
    item_exec = item_executor or _default_item_executor
    log = logger or (lambda msg: None)
    with_detail = bool(defaults.get("with_detail", False))
    workers = max(1, int(workers))
    max_unlock_retries = max(0, int(max_unlock_retries))

    items_map = {idx: it for idx, it in indexed_items}
    pending = dict(items_map)
    item_results: dict[int, dict] = {}
    errors: list[dict] = []
    unlock_logs: list[dict] = []
    needs_login = False
    attempts = 0

    def lock_and_unlock(reason: str) -> dict:
        with _cred_lock(cfg.cred_path):
            t0 = time.time()
            log(f"instance {cfg.index}: unlock start ({reason})")
            ures = dict(runner(cfg) or {})
            ures.update({"instance": cfg.index, "reason": reason,
                         "elapsed_total": round(time.time() - t0, 2)})
            unlock_logs.append({k: ures.get(k) for k in
                                ("instance", "reason", "ok", "elapsed", "elapsed_total",
                                 "returncode", "error", "log") if k in ures})
            log(f"instance {cfg.index}: unlock done ok={ures.get('ok')} "
                f"elapsed={ures.get('elapsed')}")
            return ures

    # ── 1) 品种查询（解锁后只重试失败项）──
    while pending:
        failed_captcha: dict[int, dict] = {}

        def one(idx_it):
            idx, it = idx_it
            last_exc = None
            for attempt in range(max(0, int(network_retries)) + 1):
                try:
                    return idx, item_exec(cfg, it, defaults), None
                except Exception as exc:
                    last_exc = exc
                    # 只对非风控/非鉴权的瞬态网络错误重试；captcha/auth 交给外层统一处理
                    if error_kind(exc) == "error" and attempt < int(network_retries):
                        time.sleep(config.NETWORK_BACKOFF_SEC * (attempt + 1))
                        continue
                    return idx, None, exc
            return idx, None, last_exc

        with ThreadPoolExecutor(max_workers=workers) as ex:
            futs = [ex.submit(one, (idx, it)) for idx, it in pending.items()]
            for fut in as_completed(futs):
                idx, res, exc = fut.result()
                if exc is None:
                    item_results[idx] = res
                    continue
                kind = error_kind(exc)
                it = items_map[idx]
                if kind == "captcha":
                    failed_captcha[idx] = it
                else:
                    if kind == "auth":
                        needs_login = True
                    errors.append({
                        "line": idx + 1, "variety": it["variety"],
                        "searchkey": it.get("searchkey") or it["variety"],
                        "kind": kind, "error": str(exc)[:300],
                    })

        if not failed_captcha:
            break
        if attempts < max_unlock_retries:
            attempts += 1
            ures = lock_and_unlock(f"40060 items={len(failed_captcha)}")
            if ures.get("ok"):
                pending = failed_captcha
                continue
            reason = str(ures.get("error")
                         or (ures.get("verdict") or {}).get("reason") or "unknown")[:200]
            for idx, it in failed_captcha.items():
                errors.append({
                    "line": idx + 1, "variety": it["variety"],
                    "searchkey": it.get("searchkey") or it["variety"],
                    "kind": "captcha", "unlock_ok": False,
                    "error": f"unlock_failed: {reason}",
                })
        else:
            for idx, it in failed_captcha.items():
                errors.append({
                    "line": idx + 1, "variety": it["variety"],
                    "searchkey": it.get("searchkey") or it["variety"],
                    "kind": "captcha", "unlock_ok": False,
                    "error": "unlock_retry_exhausted",
                })
        break

    # ── 2) 详情补抓（按 wholesaleid 去重；40060 解锁后重试失败详情）──
    detail_map: dict[str, dict] = {}
    if with_detail:
        wid_owner: dict[str, int] = {}
        for idx, res in item_results.items():
            for rec in res.get("rows", []):
                wid = rec["raw"].get("wholesaleid")
                if wid is not None:
                    wid_owner.setdefault(str(wid), idx)
        pending_wids = list(wid_owner.keys())

        def _wid_loc(wid: str) -> tuple[int, str, str]:
            """由 wholesaleid 反查它属于哪个品种第几行，供错误条目可定位。"""
            idx = wid_owner.get(wid, 0)
            it = items_map.get(idx) or {}
            variety = it.get("variety", "")
            res = item_results.get(idx) or {}
            searchkey = res.get("searchkey") or it.get("searchkey") or variety
            return idx + 1, variety, searchkey

        detail_attempts = 0
        while pending_wids:
            got = _run_details(cfg, pending_wids, workers)
            bad: list[str] = []
            for wid, det in got.items():
                code = str(det.get("code", ""))
                if code == "40060":
                    bad.append(wid)
                elif code == "40020":
                    # 详情阶段的登录失效必须显式上报，不能静默当普通失败
                    needs_login = True
                    detail_map[wid] = det
                    ln, vt, sk = _wid_loc(wid)
                    errors.append({
                        "line": ln, "variety": vt,
                        "searchkey": sk, "wholesaleid": wid,
                        "kind": "auth",
                        "error": f"详情返回 40020: {str(det.get('message', ''))[:200]}",
                    })
                else:
                    detail_map[wid] = det
            if not bad:
                break
            if detail_attempts < max_unlock_retries:
                detail_attempts += 1
                ures = lock_and_unlock(f"40060 details={len(bad)}")
                if ures.get("ok"):
                    pending_wids = bad
                    continue
            for wid in bad:
                detail_map[wid] = {"ok": False, "code": "40060",
                                   "message": "detail unlock failed"}
                # 详情风控最终没放行，必须记账：否则 partial=false 而详情列全空，
                # 等于把「数据缺失」伪装成「成功导出」
                ln, vt, sk = _wid_loc(wid)
                errors.append({
                    "line": ln, "variety": vt, "searchkey": sk,
                    "wholesaleid": wid, "kind": "captcha", "unlock_ok": False,
                    "error": f"详情返回 40060: 解锁未成功（detail_attempts={detail_attempts}）",
                })
            break

    # ── 3) 规整成行（按品种原始顺序）──
    norm_client = None
    try:
        norm_client = make_client(cfg.cred_path)
    except Exception:
        pass
    captured_at = time.strftime("%Y-%m-%d %H:%M:%S")
    rows_by_item: dict[int, list] = {}
    all_rows: list[dict] = []
    for idx in sorted(item_results):
        it = items_map[idx]
        res = item_results[idx]
        searchkey = res.get("searchkey") or it.get("searchkey") or it["variety"]
        meta = {"query_num": res.get("query_num"),
                "total_page": res.get("total_page"),
                "sort": res.get("sort") or it.get("sort") or defaults.get("sort")}
        out_rows: list[dict] = []
        for rec in res.get("rows", []):
            wid = str(rec["raw"].get("wholesaleid"))
            try:
                out_rows.append(inquiry.normalize_row(
                    rec["raw"], it["variety"], searchkey,
                    rec["page"], rec["rank"], norm_client,
                    detail_map.get(wid), captured_at, meta))
            except Exception as exc:
                errors.append({"line": idx + 1, "variety": it["variety"],
                               "searchkey": searchkey, "kind": "normalize",
                               "error": str(exc)[:200]})
        rows_by_item[idx] = out_rows
        all_rows.extend(out_rows)

    return {
        "instance": cfg.index,
        "rows_by_item": rows_by_item,
        "rows": all_rows,
        "errors": errors,
        "unlock_logs": unlock_logs,
        "needs_login": needs_login,
        # 口径：实际发起的解锁次数（含详情阶段），与 unlock_logs 条数一致
        "unlock_attempts": len(unlock_logs),
    }


def load_tasks(path: str | Path) -> tuple[list[dict], dict]:
    """读取任务 JSON。支持 {"items":[...], ...默认值} 或裸数组。"""
    raw = json.loads(Path(path).read_text(encoding="utf-8-sig"))
    if isinstance(raw, list):
        data: dict = {"items": raw}
    elif isinstance(raw, dict):
        data = raw
    else:
        raise ValueError("任务文件必须为对象或数组")

    items: list[dict] = []
    for entry in data.get("items") or []:
        if isinstance(entry, str):
            entry = {"variety": entry}
        if not isinstance(entry, dict):
            raise ValueError("items 元素必须为字符串或对象")
        variety = entry.get("variety") or entry.get("keyword") or entry.get("searchkey")
        if not variety:
            raise ValueError("items 元素缺少 variety / keyword / searchkey")
        it: dict = {"variety": str(variety)}
        for k in ("searchkey", "sort", "pages", "pagesize", "buttons", "button_list"):
            if k in entry:
                it[k] = entry[k]
        items.append(it)

    defaults = {k: data[k] for k in
                ("pages", "pagesize", "sort", "with_detail", "buttons",
                 "button_list", "workers") if k in data}
    return items, defaults


def run_pipeline(items: list[dict], instances: list[InstanceConfig], defaults: dict, *,
                 workers: int = 4,
                 max_unlock_retries: int = config.MAX_UNLOCK_RETRIES,
                 network_retries: int = config.NETWORK_RETRIES,
                 unlock_runner=None, item_executor=None, logger=None) -> dict:
    """多实例并发执行任务，合并结果保持原始任务顺序。

    任务按轮询交错分片（indexed[i::n]），让各实例负载均匀。
    """
    if not instances:
        raise ValueError("至少需要 1 个实例")
    indexed = list(enumerate(items))
    shards = [indexed[i::len(instances)] for i in range(len(instances))]
    t0 = time.time()
    with ThreadPoolExecutor(max_workers=len(instances)) as ex:
        futs = [ex.submit(process_instance, cfg, shards[i], defaults,
                          workers=workers, max_unlock_retries=max_unlock_retries,
                          network_retries=network_retries,
                          unlock_runner=unlock_runner, item_executor=item_executor,
                          logger=logger)
                for i, cfg in enumerate(instances)]
        parts = [f.result() for f in futs]

    rows_by_item: dict[int, list] = {}
    errors: list[dict] = []
    unlock_logs: list[dict] = []
    needs_login = False
    unlock_attempts = 0
    for p in parts:
        rows_by_item.update(p["rows_by_item"])
        errors.extend(p["errors"])
        unlock_logs.extend(p["unlock_logs"])
        needs_login = needs_login or p["needs_login"]
        unlock_attempts += int(p.get("unlock_attempts", 0))

    rows: list[dict] = []
    for idx in range(len(items)):
        rows.extend(rows_by_item.get(idx, []))
    errors.sort(key=lambda e: (e.get("line", 0), e.get("kind", "")))

    stats = {
        "items": len(items),
        "rows": len(rows),
        "errors": len(errors),
        "partial": bool(errors),
        "instances": len(instances),
        "unlock_attempts": unlock_attempts,
        "needs_login": needs_login,
        "elapsed": round(time.time() - t0, 2),
    }
    return {"rows": rows, "errors": errors, "unlock_logs": unlock_logs,
            "stats": stats, "needs_login": needs_login}


def _write_json(path: Path, obj) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(path.name + ".tmp")
    tmp.write_text(json.dumps(obj, ensure_ascii=False, indent=2), encoding="utf-8")
    os.replace(tmp, path)


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(
        description="药师帮后台批处理：并发询价 + 40060 自动解锁 + 多实例")
    ap.add_argument("--tasks", required=True, help="任务 JSON（items + 默认参数）")
    ap.add_argument("--out", required=True, help="输出目录")
    ap.add_argument("--instances", type=int, default=1, help="实例数")
    ap.add_argument("--workers", type=int, default=4, help="每实例 HTTP 并发")
    ap.add_argument("--credential", default=None, help="凭证路径（默认凭证位）")
    ap.add_argument("--credentials", default=None, help="多实例凭证路径，逗号分隔")
    ap.add_argument("--profile-base", default=None, help="Edge profile 目录前缀")
    ap.add_argument("--port-base", type=int, default=config.PORT_BASE, help="CDP 端口起点")
    ap.add_argument("--runtime-base", default=None, help="实例运行时目录根")
    ap.add_argument("--headless", action="store_true", help="解锁浏览器无头模式")
    ap.add_argument("--login-timeout", type=int, default=config.LOGIN_TIMEOUT_WORKER,
                    help="注入模式登录检测秒数")
    ap.add_argument("--max-unlock-retries", type=int, default=config.MAX_UNLOCK_RETRIES,
                    help="40060 解锁重试上限（实例级累计）")
    ap.add_argument("--network-retries", type=int, default=config.NETWORK_RETRIES,
                    help="瞬态网络错误重试次数")
    ap.add_argument("--store-id", type=int, default=None)
    ap.add_argument("--store-title", default=None)
    ap.add_argument("--address", default=None)
    ap.add_argument("--user", default=None)
    ap.add_argument("--no-xlsx", action="store_true", help="不导出 xlsx")
    args = ap.parse_args(argv)

    items, defaults = load_tasks(args.tasks)
    out = Path(args.out)
    out.mkdir(parents=True, exist_ok=True)
    instances = build_instances(
        args.instances, credential=args.credential, credentials=args.credentials,
        profile_base=args.profile_base, port_base=args.port_base,
        runtime_base=args.runtime_base or str(out / "runtime"),
        headless=args.headless, login_timeout=args.login_timeout,
        store_id=args.store_id, store_title=args.store_title,
        address=args.address, user=args.user,
    )
    workers = int(defaults.get("workers") or args.workers)

    def logger(msg):
        print(f"[{time.strftime('%H:%M:%S')}] {msg}", flush=True)

    report = run_pipeline(items, instances, defaults, workers=workers,
                          max_unlock_retries=args.max_unlock_retries,
                          network_retries=args.network_retries, logger=logger)
    report["generated_at"] = time.strftime("%Y-%m-%d %H:%M:%S")
    report["instance_configs"] = [
        {"index": c.index, "profile_dir": c.profile_dir, "port": c.port,
         "runtime_dir": c.runtime_dir, "headless": c.headless} for c in instances
    ]
    _write_json(out / "worker_report.json", report)
    if report["rows"] and not args.no_xlsx:
        try:
            from .export import export_xlsx
            export_xlsx(report["rows"], out / "inquiry.xlsx")
        except Exception as exc:
            report.setdefault("warnings", []).append(
                f"xlsx_export_failed: {str(exc)[:160]}")
            _write_json(out / "worker_report.json", report)

    print(json.dumps(report["stats"], ensure_ascii=False), flush=True)
    print(f"REPORT -> {out / 'worker_report.json'}", flush=True)
    if report["needs_login"]:
        return 4
    return 0 if not report["errors"] else 3


if __name__ == "__main__":
    sys.exit(main())
