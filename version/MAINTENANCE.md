# 版本维护层 · 维护手册

> 本层只读不改：运行时 agent 不写本目录；所有变更由维护者人工执行并同步三处版本。
> 本文只描述技能本身的结构与目标机器上通用的目录形态，不记录任何一台机器的安装状态、实测数值或私有路径。
> 四章：目录结构 / 层级架构 / 依赖环境 / 更新。

## 1. 目录结构

### 1.1 技能包内（随版本更新覆盖）

```
药师帮询价助手/                       ← 技能根 = 本包，唯一正版
├── SKILL.md                          L1 入口：能力边界 + 路由 + 快速上手 + 鉴权声明（版本权威源之一）
├── manifest.json                     分层清单 + 数据边界 + 鉴权 + 兼容 + 发布源（版本权威源之一）
├── README.md / CHANGELOG.md / LICENSE / requirements.txt
├── references/                       L1 按需参考：api-contract / params / crypto-and-price / login /
│                                     risk-control / batch / fields / troubleshooting
├── scripts/                          L2 执行层
│   ├── ysb/                          config · client · price · crypto · credential · facets ·
│   │                                 inquiry · export · batch · errors
│   └── *.py                          cli · login · unlock · gap · doctor · selftest
├── assets/                           数据资产层（解耦、可增删查改）
│   ├── field_dictionary.json         主字典（服务端字段全集 + 直译参考，非权威）
│   ├── field_dictionary_extra.json   结构 A 明文价键补充
│   ├── field_dictionary_frontend.json 实证表头层（A/B/V/N/X 分级，带出处）
│   ├── detail_manual_fields.json     详情说明书列清单
│   ├── derived_fields.json           派生业务字段列清单（含阶梯价逐档）
│   ├── openapi.yaml · stores.json · tasks.example.json
├── tests/                            验证层：单测 + baseline_columns.json + manifest.json（文件清单）
└── version/                          L5 版本维护层
    ├── VERSION.md                    版本事实入口（「当前版本：x.y.z」）
    ├── MAINTENANCE.md                本手册
    └── PRINCIPLES.md                 构建与维护原则
```

各目录内文件数量属版本快照，以包内实际文件为准；本文不写死数字。

### 1.2 用户区（不进包，技能更新不覆盖）

路径由环境变量解析，不绑定任何一台具体机器：

```
YSB_OPERATIONS_HOME / 默认 %LOCALAPPDATA%\ysb-operations-query\
├── credential.json                   官方登录凭证（Cookie/Token），受权限保护
└── （运行时缓存 / 会话）
```

## 2. 层级架构

- **L1 入口层**（SKILL.md + references/）：路由与按需文档，语义入口。
- **L2 执行层**（scripts/）：官方接口调用 + 签名/解密/价格解码 + 导出，是本体。
- **数据资产层**（assets/）：字段字典与列清单，**与代码解耦**，便于后期增删查改；表头合并优先级 主字典 < extra < 实证层。
- **验证层**（tests/ + scripts/selftest.py）：selftest 20 项门禁 + 单测；26 列基线快照守门。
- **L5 版本维护层**（version/）：版本事实与更新纪律。

## 3. 依赖环境

- Python 3.10+；必装 `requests` / `cryptography` / `openpyxl`；登录/滑块可选 `patchright` / `pillow` / `qrcode`。
- 装依赖优先官方镜像（清华/阿里）：`pip install -r requirements.txt -i https://pypi.tuna.tsinghua.edu.cn/simple`。
- Windows 控制台：命令前置 `$env:PYTHONIOENCODING='utf-8'`，避免中文乱码。
- 环境缺失先跑 `python scripts/doctor.py`；按其输出补齐，不轻易放弃。

## 4. 更新

### 4.1 口径：唯一正版 ≠ 不能更新

- **运行时禁止**：agent 处理询价任务时不得自动拉取 / 自动更新 / 自动部署。
- **更新是独立维护行为**：由用户按需触发，或由平台定时调度器触发；都不在业务运行时链路上。
- 本包以 §4.2 登记的地址为唯一发布源；用户区凭证与数据不受更新影响。

### 4.2 更新地址登记表

| 对象 | 地址 | 说明 |
|---|---|---|
| 技能包本体（唯一正版） | `<待填：药师帮询价助手的 GitHub 公开仓库 URL>` | 公开仓库；按 §4.3 触发机制更新，运行时不自动拉取 |
| GitHub IP 数据源（网络受限兜底） | `https://hosts.gitcdn.top/hosts.json` | 无法直连 GitHub 时用它解析可用 IP 写入 hosts，恢复对发布源的访问 |

> GitHub 仓库地址由维护者填写，**技能包内不臆造 URL**。用户提供后在 §4.2 与 `manifest.json.publish_source.github_repo` 同步登记。

### 4.3 更新触发机制

**默认按需**：用户/维护者需要升级时才执行 §4.4；运行时不检查、不拉取、不提示更新。

**可选每周定时**（平台调度器，非技能运行时）：每周触发一次自动检查发布源并按需升级。agent 判定是否已开启 = 查平台是否已有该定时任务，技能本身不存状态。

定时任务一次执行流程：

1. `git fetch` 发布源，比对本地 HEAD 与远端。
2. 无新版 → 报告「已是最新」，结束。
3. 有新版 → 先查工作区是否干净；有未提交改动则不覆盖，报告后停止。
4. 干净 → `git pull --ff-only`，按 §4.4 复跑 selftest 并同步版本。
5. selftest 不过 → 回退到更新前的 commit 并报告；全程不触碰用户区。

**网络受限解法（钉 IP）**：若 `github.com` 解析失败/超时，从 `https://hosts.gitcdn.top/hosts.json`
取 GitHub 相关域名的可用 IP，追加/备份写入系统 hosts（先备份原文件），重试 `git fetch`；更新完成后按需还原。

**设置引导**（平台无关，择一）：Agent 平台定时任务 / Windows 任务计划程序 / Linux·macOS cron，
每周执行一次 `git -C <技能包> fetch && git -C <技能包> pull --ff-only && python scripts/selftest.py`。
`<技能包>` 为目标机器实际路径，由使用者填写；本包不记录任何一台机器路径。

### 4.4 版本升级流程（维护者）

1. 改代码/文档 → 跑 `python scripts/selftest.py`，20 项断言须全过；并跑 `python -m pytest tests/ -q`。
2. 增删文件后重生成清单：`python scripts/selftest.py --write-manifest`（否则文件清单断言失败）。
3. 三处版本同步：`SKILL.md` frontmatter `version:`、`manifest.json` 的 `version`、`version/VERSION.md`「当前版本：x.y.z」。
4. 在 `CHANGELOG.md` 追加版本条目。
5. 再跑一次 selftest（版本一致性会校验三处；不一致即退出码非 0）。

### 4.5 回滚

| 场景 | 回滚方式 |
|---|---|
| 代码改坏 | 退回上一版本 tag/commit；用户区不动 |
| 字段字典/清单改坏 | 用变更前快照覆盖 `assets/` 对应文件（均为数据，回滚不影响代码） |
| 钉 IP 出问题 | 还原 hosts 备份 |
