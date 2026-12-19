# -*- coding: utf-8 -*-
"""客户端测试：签名缓存、游标隔离、错误分流、放行判定。全部离线（mock Session）。"""
from __future__ import annotations

import json

import pytest

from ysb import config
from ysb.client import YsbClient
from ysb.errors import AuthRequired, CaptchaRequired, error_kind


class FakeResponse:
    def __init__(self, payload=None, text=None):
        self._payload = payload
        self.text = text if text is not None else json.dumps(payload or {})

    def json(self):
        if self._payload is None:
            raise ValueError("no json")
        return self._payload


class FakeSession:
    """记录所有请求，按 URL 返回预设响应。"""

    def __init__(self, routes):
        self.routes = routes
        self.calls = []
        self.trust_env = True

    def post(self, url, json=None, headers=None, timeout=None):
        self.calls.append({"url": url, "body": json, "timeout": timeout})
        for key, resp in self.routes.items():
            if url.endswith(key):
                return resp() if callable(resp) else resp
        raise AssertionError(f"未预设的请求: {url}")


def make_client(routes):
    c = YsbClient(cookie_str="rcfp=a; Token=b", body_token="b")
    c.s = FakeSession(routes)
    return c


def _time_resp(ms=1700000000000):
    return FakeResponse({"code": "40001", "data": {"systemTimeMillis": ms}})


def _search_ok(ws=None, state="SV1", total=3):
    plain = {"wholesales": ws if ws is not None else [{"wholesaleid": "1"}],
             "stateValue": state, "totalPage": total, "queryNum": 1}
    import base64
    import gzip
    from cryptography.hazmat.primitives.ciphers import Cipher, algorithms, modes
    from ysb.crypto import aes_key, pkcs7_pad
    gz = gzip.compress(json.dumps(plain).encode())
    enc = Cipher(algorithms.AES(aes_key(config.SEED_RESP)), modes.ECB()).encryptor()
    ct = enc.update(pkcs7_pad(gz)) + enc.finalize()
    return FakeResponse({"code": "40001",
                         "data": {"i": True, "o": base64.b64encode(ct).decode()}})


# ── D-2：时间偏移缓存 ────────────────────────────────────────────────────
def test_dvalue_cached_across_searches():
    c = make_client({config.EP_SYSTEM_TIME: _time_resp(), config.EP_SEARCH: _search_ok})
    c.search("词")
    c.search("词")
    c.search("词")
    time_calls = [x for x in c.s.calls if x["url"].endswith(config.EP_SYSTEM_TIME)]
    assert len(time_calls) == 1, "三次搜索只应打一次 getSystemTime"


def test_dvalue_falls_back_on_error():
    def boom():
        raise OSError("network down")
    c = make_client({config.EP_SYSTEM_TIME: boom, config.EP_SEARCH: _search_ok})
    assert c.dvalue_ms() == config.DVALUE_FALLBACK_MS


def test_signed_o_used_everywhere():
    c = make_client({config.EP_SYSTEM_TIME: _time_resp(), config.EP_SEARCH: _search_ok})
    c.search("词")
    body = next(x["body"] for x in c.s.calls if x["url"].endswith(config.EP_SEARCH))
    assert body["o"] and isinstance(body["o"], str)


# ── 硬门槛参数 ───────────────────────────────────────────────────────────
def test_search_body_has_hard_gates():
    c = make_client({config.EP_SYSTEM_TIME: _time_resp(), config.EP_SEARCH: _search_ok})
    c.search("词")
    body = next(x["body"] for x in c.s.calls if x["url"].endswith(config.EP_SEARCH))
    assert body["platform"] == config.PLATFORM
    assert body["version"] == config.VERSION
    assert body["o"]
    assert body["pagesize"] == "60" and isinstance(body["pagesize"], str)
    assert body["firstSearch"] is True


# ── 游标隔离 ─────────────────────────────────────────────────────────────
def test_explicit_state_value_does_not_touch_instance_cursor():
    c = make_client({config.EP_SYSTEM_TIME: _time_resp(), config.EP_SEARCH: _search_ok})
    c.search("词", page=1, first_search=True, state_value=None)
    assert c.state_value == "SV1"
    c.search("词", page=2, first_search=False, state_value="EXPLICIT")
    assert c.state_value == "SV1", "显式传游标时不得改写实例游标"


def test_instance_cursor_auto_continues():
    c = make_client({config.EP_SYSTEM_TIME: _time_resp(), config.EP_SEARCH: _search_ok})
    c.search("词", page=1, first_search=True)
    c.search("词", page=2, first_search=False)
    body = [x["body"] for x in c.s.calls if x["url"].endswith(config.EP_SEARCH)][-1]
    assert body["stateValue"] == "SV1"
    assert body["firstSearch"] is False


def test_all_pages_dedupes_and_stops():
    rows = [{"wholesaleid": "1"}, {"wholesaleid": "2"}, {"wholesaleid": "1"}]
    c = make_client({config.EP_SYSTEM_TIME: _time_resp(),
                     config.EP_SEARCH: _search_ok(ws=rows, total=1)})
    got = c.all_pages("词", max_pages=3)
    assert [r["wholesaleid"] for r in got] == ["1", "2"]


