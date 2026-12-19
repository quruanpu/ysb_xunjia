# 接口契约

药师帮采购站 `https://dian.ysbang.cn` 的接口清单、请求体、返回结构与错误码。
机器可读版本见 `assets/openapi.yaml`。

## 目录

- [端点清单](#端点清单)
- [硬门槛与可选参数](#硬门槛与可选参数)
- [搜索请求体](#搜索请求体)
- [搜索返回结构](#搜索返回结构)
- [详情返回结构](#详情返回结构)
- [错误码](#错误码)
- [切店两步](#切店两步)
- [风控放行](#风控放行)

## 端点清单

除两个扫码接口与用户信息接口为 GET 外，其余全部为 POST + JSON。

| 端点 | 方法 | 用途 | 代码位置 |
|---|---|---|---|
| `/wholesale-drug/sales/getWholesaleList/v4270` | POST | **核心搜索（必建）** | `ysb/client.py` `search()` |
| `/wholesale-drug/sales/getSearchFiltersForPc/v5400` | POST | 筛选候选（明文，无加密） | `ysb/facets.py` `get_facets_for()` |
| `/wholesale-drug/sales/facetWholesaleList/v4270` | POST | 分面动态计数（契约存在，代码未调用） | — |
| `/wholesale-drug/sales/getPreferenceDetail/v5280` | POST | 商品详情 | `ysb/client.py` `detail()` |
| `/wholesale-drug/sales/calculateGoodsPrice` | POST | 按量算价（契约存在，代码未调用） | — |
| `/commons-api/api/common/getSystemTime` | POST | 服务端时间 | `ysb/client.py` `dvalue_ms()` |
| `/wholesale-drug/verify/checkCaptchaResult` | POST | 风控放行 | `ysb/client.py` `submit_captcha_body()` |
| `/ysb-user/api/store/getHintForChangeStore/v4440` | POST | 切店第 1 步 | `ysb/client.py` `switch_store()` |
| `/ysb-user/api/store/joinDrugStore/v5260` | POST | 切店第 2 步（会话级生效） | `ysb/client.py` `switch_store()` |
| `/ysb-user/api/auth/confirmCaptchaCode` | POST | 登录前置，下发 `rcfp` cookie | `scripts/login.py` |
| `/ysb-user/api/qr/getQrLoginInfo` | GET | 取二维码 | `scripts/login.py` |
| `/ysb-user/api/qr/qrLoginStatus` | GET | 轮询登录态 | `scripts/login.py` |
| `/ysb-user/api/user/getUserInfoForPC` | GET | 用户信息 / 凭证远端校验 | `scripts/login.py` |

`calculateGoodsPrice` 与 `facetWholesaleList` 保留在契约中但未接入：
前者返回的 `priceShown` 是按请求随机化的反爬混淆串，不可当价格；后者当前流程不需要。

## 硬门槛与可选参数

| 参数 | 必须 | 删除后果 |
|---|---|---|
| `platform=pc` | 是 | `40003` |
| `version=6.7.0` | 是 | `40003` |
| `o`（AES 签名） | 是 | `40050` |
| 登录态（cookie `Token` **或** body `token`） | 二选一 | `40020` |

以下参数服务端不校验，客户端保持原样即可，**删除仍返回 `40001`**：
`ua`、`trafficType`、`ex`、`ex1`、`pagesize` 及其余静态遗留字段。

## 搜索请求体

极简可行集（9~11 个字段即可 `40001`）：

```
platform, version, o, searchkey, page, pagesize, sort, token, firstSearch
```

客户端另外自动填入 24 个静态遗留字段（`classify_id` / `drugId=-1` / `tagId` /
`synonymId=0` / `activityTypes=[]` / `provider_filter` 等），调用方无需传。
完整定义见 `ysb/config.py` 的 `SEARCH_BASE_FIELDS`。

`search()` 追加或覆盖的字段：

| 字段 | 说明 |
|---|---|
| `o` | 带服务端时间偏移的签名 |
| `page` | 从 1 开始 |
| `pagesize` | 字符串，默认 `"60"` |
| `searchkey` | 搜索词；批准文号传**纯号**（如 `Z42021920`，去掉「国药准字」前缀） |
| `sort` | 仅 `默认` / `月店数` / `销量`，无升降序参数 |
| `token` | 会话 body token |
| `firstSearch` | 首搜 true、翻页 false，默认按 `page == 1` 判定 |
| `buttons` | 快捷标签数组 |
| `buttonList` | 维度筛选数组 |
| `stateValue` | 翻页游标 |

## 搜索返回结构

响应体是 `{code, data:{i:true, o:base64}}`，`data.o` 经 AES-128-ECB + gzip 解密后得到明文。

| 顶层键 | 含义 |
|---|---|
| `wholesales[]` | 当页商品数组，每行 76（结构 B）或 85（结构 A）个字段 |
| `queryNum` / `totalPage` | 命中数 / 总页数 |
| `buttons[]` | 服务端按词下发的快捷标签 |
| `stateValue` | 翻页游标，客户端自动接续 |
| `sampleSackWs` | 样品袋推荐（另一组商品，通常不用） |

`wholesales[]` 常用字段：

| 字段 | 中文 | 备注 |
|---|---|---|
| `wholesaleid` | 批发商品 ID | **取详情与价格的钥匙** |
| `drugname` | 商品名 | |
| `manufacturer` | 厂家 | |
| `abbreviation` | 商家简称 | **展示用这个**，`provider_name` 常为空 |
| `brand` | 品牌 | |
| `specification` | 规格 | |
| `valid_date` | 有效期 | 或 `joinCarMap.validDate` |
| `promotion_type` / `activitytype` | 活动类型 | |
| `tagList` / `wsTags` / `excellentTags` / `wholesaleLabelList` / `globuyLables` | 标签角标 | 值本身即中文 |
| `priceToken` | 价格令牌 | **权威价来源**，交给价格视图解码 |
| `goodsPrice` | 展示价密文 | 反爬混淆，**不可当价格** |

## 详情返回结构

返回 `{ok, code, message, data}`，`ok = (code == 40001 且 data 是对象)`。

| 想要的结果 | 取法 |
|---|---|
| 明文价格 | `data['price']` / `data['old_price']` / `data['promotionalPrice']` |
| 折后信息 | `data['disPriceInfo']`（仅详情展示，**不得回填列表或其他商品行**） |
| 中文说明书 | `data['pcWsInfoList']['drugInfoListLeft'/'Right'/'Bottom'][].title`，正文在 `[].content[].texts[].text` |
| 基础信息 | `data['druginfo']['specification'/'manufacturer'/'approval'/'indication'/'medicareCode'/'medicare']` |
| 效期 / 生产日期 | `data['expireDate']` / `data['prodDate']` |
| 标签 | `data['wsTagList']` / `data['excellentTags']` / `data['specialOfferLabelInfo']` / `data['fastDeliveryFlag']` |
| 购物车信息 | `data['joinCarMap']` |

成功详情约 120 个顶层字段 / 269 条路径，全明文。

## 错误码

| code | 含义 | 处理 |
|---|---|---|
| `40001` | 成功 | 唯一放行码 |
| `40003` | 缺 `version` / `platform` | 内部配置问题，应升级技能版本 |
| `40004` | 详情：拼团活动暂未开始 | **真实业务状态**，价格与效期回退列表行，不算失败 |
| `40020` | 需登录 | `python scripts/login.py --reuse`；后台编排标记 `needs_login`、不重试、退出码 4 |
| `40050` | `o` 签名缺失或格式非法 | 内部配置问题，应升级技能版本 |
| `40060` | 风控拦截 | 走风控处理流程 |

技能内部用结构化异常承载这些码（`ysb/errors.py`），编排层按类型分流，不做字符串子串匹配。

## 切店两步

```
POST getHintForChangeStore/v4440  { targetStoreId, o, page, pagesize, token, platform, version }
   ↓ code 为空或 40001 才继续
POST joinDrugStore/v5260          { operationType:1, storeInfo:{storeId,address,storeTitle}, token, ... }
   ↓ code == 40001 即成功
```

**切换后搜索请求体不含 `storeId`**，服务端按会话中已切换的店决定价格、权限与券。
所以「换店查」= 先切会话，再正常搜索。

门店映射不在技能包内（`assets/stores.json` 默认空），用
`python scripts/cli.py store --add <storeId> "<门店名>"` 添加。

## 风控放行

`POST /wholesale-drug/verify/checkCaptchaResult`，请求体必须包含完整 10 个字段：

```
platform, version, ua, ex, trafficType, ex1, key, type, validate, token
```

- `type` 取 `WS_QUERY` 或 `WS_QUERY_USER`
- `validate` 形如 `CN31_<base64>_v_i_1`
- 前提：客户端 cookie 与 body 来自**同一会话**（`rcfp` + `Token` 一致）

成功响应：`{"code":"40001","message":"验证通过，请继续操作","data":{"result":true}}`

放行判定按 JSON 结构判断（`code == 40001` 且 `data.result is True`），
不用字符串匹配 —— `message` 里偶然出现 `40001` 会造成误判。

风控机制与放行流程见 `references/risk-control.md`。
