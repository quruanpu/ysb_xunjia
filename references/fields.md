# 字段字典与数据口径

## 目录

- [两个字典文件](#两个字典文件)
- [字典结构](#字典结构)
- [中文三级来源](#中文三级来源)
- [导出表的字段处理](#导出表的字段处理)
- [如何查字段](#如何查字段)
- [数据口径](#数据口径)

## 两个字典文件

| 文件 | 内容 | 条目数 |
|---|---|---|
| `assets/field_dictionary.json` | 服务端响应字段路径全字典 | 593 |
| `assets/field_dictionary_extra.json` | 结构 A 明文价键的中文表头 | 9 |

第二个文件独立存在的原因：主字典的 `_meta` 计数（591 / 2 / 593）被自检硬断言，
补登会打破断言；而这 9 个键在结构 A 场景确实需要中文表头。

## 字典结构

主字典有 6 个顶层键：

| 键 | 条目数 | 内容 |
|---|---|---|
| `_meta` | — | 计数与说明 |
| `list_wholesales` | 247 | 搜索结果 `wholesales[]` 每行的字段 |
| `list_response_top` | 14 | 搜索响应顶层字段 |
| `detail` | 269 | 详情接口字段 |
| `filter_facet` | 61 | 筛选候选接口字段 |
| `frontend_computed` | 2 | 前端边界字段 |

每条条目有 4 个元属性：

```
type          字段类型（str / int / list / dict / bool / 联合类型等）
cn            中文名（可能为空）
cn_source     中文来源级别
field_source  字段来源（全部为「服务端响应」）
```

### 大小写敏感

**字典里存在仅大小写不同的真实字段**（例如 `teamBuyTogether` 与 `teambuyTogether`）。
解析时**禁止使用大小写不敏感的 JSON 解析器**，否则会丢字段。

### 字典口径的边界

字典是**已抓包样本的全集**，不是服务端 schema 的绝对全集。
可能存在未触发场景下才出现的字段未被收录。

## 中文三级来源

`cn_source` 把中文名分成三档，**不做主观翻译冒充权威**：

| 级别 | 含义 | 数量 |
|---|---|---|
| 权威 | 来自服务端 title 或前端 bundle 文案 | 11 |
| 直译参考 | 字段名直译，仅供理解，非权威 | 约 420 |
| 未获中文 | 结构位、空值或无法直译 | 约 160 |

另有约 117 条路径的值本身即中文（如标签数组的元素），不需要译名。

**导出时**：有 `cn` 用 `cn`，没有则退回英文字段名 —— 字典里有 35 条 `cn` 为空，
这是不可避免的，不是缺陷。

## 导出表的字段处理

### 核心表

36 列（26 列基线 + 10 列追加），列名与顺序由 `ysb/inquiry.py` 定义，
中文表头由 `CORE_COLUMNS_CN` / `APPEND_COLUMNS_CN` 维护。
追加列含页面级元数据（命中商品总数/总页数/排序方式）与 `本批筛选条件`
（该批抓取时勾选的筛选标签，批级冗余写入每行，无勾选则空）。

基线快照在 `tests/baseline_columns.json`，自检会逐字校验，防止重构时手抄出错。

### 全字段保真表

- 列 = `variety` + `wholesaleid` + 所有行 `_raw` 键的**首次出现顺序并集**
- 表头中文来自主字典的 `list_wholesales`（剥掉 `wholesales[].` 前缀）
  与 `field_dictionary_extra.json`
- `dict` / `list` 类型的值序列化为 JSON 字符串，保留完整结构

## 如何查字段

```bash
# 看某个字段的中文与来源级别
python -c "
import json
d = json.load(open('assets/field_dictionary.json', encoding='utf-8'))
m = d['list_wholesales'].get('wholesales[].abbreviation')
print(m)
"

# 看核心表列定义
python -c "
import sys; sys.path.insert(0, 'scripts')
from ysb.inquiry import ALL_COLUMNS, CORE_COLUMNS_CN, APPEND_COLUMNS_CN
cn = {**CORE_COLUMNS_CN, **APPEND_COLUMNS_CN}
for i, k in enumerate(ALL_COLUMNS, 1):
    print(f'{i:>2} {k:<26} {cn.get(k, \"\")}')
"
```

## 数据口径

### 价格

唯一权威来源是 `priceToken` protobuf 明文。详见 `references/crypto-and-price.md`。

**`goodsPrice` 展示价密文不可当价格** —— 它按请求随机化，是反爬混淆字段。

### 商家名

展示用 `abbreviation`。`provider_name` 常为空。

### 有效期

优先 `valid_date`，回退 `joinCarMap.validDate`；有详情时还有 `detail_expireDate`。

### 标签

合并五个来源：`tagList` / `wsTags` / `excellentTags` / `wholesaleLabelList` / `globuyLables`。
每个元素取 `word` / `labelName` / `name` / `text` 中第一个非空值，去重后用 `|` 连接。

### 医保类型

由 `druginfo.medicareCode` 末位字符推导：末位是「甲」或「乙」时显示「医保甲」/「医保乙」，
否则只要有医保代码或 `medicare` 为真就显示「医保」。

### 详情缺失

详情返回 `40004`（拼团未开始）时，`detail_code` 列记录状态码，
其余 `detail_*` 列留空，价格与效期回退列表行。**这不是失败。**
