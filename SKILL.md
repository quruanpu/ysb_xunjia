---
name: yaoshibang-inquiry-assistant
version: 2.7.0
author: "刘蕊成"
display_name: "药师帮询价助手"
display_name_en: "Yaoshibang-Inquiry-Assistant"
description: "药师帮询价助手——帮助商家前端询价，使用需官方账号，按官方鉴权！面向药师帮（dian.ysbang.cn）B2B 采购站的商品询价：查药品价格、按商家/厂家/规格/快捷标签筛选、排序、翻页、取商品详情、导出询价表、批量后台询价，以及 40060 风控滑块解锁。凡涉及 药师帮、ysbang、药品询价、查药价、药品比价、导出询价表、批量询价、40060 风控，一律用本技能。"
description_zh: "调用药师帮官方接口做商家前端询价，登录与询价按官方鉴权，仅风控滑块需浏览器现场拖动；产出五张工作表的询价 xlsx 与 JSON 结果。"
description_en: "Programmatic drug price inquiry on the Yaoshibang (dian.ysbang.cn) B2B store for merchants, using official accounts and official authentication; search/filter/sort/paginate/detail, decode authoritative prices, export xlsx, and unlock 40060 risk-control sliders."
triggers: 药师帮；ysbang；药品询价；查药价；药品比价；导出询价表；批量询价；40060 风控；前端询价
examples_zh:
  - "帮我查一下布洛芬缓释胶囊在药师帮各商家的价格并导出表格"
  - "在药师帮按销量排序翻 3 页查三金片，只看央拓医药的商品"
  - "药师帮询价提示 40060，帮我解锁后继续批量导出"
examples_en:
  - "Query ibuprofen prices across sellers on Yaoshibang and export to xlsx"
  - "Search sanjinpian sorted by sales, 3 pages, only one seller"
  - "Yaoshibang returns 40060; unlock and continue the batch export"
license: "MIT"
compatibility: "Python 3.10+；必装 requests、cryptography、openpyxl；登录/滑块可选 patchright、pillow、qrcode；Windows 控制台需 PYTHONIOENCODING=utf-8。"
---

# 药师帮询价助手

> 帮助商家前端询价，使用需官方账号，按官方鉴权！

对药师帮采购站做程序化询价：登录 → 搜索 → 筛选 → 排序 → 翻页 → 详情 → 权威价格 → 导出。
**登录与询价全程调用药师帮官方接口、按官方鉴权（用商家本人的官方账号）；仅风控滑块需要浏览器现场拖动。**

本技能只服务药师帮站点，不是通用爬虫。

## 能力边界（先读）

| 能做 | 怎么做 |
|---|---|
| 扫码登录 | 纯 HTTP + tkinter 二维码窗口，**唯一需要人工的一步** |
| 切换采购药店 | 纯 HTTP 两步，会话级生效 |
| 搜索 / 筛选 / 排序 / 翻页 | 纯 HTTP |
| 商品详情 | 纯 HTTP（`40004` 是真实业务状态，不算失败） |
| 权威价格 | 纯本地解码 `priceToken` protobuf |
| 导出 xlsx | 核心表 + 全字段保真表 |
| 批量 / 后台 / 多实例 | 并发 + 遇 `40060` 自动解锁重试 |
| 风控 `40060` 放行 | 浏览器现场拖动拿真 validate → 同会话纯 HTTP 提交 |

| 不能做 | 原因 |
|---|---|
| 纯协议拿风控 validate | 重放与首次提交双路径实测均不可行 |
| 控制风控触发时机 | 服务端裁决，客户端不可控 |
| 账号密码 / 短信登录 | 未支持，只有扫码 |
| 复现排序权重公式 | 服务端私有，只能行为等价复现 |

## 三步决策（每次任务开始先走）

```
① 环境与凭证就绪吗？
   python scripts/doctor.py          环境自检，有阻断项时按提示修复
   python scripts/cli.py status      只读查凭证（不联网、不弹窗）
   凭证是否过期以实际询价返回 40020 为准；缺失或 40020 → 走「登录」

② 用户要什么？
   单品查价 / 批量导出 / 换店查 / 只要详情 / 后台跑一批

③ 遇到 40060 吗？
   走「风控处理」：拿当次真 body 提交放行
```

## 环境前置

首次使用先跑 `python scripts/doctor.py`。它只检测、不自动安装，逐项给出可复制的修复命令与缺失影响。

