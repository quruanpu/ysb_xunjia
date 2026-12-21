# 参数：筛选、排序、翻页、详情、切店

## 目录

- [维度筛选 buttonList](#维度筛选-buttonlist)
- [快捷标签 buttons](#快捷标签-buttons)
- [排序](#排序)
- [翻页](#翻页)
- [口语到参数](#口语到参数)
- [详情](#详情)
- [切换药店](#切换药店)

## 维度筛选 buttonList

结构：

```json
[{"key": "provider",
  "valueStatus": [{"status": 1, "value": "<原样 JSON 串>"}]}]
```

| key | 中文 | value 来源 |
|---|---|---|
| `provider` | 商家 / 供应商 | `flattenFilters[categoryKey=provider].list[].value` |
| `factory` | 厂家 | `flattenFilters[categoryKey=factory].list[].value` |
| `spec` | 规格 | `flattenFilters[categoryKey=spec].list[].value`（完整 JSON 串，**不要自己拼 `num`**） |

**三条铁律**：

1. value 必须取自候选接口，**原样使用**。
2. **同一维度传多个值会被服务端去重漏数据** —— 必须分维度值单独查再并集。
3. 命名区分：Python 参数是 `button_list`（下划线），HTTP 请求体键是 `buttonList`（驼峰），客户端自动映射。

### 命令行怎么用

```bash
# 模糊匹配简称
python scripts/cli.py search "<商品词>" --provider "<商家简称>"

# 精确指定全名
python scripts/cli.py search "<商品词>" --provider-exact "<商家全名>"

# 多个商家：export 自动拆成多次查询再并集
python scripts/cli.py export "<商品词>" --provider "<简称A>" --provider "<简称B>"

# 叠加多个维度
python scripts/cli.py export "<商品词>" --provider "<简称>" --factory "<厂家>" --spec "<规格>"
```

行为约定：

- `search` 单次只接受一个筛选组合。某维度命中多个候选时**报错**，并列出候选，要求改用 `--xxx-exact`。
- `export` 命中多个组合时**自动拆分**为多次查询，结果按（品种, 商品 ID）去重后并集。
- 组合数超过 20 时报错，防止笛卡尔积爆炸。

## 快捷标签 buttons

结构与维度筛选相同（`key` + `valueStatus`），但语义是「快捷开关」。
**标签集合由服务端按搜索词动态下发**，读响应的 `buttons[]` 即可，不必预先枚举。

7 个品类（成药 / 西药 / 器械 / 针剂 / 口服液）线上实测并集，共 **11 个**标签：

| 界面标签 | key | value | 子值中文（服务端原文） |
|---|---|---|---|
| 拼团包邮 | `freeShipping` | `"0"` | —（`isLinkage=1`，与其他标签联动） |
| 1 盒起购 | `minAmount1` | `"0"` | — |
| 可用商家券 | `availableCoupon` | `"0"` | — |
| 不可用商家券 | `unavailableCoupon` | `"0"` | — |
| 买过的店 | `onlyShowRecentlyPurchased` | `"0"` | — |
| 追溯码 | `isTraceCode` | `MIDDLE` | `仅中包装有码，最小包装无码`（**一条**，中间是逗号） |
| | | `SMALL` | `最小包装有码` |
| | | `SCAN` | `商家出库全扫码` |
| 有效期 | `validMonthOption` | `12,oo` | `1年以上` |
| | | `15,oo` | `15个月以上` |
| | | `-oo,12` | `1年以内` |
| 省内发货 | `deliveryByProvince` | `"0"` | — |
| 开票快 | `isInvQuick` | `"0"` | — |
| 优质服务 | `excellentTag` | `发货快` / `顺丰/京东` / `顺丰` / `京东` | 四个子值**各自独立生效** |
| 只看针剂 | `onlyInjection` | `"0"` | **仅针剂类搜索词才下发**（葡萄糖注射液、注射用头孢曲松钠有；三金片、波依定、阿莫西林、口罩、藿香正气水无） |

响应里每项的形态是 `{name, key, selected, value, icon, isLinkage, secondaryQuickButtons[]}`；
带子值的标签（追溯码、有效期、优质服务）把子项放在 `secondaryQuickButtons[]` 里。
注意**响应形态**（`secondaryQuickButtons`）与**请求形态**（`key` + `valueStatus`）不同，别照抄。

两个容易踩的坑：

- **「整件购」不是搜索页筛选标签。** 抽样观测 个品类的 `buttons[]` 都没有它；
  它是独立的整件购页面（前端路由 `chainIndex` / `WholePurchaseSearch`，
  接口 `/wholesale-drug/chain/*`）。想用标签筛出整件购是筛不出来的。
- `validMonthOption` 的取值里 `oo` 是**两个小写字母 o**，不是零、不是无穷符号，照抄即可。

命令行：

```bash
python scripts/cli.py search "<商品词>" --button freeShipping 0
python scripts/cli.py search "<商品词>" --button isTraceCode MIDDLE --button minAmount1 0
```

**快捷标签、维度筛选、排序三者正交，可叠加取交集。**

## 排序

只有三个值：`默认` / `月店数` / `销量`。**没有升降序参数。**

界面显示文案与请求值不完全一致：界面上写「**月销店数**」，请求值传的是「**月店数**」。
照界面文案传值会失败，一律传 `config.SORTS` 里的原值。

排序完全在服务端完成，前端零计算 —— 传 `sort` 拿到的数组顺序就是界面顺序。
ES 权重公式私有，无法从前端复现，只能行为等价复现。

**怎么验证排序生效**：搜索响应里**没有销量字段**（`sale_type` / `wholesaleType` 是类型不是数量），
所以无法从数据侧证明「销量单调递减」。能验证的是这两条，够用了：

- 换 `sort` 后首屏结果集**确实不同**（对比 `wholesaleid` 集合）
- 翻页时各页 `wholesaleid` **互不重叠**

不要向用户声称「已确认销量从高到低」，只能说「已按销量的服务端顺序返回」。
用户若要求升序/降序切换，直接说明没有该参数，取反只能自己重排已抓到的行。

## 翻页

- 服务端首搜后下发 `stateValue`，**翻页必须沿用上一页响应的值**
- `nextRequestKey` 恒为空，翻页只需 `page` + `stateValue`
- 按 `wholesaleid` 去重；`page >= totalPage` 或空页即停

三条实现路径（都在 `ysb/client.py` 与 `ysb/inquiry.py`）：

| 场景 | 做法 |
|---|---|
| 单线程便捷 | `search()` 自动接续实例游标 |
| 跨页全量 | `all_pages()` 用局部游标 |
| 并发批量 | `fetch_one()` 用局部游标，每品种独立 client |

**并发场景必须用局部游标**，否则多个品种会串页。

命令行：

```bash
python scripts/cli.py search "<商品词>" --page 2
python scripts/cli.py export "<商品词>" --pages 3      # 默认 3 页
```

## 口语到参数

`ysb/facets.py` 负责把口语简称变成正确的筛选值。

匹配四级优先级，**仅当高一级无命中才降级**，同级多命中全部保留：

1. 原文完全相等
2. 原文双向包含
3. 归一化后完全相等
4. 归一化后双向包含

归一化会剔除：括号补充说明、20 个省/市名、`旗舰店/大药房/药房/医药/药业/药行/商贸/科技/有限公司/股份/集团/公司/店/铺`、空白与标点。

设计目的是让「重庆央拓」匹配到「央拓医药」，同时避免「10g*9袋」误配「10g*9袋(精装)」。

先看候选再决定：

```bash
python scripts/cli.py plan "<商品词>" --providers "<简称A>,<简称B>"
```

输出含 `candidate_categories` / `candidates_preview` / 各维度的 `matches` / `unmatched` / `ambiguous` / `query_count`。

## 详情

```bash
python scripts/cli.py detail <wholesaleid>
```

- `code == 40001` 且 `data` 是对象 → 成功
- `code == 40004` → 拼团未开始，**真实业务状态**，价格与效期回退列表行
- `code == 40060` → 风控，需先放行

批量导出时 `export` 默认补抓详情（按 `wholesaleid` 去重），`--no-detail` 可跳过以提速。
后台编排默认**不**抓详情，需要时在任务文件里设 `with_detail: true`。

## 切换药店

```bash
# 列出已配置门店
python scripts/cli.py store --list

# 新增或更新映射
python scripts/cli.py store --add <storeId> "<门店名>" --address "<地址>"

# 切换
python scripts/cli.py store <storeId>
python scripts/cli.py store <storeId> --title "<药店名>" --address "<地址>" --user "<账号名>"
```

切换是**会话级**的：切换后搜索请求体不含 `storeId`，服务端按会话决定价格、权限与券。

批量或风控解锁时**必须透传 `--store-id`**，否则放行后会话店铺可能与任务不一致，价格口径全错。
