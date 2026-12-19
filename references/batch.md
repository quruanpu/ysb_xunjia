# 批量与后台编排

## 目录

- [两种批量方式](#两种批量方式)
- [后台命令](#后台命令)
- [任务文件](#任务文件)
- [多实例隔离](#多实例隔离)
- [风控自动解锁](#风控自动解锁)
- [结果与退出码](#结果与退出码)
- [并发安全](#并发安全)

## 两种批量方式

| 方式 | 入口 | 适用 |
|---|---|---|
| CLI 批量 | `python scripts/cli.py export "<词1>,<词2>"` | 少量品种，手动看结果 |
| 后台编排 | `python -m ysb.batch --tasks <文件> --out <目录>` | 大量品种，需要自动处理风控 |

两者共用同一套询价与导出逻辑，区别在于后台编排会**自动调解锁工具并重试失败品种**。

## 后台命令

```bash
cd scripts
python -m ysb.batch --tasks ../assets/tasks.example.json --out ../.runtime/worker_out \
  --instances 2 --workers 4 \
  --credential "$LOCALAPPDATA/ysb-operations-query/credential.json" \
  --profile-base "$TEMP/ysb_captcha_worker" --port-base 9342 \
  --runtime-base ../.runtime/workers --headless --login-timeout 25
```

| 参数 | 默认 | 说明 |
|---|---|---|
| `--tasks` | 必填 | 任务 JSON |
| `--out` | 必填 | 输出目录 |
| `--instances` | `1` | 实例数 |
| `--workers` | `4` | 每实例 HTTP 并发（任务文件里的 `workers` 优先） |
| `--credential` | 默认凭证位 | 单凭证路径，所有实例共享 |
| `--credentials` | 无 | 多凭证逗号分隔，数量必须为 1 或等于实例数 |
| `--profile-base` | `%TEMP%/ysb_captcha_unlock_edge` | Edge profile 目录前缀 |
| `--port-base` | `9342` | CDP 端口起点 |
| `--runtime-base` | `<out>/runtime` | 实例运行时目录根 |
| `--headless` | 关 | 解锁浏览器无头模式 |
| `--login-timeout` | `25` | 注入模式登录检测秒数 |
| `--max-unlock-retries` | `2` | 解锁重试上限（实例级累计） |
| `--network-retries` | `2` | 瞬态网络错误重试次数 |
| `--store-id` / `--store-title` / `--address` / `--user` | 无 | 透传给解锁工具 |
| `--no-xlsx` | 关 | 只出 JSON 报告 |

## 任务文件

```json
{
  "items": [
    {"variety": "<药品名A>", "pages": 1, "sort": "销量"},
    {"variety": "<药品名B>"},
    "<药品名C>"
  ],
  "pages": 1,
  "with_detail": false,
  "workers": 4
}
```

- `items` 元素可以是字符串（等价于 `{"variety": "..."}`）或对象
- 品种字段依次回退 `variety` → `keyword` → `searchkey`，都没有则报错
- 单项可覆盖：`searchkey` / `sort` / `pages` / `pagesize` / `buttons` / `button_list`
- 顶层可设默认值：`pages` / `pagesize` / `sort` / `with_detail` / `buttons` / `button_list` / `workers`

**`with_detail` 默认 `false`** —— 后台默认不抓详情（与 CLI `export` 相反）。
需要详情时在任务文件里显式设为 `true`。

## 多实例隔离

每个实例独立：`credential` / `profile_dir` / `port` / `runtime_dir`。

| 项 | 单实例 | 多实例 |
|---|---|---|
| profile 目录 | 沿用 `--profile-base` 原值 | 加后缀 `_0` / `_1` / ... |
| 运行时目录 | 沿用 `--runtime-base` | `<base>/instance_<i>` |
| CDP 端口 | `--port-base` | `--port-base + i` |

任务按**轮询交错**分片（`items[i::实例数]`），让各实例负载均匀。

多实例共享同一凭证时，解锁会通过凭证级锁**串行**，避免会话与文件竞态。
独立凭证（`--credentials`）可以并行解锁。

> 凭证锁是进程内锁，多进程部署时不覆盖。

## 风控自动解锁

品种查询遇到 `40060` 时：

```
收集所有 captcha 失败品种
   ↓
若实例级解锁次数未用尽 → 调解锁工具（全程持有凭证锁）
   ├─ 成功 → 只重试这些失败品种
   └─ 失败 → 记 unlock_failed + verdict.reason
次数用尽 → 记 unlock_retry_exhausted
```

**解锁预算是实例级累计，不随轮次重置。**
这样设计是刻意的：一次解锁是最长 900 秒、含最多 700 次触发搜索的浏览器子进程，
按轮次重置预算会成倍放大风控触发面。

详情阶段有**独立**的解锁预算，同样最多 2 次。

其他错误处理：

| 错误类型 | 处理 |
|---|---|
| `40020` 需登录 | 标记 `needs_login`，**不重试**，退出码 4 |
| 瞬态网络错误 | 自动重试最多 2 次，退避 `0.2 × 第 n 次` 秒 |
| 详情 `40004` | 真实业务状态，回退列表行，不算失败 |
| 规整异常 | 记 `kind=normalize`，该行跳过 |

## 结果与退出码

输出目录内容：

- `worker_report.json` —— 完整报告（原子写），含 `stats` / `errors[]` / `unlock_logs[]` / `instance_configs[]`
- `inquiry.xlsx` —— 导出表（`--no-xlsx` 可跳过）

| 退出码 | 含义 |
|---|---|
| `0` | 全部成功 |
| `3` | 部分失败，见 `errors[].kind` |
| `4` | 需要重新登录 |

`errors[].kind` 取值：`captcha` / `auth` / `error` / `normalize`。

行按**原始任务顺序**归位，与并发完成顺序无关。

## 并发安全

| 场景 | 做法 |
|---|---|
| 多品种并发搜索 | 每品种独立 client + 局部翻页游标 |
| 详情并发 | 每请求独立 client，不共享 `requests.Session` |
| 多实例 | 独立 profile / 端口 / 运行时目录 |
| 同凭证解锁 | 凭证级锁串行 |
| 文件写入 | 临时文件 + `os.replace` 原子替换 |

后台默认**直连**（忽略环境代理），避免本机代理抖动干扰批量任务。
需要走代理时在启动前设 `YSB_TRUST_ENV=1`。