def test_all_pages_stops_on_empty():
    c = make_client({config.EP_SYSTEM_TIME: _time_resp(),
                     config.EP_SEARCH: _search_ok(ws=[], total=5)})
    assert c.all_pages("词", max_pages=5) == []


# ── 错误分流 ─────────────────────────────────────────────────────────────
def test_search_raises_captcha_on_40060():
    c = make_client({config.EP_SYSTEM_TIME: _time_resp(),
                     config.EP_SEARCH: FakeResponse({"code": "40060", "message": "风控"})})
    with pytest.raises(CaptchaRequired) as ei:
        c.search("词")
    assert ei.value.code == "40060"
    assert "unlock.py" in ei.value.message


def test_search_raises_auth_on_40020():
    c = make_client({config.EP_SYSTEM_TIME: _time_resp(),
                     config.EP_SEARCH: FakeResponse({"code": "40020", "message": "登录"})})
    with pytest.raises(AuthRequired):
        c.search("词")


def test_error_kind_uses_structured_code():
    assert error_kind(CaptchaRequired("40060", "")) == "captcha"
    assert error_kind(AuthRequired("40020", "")) == "auth"
    assert error_kind(RuntimeError("搜索词 40060 感冒灵")) == "error", \
        "字符串子串匹配会误判，必须只看结构化 code"


# ── D-9：放行判定按 JSON 结构 ────────────────────────────────────────────
def test_submit_captcha_accepts_true_result():
    c = make_client({config.EP_CAPTCHA: FakeResponse(
        {"code": "40001", "message": "验证通过，请继续操作", "data": {"result": True}})})
    ok, _txt = c.submit_captcha_body({"validate": "x"})
    assert ok is True


def test_submit_captcha_rejects_result_false_even_with_40001_in_message():
    c = make_client({config.EP_CAPTCHA: FakeResponse(
        {"code": "40001", "message": "含 40001 但未通过", "data": {"result": False}})})
    ok, _txt = c.submit_captcha_body({"validate": "x"})
    assert ok is False, "message 里出现 40001 不得被判为放行成功"


def test_submit_captcha_rejects_non_json():
    c = make_client({config.EP_CAPTCHA: FakeResponse(text="<html>502</html>")})
    ok, _txt = c.submit_captcha_body({"validate": "x"})
    assert ok is False


def test_submit_captcha_handles_network_error():
    def boom():
        raise OSError("down")
    c = make_client({config.EP_CAPTCHA: boom})
    ok, txt = c.submit_captcha_body({"validate": "x"})
    assert ok is False and "down" in txt


# ── 详情 ─────────────────────────────────────────────────────────────────
def test_detail_40004_is_not_ok_but_returns_code():
    c = make_client({config.EP_DETAIL: FakeResponse({"code": "40004", "message": "未开始"})})
    d = c.detail("1")
    assert d["ok"] is False and d["code"] == "40004" and d["data"] == {}


def test_detail_ok():
    c = make_client({config.EP_DETAIL: FakeResponse(
        {"code": "40001", "data": {"price": "21.50"}})})
    d = c.detail("1")
    assert d["ok"] is True and d["data"]["price"] == "21.50"


def test_detail_40060_message_has_guidance():
    c = make_client({config.EP_DETAIL: FakeResponse({"code": "40060", "message": "风控"})})
    d = c.detail("1")
    assert "unlock.py" in d["message"]


# ── 切店 ─────────────────────────────────────────────────────────────────
def _store_calls(c):
    """切店链路会先打一次 getSystemTime 取签名偏移，过滤掉它。"""
    return [x for x in c.s.calls if not x["url"].endswith(config.EP_SYSTEM_TIME)]


def test_switch_store_two_steps():
    c = make_client({
        config.EP_SYSTEM_TIME: _time_resp(),
        config.EP_STORE_HINT: FakeResponse({"code": "40001", "data": {}}),
        config.EP_STORE_JOIN: FakeResponse({"code": "40001"}),
    })
    r = c.switch_store(123, store_info={"storeId": 123, "storeTitle": "门店"})
    assert r["ok"] is True
    urls = [x["url"] for x in _store_calls(c)]
    assert urls[0].endswith(config.EP_STORE_HINT)
    assert urls[1].endswith(config.EP_STORE_JOIN)


def test_switch_store_stops_when_step1_fails():
    c = make_client({
        config.EP_SYSTEM_TIME: _time_resp(),
        config.EP_STORE_HINT: FakeResponse({"code": "40020", "message": "登录"}),
    })
    r = c.switch_store(123)
    assert r["ok"] is False and r["code"] == "40020"
    assert len(_store_calls(c)) == 1, "第 1 步失败不应继续第 2 步"


def test_switch_store_body_has_no_store_id_in_search():
    """切换后搜索请求体不含 storeId —— 服务端按会话决定价格。"""
    c = make_client({config.EP_SYSTEM_TIME: _time_resp(), config.EP_SEARCH: _search_ok()})
    c.search("词")
    body = next(x["body"] for x in c.s.calls if x["url"].endswith(config.EP_SEARCH))
    assert "storeId" not in body
