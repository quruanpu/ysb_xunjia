# 登录与凭证

## 目录

- [唯一登录方式](#唯一登录方式)
- [链路](#链路)
- [Token 从哪来](#token-从哪来)
- [凭证格式与位置](#凭证格式与位置)
- [命令行](#命令行)
- [判断凭证是否有效](#判断凭证是否有效)
- [边界](#边界)

## 唯一登录方式

**药师帮 APP 扫码**。账号密码与短信登录不支持。

登录器是纯 HTTP 实现，用 tkinter 自造二维码窗口，**全程不启动浏览器**。
二维码窗口是唯一需要人工操作的一步。

## 链路

```
① 建立会话
   GET  /#/login                       建会话（异常忽略）
   POST confirmCaptchaCode             下发 rcfp cookie（必调）
        ↓
② 取二维码
   GET  getQrLoginInfo                 → qrLoginId + url
   本地生成二维码，内容 = url + qrLoginId（相对路径，不拼域名）
        ↓
③ 轮询
   GET  qrLoginStatus                  每 2.5 秒
     data == 1  成功
     data == 2  未扫码，继续
     data == 3  失效，自动重载（最多 3 次）
   有效期 170 秒（服务端 180 秒，留 10 秒余量）
        ↓
④ 取 Token
   优先：响应头 set-cookie 里匹配 Token=<32 位十六进制>
   回退：会话 cookie 里的 Token
   都没有 → 报错
        ↓
⑤ 丰富用户信息
   GET  getUserInfoForPC               失败不影响登录
        ↓
⑥ 原子落盘
```

登录器有主机与路径白名单，只允许访问 `dian.ysbang.cn` 及上述端点，越界直接报错。

## Token 从哪来

**Token 由 `qrLoginStatus` 成功响应的 `Set-Cookie` 直接写入。**

这一点很关键：只有 CDP 的 `responseReceivedExtraInfo` 能看到，Playwright 的普通响应头里看不到。
正因为 Token 走 `Set-Cookie`，
requests 会话可以直接吸收，登录器才能做成纯 HTTP。

## 凭证格式与位置

位置（唯一）：

```
Windows   %LOCALAPPDATA%/ysb-operations-query/credential.json
其他      $XDG_DATA_HOME/ysb-operations-query/credential.json
          或 ~/.local/share/ysb-operations-query/credential.json
覆盖      环境变量 YSB_OPERATIONS_HOME
```

必需字段：`cookie_str` 或 `body_token`（任一即可，两者都无则服务端返回 `40020`）。

实际 cookie 通常包含：`rcfp`、`Token`、`__snaker__id`、`sensorsdata2015jssdkcross`、`gdxidpyhxdE`。

`body_token` 与登录态 `Token` **同值**，是搜索请求体里的 token 字段。

### 三种写入来源

读取需兼容三种字段形状（都含 `cookie_str` / `body_token`）：

| 来源 | 特征字段 |
|---|---|
| 登录器扫码 | `source='qr'`、`user{}`、`createdAt` / `validatedAt` |
| 风控解锁回写 | `source='captcha_unlock_sync'`、`validate_ok`、`page_store` |
| 手工复制会话文件 | `captured_at`、`origin`、`store_switch` |

写入统一走 `ysb/credential.py` 的原子写：临时文件 → flush + fsync → chmod 600 → `os.replace`。
写入中途失败不会破坏原文件。读取用 `utf-8-sig` 容忍 BOM。

**凭证是明文 JSON，不要外传。**

## 命令行

```bash
python scripts/login.py --check       # 环境自检，绝不弹窗
python scripts/login.py --status      # 只读验证已有凭证（默认做远端校验）
python scripts/login.py --reuse       # 有效则复用，失效才弹窗（首选）
python scripts/login.py --no-remote   # 配合 --status，跳过远端校验
python scripts/login.py               # 无参数：强制重新扫码
```

退出码：`0` 成功 / `1` 失败 / `2` 环境缺失。

扫码成功时窗口会显示绿色对勾并在约 1 秒后自动关闭 —— **这是正常成功信号，不要重复扫**。

## 判断凭证是否有效

分三层，不要混淆：

| 手段 | 能证明什么 | 不能证明什么 |
|---|---|---|
| `cli.py status` | 本地文件存在且字段齐全 | 登录态是否过期（不联网） |
| `login.py --status` | 远端校验通过（`getUserInfoForPC` 返回 `40001`） | — |
| 实际询价返回码 | **最终判据** | — |

**凭证是否过期以实际询价返回 `40020` 为准。**

网络类异常会被判为「未验证」而不是「已失效」，避免网络抖动导致误判要重新扫码。

## 边界

- 仅支持药师帮 APP 扫码
- `Token` 的 `Max-Age` 约 15 天，`body_token` 也有时效
- 需要**含 tkinter 的 Python 3.12+**；部分精简发行版不含 tkinter，
  此时 `doctor.py` 会报出来，需要换用官方 Python
- 登录器与解锁器共用同一个凭证位；解锁成功后可用 `--sync-credential` 原子回写
