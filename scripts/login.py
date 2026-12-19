#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""药师帮扫码登录 · 纯 HTTP + tkinter 自造二维码窗口（单文件自包含，不启动浏览器）。

Agent 调用契约（唯一登录入口）：
  --check                 环境自检（requests / qrcode[pil] / tkinter，不弹窗、不联网）
  --status [--no-remote]  只读验证已有凭证（退出码 0 = 可用）
  --reuse                 推荐：有效复用，失效才弹窗扫码
  （默认）                强制重新扫码
  --no-remote             跳过远端校验

退出码：0 成功 / 1 失败（业务错误 + 参数错误 + 未分类）/ 2 环境缺失。

端点、UA、version、platform、trafficType、轮询间隔、二维码 TTL 一律取自
scripts/ysb/config.py；凭证的定位 / 读取 / 原子写入一律走 scripts/ysb/credential.py，
本文件不再自带路径推导与原子写，避免两套实现漂移。
可 import：relogin / verify_credential / get_credential / is_authenticated /
          run_login_dialog / LoginFlow。

依赖：requests、qrcode[pil]、tkinter（须用含 tkinter 的 Python 3.12+）。
诚实边界：仅支持药师帮 APP 扫码；不支持账号密码 / 短信登录。
"""
from __future__ import annotations

import argparse
import io
import json
import random
import re
import string
import sys
import threading
import time
from pathlib import Path
from typing import Any, Callable
from urllib.parse import urlparse

import requests
from requests import Response

sys.path.insert(0, str(Path(__file__).resolve().parent))
from ysb import config
from ysb.credential import default_path, save as save_credential, cookie_str_from
from ysb.credential import load as load_credential, status as credential_status
from ysb.errors import CredentialError


# ── 错误类型 ─────────────────────────────────────────────────────────────
class YsbError(Exception):
    """登录器自有的字符串错误码体系。

    与 ysb.errors 的数字码体系互不干扰：登录流程没有服务端 code 可用，
    只能靠字符串码让编排层分支（重载 / 重试 / 直接失败）。
    """

    def __init__(
        self,
        code: str,
        message: str,
        *,
        retryable: bool = False,
        details: dict[str, Any] | None = None,
    ) -> None:
        super().__init__(message)
        self.code = code
        self.message = message
        self.retryable = retryable
        self.details = details or {}

    def to_dict(self) -> dict[str, Any]:
        output: dict[str, Any] = {
            "code": self.code,
            "message": self.message,
            "retryable": self.retryable,
        }
        if self.details:
            output["details"] = self.details
        return output


# ── 启动文件名 ───────────────────────────────────────────────────────────
# 副本重命名后，运行时提示自动跟随实际文件名。
_SELF = Path(sys.argv[0]).name if sys.argv and sys.argv[0] else "login.py"


# ── 命令行输出工具 ───────────────────────────────────────────────────────
def configure_stdio() -> None:
    for stream in (sys.stdin, sys.stdout, sys.stderr):
        reconfigure = getattr(stream, "reconfigure", None)
        if reconfigure:
            reconfigure(encoding="utf-8", errors="replace")


def emit(value: dict[str, Any]) -> None:
    json.dump(value, sys.stdout, ensure_ascii=False, separators=(",", ":"))
    sys.stdout.write("\n")


# ── 连接配置 ─────────────────────────────────────────────────────────────
# 端点 / UA / version / platform / ex / trafficType 全部来自 config，本文件不硬编码。
YSB_HEADERS: dict[str, str] = {
    "User-Agent": config.UA_HEADER,
    "Accept": "application/json, text/plain, */*",
    "Accept-Language": "zh-CN,zh;q=0.9",
    "Referer": config.REFERER,
}

# config 未提供登录专用超时，沿用实测值：建连 20s / 读 30s。
CONNECT_TIMEOUT = 20.0
READ_TIMEOUT = 30.0


# ── HTTP 传输层 ──────────────────────────────────────────────────────────
# 白名单从 config 派生：只允许官方主机与登录相关端点，防止误发到别处。
_ALLOWED_HOSTS = frozenset({urlparse(config.ORIGIN).hostname})
_GET_PATHS = frozenset({config.EP_QR_INFO, config.EP_QR_STATUS, config.EP_USER_INFO})
_POST_PATHS = frozenset({config.EP_CONFIRM_CAPTCHA})


def _rand_ex1(n: int = 10) -> str:
    return "".join(random.choice(string.ascii_lowercase + string.digits) for _ in range(n))


def _common_params() -> dict[str, Any]:
    return {
        "platform": config.PLATFORM, "version": config.VERSION, "ua": config.UA_BODY,
        "ex": config.EX_LOGIN, "trafficType": config.TRAFFIC_LOGIN, "ex1": _rand_ex1(),
    }


class Transport:
    """登录专用 HTTP 传输层：固定官方主机、端点白名单、不走系统代理、会话保持 cookie。"""

    def __init__(self) -> None:
        self.session = requests.Session()
        self.session.trust_env = False
        self.session.headers.update({
            "User-Agent": config.UA_HEADER,
            "Accept-Language": "zh-CN,zh;q=0.9",
        })
        self.timeout = (CONNECT_TIMEOUT, READ_TIMEOUT)

    def close(self) -> None:
        self.session.close()

    def _url(self, path: str) -> str:
        if path not in _GET_PATHS and path not in _POST_PATHS:
            raise YsbError("ENDPOINT_NOT_ALLOWED", "请求端点不在白名单中。")
        if urlparse(config.ORIGIN + path).hostname not in _ALLOWED_HOSTS:
            raise YsbError("HOST_NOT_ALLOWED", "请求主机不在白名单中。")
        return config.ORIGIN + path

    def get_raw(self, path: str, params: dict[str, Any]) -> Response:
        return self.session.get(self._url(path), params=params, timeout=self.timeout)

    def get_json(self, path: str, params: dict[str, Any]) -> dict[str, Any]:
        return self.json(self.get_raw(path, params))

    def post_json(self, path: str, body: dict[str, Any]) -> dict[str, Any]:
        h = dict(YSB_HEADERS)
        h["content-type"] = "application/json"
        r = self.session.post(self._url(path), json=body, headers=h, timeout=self.timeout)
        return self.json(r)

    def cookies(self) -> list[dict[str, str]]:
        return [{"name": c.name, "value": c.value} for c in self.session.cookies]

    def cookie_str(self) -> str:
        # 拼串规则统一交给 credential.cookie_str_from，避免与读取侧各写一份。
        return cookie_str_from(self.cookies())

    @staticmethod
    def json(response: Response) -> dict[str, Any]:
        try:
            data = response.json()
        except ValueError as exc:
            raise YsbError("RESPONSE_INVALID_JSON", "接口返回了无效 JSON。") from exc
        if not isinstance(data, dict):
            raise YsbError("RESPONSE_SCHEMA_CHANGED", "接口返回结构不是 JSON 对象。")
        return data


__all__ = [
    "get_credential", "verify_credential", "relogin", "is_authenticated",
    "run_login_dialog", "LoginFlow", "build_credential",
    "login_and_store", "fetch_user_info",
    "YsbError", "STAGE_LOADING", "STAGE_QR_READY", "STAGE_SCANNED",
    "STAGE_AUTHENTICATING", "STAGE_FAILED",
    "STATUS_LOADING", "STATUS_SCAN", "STATUS_CONFIRM", "STATUS_LOGGING_IN", "STATUS_RETRY",
]

# ── 阶段文案（扫码登录窗口）──────────────────────────────────────────────
STAGE_LOADING = "loading"
STAGE_QR_READY = "qr_ready"
STAGE_SCANNED = "scanned"
STAGE_AUTHENTICATING = "authenticating"
STAGE_FAILED = "failed"

STATUS_LOADING = "加载中......"
STATUS_SCAN = "请药师帮APP扫码......"
STATUS_CONFIRM = "请确认登录！"
STATUS_LOGGING_IN = "登录中......"
STATUS_RETRY = "请点击重试！"

_FONT_FAMILY = "Microsoft YaHei UI"
_RECOVERABLE_CODES = frozenset({"AUTH_REQUIRED", "AUTH_EXPIRED", "CREDENTIALS_INVALID"})
# 扫码已成功但换凭证失败时，重开二维码比直接报错更可能成功。
_RELOADABLE_AFTER_SCAN = frozenset({"AUTH_EXPIRED", "AUTH_TOKEN_MISSING"})
_RELOAD = object()

# 绿√停留 900ms：窗口内固定停留时长


def _interruptible_sleep(seconds: float, is_aborted: Callable[[], bool]) -> bool:
    deadline = time.monotonic() + max(0.0, float(seconds))
    while True:
        if is_aborted():
            return False
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            return True
        time.sleep(min(0.1, remaining))


def _extract_token_from_setcookie(setcookie: str) -> str:
    m = re.search(r"(?:^|[,;]\s*)Token=([0-9a-fA-F]{32})", setcookie or "")
    return m.group(1) if m else ""


def _make_qr_png(qrcode: Any, content: str) -> bytes:
    """本地生成二维码 PNG。内容为相对路径，不拼域名。"""
    qr = qrcode.QRCode(error_correction=qrcode.constants.ERROR_CORRECT_M,
                       box_size=6, border=2)
    qr.add_data(content)
    qr.make(fit=True)
    img = qr.make_image(fill_color="black", back_color="white")
    buf = io.BytesIO()
    img.save(buf, format="PNG")
    return buf.getvalue()


# ── 凭证打包 ─────────────────────────────────────────────────────────────
def build_credential(
    credentials: dict[str, Any],
    *,
    source: str,
    reused: bool,
) -> dict[str, Any]:
    token = str(credentials.get("token") or "")
    cookie_str = str(credentials.get("cookie_str") or "")
    headers = dict(YSB_HEADERS)
    if cookie_str:
        headers["cookie"] = cookie_str
    result: dict[str, Any] = {
        "ok": True,
        "authenticated": True,
        "source": source,
        "reused": reused,
        "token": token,
        "cookie_str": cookie_str,
        "cookies": credentials.get("cookies") or [],
        "body_token": str(credentials.get("body_token") or token),
        "headers": headers,
        "createdAt": int(credentials.get("createdAt") or 0),
        "validatedAt": int(credentials.get("validatedAt") or 0),
        "origin": config.ORIGIN,
        "credentialPath": str(credentials.get("credentialPath") or ""),
    }
    user = credentials.get("user")
    if user:
        result["user"] = user
    return result


# ── 登录流程内核（纯 HTTP + 回调驱动 UI）────────────────────────────────
class LoginFlow:
    """药师帮扫码登录完整流程（纯 HTTP，无浏览器）：通过回调把阶段抛给 tkinter 弹窗。

    本类不含界面依赖；窗口由本文件 run_login_dialog 用 tkinter 原生创建。
    ⚠ 内部组件：仅供本文件的图形弹窗使用；外部 / Agent 取凭证请用门面
    （relogin / get_credential）——禁止自行组装本流程 ✗。

    回调（构造，均可省略）：
        on_stage(stage, message)  UI 阶段切换
        on_qr(png_bytes)          二维码图片字节
        on_notice(text)           非阻塞提示
        is_aborted()              返回 True 立即中止（用于取消 / 关窗）
    """

    def __init__(
        self,
        *,
        on_stage: Callable[[str, str], None] | None = None,
        on_qr: Callable[[bytes], None] | None = None,
        on_notice: Callable[[str], None] | None = None,
        is_aborted: Callable[[], bool] | None = None,
        max_auto_reload: int = config.MAX_AUTO_RELOAD,
    ) -> None:
        self.on_stage = on_stage or (lambda *_: None)
        self.on_qr = on_qr or (lambda _: None)
        self.on_notice = on_notice or (lambda _: None)
        self.is_aborted = is_aborted or (lambda: False)
        self.max_auto_reload = max(0, int(max_auto_reload))
        self.last_error: YsbError | None = None

    def run(self) -> dict[str, Any]:
        transport = Transport()
        reloads = 0
        try:
            while True:
                if self.is_aborted():
                    raise self._abort_error()

                # ---- 第一步：建会话 + 前置风控 + 取二维码 ---- #
                self.on_stage(STAGE_LOADING, STATUS_LOADING)
                try:
                    self._establish_session(transport)
                    qr_id, qr_url = self._get_qr(transport)
                    try:
                        import qrcode
                    except ImportError as exc:
                        raise YsbError("QRCODE_MISSING", "缺少 qrcode，请先 --check。") from exc
                    png = _make_qr_png(qrcode, qr_url + qr_id)  # 相对路径，逐字一致
                except YsbError as exc:
                    raise self._fail(exc)

                self.on_qr(png)
                self.on_stage(STAGE_QR_READY, STATUS_SCAN)

                # ---- 第二步：轮询扫码状态（2未扫 / 3失效 / 1成功）---- #
                token = self._poll(transport, qr_id)
                if token is _RELOAD:
                    reloads += 1
                    if reloads > self.max_auto_reload:
                        raise self._fail(YsbError("QR_EXPIRED", "二维码多次失效，请点击重试。"))
                    self.on_notice("二维码已失效，正在重新加载")
                    continue
                if self.is_aborted():
                    raise self._abort_error()

                # ---- 第三步：绿√反馈 → 换取凭证 ---- #
                # data=1 即"扫码且已确认"；先切到 SCANNED 让用户看到绿√，再落凭证。
                self.on_stage(STAGE_SCANNED, STATUS_CONFIRM)
                self.on_stage(STAGE_AUTHENTICATING, STATUS_LOGGING_IN)
                try:
                    return self._finish(transport, str(token))
                except YsbError as exc:
                    reloads += 1
                    if exc.code not in _RELOADABLE_AFTER_SCAN:
                        raise self._fail(exc)
                    if reloads > self.max_auto_reload:
                        raise self._fail(exc)
                    self.on_notice(f"{exc.message} 正在重新加载二维码")
        finally:
            transport.close()

    def _establish_session(self, transport: Transport) -> None:
        """建立会话：GET 登录页（忽略异常）+ POST 前置风控（下发 rcfp cookie）。"""
        try:
            transport.session.get(config.ORIGIN + config.LOGIN_PAGE, timeout=CONNECT_TIMEOUT)
        except Exception:
            pass
        transport.post_json(config.EP_CONFIRM_CAPTCHA, dict(_common_params()))

    def _get_qr(self, transport: Transport) -> tuple[str, str]:
        body = transport.get_json(config.EP_QR_INFO, _common_params())
        data = body.get("data") or {}
        qr_id = str(data.get("qrLoginId") or body.get("qrLoginId") or "")
        qr_url = str(data.get("url") or body.get("url") or "")
        if not qr_id:
            raise YsbError("QR_CREATE_FAILED", "未拿到 qrLoginId。")
        return qr_id, qr_url

    def _poll(self, transport: Transport, qr_id: str) -> Any:
        """轮询 qrLoginStatus；返回 token 字符串或 _RELOAD。"""
        deadline = time.monotonic() + config.QR_TTL_SECONDS
        while time.monotonic() < deadline:
            if self.is_aborted():
                raise self._abort_error()
            p = _common_params()
            p["qrLoginId"] = qr_id
            try:
                resp = transport.get_raw(config.EP_QR_STATUS, p)
                body = transport.json(resp)
            except YsbError:
                if not _interruptible_sleep(config.POLL_INTERVAL, self.is_aborted):
                    raise self._abort_error()
                continue
            try:
                state = int(body.get("data"))
            except (TypeError, ValueError):
                state = -1
            if state == 1:
                token = _extract_token_from_setcookie(resp.headers.get("set-cookie", ""))
                if not token:
                    token = str(transport.session.cookies.get("Token", "") or "")
                if not token:
                    raise YsbError("AUTH_TOKEN_MISSING", "扫码成功但未提取到 Token。")
                return token
            if state == 3:
                return _RELOAD
            # state==2 未扫 / 其它：继续轮询
            if not _interruptible_sleep(config.POLL_INTERVAL, self.is_aborted):
                raise self._abort_error()
        return _RELOAD

    def _finish(self, transport: Transport, token: str) -> dict[str, Any]:
        """拉用户信息（丰富凭证）+ 打包。Token 已在 data=1 阶段写入 session cookie。"""
        user: dict[str, Any] = {}
        try:
            info = transport.get_json(config.EP_USER_INFO, _common_params())
            payload = info.get("data") if isinstance(info.get("data"), dict) else info
            for key in ("userId", "userName", "nickName", "phone", "areaId", "storeinfos"):
                value = payload.get(key)
                if value not in (None, "", [], {}):
                    user[key] = value
        except Exception:
            user = {}
        return build_credential(
            {
                "token": token,
                "cookie_str": transport.cookie_str(),
                "cookies": transport.cookies(),
                "body_token": token,   # 搜索请求体 token，与登录态 Token 同值
                "createdAt": int(time.time()),
                "validatedAt": int(time.time()),
                "user": user,
            },
            source="qr",
            reused=False,
        )

    # --------------------------- 错误收口 --------------------------- #
    def _abort_error(self) -> YsbError:
        exc = YsbError("LOGIN_CANCELLED", "登录已取消。")
        self.last_error = exc
        return exc

    def _fail(self, exc: YsbError) -> YsbError:
        self.last_error = exc
        self.on_stage(STAGE_FAILED, STATUS_RETRY)
        return exc


# ── 功能二：读取本地凭证并验证是否有效（绝不弹窗）──────────────────────
def fetch_user_info(credential: dict[str, Any]) -> dict[str, Any]:
    user = credential.get("user")
    if not isinstance(user, dict) or not user:
        raise YsbError("USER_INFO_FAILED", "凭证中没有账户信息，请重新登录。")
    return user


def verify_credential(
    *,
    validate_remote: bool = True,
    raise_on_invalid: bool = False,
) -> dict[str, Any]:
    """验证本地凭证文件里的凭证。**绝不会弹窗。**"""
    cred_path = default_path()

    def _invalid(reason: str, exc: YsbError) -> dict[str, Any]:
        if raise_on_invalid:
            raise exc
        return {
            "ok": False, "authenticated": False, "source": "local", "reused": True,
            "reason": reason, "error": exc.to_dict(), "credentialPath": str(cred_path),
        }

    # 本地读取交给 credential.status/load：status 不抛，用来区分「缺失/损坏」与「字段为空」。
    st = credential_status(cred_path)
    if not st.get("ok"):
        if st.get("reason") == "empty":
            return _invalid("invalid", YsbError("CREDENTIALS_INVALID", "本地凭证缺少 Token / Cookie。"))
        return _invalid("missing", YsbError("AUTH_REQUIRED", "尚未登录药师帮，请先执行登录。"))
    try:
        credential = load_credential(cred_path)
    except CredentialError as exc:
        return _invalid("invalid", YsbError("CREDENTIALS_INVALID", str(exc)))

    if validate_remote:
        transport = Transport()
        try:
            transport.session.headers.update({"cookie": str(credential.get("cookie_str") or "")})
            body = transport.get_json(config.EP_USER_INFO, _common_params())
            # 未登录时服务端返回非 40001 业务码；此处只判"明确失败"，网络类不判失效。
            code = str(body.get("code") or "")
            if code and code != config.SUCCESS_CODE:
                return _invalid("expired", YsbError("AUTH_EXPIRED", f"凭证校验失败（code={code}）"))
        except YsbError as exc:
            return _invalid("not_validated", YsbError("NETWORK_ERROR", f"远端校验未完成：{exc.message}"))
        finally:
            transport.close()

    credential["validatedAt"] = int(time.time())
    save_credential(cred_path, credential)
    result = dict(credential)
    result.setdefault("ok", True)
    result.setdefault("authenticated", True)
    result["source"] = "local"
    result["reused"] = True
    result["credentialPath"] = str(cred_path)
    return result


def is_authenticated(validate_remote: bool = True) -> bool:
    return bool(verify_credential(validate_remote=validate_remote)["authenticated"])


# ── 功能一：重新登录 + 组合入口 ─────────────────────────────────────────
def get_credential(
    *,
    force_relogin: bool = True,
    validate_remote: bool = True,
    interactive: bool = True,
    parent: Any = None,
) -> dict[str, Any]:
    if not force_relogin:
        result = verify_credential(validate_remote=validate_remote)
        if result["authenticated"]:
            return result
        error = result.get("error") or {}
        code = str(error.get("code") or "")
        message = str(error.get("message") or "本地凭证不可用。")
        if not interactive or code not in _RECOVERABLE_CODES:
            raise YsbError(code or "AUTH_REQUIRED", message)
    if not interactive:
        raise YsbError(
            "AUTH_REQUIRED",
            "本地没有可用凭证（非交互模式，绝不弹窗）。"
            f"需要新登录时请运行：python {_SELF} --reuse（原生扫码窗）。",
        )
    return login_and_store(parent=parent)


def relogin(*, parent: Any = None) -> dict[str, Any]:
    return login_and_store(parent=parent)


def login_and_store(*, parent: Any = None) -> dict[str, Any]:
    """调起二维码窗口扫码，落盘并返回完整凭证。"""
    credential = run_login_dialog(parent=parent)
    credential["credentialPath"] = str(save_credential(default_path(), credential))
    return credential


# ── 二维码窗口（tkinter，置顶显示）──────────────────────────────────────
def run_login_dialog(*, parent: Any = None) -> dict[str, Any]:
    """弹出二维码窗口（tkinter 标准库、置顶）并等待完成（同步用法）。

    窗口行为：显示二维码 → 用户扫码后盖半透明蒙版 + 绿色大√并提示"请确认" →
    确认成功自动关闭窗口并返回凭证；失效在窗口内自动重载（≤ config.MAX_AUTO_RELOAD 次，
    由 LoginFlow 控制）；用户关窗 → YsbError(LOGIN_CANCELLED)。
    """
    import queue as _queue
    import threading as _th
    import tkinter as tk

    root = tk.Tk()
    root.title("药师帮 · 扫码登录")
    root.attributes("-topmost", True)
    root.resizable(False, False)

    QR = 300
    canvas = tk.Canvas(root, width=QR, height=QR, highlightthickness=0, bg="#FFFFFF")
    canvas.pack(padx=12, pady=(12, 6))
    img_item = canvas.create_image(QR // 2, QR // 2)
    mask = canvas.create_rectangle(0, 0, QR, QR, fill="#000000", stipple="gray50",
                                   outline="", state="hidden")
    # 绿色大√：绿圆 + 两段白勾（Canvas 原生绘制，零依赖）
    r = int(QR * 0.25)
    cx = cy = QR // 2
    tick_circle = canvas.create_oval(cx - r, cy - r, cx + r, cy + r,
                                     fill="#00A651", outline="", state="hidden")
    lw = max(6, int(r * 0.3))
    tick_l1 = canvas.create_line(cx - r * 0.46, cy + r * 0.02,
                                 cx - r * 0.12, cy + r * 0.36,
                                 width=lw, fill="#FFFFFF", capstyle=tk.ROUND, state="hidden")
    tick_l2 = canvas.create_line(cx - r * 0.12, cy + r * 0.36,
                                 cx + r * 0.48, cy - r * 0.34,
                                 width=lw, fill="#FFFFFF", capstyle=tk.ROUND, state="hidden")

    tip = tk.Label(root, text="正在获取二维码……", font=(_FONT_FAMILY, 10),
                   wraplength=240, justify="center")
    tip.pack(padx=12, pady=(0, 12))

    evt_q: _queue.Queue = _queue.Queue()
    result: dict[str, Any] = {"cred": None, "error": None}
    cancel = {"v": False}
    deadline = {"v": 0.0}
    scanned = {"v": False}

    def _hide_tick() -> None:
        for it in (mask, tick_circle, tick_l1, tick_l2):
            canvas.itemconfig(it, state="hidden")

    def _layout(d: int) -> None:
        """画布与图心/蒙版/绿√ 全部贴合当前显示尺寸 d——二维码紧贴画布，不留大边。"""
        canvas.config(width=d, height=d)
        canvas.coords(img_item, d // 2, d // 2)
        canvas.coords(mask, 0, 0, d, d)
        r = int(d * 0.25)
        cx = cy = d // 2
        canvas.coords(tick_circle, cx - r, cy - r, cx + r, cy + r)
        lw = max(6, int(r * 0.3))
        canvas.coords(tick_l1, cx - r * 0.46, cy + r * 0.02, cx - r * 0.12, cy + r * 0.36)
        canvas.coords(tick_l2, cx - r * 0.12, cy + r * 0.36, cx + r * 0.48, cy - r * 0.34)
        canvas.itemconfig(tick_l1, width=lw)
        canvas.itemconfig(tick_l2, width=lw)

    def set_qr(png: bytes) -> None:
        """（重新）载入二维码——失效重载时复用同一窗口。"""
        try:
            photo = tk.PhotoImage(data=png)
            w = max(photo.width(), photo.height())
            if w > QR:
                # 缩放因子必须向上取整：floor 在 QR < w < 2*QR 时因子=1，图溢出画布被裁。
                photo = photo.subsample(max(1, -(-w // QR)))
            _layout(max(photo.width(), photo.height()))
            canvas.itemconfig(img_item, image=photo)
            canvas._qr_img = photo                  # 保持引用防 GC
            _hide_tick()
            scanned["v"] = False
            deadline["v"] = time.time() + config.QR_TTL_SECONDS
            tip.configure(text="请使用药师帮APP扫码", fg="#333333",
                          font=(_FONT_FAMILY, 10))
        except Exception as exc:
            tip.configure(text=f"二维码渲染失败：{exc}", fg="#C0392B")

    def show_scanned() -> None:
        """已扫码待确认：蒙版 + 绿色大√ + 提示切换。"""
        _hide_tick()
        canvas.itemconfig(mask, state="normal")
        canvas.itemconfig(tick_circle, state="normal")
        canvas.itemconfig(tick_l1, state="normal")
        canvas.itemconfig(tick_l2, state="normal")
        scanned["v"] = True
        tip.configure(text="扫码成功！请确认~", fg="#00A651",
                      font=(_FONT_FAMILY, 10, "bold"))

    def worker() -> None:
        try:
            flow = LoginFlow(
                on_qr=lambda png: evt_q.put(("qr", png)),
                on_notice=lambda text: evt_q.put(("notice", text)),
                on_stage=lambda stage, message: evt_q.put(("stage", (stage, message))),
                is_aborted=lambda: cancel["v"],
            )
            result["cred"] = flow.run()
        except BaseException as exc:  # 线程内异常回传主线程
            result["error"] = exc
        finally:
            evt_q.put(("done", None))

    def pump() -> None:
        try:
            while True:
                kind, payload = evt_q.get_nowait()
                if kind == "qr":
                    set_qr(payload)
                elif kind == "notice":
                    tip.configure(text=str(payload), fg="#B7791F")
                elif kind == "stage":
                    stage, message = payload
                    if stage == STAGE_SCANNED:
                        show_scanned()
                    elif message:
                        tip.configure(text=str(message), fg="#333333")
                elif kind == "done":
                    root.after(900, root.destroy)   # 让用户看清绿√后再自动关窗
                    return
        except _queue.Empty:
            pass
        if deadline["v"] and not scanned["v"]:
            left = int(deadline["v"] - time.time())
            if left > 0:
                tip.configure(text=f"请使用药师帮APP扫码【剩余 {left}s】", fg="#333333")
            else:
                tip.configure(text="二维码已过期，正在重新加载…", fg="#C0392B")
        root.after(150, pump)

    def on_close() -> None:
        cancel["v"] = True
        root.destroy()

    root.protocol("WM_DELETE_WINDOW", on_close)
    pump()
    _th.Thread(target=worker, daemon=True).start()
    root.mainloop()

    if result["error"]:
        raise result["error"]
    if not result["cred"]:
        raise YsbError("LOGIN_CANCELLED", "用户取消了登录。")
    return result["cred"]


# ── 环境自检 ─────────────────────────────────────────────────────────────
def check_env() -> dict[str, Any]:
    """环境自检：依赖 / 凭证仓库可写 与下一步指引；绝不弹窗、不联网。"""
    cred_dir = default_path().parent
    out: dict[str, Any] = {
        "ok": True,
        "python": sys.version.split()[0],
        "exe": sys.executable,
        "gui": None, "qr": None, "http": None,
        "credentialDir": str(cred_dir),
        "fix": None,
        "next": f"python {_SELF} --reuse（弹窗登录）｜--status（只验证）",
    }
    for mod, key, label, fix in [
        ("tkinter", "gui", "tkinter（标准库）", "改用含 tkinter 的 Python 3.12+ 解释器"),
        ("qrcode", "qr", "qrcode[pil]", "pip install qrcode[pil]"),
        ("requests", "http", "requests", "pip install requests"),
    ]:
        try:
            __import__(mod)
            out[key] = f"{label}（已可用）"
        except ImportError:
            out.update(ok=False, fix=fix)
            out[key] = f"{label}（缺失）"
    try:
        cred_dir.mkdir(parents=True, exist_ok=True)
    except OSError as exc:
        out.update(ok=False, fix="检查用户数据目录写入权限", next=f"凭证仓库目录不可写：{exc!r}"[:200])
    return out


# ── 命令行入口 ───────────────────────────────────────────────────────────
class _Parser(argparse.ArgumentParser):
    """把 argparse 默认的退出码 2 改为 1：参数错误属于「失败」，2 只留给环境缺失。"""

    def error(self, message):
        self.print_usage(sys.stderr)
        self.exit(1, f"{self.prog}: 参数错误: {message}\n")


def main(argv: list[str] | None = None) -> int:
    parser = _Parser(
        description="药师帮 PC · 扫码登录（自造窗口 + 纯 HTTP；默认弹窗重新登录；也可只验证已有凭证）",
        epilog=(
            "给 AI · Agent 的调用契约（唯一登录入口 → 直接调用本登录器（黑盒））：\n"
            "  1) 自检：--check   2) 验证：--status   3) 登录：--reuse\n"
            "  4) 取凭证：--status 输出（门面 relogin / verify_credential / get_credential）\n"
            "  禁止：自写登录流程 / 自取二维码 / 自拼鉴权 / 组装内部类（LoginFlow 等）。\n"
        ),
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    parser.add_argument("--check", action="store_true", help="环境自检")
    parser.add_argument("--status", action="store_true", help="只验证已有凭证是否有效，绝不弹窗")
    parser.add_argument("--reuse", action="store_true", help="优先复用本地有效凭证，失效才弹窗")
    parser.add_argument("--no-remote", action="store_true", help="跳过远端校验")
    args = parser.parse_args(argv)

    configure_stdio()
    try:
        if args.check:
            result = check_env()
            emit(result)
            return 0 if result.get("ok") else 2   # 依赖缺失 / 目录不可写 = 环境缺失
        if args.status:
            result = verify_credential(validate_remote=not args.no_remote)
            print(
                "[ysb-login] " + ("凭证有效" if result["authenticated"] else f"凭证无效：{result.get('reason')}"),
                file=sys.stderr,
            )
            emit(result)
            return 0 if result["authenticated"] else 1
        credential = get_credential(
            force_relogin=not args.reuse,
            validate_remote=not args.no_remote,
            interactive=True,
        )
    except YsbError as exc:
        emit({"ok": False, "authenticated": False, "error": exc.to_dict()})
        return 1
    except Exception:
        emit({
            "ok": False, "authenticated": False,
            "error": YsbError("INTERNAL_ERROR", "药师帮登录发生未分类错误。").to_dict(),
        })
        return 1

    print(
        f"[ysb-login] 登录成功（{credential['source']}），账户 "
        f"{credential.get('user', {}).get('userName', '')}",
        file=sys.stderr,
    )
    emit(credential)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