- **必需**：Python ≥ 3.12、`requests`、`cryptography`、`openpyxl`、可访问 `dian.ysbang.cn`
- **登录需要**：含 tkinter 的 Python、`qrcode[pil]`
- **风控解锁需要**：`patchright`、`pillow`、系统 Edge、`curl`
  （驱动系统已装的 Edge，**不需要下载 Chromium**）

pip 慢或失败时换镜像：

```bash
python -m pip install <包名> -i https://pypi.tuna.tsinghua.edu.cn/simple
python -m pip install <包名> -i https://mirrors.aliyun.com/pypi/simple
```

完整排查见 [troubleshooting.md](references/troubleshooting.md)。

### Windows 控制台必做设置

Windows PowerShell 控制台默认 GBK，**中文关键词传不进去、输出全是乱码**，实测会让每次任务白跑几轮。
开工前先设编码，并把结果落文件而不是靠肉眼看终端：

```powershell
$env:PYTHONIOENCODING = "utf-8"
[Console]::OutputEncoding = [Text.Encoding]::UTF8
```

三条已验证的坑：

- **别用 `python -c "..."` 传中文或带 `[]` 的表达式** —— PowerShell 会先解析引号/方括号，
  报 `MissingTypename` 或把中文打乱。要跑代码就写成 `.py` 文件再执行。
- **别用 `>` 重定向再读文件** —— PowerShell 5.1 的 `Out-File` 默认 UTF-16，
  读出来是二进制。要么加 `-Encoding utf8`，要么让程序自己写文件。
- 乱码**通常只是显示层问题**，传参与落盘内容是对的。判断成败看退出码和落盘文件，
  别因为终端显示乱码就重跑一次线上请求。

## 必需输入（缺哪项就问用户）

```
1. 【必须】品种清单
   来源：直接对话 / 或给文件路径
   格式：逗号分隔的药品名，或 txt（每行一个）/ csv / xlsx（取第一列）

2. 【可选】筛选条件
   商家简称、厂家、规格、快捷标签、排序（默认/月店数/销量）、页数

3. 【可选】目标门店
   门店名或 storeId；未配置时用当前登录账号的默认门店
   新增映射：python scripts/cli.py store --add <storeId> "<门店名>"

4. 【首次必须】扫码登录
   运行 python scripts/login.py --reuse，会弹出二维码窗口，
   用药师帮 APP 扫码并在手机确认，窗口自动关闭即成功（不要重复扫）
```

**筛选值不需要用户提供** —— 商家/厂家/规格的完整候选由技能动态从服务端获取。
**登录地址固定** 为 `https://dian.ysbang.cn`，不需要问用户。

## 标准工作流

```bash
# ① 环境与凭证
python scripts/doctor.py
python scripts/cli.py status

# ② 登录（凭证缺失或 40020 时）
python scripts/login.py --reuse

# ③ 看权威候选（简称 → 全名，零猜测）
python scripts/cli.py plan "<商品词>" --providers "<商家简称>"

# ④ 单页看结构
python scripts/cli.py search "<商品词>" --sort 销量 --page 1 --limit 5

# ⑤ 批量导出全字段
python scripts/cli.py export "<词1>,<词2>" --pages 3 --workers 5 --out .runtime/output/

# ⑥ 遇 40060 —— 先分清是哪个接口
python scripts/cli.py probe --keyword "<词>" --detail
#   search 就返回 40060  → 跑下面的 unlock.py 现场放行
#   只有 detail 返回 40060 → unlock.py 解不开它（见下方警告），改用 --no-detail

python scripts/unlock.py --store-id <storeId> --store-title "<药店名>" \
  --credential "$LOCALAPPDATA/ysb-operations-query/credential.json" \
  --sync-credential "$LOCALAPPDATA/ysb-operations-query/credential.json"
```

> **`40060` 有两个独立闸门。** `unlock.py` 靠连续搜索撞滑块，只解开**搜索**侧；
> **详情**侧的 40060 它解不开（已实盘验证：`verdict.ok=true` 后 detail 仍 40060）。
> 详情被锁时不要拿 unlock.py 反复冲击账号，直接 `--no-detail` —— 挂网价 / 折后价 /
> 阶梯价本就取自列表行的 `priceToken`，不受影响，只损失批文、医保、详情效期等补充字段。
> 详见 [risk-control.md](references/risk-control.md)。

## 命令参考

全部命令在技能根目录执行。**`--credential` 是全局参数，必须放在子命令之前**（`cli.py --credential <路径> search <词>`），放到子命令后面会被判为参数错误。

