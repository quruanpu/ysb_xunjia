# 药师帮询价助手

> 帮助商家前端询价，使用需官方账号，按官方鉴权！

面向药师帮（`dian.ysbang.cn`）B2B 采购站的商家前端询价技能。
登录与询价全程调用药师帮官方接口、按官方鉴权（用商家本人的官方账号）；只有风控滑块需要浏览器现场拖动。

## 能做什么

- 扫码登录（唯一需要人工的一步）
- 切换采购药店
- 搜索商品，按商家 / 厂家 / 规格 / 快捷标签筛选
- 排序（默认 / 月店数 / 销量）、翻页
- 取商品详情
- 取权威价格
- 导出 xlsx（核心表 + 搜索行全字段保真 + 详情全字段 + 详情说明书 + 派生业务字段）
- 批量与后台多实例询价，遇风控自动解锁重试

## 不能做什么

- 纯协议拿风控 validate（实测不可行）
- 控制风控触发时机（服务端裁决）
- 账号密码 / 短信登录（只有扫码）
- 复现排序权重公式（服务端私有）

## 安装

```bash
# 1 解压到任意目录
# 2 装依赖
python -m pip install requests cryptography openpyxl
python -m pip install qrcode[pil]          # 登录需要
python -m pip install patchright pillow    # 风控解锁需要（另需系统 Edge 与 curl）

# 3 环境自检
python scripts/doctor.py

# 4 扫码登录
python scripts/login.py --reuse
```

pip 慢或失败时换镜像：

```bash
python -m pip install <包名> -i https://pypi.tuna.tsinghua.edu.cn/simple
```

## 快速开始

```bash
# 看某个药的价格
python scripts/cli.py search "<药品名>" --limit 5

# 按商家筛选
python scripts/cli.py search "<药品名>" --provider "<商家简称>"

# 批量导出
python scripts/cli.py export "<药品A>,<药品B>" --pages 3 --out .runtime/output/

# 只看候选，不查价
python scripts/cli.py plan "<药品名>" --providers "<商家简称>"

# 遇到风控 40060
python scripts/unlock.py --store-id <storeId> --store-title "<药店名>"
```

完整命令与参数见 `SKILL.md`。

## 目录

```
SKILL.md          技能入口：能力边界、决策流程、命令参考、路由表
scripts/          可执行层
  cli.py          询价主链路（唯一命令面）
  login.py        扫码登录
  unlock.py       风控 40060 解锁
  gap.py          滑块缺口识别
  doctor.py       环境自检与修复引导
  selftest.py     技能自检
  ysb/            核心库（纯 HTTP，零浏览器依赖）
references/       按需查阅的专题文档（8 篇）
assets/           字段字典、接口契约、门店表、任务模板
tests/            隔离测试与基线快照
```

## 门店配置

技能包**不含任何门店数据**。需要换店查询时先添加映射：

```bash
python scripts/cli.py store --add <storeId> "<门店名>" --address "<地址>"
python scripts/cli.py store --list
```

不配置时使用当前登录账号的默认门店。

## 常见问题

**Q：`status` 说凭证就绪，但询价返回 40020？**
A：`status` 只检查本地文件存在，不联网。凭证是否过期以实际询价返回码为准，运行 `login.py --reuse`。

**Q：多个商家一起查，数据少了？**
A：服务端对同一维度的多个值会去重。`export` 会自动拆成多次查询再并集；`search` 会报错要求精确指定。

**Q：详情列是空的？**
A：详情返回 `40004`（拼团未开始）是真实业务状态，价格与效期会回退列表行。看 `detail_code` 列。

**Q：导出表有英文表头？**
A：字段字典里有 35 条没有中文名，查不到时退回英文原字段名，这是预期行为。

**Q：解锁需要下载 Chromium 吗？**
A：不需要。工具驱动系统已装的 Edge。

**Q：改了代码怎么验证？**
A：`python scripts/selftest.py` 全量自检，必须全绿。

## 诚实边界

- 登录只支持扫码
- 风控放行需浏览器现场拿当次真值；高频长期稳定由服务端裁决，客户端不保证
- 权威价格只来自 `priceToken` 明文；展示价密文是反爬混淆串，不可当价格
- 排序权重私有，只能行为等价复现
- 字段中文分权威 / 直译参考 / 未获三档，不做主观翻译冒充权威

请遵守平台规则与相关法律法规，控制请求频率。

## 许可证

MIT，见 `LICENSE`。
