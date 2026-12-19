# 故障排查

## 目录

- [先跑自检](#先跑自检)
- [故障树](#故障树)
- [环境问题](#环境问题)
- [网络问题](#网络问题)
- [风控相关](#风控相关)
- [导出为空](#导出为空)
- [浏览器清理](#浏览器清理)

## 先跑自检

```bash
python scripts/doctor.py          # 环境与凭证
python scripts/selftest.py        # 技能包自身是否完好
```

`doctor.py` 只检测不安装，逐项给出可复制的修复命令与缺失影响。
`selftest.py` 校验技能包内部一致性；改过代码后必跑。

## 故障树

```
询价失败
├─ 退出码 2  环境缺失
│    └─ doctor.py → 逐项 fix → 执行后重跑 doctor
│
├─ 退出码 4  需重新登录（40020）
│    ├─ 凭证不存在 / 已过期 → python scripts/login.py --reuse
│    └─ 凭证损坏           → 同上（凭证读取会明确报错）
│
├─ 退出码 3  部分失败
│    ├─ errors[].kind = captcha   → 解锁后重跑（批量必须带 --store-id）
│    ├─ errors[].kind = auth      → 重新登录后重跑
│    ├─ errors[].kind = error     → 看 message；网络类已自动重试 2 次
│    └─ errors[].kind = normalize → 内部错误，报告字段并升级版本
│
├─ 40003 / 40050
│    └─ 内部配置问题（缺 platform/version 或签名非法）
│       → 升级技能版本，并报告 scripts/ysb/config.py 的 VERSION
│
└─ 导出为空
     ├─ 品种词无命中        → 换词，或去掉筛选条件
     ├─ 筛选值不匹配        → python scripts/cli.py plan "<词>" 看候选
     └─ 同维度传了多个值    → 服务端会去重漏数据，必须分查再并集
```

## 环境问题

| 现象 | 原因 | 处理 |
|---|---|---|
| `ModuleNotFoundError: tkinter` | 当前 Python 未编译 tkinter | 换用官方 Python 3.12+（Windows 官方包默认含 tkinter） |
| `ModuleNotFoundError: qrcode` | 缺登录依赖 | `python -m pip install qrcode[pil]` |
| `ModuleNotFoundError: patchright` | 缺解锁依赖 | `python -m pip install patchright pillow` |
| 解锁报找不到 Edge | 系统未装 Edge | 从微软官方安装；**不需要下载 Chromium** |
| 解锁报找不到 curl | 系统无 curl | Windows 10+ 自带；缺失时安装 |
| openpyxl 缺失 | 导出不可用 | `python -m pip install openpyxl` |
| Python 版本过低 | 需要 ≥ 3.12 | 装新版 Python |

**patchright 不需要 `playwright install`** —— 工具用 `channel='msedge'` 驱动系统已装的 Edge。

### 中文乱码 / 关键词传不进去（Windows 高频）

这不是技能故障，是 PowerShell 控制台编码。先设：

```powershell
$env:PYTHONIOENCODING = "utf-8"
[Console]::OutputEncoding = [Text.Encoding]::UTF8
```

| 现象 | 真因 | 处理 |
|---|---|---|
| 中文关键词报 `UnicodeEncodeError: 'gbk' codec` | 控制台无法编码输出 | 设 `PYTHONIOENCODING=utf-8`，别重跑线上请求 |
| 落盘的 JSON / 日志中文乱码 | PowerShell 用 GBK 解码子进程输出 | 加 `[Console]::OutputEncoding = UTF8` 再重定向 |
| `Out-File` 出来的文件被当成二进制 | PS 5.1 默认写 UTF-16 | 加 `-Encoding utf8`，或让程序自己写文件 |
| `python -c "..."` 报 `MissingTypename` | PowerShell 抢先解析引号与 `[]` | 改写成 `.py` 文件执行 |
| 终端看着乱码，不确定成没成功 | 显示层问题，数据本身是对的 | 以退出码 + 落盘文件为准 |

## 网络问题

### pip 慢或失败

```bash
# 清华镜像
python -m pip install <包名> -i https://pypi.tuna.tsinghua.edu.cn/simple

# 阿里镜像
python -m pip install <包名> -i https://mirrors.aliyun.com/pypi/simple

# 需要信任主机时
python -m pip install <包名> -i https://pypi.tuna.tsinghua.edu.cn/simple \
  --trusted-host pypi.tuna.tsinghua.edu.cn
```

### 必须下载 Chromium 时

```bash
# Windows PowerShell
$env:PLAYWRIGHT_DOWNLOAD_HOST="https://npmmirror.com/mirrors/playwright"

# bash
export PLAYWRIGHT_DOWNLOAD_HOST="https://npmmirror.com/mirrors/playwright"
```

### 访问 GitHub 慢

优先使用国内镜像。只有必须直连 GitHub 时才考虑改 hosts —— **不要硬编码 IP**，
IP 会变；用 hosts 查询工具取当前可用地址。

### 询价超时或 502

技能**默认直连**（忽略环境代理），避免本机代理抖动干扰。

```bash
# 确认直连
echo $YSB_TRUST_ENV        # 空或 0 表示直连

# 必须走代理时
export YSB_TRUST_ENV=1
```

### 站点不可达

```bash
curl -I https://dian.ysbang.cn
```

不通时排查企业防火墙、VPN 与 DNS。

## 风控相关

解锁结果在 `.runtime/captcha/unlock_result.json`，看 `verdict.ok` 与 `verdict.reason`。

| reason | 含义 | 处理 |
|---|---|---|
| `no_40060` | 服务端豁免期，未触发 | **不是错误**，等待后重试 |
| `login_timeout` | 登录检测超时 | 加大 `--login-timeout`，或先手动登录 |
| `no_real_body` | 滑块全部失败 | 转人工拖动（600 秒窗口） |
| `no_cookie` | 凭证缺 `Token` / `rcfp` | 重新登录 |
| `store_switch_failed` | 切店失败 | 用 `cli.py store --list` 核对 storeId |
| `slider_not_visible` | 页面未渲染滑块 | 重跑，或用 `--stop-at-slider` 停在现场排查 |

失败归因看 `events[]`，它记录每轮拖动、搜索与校验的明细。

**放行后会话店铺可能变化** —— 批量场景必须带 `--store-id`，否则价格口径会错。

**会话脆弱排查**：`login.py --check/--status` 显示「凭证有效」只代表缓存校验位，不代表实盘可用。
若 `probe` 第一条通、随后批量 `40020`，或 `40020` 伴随登录仍失败，多为**账号 API 会话在平台侧被判需重新登录**：
此时 QR 登录得到的 `Token` 与浏览器 profile 缓存态都可能不被搜索接口接受。
`login.py` 的扫码路径只采集 `Token`+`rcfp`、不会加载应用页采集易盾 `gdxidpyhxdE`，会话更脆弱；
**需要稳定/完整会话时走 `unlock.py`（真实浏览器导航站点后采集完整 cookie 并回写）**。
若 `unlock.py` 全量 5-cookie 会话仍 `40020`，说明是账号侧需重新核验，应让用户在 App 端重新登录、
必要时先在网站完成一次滑块/行为验证，再重跑——这不是脚本缺陷，不要靠反复重跑冲击账号。

## 导出为空

```bash
# 1 确认品种词本身有命中
python scripts/cli.py search "<词>" --limit 3

# 2 确认筛选值能匹配上
python scripts/cli.py plan "<词>" --providers "<简称>"

# 3 确认没有同维度多值（服务端会去重）
python scripts/cli.py plan "<词>" --providers "<简称A>,<简称B>"
# 看输出里的 query_count，大于 1 说明需要分查
```

## 浏览器清理

解锁工具只用 `%TEMP%/ysb_*` 下的独立 profile。

如需手动清理，**只结束命令行含 `--user-data-dir` 且指向该目录的 Edge 进程**。

**禁止无差别结束全部 Edge** —— 那会杀掉用户自己的浏览器。

查看方式：

```powershell
# Windows：列出带 profile 参数的 Edge 进程
Get-CimInstance Win32_Process -Filter "Name='msedge.exe'" |
  Where-Object { $_.CommandLine -match '--user-data-dir' } |
  Select-Object ProcessId, CommandLine
```

清理 profile 目录本身是安全的（它们只是临时浏览器数据）。