退出码：`0` 成功 / `1` 参数或业务错误 / `3` 部分失败 / `4` 需重新登录。

### `scripts/cli.py` — 询价主链路（Agent 唯一命令面）

| 子命令 | 用途 | 关键参数 |
|---|---|---|
| `status` | 只读凭证状态 | — |
| `plan` | 口语 → 参数计划 | `keyword` `--sort` `--providers` `--factories` `--specs` |
| `search` | 单页搜索 | `keyword` `--sort` `--page` `--pagesize` `--limit` + 筛选参数 |
| `detail` | 商品详情 | `wholesaleid` |
| `price` | 价格视图 | `wholesaleid` 或 `--token`（离线解价） |
| `export` | 批量询价 + 导出 | `keywords` `--pages`(默认 3) `--workers` `--sort` `--out` `--no-detail` + 筛选参数 |
| `store` | 门店 | `store_id` `--list` `--add <id> <name>` `--title` `--address` `--user` |
| `probe` | 连通探测 | `--keyword` `--detail` |

**筛选参数**（`search` / `export` 通用）：

```
--provider <简称>        商家（自动匹配候选全名）
--provider-exact <全名>  商家（精确匹配）
--factory / --factory-exact    厂家
--spec / --spec-exact          规格
--button <KEY> <VALUE>   快捷标签，值须取自响应 buttons[]
```

**筛选的三条规则**：

1. 候选值一律取自服务端下发的候选，技能自动匹配，**不要自己拼**。
2. 同一维度命中多个候选时，服务端会去重漏数据。
   `search` 会**报错**要求精确指定；`export` 会**自动拆成多次查询再并集**。
3. 快捷标签、维度筛选、排序三者正交，可叠加取交集。

**命名区分**：Python 参数是 `button_list` / `buttons`（下划线）；发到服务端的 HTTP 请求体键是 `buttonList` / `buttons`（驼峰）。用命令行时不需要关心，客户端自动映射。

### `scripts/login.py` — 扫码登录

`--check` 环境自检（不弹窗） / `--status` 只读验证（含远端校验） / `--reuse` 有效复用、失效弹窗（**首选**） / `--no-remote` 跳过远端校验。

### `scripts/unlock.py` — 风控 40060 放行

`--store-id` `--store-title` `--address` `--user` `--stop-at-slider` `--profile-dir` `--port` `--runtime-dir` `--credential` `--sync-credential` `--headless` `--login-timeout`

**批量场景必须带 `--store-id`**，否则放行后会话店铺可能与任务不一致，价格口径全错。

### `scripts/doctor.py` — 环境自检

### `scripts/selftest.py` — 技能自检

```bash
python scripts/selftest.py            # 全量离线自检
python scripts/selftest.py --quick    # 只跑核心向量
python scripts/selftest.py --arch     # 只跑架构与一致性审计
python scripts/selftest.py --online   # 在线冒烟（需有效凭证，默认不跑）
```

## 输出

`export` 产出 xlsx，五张工作表：

- **询价核心表**：36 列（26 列基线 + 10 列追加），全中文表头，一行一商品
- **全字段保真**：**搜索响应行**的全部原始字段，表头中文优先，查不到时退回英文
- **详情全字段**：**详情接口响应**的全部顶层字段（抽样观测 列）。
  详情是独立接口的独立数据，只收录真正取到详情的那些行；
  用 `--no-detail` 或详情被风控挡住时该表只有表头
- **详情说明书**：把埋在 `druginfo` 嵌套块里、服务端带中文标签的高价值文本字段
  （批准文号 / 通用名 / 包装规格 / 生产厂家 / 医保代码 / 主要成分 / 功能主治 /
  用法用量 / 不良反应 / 禁忌 / 注意事项 / OTC分类 / 建议零售价 …）摊平成带名列。
  列清单见 `assets/detail_manual_fields.json`，仅收录真正取到详情的行
- **派生业务字段**：业务规范『全都补』的业务列，分两类来源：
  - **搜索行**（详情被风控也产出）：起购 / 限购 / 库存 / 库存状态 / 已拼数量 / 券类型 / 券文案 / 券面额，
    及 8 个标签命中判定（国家医保 / 买过的店 / 1盒起购 / 拼团包邮 / 开票快 / 发货快 / 顺丰 / 京东，命中记「是」）。
    以及**阶梯价逐档展开**：`阶梯价1档`…`阶梯价5档`（priceToken field7 各档价，不再塌缩成一个区间）+
    `阶梯门槛(件)`（joinCarMap.stepCnt 过滤 INT_MAX 哨兵后的真实数量档），修复「只能看见一档」。
  - **详情行**（取到详情才填，否则留空、不冒充「否」）：是否旗舰店 / 商品分类路径 / 活动起止时间 /
    店铺上架种数 / 店铺经营概况 / 销量(件)。
  列清单见 `assets/derived_fields.json`；成交金额 / 下单人数 / 商家类型码 因证据不足登记在 `_excluded` 未建列。

