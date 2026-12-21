# -*- coding: utf-8 -*-
"""药师帮询价技能核心库（纯 HTTP，零浏览器依赖）。

用法（脚本式，sys.path 需包含 scripts/ 目录）：
    python scripts/cli.py search "关键词"

包内导入一律用相对导入，不依赖 sys.path 之外的约定。
"""
from __future__ import annotations

__version__ = "2.6.0"

from . import config, errors
from .client import YsbClient, make_client
from .credential import default_path as default_credential_path, load as load_credential, status as credential_status
from .crypto import decrypt_response, make_o
from .errors import (ApiError, AuthRequired, CaptchaRequired, ConfigError,
                     CredentialError, DetailNotAvailable, YsbError, error_kind)
from .facets import build_button_lists, fuzzy_match, get_facets_for, resolve
from .inquiry import (ALL_COLUMNS, APPEND_COLUMNS, CORE_COLUMNS,
                      batch_inquiry_ex, fetch_one, normalize_row)
from .price import PriceDecoder, origin_price, step_price_text

__all__ = [
    "__version__",
    "config", "errors",
    "YsbClient", "make_client",
    "default_credential_path", "load_credential", "credential_status",
    "decrypt_response", "make_o",
    "ApiError", "AuthRequired", "CaptchaRequired", "ConfigError",
    "CredentialError", "DetailNotAvailable", "YsbError", "error_kind",
    "build_button_lists", "fuzzy_match", "get_facets_for", "resolve",
    "ALL_COLUMNS", "APPEND_COLUMNS", "CORE_COLUMNS",
    "batch_inquiry_ex", "fetch_one", "normalize_row",
    "PriceDecoder", "origin_price", "step_price_text",
]
