# 加密、签名与价格解码

## 目录

- [密钥派生](#密钥派生)
- [请求签名 o](#请求签名-o)
- [响应解密](#响应解密)
- [priceToken 解码](#pricetoken-解码)
- [价格结构 A 与 B](#价格结构-a-与-b)
- [展示价密文](#展示价密文)
- [导出价格口径](#导出价格口径)
- [自检向量](#自检向量)

## 密钥派生

三个种子都是前端硬编码常量（非用户数据），集中定义在 `ysb/config.py`。

```
key = MD5(seed).hexdigest()[:16].upper()   →  16 字节 ASCII，作 AES-128 密钥
```

| 用途 | 种子 | 派生结果 |
|---|---|---|
| 请求 `o` 签名 | `BgLIbJv08WC8fiOHdNxu` | `1AA00F7BB06A4E25` |
| 搜索响应解密 | `BhCLxFfFhd12K4qRGPfy` | `69091A0C978D8060` |
| 展示价密文解密 | `BsYQBcjyREqnPInAZjY3RzXXknsCaI62PPU0TfkAKZhQvdY5` | `D9BA088CC2B8B5C2` |

## 请求签名 o

```
ms  = 本地毫秒时间戳 + 服务端时间偏移
o   = base64( AES-128-ECB(key_req, PKCS7(str(ms))) )
```

**服务端只校验 base64/AES 格式合法，不校验内容。** 因此：

- 时间偏移不可用时回退到固定值 `61000` 毫秒
- 删除 `o` 会得到 `40050`

时间偏移通过 `getSystemTime` 获取，按 900 秒缓存 —— 每次搜索都打一次会让请求数翻倍，
并增加风控暴露面，而服务端并不校验这个值。

**所有需要签名的请求都走同一个方法** `YsbClient.signed_o()`，避免出现「某处带偏移、
某处不带」的不一致。

## 响应解密

```
data.o = base64( AES-128-ECB(key_resp) )  →  gzip(wbits=31)  →  JSON
```

- 无 IV、无 MAC
- `data.i` 为假表示未加密，直接返回
- `code` 非 `40001` 时按结构化异常抛出

**请求体不加密**，是明文 JSON，只带 `o` 签名字段。

## priceToken 解码

`priceToken` 是 protobuf 编码的 base64 串。解码器手写 wire 解析，不依赖 protobuf 库：

```
tag(varint) → field = tag >> 3, wire_type = tag & 7
```

- `wire_type` 0 = varint，2 = length-delimited，5 = 4 字节，1 = 8 字节
- group（3/4）不支持，遇到即停止
- 只收录能解码为 UTF-8 且「形如数字」或「含『折后』」的字符串值
- 任何解析异常都静默停止，不抛

### 字段语义

| field | 含义 | 导出列 |
|---|---|---|
| 2 / 5 | 基础单盒价（field 2 优先，回退 field 5） | `price_display` 的兜底来源 |
| 7 | 阶梯价数组（repeated） | `price_step` |
| 8 | 折后价明文串，形如「折后约¥14.85」 | `price_discount` |
| 9 | 最低价 | 不导出（易被误当折后价） |
| 12 | 划线价（**常见值为 `0.00`**） | `price_origin` 的优先来源 |
| 15 | 辅助价（积分价 / 建议价，视活动） | 不导出 |

**field 12 的陷阱**：字符串 `"0.00"` 在布尔判断中为真，直接写 `dash or base` 会把
`0.00` 当成原价导出。必须显式排除 `None` / `""` / `"0"` / `"0.0"` / `"0.00"` 后才回退。

## 价格结构 A 与 B

判定规则：行内任一明文价字段非 `None` 即为结构 A。

| 结构 | 行字段数 | 场景 | 权威展示价 |
|---|---|---|---|
| A 明文 | 85 | 服务端直返明文价 | `row['price']`，缺省回退 `priceToken` 基础价 |
| B 密文 | 76 | 拼团搜索 | `priceToken` 基础价 |

明文价字段（`ysb/config.py` 的 `PLAIN_PRICE_FIELDS`）：

```
price, stepPrice, minprice, singlePrice, chainPrice,
old_price, promotionalPrice, disPriceInfo, recommendedRetailPrice
```

这 9 个键在主字段字典里没有登记，导出全字段表时靠
`assets/field_dictionary_extra.json` 补中文表头。

## 展示价密文

`goodsPrice.priceShown` 是 AES-128-ECB 密文，用第三个种子解密，精确复现前端渲染逻辑。

**解密算法完全正确且可逆**（重加密能还原原密文），与前端 DOM 逐字节一致。
但**明文是按请求随机化的反爬混淆串**，跨请求不稳定。

结论：`goodsPrice` 是服务端冗余字段，**不是界面价格来源**。
解密结果只用于自检，任何路径都不得写入导出表的价格列。

## 导出价格口径

| 导出列 | 取值 |
|---|---|
| `price_display` | 价格视图的 `display_price` |
| `price_origin` | 划线价；为空或零值时回退基础价 |
| `price_discount` | 折后串解析出的数字；无 field 8 时留空 |
| `price_step` | 阶梯价去重：单档显示单值，多档显示「最低~最高」 |

**旧口径已废弃**：field 9（最低价）与 field 15（辅助价）曾被误当折后价。

**折后价不回填详情**：`disPriceInfo` 只用于详情页展示，不得回填列表行或其他商品行。

## 自检向量

`PriceDecoder.self_test()` 内置四组真实样本，必须全部通过：

| 检查 | 样本 | 期望 |
|---|---|---|
| 展示价解密 | `B0WCbonvehOcL1JnX+8MAw==` | `坑命囹` |
| 可逆性 | 重加密上面结果 | 还原原密文 |
| priceToken | `CP2/0cQEIAEqBTEzLjUyMgX/////BzoFMTMuNTI6BTEzLjUyQh` | 基础价 `13.52` |
| 结构识别 | 含 `price` 的行 | 判为结构 A，展示价 81.00 |

`python scripts/selftest.py --quick` 会跑这些向量。