后四张表都靠 `品种` + `批发商品ID` 关联回核心表。**「全字段保真」只覆盖搜索行，
不含详情页**——详情字段看第三、第四张表，业务派生看第五张表。

表头中文名分三层来源，**可信度不同**：核心表 26 列有实证；详情说明书表的列名
由服务端 title + 真实抓包值锚定（A 级，见 `取值实证`）；
「全字段保真 / 详情全字段」两表优先取 `field_dictionary_frontend.json`（带出处与
A/B/V/N 等级的实证名），其次才是主字典里**按字段名直译**出来的名字。因此这两张表里
部分表头可能仍显得笼统（如「描述」「数量」），**不要把它们的措辞当成前端原文**。

每行还带本次查询的 `命中商品总数` / `总页数` / `排序方式`，
用于判断「这个品种全站共多少条、我抓的样本占多大比例」。

JSON 结果含 `stats` / `errors[]` / `recovery_hint`。**有错误时退出码为 3，绝不伪装成功。**

### 价格口径（唯一权威，不可变更）

| 列 | 来源 |
|---|---|
| `price_display` 挂网价(元)/当前价(元) | 价格视图的 `display_price` |
| `price_origin` 原价 | `priceToken` 划线价；为空或 `0.00` 时回退基础价 |
| `price_discount` 折后价 | `priceToken` 折后串；无优惠留空 |
| `price_step` 阶梯价 | `priceToken` 阶梯数组；单档单值，多档「最低~最高」 |

**`goodsPrice` 展示价密文是按请求随机化的反爬混淆串，解密结果只用于自检，任何情况下都不得当作价格值。**

## 路由表（按任务载入参考文档）

| 用户任务 / 关键词 | 载入文档 |
|---|---|
| 接口、端点、请求体、错误码、参数字段 | [api-contract.md](references/api-contract.md) |
| 筛选、排序、翻页、详情、切店、快捷标签 | [params.md](references/params.md) |
| 签名、解密、价格解码、价格结构 | [crypto-and-price.md](references/crypto-and-price.md) |
| 登录、凭证、40020、扫码 | [login.md](references/login.md) |
| 40060 风控、滑块、验证码、凭证回写 | [risk-control.md](references/risk-control.md) |
| 批量、后台、多实例、自动重试 | [batch.md](references/batch.md) |
| 字段含义、中文名、数据口径 | [fields.md](references/fields.md) |
| 报错排查、环境修复、网络问题 | [troubleshooting.md](references/troubleshooting.md) |

机器可读契约在 `assets/openapi.yaml`，字段字典在 `assets/field_dictionary.json`。

## 诚实边界

1. **登录**：仅扫码；账号密码与短信登录不支持。首次扫码是唯一人工步。
2. **风控**：纯协议拿真 validate 不可行；放行需浏览器现场拿当次真值。高频长期稳定由服务端裁决，客户端不可保证。建议单次重试间隔 ≥ 1.5 秒，不要连续失败重试。
3. **价格**：权威价只来自 `priceToken` 明文；展示价密文按请求随机化。
4. **排序**：权重公式私有，只能行为等价复现。
5. **中文**：字段中文分权威 / 直译参考 / 未获三档，不做主观翻译冒充权威。
6. **详情 `40004`**：拼团未开始是真实业务状态，价格与效期回退列表行。
7. **门店映射**：技能包内不含任何门店数据，需用户自行添加。
8. **合规**：请遵守平台规则与相关法律法规，控制请求频率。

## 目录

```
SKILL.md          本文件：边界、决策、路由、命令
scripts/          可执行层
  cli.py          询价主链路（唯一命令面）
  login.py        扫码登录
  unlock.py       风控解锁
  gap.py          滑块缺口识别
  doctor.py       环境自检
  selftest.py     技能自检
  ysb/            核心库（纯 HTTP，零浏览器依赖）
references/       按需载入的专题文档
assets/           字段字典、接口契约、门店表、任务模板
tests/            隔离测试
```
