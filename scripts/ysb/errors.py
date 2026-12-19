# -*- coding: utf-8 -*-
"""结构化异常：把服务端 code 变成可判断的类型，不再用字符串子串匹配。

只覆盖 API 数字码（40001/40003/40004/40020/40050/40060）。
登录器（scripts/login.py）自有的字符串错误码体系不在此列，两套互不干扰。
"""
from __future__ import annotations

__all__ = [
    "YsbError", "ApiError", "ConfigError", "DetailNotAvailable",
    "AuthRequired", "CaptchaRequired", "CredentialError",
    "raise_for_code", "error_kind",
]


class YsbError(Exception):
    """技能内所有可预期错误的基类。`code` 是结构化字段，可安全用于分支判断。"""

    def __init__(self, code: str, message: str = "", raw=None):
        self.code = str(code or "")
        self.message = str(message or "")
        self.raw = raw
        super().__init__(f"[{self.code}] {self.message}" if self.code else self.message)

    def to_dict(self) -> dict:
        return {"code": self.code, "message": self.message,
                "type": type(self).__name__}


class ApiError(YsbError):
    """未列入已知清单的服务端返回码。"""


class ConfigError(YsbError):
    """40003 / 40050：缺 platform/version 或 o 签名非法。属技能内部问题，应升级版本。"""


class DetailNotAvailable(YsbError):
    """40004：拼团活动暂未开始。这是真实业务状态，不是失败。

    调用方应回退到列表行的 priceToken 与 valid_date。
    """


class AuthRequired(YsbError):
    """40020：凭证缺失或已过期，需要重新扫码登录。"""


class CaptchaRequired(YsbError):
    """40060：风控拦截，需要拿当次真 validate 提交放行。"""


class CredentialError(RuntimeError):
    """凭证文件缺失、损坏或缺少必需字段。"""


_CODE_TO_CLASS = {
    "40003": ConfigError,
    "40004": DetailNotAvailable,
    "40020": AuthRequired,
    "40050": ConfigError,
    "40060": CaptchaRequired,
}


def raise_for_code(code, message: str = "", raw=None) -> None:
    """按服务端 code 抛出对应异常。code 为 40001 时不抛。"""
    c = str(code or "")
    if c == "40001":
        return
    cls = _CODE_TO_CLASS.get(c, ApiError)
    raise cls(c, message, raw)


def error_kind(exc: Exception) -> str:
    """把异常归类为 captcha / auth / error，供编排层分流。

    只看结构化 code，不做字符串子串匹配 —— 搜索词或商品 ID 里恰好含
    "40060" 这类数字串时不会误判。
    """
    if isinstance(exc, CaptchaRequired):
        return "captcha"
    if isinstance(exc, AuthRequired):
        return "auth"
    # 兜底：直接抛基类 YsbError 时按结构化 code 归类，避免退化成 "error"
    # 而让编排层把风控当普通网络错误重试。
    code = str(getattr(exc, "code", "") or "")
    if code == "40060":
        return "captcha"
    if code == "40020":
        return "auth"
    return "error"
