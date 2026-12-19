# -*- coding: utf-8 -*-
"""凭证仓库：定位、读取、状态、原子保存。

凭证文件位置（唯一）：
    Windows  %LOCALAPPDATA%/ysb-operations-query/credential.json
    其他     $XDG_DATA_HOME/ysb-operations-query/credential.json 或 ~/.local/share/...
    覆盖     环境变量 YSB_OPERATIONS_HOME

读取需兼容三种写入来源（字段形状不同，但都含 cookie_str / body_token）：
    1. scripts/login.py 扫码登录写入
    2. scripts/unlock.py --sync-credential 放行后回写
    3. 手工复制 unlock 导出的 ysb_session.json
"""
from __future__ import annotations

import json
import os
import tempfile
from pathlib import Path

from .errors import CredentialError

__all__ = ["data_home", "default_path", "load", "status", "save", "cookie_str_from"]


def data_home() -> Path:
    """凭证仓库目录。"""
    override = os.environ.get("YSB_OPERATIONS_HOME", "").strip()
    if override:
        return Path(override).expanduser().resolve()
    if os.name == "nt":
        base = os.environ.get("LOCALAPPDATA") or str(Path.home() / "AppData" / "Local")
        return Path(base) / "ysb-operations-query"
    xdg = os.environ.get("XDG_DATA_HOME", "").strip()
    root = Path(xdg).expanduser() if xdg else Path.home() / ".local" / "share"
    return root / "ysb-operations-query"


def default_path() -> Path:
    """凭证文件的唯一位置。"""
    return data_home() / "credential.json"


def load(path: str | Path | None = None) -> dict:
    """读取凭证。缺失/损坏/缺必需字段时抛 CredentialError。

    注意：只做本地校验。凭证是否过期以实际询价返回 40020 为准。
    """
    p = Path(path) if path else default_path()
    if not p.exists():
        raise CredentialError(
            f"凭证不存在: {p}\n"
            "请先扫码登录：python scripts/login.py --reuse"
        )
    try:
        data = json.loads(p.read_text(encoding="utf-8-sig"))
    except (OSError, json.JSONDecodeError) as exc:
        raise CredentialError(f"凭证读取失败: {exc}") from exc
    if not isinstance(data, dict) or not (data.get("cookie_str") or data.get("body_token")):
        raise CredentialError("凭证缺少 cookie_str / body_token，请重新扫码登录")
    return data


def status(path: str | Path | None = None) -> dict:
    """只读状态。不联网、不弹窗、绝不抛异常。

    只反映本地文件是否存在且字段齐全，不证明登录态仍然有效。
    """
    p = Path(path) if path else default_path()
    if not p.exists():
        return {"ok": False, "reason": "missing", "path": str(p)}
    try:
        d = json.loads(p.read_text(encoding="utf-8-sig"))
    except Exception as exc:
        return {"ok": False, "reason": f"unreadable: {exc}", "path": str(p)}
    if not isinstance(d, dict):
        return {"ok": False, "reason": "not_object", "path": str(p)}
    ok = bool(d.get("cookie_str") or d.get("body_token"))
    return {
        "ok": ok,
        "reason": "ready" if ok else "empty",
        "path": str(p),
        "source": d.get("source", ""),
        "createdAt": d.get("createdAt", 0),
        "validatedAt": d.get("validatedAt", 0),
        "cookie_names": sorted(d.get("cookies") and
                               [c.get("name") for c in d["cookies"] if isinstance(c, dict)] or []),
    }


def save(path: str | Path, data: dict) -> Path:
    """原子写入凭证：临时文件 → flush+fsync → chmod 600 → os.replace。

    写入中途失败不会破坏原文件。
    """
    p = Path(path)
    p.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(dir=str(p.parent), prefix=".cred_", suffix=".tmp")
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            json.dump(data, f, ensure_ascii=False, indent=2)
            f.write("\n")
            f.flush()
            os.fsync(f.fileno())
        try:
            os.chmod(tmp, 0o600)
        except OSError:
            pass    # Windows 上 chmod 语义有限，失败不影响原子性
        os.replace(tmp, p)
    except BaseException:
        try:
            os.unlink(tmp)
        except OSError:
            pass
        raise
    return p


def cookie_str_from(cookies) -> str:
    """把 cookies 列表拼成请求头用的 cookie 串。"""
    parts = []
    for c in cookies or []:
        if isinstance(c, dict) and c.get("name"):
            parts.append(f"{c['name']}={c.get('value', '')}")
    return "; ".join(parts)
