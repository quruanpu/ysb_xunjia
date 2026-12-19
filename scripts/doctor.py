#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""环境自检与修复引导。

只检测、不自动安装。任何修复动作都由用户确认后自行执行，
本脚本只给出可直接复制的命令与缺失影响。

退出码：0 全部就绪（可有 warning）/ 2 存在阻断项
"""
from __future__ import annotations

import json
import os
import platform
import shutil
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

from ysb import config                                        # noqa: E402
from ysb.credential import status as credential_status        # noqa: E402

MIN_PY = (3, 12)

PIP_MIRRORS = {
    "清华": "https://pypi.tuna.tsinghua.edu.cn/simple",
    "阿里": "https://mirrors.aliyun.com/pypi/simple",
}

CORE_DEPS = {
    "requests": "HTTP 请求",
    "cryptography": "AES 加解密",
    "openpyxl": "xlsx 导出",
}
OPTIONAL_DEPS = {
    "qrcode": ("扫码登录二维码", "login.py"),
    "PIL": ("滑块缺口识别", "unlock.py"),
    "patchright": ("风控解锁浏览器驱动", "unlock.py"),
}

EDGE_PATHS = [
    r"C:\Program Files (x86)\Microsoft\Edge\Application\msedge.exe",
    r"C:\Program Files\Microsoft\Edge\Application\msedge.exe",
    "/Applications/Microsoft Edge.app/Contents/MacOS/Microsoft Edge",
    "/usr/bin/microsoft-edge",
    "/usr/bin/microsoft-edge-stable",
]


def _check(cid, name, ok, detail, fix="", impact="", warn_only=False):
    status = "ok" if ok else ("warn" if warn_only else "fail")
    return {"id": cid, "name": name, "status": status, "detail": detail,
            "fix": fix, "impact": impact}


def _pip_cmd(pkgs: str) -> str:
    base = f"{sys.executable} -m pip install {pkgs}"
    return (f"{base}\n"
            f"  # 慢或失败时换镜像：\n"
            f"  {base} -i {PIP_MIRRORS['清华']}\n"
            f"  {base} -i {PIP_MIRRORS['阿里']}")


def _importable(mod: str) -> tuple[bool, str]:
    try:
        __import__(mod)
        return True, ""
    except Exception as exc:
        return False, str(exc)[:120]


def run_checks() -> list[dict]:
    checks: list[dict] = []

    # 1 Python 版本
    v = sys.version_info
    ok = (v.major, v.minor) >= MIN_PY
    checks.append(_check(
        "python", "Python 版本", ok,
        f"{platform.python_version()} ({sys.executable})",
        fix=("请安装 Python 3.12 或更高版本（含 tkinter）。\n"
             "  官方：https://www.python.org/downloads/\n"
             f"  清华镜像：https://mirrors.tuna.tsinghua.edu.cn/python/"),
        impact="阻断全部功能",
    ))

    # 2 tkinter
    ok, err = _importable("tkinter")
    checks.append(_check(
        "tkinter", "tkinter（登录二维码窗口）", ok,
        "可用" if ok else f"不可用: {err}",
        fix=("当前 Python 未编译 tkinter。请改用含 tkinter 的 Python 3.12+。\n"
             "  Windows 官方安装包默认包含 tkinter；部分精简发行版（如部分内置 Python）不含。"),
        impact="扫码登录不可用（唯一人工步）",
    ))

    # 3 核心依赖
    missing = [m for m in CORE_DEPS if not _importable(m)[0]]
    checks.append(_check(
        "core_deps", "核心依赖（requests / cryptography / openpyxl）", not missing,
        "全部可用" if not missing else f"缺失: {', '.join(missing)}",
        fix=_pip_cmd(" ".join(missing)) if missing else "",
        impact="阻断询价与导出",
    ))

    # 4 可选依赖
    missing_opt = [m for m in OPTIONAL_DEPS if not _importable(m)[0]]
    detail = "全部可用" if not missing_opt else "缺失: " + ", ".join(
        f"{m}（{OPTIONAL_DEPS[m][0]}）" for m in missing_opt)
    checks.append(_check(
        "optional_deps", "可选依赖（qrcode / pillow / patchright）", not missing_opt,
        detail,
        fix=_pip_cmd(" ".join(
            "qrcode[pil]" if m == "qrcode" else ("pillow" if m == "PIL" else m)
            for m in missing_opt)) if missing_opt else "",
        impact="仅影响登录与风控解锁；纯 HTTP 询价不受影响",
        warn_only=True,
    ))

    # 5 系统 Edge
    edge = next((p for p in EDGE_PATHS if Path(p).exists()), None) \
        or shutil.which("msedge") or shutil.which("microsoft-edge")
    checks.append(_check(
        "edge", "系统 Edge 浏览器", bool(edge),
        edge or "未找到",
        fix=("风控解锁用 patchright 驱动系统已装的 Edge，**不需要下载 Chromium**。\n"
             "  未安装 Edge 时请从微软官方下载：https://www.microsoft.com/edge"),
        impact="风控解锁不可用（遇 40060 无法自动放行）",
        warn_only=True,
    ))

    # 6 curl
    curl = shutil.which("curl")
    checks.append(_check(
        "curl", "curl", bool(curl),
        curl or "未找到",
        fix="Windows 10+ 自带 curl；缺失时请安装或改用系统包管理器。",
        impact="风控解锁下载验证码图片失败",
        warn_only=True,
    ))

    # 7 网络连通
    net_ok, net_detail = _probe_network()
    checks.append(_check(
        "network", f"网络可达 {config.ORIGIN}", net_ok, net_detail,
        fix=(f"自测：curl -I {config.ORIGIN}\n"
             "  排查企业防火墙 / VPN / DNS。\n"
             "  技能默认直连（忽略环境代理）；若必须走代理，设置 YSB_TRUST_ENV=1。"),
        impact="阻断全部功能",
    ))

    # 8 凭证
    st = credential_status()
    checks.append(_check(
        "credential", "登录凭证", st.get("ok", False),
        f"{st.get('reason')} | {st.get('path')}"
        + (f" | 来源={st.get('source')}" if st.get("source") else ""),
        fix="运行 python scripts/login.py --reuse 扫码登录（需含 tkinter 的 Python 3.12+）",
        impact="阻断询价（服务端返回 40020）",
    ))

    return checks


def _probe_network() -> tuple[bool, str]:
    try:
        import requests
    except ImportError:
        return False, "requests 未安装，无法探测"
    try:
        r = requests.get(config.ORIGIN, timeout=10, allow_redirects=True)
        return (200 <= r.status_code < 400), f"HTTP {r.status_code}"
    except Exception as exc:
        return False, f"不可达: {str(exc)[:150]}"


def _proxy_warning() -> str | None:
    if not (os.environ.get("HTTP_PROXY") or os.environ.get("HTTPS_PROXY")
            or os.environ.get("http_proxy") or os.environ.get("https_proxy")):
        return None
    if str(os.environ.get("YSB_TRUST_ENV", "0")).strip().lower() in config.TRUST_ENV_VALUES_OFF:
        return ("检测到代理环境变量，但技能默认直连（YSB_TRUST_ENV 未开启）。"
                "若必须走代理，请设置 YSB_TRUST_ENV=1。")
    return None


def main(argv=None) -> int:
    import argparse
    ap = argparse.ArgumentParser(description="药师帮询价技能 · 环境自检")
    ap.add_argument("--json", action="store_true", help="只输出 JSON")
    args = ap.parse_args(argv)

    checks = run_checks()
    blocking = [c for c in checks if c["status"] == "fail"]
    warnings = [c for c in checks if c["status"] == "warn"]
    proxy_warn = _proxy_warning()
    report = {
        "ok": not blocking,
        "python": sys.executable,
        "version": platform.python_version(),
        "blocking": [c["id"] for c in blocking],
        "warnings": [c["id"] for c in warnings],
        "proxy_warning": proxy_warn,
        "checks": checks,
    }

    if args.json:
        print(json.dumps(report, ensure_ascii=False, indent=2))
    else:
        icon = {"ok": "[OK]  ", "warn": "[WARN]", "fail": "[FAIL]"}
        print(f"药师帮询价技能 · 环境自检（Python {platform.python_version()}）")
        print(f"解释器：{sys.executable}\n")
        for c in checks:
            print(f"{icon[c['status']]} {c['name']}")
            print(f"        {c['detail']}")
            if c["status"] != "ok":
                if c["impact"]:
                    print(f"        影响：{c['impact']}")
                if c["fix"]:
                    for line in c["fix"].splitlines():
                        print(f"        {line}")
            print()
        if proxy_warn:
            print(f"[WARN] {proxy_warn}\n")
        if blocking:
            print(f"结论：{len(blocking)} 项阻断，必须先修复："
                  f"{', '.join(c['name'] for c in blocking)}")
        elif warnings:
            print(f"结论：可正常询价；{len(warnings)} 项警告仅影响登录或风控解锁。")
        else:
            print("结论：环境完整。")

    return 0 if not blocking else 2


if __name__ == "__main__":
    sys.exit(main())
