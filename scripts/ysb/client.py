# -*- coding: utf-8 -*-
"""HTTP 客户端（纯 HTTP，无浏览器、无 hook）。

硬约束：本模块及其所在包不得 import tkinter / qrcode / playwright / patchright / PIL。
风控解锁由 scripts/unlock.py 独立承担，编排层只通过 subprocess 调它。
"""
from __future__ import annotations

import json
import os
import time

import requests

from . import config
from .crypto import decrypt_response, make_o
from .errors import CaptchaRequired
from .price import PriceDecoder

__all__ = ["YsbClient", "make_client"]


class YsbClient:
    """药师帮询价客户端。一个实例对应一个会话。

    并发使用约定：
      - 多品种并发时，每个品种必须用独立 client（独立 Session + 独立翻页游标）
      - 翻页游标用 search(state_value=...) 显式传入，此时不读写实例游标
    """

    def __init__(self, cookie_str: str | None = None, body_token: str = "",
                 ua: str = config.UA_BODY, timeout: int = 30):
        self.s = requests.Session()
        # 默认直连（忽略环境代理），避免本机代理抖动/502 干扰批量任务。
        # 需要走环境代理时显式设置 YSB_TRUST_ENV=1。
        if str(os.environ.get("YSB_TRUST_ENV", "0")).strip().lower() in config.TRUST_ENV_VALUES_OFF:
            self.s.trust_env = False
        self.body_token = body_token
        self.timeout = timeout
        self.state_value = ""           # 服务端首搜后回填，后续请求沿用
        self._dvalue: tuple[int, float] | None = None
        self._price_decoder: PriceDecoder | None = None

        self.base = {
            "platform": config.PLATFORM,
            "version": config.VERSION,
            "ua": ua,
            "ex": config.EX_SEARCH,
            "trafficType": config.TRAFFIC_SEARCH,
            "pagesize": config.PAGESIZE,
            "buttons": [],
            "buttonList": [],
        }
        self.base.update(config.SEARCH_BASE_FIELDS)

        self.headers = {
            "user-agent": config.UA_HEADER,
            "accept": "*/*",
            "content-type": "application/json",
            "referer": config.REFERER,
            "accept-language": "zh-CN,zh;q=0.9",
        }
        if cookie_str:
            self.headers["cookie"] = cookie_str.strip()

    # ── 签名 ─────────────────────────────────────────────────────────────
    def dvalue_ms(self) -> int:
        """服务端时间偏移（毫秒），用于 o 的时间戳。

        结果按 DVALUE_TTL_SEC 缓存：服务端只校验 o 的格式不校验内容，
        无需每次搜索都打一次 getSystemTime（那会让请求数翻倍、增加风控暴露面）。
        """
        now = time.time()
        if self._dvalue and (now - self._dvalue[1]) < config.DVALUE_TTL_SEC:
            return self._dvalue[0]
        try:
            j = self.s.post(config.ORIGIN + config.EP_SYSTEM_TIME,
                            headers=self.headers, timeout=config.TIMEOUT_TIME).json()
            offset = int(j["data"]["systemTimeMillis"]) - int(now * 1000)
        except Exception:
            offset = config.DVALUE_FALLBACK_MS
        self._dvalue = (offset, now)
        return offset

    def signed_o(self) -> str:
        """带服务端时间偏移的 o 签名。所有需要签名的请求都走这里，保证一致。"""
        return make_o(int(time.time() * 1000) + self.dvalue_ms())

    # ── 搜索 ─────────────────────────────────────────────────────────────
    def search(self, keyword, page: int = 1, pagesize: int = 60,
               sort: str = "默认", buttons=None, button_list=None,
               first_search: bool | None = None, state_value: str | None = None) -> dict:
        """搜索商品，返回解密后的完整明文 dict（含 wholesales[] 全字段）。

        state_value 显式传入时不读不写实例游标（并发隔离）；不传则沿用实例游标。
        遇 40060 抛 CaptchaRequired。
        """
        explicit = state_value is not None
        cursor = state_value if explicit else self.state_value
        p = dict(self.base)
        p.update({
            "o": self.signed_o(),
            "page": page,
            "pagesize": str(pagesize),
            "searchkey": keyword,
            "sort": sort,
            "token": self.body_token,
            "firstSearch": (page == 1) if first_search is None else first_search,
            "buttons": buttons or [],
            "buttonList": button_list or [],
            "stateValue": cursor,
        })
        r = self.s.post(config.ORIGIN + config.EP_SEARCH, json=p,
                        headers=self.headers, timeout=config.TIMEOUT_SEARCH)
        try:
            plain = decrypt_response(r.text)[1]
        except CaptchaRequired as exc:
            raise CaptchaRequired(
                exc.code,
                "遇 40060 风控拦截。请运行 python scripts/unlock.py 拿当次真 body "
                "并提交放行（批量场景请带 --store-id），或改用后台编排自动解锁重试。",
            ) from exc
        if plain.get("stateValue") and not explicit:
            self.state_value = plain["stateValue"]
        return plain

    def all_pages(self, keyword, max_pages: int = 10, **kw) -> list[dict]:
        """翻页聚合，按 wholesaleid 去重。

        使用局部游标逐页显式传递，不依赖实例游标，避免与外部调用互相污染。
        """
        seen: set = set()
        rows: list[dict] = []
        cursor = ""
        for page in range(1, max_pages + 1):
            data = self.search(keyword, page=page, first_search=(page == 1),
                               state_value=(cursor or None), **kw)
            ws = data.get("wholesales") or []
            if not ws:
                break
            for w in ws:
                wid = w.get("wholesaleid")
                if wid not in seen:
                    seen.add(wid)
                    rows.append(w)
            if data.get("stateValue"):
                cursor = data["stateValue"]
            if page >= (data.get("totalPage") or 1):
                break
        return rows

    # ── 详情 ─────────────────────────────────────────────────────────────
    def detail(self, wholesaleid) -> dict:
        """商品详情。返回 {'ok','code','message','data'}。

        code=40004 是真实业务状态（拼团活动暂未开始），不是失败；
        此时 data 为空，调用方应回退列表行的 priceToken 与 valid_date。
        """
        p = dict(self.base)
        p.update({
            "ex": config.EX_DETAIL,
            "trafficType": config.TRAFFIC_DETAIL,
            "wholesaleid": str(wholesaleid),
            "showRecentlyPurchasedFlag": True,
            "isClinic": 0,
            "scene": [0],
            "adConfigId": 0,
            "token": self.body_token,
        })
        r = self.s.post(config.ORIGIN + config.EP_DETAIL, json=p,
                        headers=self.headers, timeout=config.TIMEOUT_DETAIL)
        j = r.json()
        code = str(j.get("code", ""))
        msg = j.get("message", "")
        hint = ""
        if code == "40060":
            # 详情侧的 40060 是「前置行为验证」门槛，与易盾滑块不是同一套：
            # 实测 unlock.py 把滑块过了（checkCaptchaResult 返回 40001）之后详情仍可 40060。
            # 因此这里不能再笼统地让用户去跑 unlock.py，否则只会加深账号风控计数。
            hint = ("详情侧 40060 属前置行为验证门槛，unlock.py 只解得开搜索侧；"
                    "请改用 --no-detail（挂网价/折后价/阶梯价取自列表行 priceToken，不受影响），"
                    "或先用 cli.py probe --keyword <词> --detail 确认到底卡在哪一侧")
            msg = (msg + " | " + hint).strip(" |")
        d = j.get("data")
        return {"ok": code == config.SUCCESS_CODE and isinstance(d, dict),
                "code": code, "message": msg, "recovery_hint": hint,
                "kind": ("captcha" if code == "40060"
                         else "auth" if code == "40020" else ""),
                "data": d if isinstance(d, dict) else {}}

    # ── 价格（纯本地）────────────────────────────────────────────────────
    def price_view(self, row: dict) -> dict:
        """价格权威视图。纯本地计算，无网络。"""
        if self._price_decoder is None:
            self._price_decoder = PriceDecoder()
        return self._price_decoder.decode_row(row)

    # ── 切店 ─────────────────────────────────────────────────────────────
    def switch_store(self, target_store_id, store_info: dict | None = None,
                     user_name: str | None = None) -> dict:
        """会话级切换采购药店（纯 HTTP 两步）。

        切换后搜索请求体不含 storeId，服务端按会话决定价格/权限/券。
        返回 {'ok','code','message','step1','step2'}。
        """
        common = {
            "o": self.signed_o(),
            "page": 1,
            "pagesize": config.PAGESIZE,
            "token": self.body_token,
            "platform": config.PLATFORM,
            "version": config.VERSION,
        }
        s1 = dict(common)
        s1["targetStoreId"] = int(target_store_id)
        try:
            j1 = self.s.post(config.ORIGIN + config.EP_STORE_HINT, json=s1,
                             headers=self.headers, timeout=config.TIMEOUT_STORE).json()
        except Exception as exc:
            return {"ok": False, "code": "ERR", "message": str(exc)[:200],
                    "step1": {}, "step2": {}}
        c1 = str(j1.get("code", ""))
        if c1 and c1 != config.SUCCESS_CODE:
            return {"ok": False, "code": c1, "message": j1.get("message", ""),
                    "step1": j1, "step2": {}}

        si = dict(store_info) if store_info else {}
        si.setdefault("storeId", int(target_store_id))
        s2 = dict(common)
        s2.update({"operationType": 1, "storeInfo": si, "token": self.body_token})
        if user_name:
            s2["userName"] = user_name
        try:
            j2 = self.s.post(config.ORIGIN + config.EP_STORE_JOIN, json=s2,
                             headers=self.headers, timeout=config.TIMEOUT_STORE).json()
        except Exception as exc:
            return {"ok": False, "code": "ERR", "message": str(exc)[:200],
                    "step1": j1, "step2": {}}
        c2 = str(j2.get("code", ""))
        return {"ok": c2 == config.SUCCESS_CODE, "code": c2,
                "message": j2.get("message", ""), "step1": j1, "step2": j2}

    # ── 风控放行 ─────────────────────────────────────────────────────────
    def submit_captcha_body(self, body: dict) -> tuple[bool, str]:
        """纯 HTTP 提交当次真 body 放行 40060。

        body 必须是浏览器现场拖动后拦截到的完整 10 字段：
            platform / version / ua / ex / trafficType / ex1 / key / type / validate / token
        前提：本实例的 cookie 与 body 来自同一会话（rcfp + Token 一致）。
        假值、空值、过期值一律无效。

        返回 (是否放行成功, 响应文本前 1000 字符)。
        """
        try:
            r = self.s.post(config.ORIGIN + config.EP_CAPTCHA, json=body,
                            headers=self.headers, timeout=config.TIMEOUT_SUBMIT)
            txt = r.text
        except Exception as exc:
            return False, str(exc)[:300]
        # 解析 JSON 后按结构判定，避免 message 中偶然出现 "40001" 造成误判。
        try:
            j = json.loads(txt)
            accepted = (str(j.get("code")) == config.SUCCESS_CODE
                        and isinstance(j.get("data"), dict)
                        and j["data"].get("result") is True)
        except (json.JSONDecodeError, AttributeError, TypeError):
            accepted = False
        return accepted, txt[:1000]


def make_client(path: str | None = None) -> YsbClient:
    """构造已鉴权的 YsbClient（纯 HTTP，无浏览器）。凭证缺失时抛 CredentialError。"""
    from .credential import load
    cred = load(path)
    return YsbClient(cookie_str=cred.get("cookie_str", ""),
                     body_token=cred.get("body_token", ""))
