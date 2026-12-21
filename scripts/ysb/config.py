# -*- coding: utf-8 -*-
"""药师帮询价技能 · 常量唯一真相源。

所有端点、密钥种子、协议常量、超时与重试上限集中在此。
其他模块一律从这里 import，不得各自硬编码。

命名约定：
  EP_*     端点路径（相对 ORIGIN）
  SEED_*   AES 密钥派生种子
  TOKEN_*  priceToken protobuf 字段号
"""
from __future__ import annotations

__all__ = [
    "ORIGIN", "LOGIN_PAGE",
    "EP_SEARCH", "EP_FILTERS", "EP_FACET", "EP_DETAIL", "EP_SYSTEM_TIME",
    "EP_CAPTCHA", "EP_STORE_HINT", "EP_STORE_JOIN", "EP_CONFIRM_CAPTCHA",
    "EP_QR_INFO", "EP_QR_STATUS", "EP_USER_INFO",
    "PLATFORM", "VERSION", "UA_BODY", "UA_HEADER", "REFERER",
    "EX_SEARCH", "EX_DETAIL", "EX_LOGIN",
    "TRAFFIC_SEARCH", "TRAFFIC_DETAIL", "TRAFFIC_LOGIN",
    "PAGESIZE", "SEARCH_BASE_FIELDS",
    "SEED_REQ_O", "SEED_RESP", "SEED_PRICE",
    "TOKEN_FIELD_BASE", "TOKEN_FIELD_STEP", "TOKEN_FIELD_DISCOUNT",
    "TOKEN_FIELD_MIN", "TOKEN_FIELD_DASH", "TOKEN_FIELD_AUX",
    "PLAIN_PRICE_FIELDS", "SORTS", "FACET_KEYS",
    "TIMEOUT_SEARCH", "TIMEOUT_DETAIL", "TIMEOUT_FILTERS", "TIMEOUT_TIME",
    "TIMEOUT_STORE", "TIMEOUT_SUBMIT",
    "DVALUE_TTL_SEC", "DVALUE_FALLBACK_MS",
    "NETWORK_RETRIES", "NETWORK_BACKOFF_SEC",
    "UNLOCK_TIMEOUT", "MAX_UNLOCK_RETRIES", "PORT_BASE",
    "LOGIN_TIMEOUT", "LOGIN_TIMEOUT_WORKER", "MANUAL_WAIT",
    "POLL_INTERVAL", "QR_TTL_SECONDS", "MAX_AUTO_RELOAD",
    "MAX_DRAG", "MAX_SEARCH", "CORR_TOL", "GAP_MIN_CONF", "CORR_MAX_STEP",
    "TRUST_ENV_VALUES_OFF", "SUCCESS_CODE",
]

# ── 站点 ────────────────────────────────────────────────────────────────
ORIGIN = "https://dian.ysbang.cn"
LOGIN_PAGE = "/#/login"          # 非 API：登录器用它建立会话

SUCCESS_CODE = "40001"           # 服务端成功码（全接口统一）

# ── 端点 ────────────────────────────────────────────────────────────────
# POST
EP_SEARCH = "/wholesale-drug/sales/getWholesaleList/v4270"
EP_FILTERS = "/wholesale-drug/sales/getSearchFiltersForPc/v5400"
EP_FACET = "/wholesale-drug/sales/facetWholesaleList/v4270"
EP_DETAIL = "/wholesale-drug/sales/getPreferenceDetail/v5280"
EP_SYSTEM_TIME = "/commons-api/api/common/getSystemTime"
EP_CAPTCHA = "/wholesale-drug/verify/checkCaptchaResult"
EP_STORE_HINT = "/ysb-user/api/store/getHintForChangeStore/v4440"
EP_STORE_JOIN = "/ysb-user/api/store/joinDrugStore/v5260"
EP_CONFIRM_CAPTCHA = "/ysb-user/api/auth/confirmCaptchaCode"   # 登录前置，下发 rcfp cookie
# GET
EP_QR_INFO = "/ysb-user/api/qr/getQrLoginInfo"
EP_QR_STATUS = "/ysb-user/api/qr/qrLoginStatus"
EP_USER_INFO = "/ysb-user/api/user/getUserInfoForPC"

# 契约中存在但本技能未调用的端点（保留说明，避免误以为遗漏）：
#   /wholesale-drug/sales/calculateGoodsPrice  按量算价；返回的 priceShown 是
#   按请求随机化的反爬混淆串，不可当价格，因此不接入。
# EP_FACET 同理：分面动态计数，当前流程不需要。

# ── 硬门槛（删除会直接报错，不可改）────────────────────────────────────
PLATFORM = "pc"        # 删除 → 40003
VERSION = "6.7.0"      # 删除 → 40003
# 请求体 o 字段（AES 签名）缺失或格式非法 → 40050

# ── 非硬门槛但保持原样（服务端不校验，改动无收益）──────────────────────
UA_BODY = "Chrome156"
UA_HEADER = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/156.0.0.0 Safari/537.36"
)
REFERER = ORIGIN + "/"
# ex 字段含固定日期与路由名；服务端不校验其内容，仅作埋点。
EX_SEARCH = "2026-12-9 17:10 https://dian.ysbang.cn os=Windows 10 indexContent"
EX_DETAIL = "2026-12-9 17:10 https://dian.ysbang.cn os=Windows 10 drugInfo"
EX_LOGIN = "2026-12-9 17:10 https://dian.ysbang.cn os=Windows 10 login"
TRAFFIC_SEARCH = 1    # 搜索请求的 trafficSource 埋点值
TRAFFIC_DETAIL = 0    # 详情请求的 trafficSource 埋点值
TRAFFIC_LOGIN = 0     # 登录请求的 trafficSource 埋点值
PAGESIZE = "60"        # 注意：服务端要求字符串

