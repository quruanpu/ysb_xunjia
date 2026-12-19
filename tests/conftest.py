# -*- coding: utf-8 -*-
"""pytest 公共夹具：把 scripts/ 加入 sys.path，并提供离线凭证目录。"""
from __future__ import annotations

import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
SCRIPTS = ROOT / "scripts"
sys.path.insert(0, str(SCRIPTS))


@pytest.fixture
def isolated_home(tmp_path, monkeypatch):
    """把凭证目录指向临时路径，避免测试碰到真实凭证。"""
    home = tmp_path / "ysb-home"
    home.mkdir()
    monkeypatch.setenv("YSB_OPERATIONS_HOME", str(home))
    return home


@pytest.fixture
def fake_credential(isolated_home):
    """写一份最小可用凭证。"""
    from ysb import credential
    data = {
        "cookie_str": "rcfp=RCFP_VALUE; Token=0123456789abcdef0123456789abcdef",
        "body_token": "0123456789abcdef0123456789abcdef",
        "source": "test",
    }
    path = credential.default_path()
    credential.save(path, data)
    return path
