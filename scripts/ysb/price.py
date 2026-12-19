# -*- coding: utf-8 -*-
"""价格解码（纯本地计算，无网络）。

三条来源：
  路径 1  priceToken（protobuf）明文价 —— 唯一权威
  路径 2  goodsPrice.priceShown 密文 —— 按请求随机化的反爬混淆串，仅用于 DOM 一致性自检
  路径 3  结构 A 服务端直返明文字段 —— 85 字段场景

硬约束：路径 2 的解密结果不得写入任何导出表的价格列。
"""
from __future__ import annotations

import base64
import re

from cryptography.hazmat.primitives.ciphers import Cipher, algorithms, modes

from . import config
from .crypto import aes_key, pkcs7_strip

__all__ = ["PriceDecoder", "origin_price", "step_price_text"]

# 划线价字段（priceToken field12）常为 "0.00"。字符串 "0.00" 在布尔判断中为真，
# 直接用 `or` 回退会把 0.00 当成原价写出，因此必须显式排除这些空值。
_EMPTY_PRICE_VALUES = (None, "", "0", "0.0", "0.00")


class PriceDecoder:
    """药师帮价格解码器。所有方法无副作用，可独立调用。"""

    def __init__(self, seed_price: str = config.SEED_PRICE):
        self.key_price = aes_key(seed_price)

    # ── 路径 1：priceToken protobuf ──────────────────────────────────────
    @staticmethod
    def decode_price_token(token) -> dict:
        """解析 priceToken -> {字段号: [值, ...]}。

        手写 wire 解析（不依赖 protobuf 库）：
            tag(varint) -> field = tag >> 3, wire_type = tag & 7
        只收录能解码为 utf-8 且形如数字或含「折后」的字符串值。
        遇到不支持的 wire type 或越界即停止，不抛异常。
        """
        def varint(b, i):
            v = s = 0
            while i < len(b):
                c = b[i]
                i += 1
                v |= (c & 0x7F) << s
                if not c & 0x80:
                    return v, i
                s += 7
            raise ValueError("bad varint")

        out: dict[int, list[str]] = {}
        if not token:
            return out
        try:
            b = base64.b64decode(token + "=" * (-len(token) % 4))
        except Exception:
            return out
        i = 0
        while i < len(b):
            try:
                tag, i = varint(b, i)
            except ValueError:
                break
            fld, wt = tag >> 3, tag & 7
            if fld == 0:
                break
            try:
                if wt == 0:
                    val, i = varint(b, i)
                elif wt == 2:
                    ln, i = varint(b, i)
                    val = b[i:i + ln]
                    i += ln
                elif wt == 5:
                    val = b[i:i + 4]
                    i += 4
                elif wt == 1:
                    val = b[i:i + 8]
                    i += 8
                else:
                    break    # group（wire type 3/4）不支持
            except (ValueError, IndexError):
                break
            if isinstance(val, bytes):
                try:
                    s = val.decode("utf-8")
                except UnicodeDecodeError:
                    continue
                if re.fullmatch(r"\d+\.?\d*", s) or "折后" in s:
                    out.setdefault(fld, []).append(s)
        return out

    @staticmethod
    def price_from_token(token) -> dict:
        """从 priceToken 提取权威价格明细。"""
        f = PriceDecoder.decode_price_token(token)
        base = [f.get(n) for n in config.TOKEN_FIELD_BASE]
        base = next((x for x in base if x), [])
        step = f.get(config.TOKEN_FIELD_STEP) or []
        mn = f.get(config.TOKEN_FIELD_MIN) or []
        dash = f.get(config.TOKEN_FIELD_DASH) or []
        aux = f.get(config.TOKEN_FIELD_AUX) or []
        return {
            "base": base[0] if base else None,
            "step": step,
            "min": mn[0] if mn else None,
            "dash": dash[0] if dash else None,
            "aux": aux[0] if aux else None,
            "fields": f,
        }

    @staticmethod
    def discount_from_token(token) -> dict:
        """从 priceToken field8 提取折后价。

        无 field8 表示该商品无优惠（折后价等于挂网价），此时 discount 为 None。
        """
        f = PriceDecoder.decode_price_token(token)
        raw_list = f.get(config.TOKEN_FIELD_DISCOUNT) or []
        raw = next((x for x in raw_list if "折后" in str(x)), None)
        if not raw:
            return {"discount": None, "source": "token.field8(无)", "raw": None}
        m = re.search(r"(\d+\.?\d*)", str(raw))
        return {
            "discount": m.group(1) if m else None,
            "source": "token.field8",
            "raw": str(raw),
        }

    # ── 路径 2：goodsPrice AES-ECB 解密（仅自检用）───────────────────────
    def decrypt_cipher(self, b64) -> str:
        """解密单个 goodsPrice 密文，精确复现前端 _0x5dae9a。

        非 ASCII、非 base64、非 AES 块长度的值原样返回（它们本就是明文提示词）。
        """
        if not b64:
            return ""
        if not isinstance(b64, str):
            return str(b64)
        try:
            b64.encode("ascii")
        except UnicodeEncodeError:
            return b64
        if not re.fullmatch(r"[A-Za-z0-9+/=_-]+", b64):
            return b64
        try:
            ct = base64.b64decode(b64 + "=" * (-len(b64) % 4))
        except Exception:
            return b64
        if len(ct) < 16 or len(ct) % 16 != 0:
            return b64
        dec = Cipher(algorithms.AES(self.key_price), modes.ECB()).decryptor()
        raw = dec.update(ct) + dec.finalize()
        body, _ = pkcs7_strip(raw)
        return body.decode("utf-8", errors="replace")

    def decrypt_goods_price(self, goods_price) -> dict:
        """解密整个 goodsPrice 对象。

        前端把 priceShown[].text 显示为整数部分、decimalText 为小数部分，
        拼接即卡片上的价格文本。此结果仅用于与 DOM 核对，不可当价格。
        """
        if not isinstance(goods_price, dict):
            return {}
        out = {}
        for fld, val in goods_price.items():
            if isinstance(val, list):
                decs = []
                for x in val:
                    if isinstance(x, dict):
                        decs.append({
                            "text": self.decrypt_cipher(x.get("text")),
                            "decimalText": self.decrypt_cipher(x.get("decimalText")),
                            "isNumber": x.get("isNumber"),
                            "type": x.get("type"),
                        })
                    else:
                        decs.append(x)
                out[fld] = decs
            elif isinstance(val, str) and len(val) >= 16 and len(val) % 4 == 0:
                out[fld] = self.decrypt_cipher(val)
            else:
                out[fld] = val
        return out

    # ── 统一：单行 -> 价格视图 ───────────────────────────────────────────
    def decode_row(self, row: dict) -> dict:
        """自动识别结构 A/B，输出价格视图。纯本地、无网络、无副作用。"""
        has_plain = any(row.get(k) is not None for k in config.PLAIN_PRICE_FIELDS)
        token = row.get("priceToken") or ""
        gp = row.get("goodsPrice")
        view = {
            "structure": "A明文" if has_plain else "B密文",
            "token_fields": self.decode_price_token(token),
            "price_from_token": self.price_from_token(token),
            "discount_from_token": self.discount_from_token(token),
            "plain_fields": {k: row.get(k) for k in config.PLAIN_PRICE_FIELDS
                             if row.get(k) is not None},
            "goods_price_decrypted": self.decrypt_goods_price(gp) if gp else {},
        }
        pft = view["price_from_token"]
        # 结构 A 前端直接显示明文价；结构 B 显示 priceToken 明文价（权威）
        view["display_price"] = (row.get("price") or pft["base"]) if has_plain else pft["base"]
        return view

    # ── 自检（内置真实抓包样本）──────────────────────────────────────────
    def self_test(self) -> list[tuple[str, bool, object]]:
        """用真实样本验证解密算法。返回 [(名称, 是否通过, 实际值)]。"""
        checks = []
        c0_text = "B0WCbonvehOcL1JnX+8MAw=="
        dec_text = self.decrypt_cipher(c0_text)
        checks.append(("goodsPrice 解出 坑命囹", dec_text == "坑命囹", dec_text))

        raw = ("坑命囹" + "\x07" * 7).encode("utf-8")
        re_enc = base64.b64encode(
            Cipher(algorithms.AES(self.key_price), modes.ECB()).encryptor().update(raw)
        ).decode()
        checks.append(("重加密还原密文", re_enc == c0_text, re_enc))

        tok = "CP2/0cQEIAEqBTEzLjUyMgX/////BzoFMTMuNTI6BTEzLjUyQh"
        pft = self.price_from_token(tok)
        checks.append(("priceToken 解出 13.52", pft["base"] == "13.52", pft["base"]))

        row_a = {"drugname": "样本", "price": 81.00, "stepPrice": [81, 79.9], "minprice": 79.90}
        va = self.decode_row(row_a)
        checks.append(("结构 A 识别",
                       va["structure"] == "A明文" and va["display_price"] == 81.00,
                       va["structure"]))
        return checks


def origin_price(price_from_token: dict) -> str:
    """导出列 price_origin 的取值。

    优先划线价（field12），但划线价常为 "0.00" 这类空值，必须显式排除后
    才回退到基础价（field2/5）。直接写 `dash or base` 会把 0.00 当原价导出。
    """
    dash = price_from_token.get("dash")
    if dash is not None and str(dash).strip() not in _EMPTY_PRICE_VALUES:
        return str(dash)
    base = price_from_token.get("base")
    return "" if base is None else str(base)


def step_price_text(step_vals) -> str:
    """导出列 price_step 的取值。

    priceToken field7 档位价：单档显示单值；多档去重后显示「最低~最高」。
    """
    uniq: list[str] = []
    for x in step_vals or []:
        s = str(x)
        if s and s not in uniq:
            uniq.append(s)
    if len(uniq) < 2:
        return uniq[0] if uniq else ""
    nums = []
    for s in uniq:
        try:
            nums.append(float(s))
        except ValueError:
            pass
    if not nums:
        return "|".join(uniq)
    lo, hi = min(nums), max(nums)
    # 去重后只剩一个不同数值时显示单值，避免退化的「13.52~13.52」
    return str(lo) if lo == hi else f"{lo}~{hi}"