# 搜索请求体的静态遗留字段。服务端不校验，客户端填默认值即可，调用方无需传。
SEARCH_BASE_FIELDS = {
    "ex1": "",
    "lastClick": -1,
    "classify_id": "",
    "onlyTcm": 0,
    "operationtype": 1,
    "qualifiedLoanee": 0,
    "drugId": -1,
    "tagId": "",
    "showRecentlyPurchasedFlag": True,
    "onlySimpleLoan": 0,
    "sn": "",
    "synonymId": 0,
    "activityTypes": [],
    "provider_filter": "",
    "factoryNames": "",
    "tcmGradeNames": [],
    "tcmExeStandardIds": [],
    "specs": "",
    "deliverFloor": 0,
    "purchaseLimitFloor": 0,
    "nextRequestKey": "",
    "adConfigId": 0,
    "stateValue": "",
    "filterLeyoProvider": False,
}

# ── 密钥种子 ────────────────────────────────────────────────────────────
# 派生规则见 crypto.aes_key：MD5(seed).hexdigest()[:16].upper() 作 16 字节 AES-128 密钥。
# 三者均为前端硬编码常量，非用户数据。
SEED_REQ_O = "BgLIbJv08WC8fiOHdNxu"   # 请求 o 签名字段
SEED_RESP = "BhCLxFfFhd12K4qRGPfy"    # 搜索响应 data.o 解密
SEED_PRICE = "BsYQBcjyREqnPInAZjY3RzXXknsCaI62PPU0TfkAKZhQvdY5"  # goodsPrice 展示价解密

# ── priceToken protobuf 字段语义 ────────────────────────────────────────
TOKEN_FIELD_BASE = (2, 5)   # 基础单盒价（field2 优先，回退 field5）
TOKEN_FIELD_STEP = 7        # 阶梯价数组（repeated）
TOKEN_FIELD_DISCOUNT = 8    # 折后价明文串，形如「折后约¥14.85」
TOKEN_FIELD_MIN = 9         # 最低价
TOKEN_FIELD_DASH = 12       # 划线价（常见值为 "0.00"，需判空后回退）
TOKEN_FIELD_AUX = 15        # 辅助价（积分价/建议价，视活动而定）

# 结构 A（服务端直返明文价，85 字段）用到的键。任一非 None 即判为结构 A。
PLAIN_PRICE_FIELDS = (
    "price", "stepPrice", "minprice", "singlePrice", "chainPrice",
    "old_price", "promotionalPrice", "disPriceInfo", "recommendedRetailPrice",
)

# ── 枚举 ────────────────────────────────────────────────────────────────
SORTS = ("默认", "月店数", "销量")            # 无升降序参数，服务端排序
FACET_KEYS = ("provider", "factory", "spec")  # buttonList 的 key 取值

# ── 超时（秒）───────────────────────────────────────────────────────────
TIMEOUT_SEARCH = 60    # 搜索响应含整页 60 条 + gzip 解密，抽样观测~45s
TIMEOUT_DETAIL = 40    # 详情约 120 顶层字段，抽样观测~35s
TIMEOUT_FILTERS = 40
TIMEOUT_TIME = 10      # getSystemTime
TIMEOUT_STORE = 30     # 切店两步各一次
TIMEOUT_SUBMIT = 40    # checkCaptchaResult

# ── 时间偏移 ────────────────────────────────────────────────────────────
DVALUE_TTL_SEC = 900        # 服务端时间偏移缓存 15 分钟；服务端只校验 o 的格式不校验内容
DVALUE_FALLBACK_MS = 61000  # getSystemTime 不可用时的回退偏移

# ── 重试 ────────────────────────────────────────────────────────────────
NETWORK_RETRIES = 2          # 多数瞬态网络错误在第二次重试内恢复
NETWORK_BACKOFF_SEC = 0.2    # 退避基数，实际等待 0.2*(第n次)

# ── 风控解锁 ────────────────────────────────────────────────────────────
UNLOCK_TIMEOUT = 900        # 单次解锁子进程上限：含触发搜索 + 拖动 + 提交 + 自验证
MAX_UNLOCK_RETRIES = 2      # 实例级累计上限（不随轮次重置，避免放大风控触发面）
PORT_BASE = 9342            # CDP 端口起点，多实例依次 +1

# ── 登录器 ──────────────────────────────────────────────────────────────
LOGIN_TIMEOUT = 300         # 人工扫码窗口
LOGIN_TIMEOUT_WORKER = 25   # 后台注入模式快速失败
POLL_INTERVAL = 2.5         # 二维码状态轮询间隔
QR_TTL_SECONDS = 170        # 服务端 180s 过期，留 10s 余量
MAX_AUTO_RELOAD = 3         # 二维码失效后自动重载次数

# ── 滑块求解 ────────────────────────────────────────────────────────────
MAX_DRAG = 15               # 自动拖动轮数上限
MAX_SEARCH = 700            # 触发风控的关键词轮搜次数上限
MANUAL_WAIT = 600           # 自动拖动全失败后的人工补滑窗口
CORR_TOL = 0.6              # 闭合校正容差（像素）
GAP_MIN_CONF = 0.75         # 缺口置信度闸门，低于此不拖（避免误检浪费一轮）
CORR_MAX_STEP = 60          # 补拖距离超过此值视为异常，放弃本轮

# ── 代理 ────────────────────────────────────────────────────────────────
# YSB_TRUST_ENV 取这些值时直连（忽略环境代理）；默认即直连。
TRUST_ENV_VALUES_OFF = ("0", "false", "no", "off")
