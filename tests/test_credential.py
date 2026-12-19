# -*- coding: utf-8 -*-
"""凭证仓库测试：原子写、三种形状兼容、损坏容错。"""
from __future__ import annotations

import json

import pytest

from ysb import credential
from ysb.errors import CredentialError


def test_default_path_follows_env(isolated_home):
    assert credential.default_path().parent == isolated_home


def test_save_and_load_roundtrip(isolated_home):
    p = credential.default_path()
    data = {"cookie_str": "rcfp=a; Token=b", "body_token": "b"}
    credential.save(p, data)
    assert credential.load() == data


def test_save_is_atomic_no_temp_left(isolated_home):
    p = credential.default_path()
    credential.save(p, {"body_token": "x"})
    leftovers = [f for f in p.parent.iterdir() if f.name != "credential.json"]
    assert leftovers == [], f"残留临时文件: {leftovers}"


def test_load_missing_raises(isolated_home):
    with pytest.raises(CredentialError) as ei:
        credential.load()
    assert "login.py" in str(ei.value)


def test_load_corrupt_raises(isolated_home):
    p = credential.default_path()
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text("{not json", encoding="utf-8")
    with pytest.raises(CredentialError):
        credential.load()


def test_load_requires_cookie_or_token(isolated_home):
    p = credential.default_path()
    credential.save(p, {"source": "test"})
    with pytest.raises(CredentialError):
        credential.load()


def test_load_tolerates_bom(isolated_home):
    p = credential.default_path()
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(json.dumps({"body_token": "x"}), encoding="utf-8-sig")
    assert credential.load()["body_token"] == "x"


# ── 三种写入形状都要能读 ─────────────────────────────────────────────────
SHAPES = {
    "login": {"ok": True, "authenticated": True, "source": "qr", "reused": False,
              "token": "t", "cookie_str": "rcfp=a; Token=t",
              "cookies": [{"name": "rcfp", "value": "a"}, {"name": "Token", "value": "t"}],
              "body_token": "t", "createdAt": 1, "validatedAt": 2,
              "user": {"userName": "u"}},
    "unlock_sync": {"cookie_str": "rcfp=a; Token=t", "body_token": "t",
                    "source": "captcha_unlock_sync", "validate_ok": True,
                    "page_store": "某门店", "captured_at": "2026-01-01 00:00:00"},
    "manual_session": {"cookie_str": "rcfp=a; Token=t",
                       "cookies": [{"name": "Token", "value": "t"}],
                       "body_token": "t", "captured_at": "2026-01-01 00:00:00",
                       "origin": "unlock", "validate_ok": True,
                       "store_switch": {"ok": True}},
}


@pytest.mark.parametrize("shape", list(SHAPES))
def test_load_accepts_all_three_shapes(isolated_home, shape):
    p = credential.default_path()
    credential.save(p, SHAPES[shape])
    assert credential.load()["body_token"] == "t"


def test_status_never_raises(isolated_home):
    assert credential.status()["ok"] is False
    assert credential.status()["reason"] == "missing"

    p = credential.default_path()
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text("{bad", encoding="utf-8")
    st = credential.status()
    assert st["ok"] is False and st["reason"].startswith("unreadable")


def test_status_reports_cookie_names(isolated_home):
    credential.save(credential.default_path(), SHAPES["login"])
    st = credential.status()
    assert st["ok"] is True
    assert st["cookie_names"] == ["Token", "rcfp"]


def test_cookie_str_from():
    assert credential.cookie_str_from(
        [{"name": "a", "value": "1"}, {"name": "b", "value": "2"}]) == "a=1; b=2"
    assert credential.cookie_str_from(None) == ""
    assert credential.cookie_str_from([{"value": "x"}]) == ""


def test_save_does_not_leak_on_failure(isolated_home, monkeypatch):
    p = credential.default_path()

    def boom(*a, **kw):
        raise OSError("disk full")

    monkeypatch.setattr("os.replace", boom)
    with pytest.raises(OSError):
        credential.save(p, {"body_token": "x"})
    assert not p.exists()
    assert [f for f in p.parent.iterdir()] == []
