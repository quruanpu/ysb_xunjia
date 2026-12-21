#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""40060 风控解锁 + 会话导出 + 纯 HTTP 自验证（一键/后台均可调用）。

链路：
  打开 Edge(独立 profile/端口) -> (可选)注入凭证 cookie 免扫码 -> 高频搜索触发 40060
  -> 自动拖动易盾滑块拿当次真 validate -> 拦截 checkCaptchaResult 真 body(abort 保持锁定)
  -> 同会话纯 HTTP 提交真 body -> 40001 复核 -> 导出会话 -> 纯 HTTP 自验证。
  -> 可选 --sync-credential 写回凭证位，供后续纯 HTTP / 后台 worker 直接读取。

关键约束：必须使用当次真实 validate + 同会话 rcfp/Token；假值/过期值重放均无效；
纯协议拿真 validate 不可行，本工具保留浏览器现场拖动。

用法：
  python scripts/unlock.py [--headless] [--credential 凭证.json --sync-credential 凭证.json]
  [--store-id ID] [--profile-dir DIR --port 9342 --runtime-dir DIR] [--login-timeout 30]
  [--stop-at-slider]   # 测试模式：滑块可见即停，不拖动/不提交/不导出

默认输出目录 .runtime/captcha/：unlock_status.json / unlock_result.json /
ysb_session.json / unlock_bg.jpg。依赖：patchright、Pillow、系统 Edge、curl。
"""
import json, io, os, re, sys, time, random, subprocess, argparse
from pathlib import Path
from urllib.parse import urlparse, parse_qs
# patchright 是 Playwright 的反检测 drop-in，降低滑块阶段被判自动化的概率。
# 缺失时必须给可操作指引，而不是把原始 ModuleNotFoundError 堆栈甩给用户。
try:
    from patchright.sync_api import sync_playwright
except ImportError as exc:
    sys.stderr.write(
        "风控解锁不可用：缺少 patchright 依赖。\n"
        "  安装：pip install patchright pillow\n"
        "  另需系统已安装 Microsoft Edge。\n"
        f"  原始错误：{exc}\n")
    raise SystemExit(2)
BROWSER_ENGINE = 'patchright'

sys.path.insert(0, str(Path(__file__).resolve().parent))
from ysb import config
from ysb.client import YsbClient
from ysb.credential import cookie_str_from, save as save_credential
from ysb.errors import YsbError
from gap import detect_gap

HERE = os.path.dirname(os.path.abspath(__file__))              # ysb-inquiry-v2/scripts
BASE = os.path.dirname(HERE)                                    # ysb-inquiry-v2（技能包根）

# 独立临时 profile（Temp/ysb_*）——清理时只按 profile 路径匹配，禁止无差别关闭全部浏览器
PROFILE = os.path.join(os.environ.get('TEMP', 'C:/Temp'), 'ysb_captcha_unlock_edge')
PORT = config.PORT_BASE
RUNTIME_DIR = os.path.join(BASE, '.runtime', 'captcha')   # 运行产物不入源码目录
STATUS = os.path.join(RUNTIME_DIR, 'unlock_status.json')
OUT = os.path.join(RUNTIME_DIR, 'unlock_result.json')
SESSION = os.path.join(RUNTIME_DIR, 'ysb_session.json')
BG = os.path.join(RUNTIME_DIR, 'unlock_bg.jpg')

KWS = ['999感冒灵', '三金片', '布洛芬', '阿莫西林', '润众', '维生素C', '连花清瘟',
       '板蓝根', '头孢克肟', '二甲双胍', '阿托伐他汀', '氯雷他定', '蒙脱石散', '感冒清热颗粒']
MAX_SEARCH = config.MAX_SEARCH      # 触发由服务端随机裁决，扩大搜索窗口撞触发
MAX_DRAG = config.MAX_DRAG          # 自动拖动碰准轮数
MANUAL_WAIT = config.MANUAL_WAIT    # 自动失败后等用户手动滑动的窗口（秒）
WAIT_LOGIN = config.LOGIN_TIMEOUT   # 登录检测窗口（每个循环，开头即写状态提示用户扫码）

DOM_STATE = """()=>{
  // 页面会残留多个隐藏的滑块实例(querySelector取第一个=幽灵元素)，必须取可见的那个
  const vis=el=>{if(!el)return false;const r=el.getBoundingClientRect(),s=getComputedStyle(el);
    return r.width>0&&r.height>0&&s.display!=='none'&&s.visibility!=='hidden';};
  const pick=sel=>[...document.querySelectorAll(sel)].find(vis)||null;
  const m=pick('.yidun_modal')||pick('.t-captcha-modal');
  const bg=pick('.yidun_bg-img');
  const sl=pick('.yidun_slider');
  const j=pick('.yidun_jigsaw');
  let vb=null;
  if(sl){const r=sl.getBoundingClientRect();
    vb={x:r.x,y:r.y,w:r.width,h:r.height};}
  return {dom:!!m, visible:vis(m), slider:!!sl, sliderVis:vis(sl), vis_box:vb,
          nw:bg?bg.naturalWidth:0, src:bg?(bg.src||''):null,
          jl:j?(j.style.left||'0px'):null, jw:j?j.offsetWidth:0, sw:sl?sl.offsetWidth:0};
}"""

CORR_TOL = config.CORR_TOL            # 闭合校正到位阈值：从 1.5px 收紧，消除视觉上 ~1px 的超前
GAP_MIN_CONF = config.GAP_MIN_CONF   # 低于此置信度或 fallback-left 不拖，避免误检浪费一轮

def calc_correction(jl_now, target_left, tol=CORR_TOL, max_step=config.CORR_MAX_STEP):
    """闭合校正位移（纯函数，便于离线单测）。

    返回 (delta, status)：
      delta   = target_left - jl_now（还应移动的像素）
      status  = 'ok' 到位 / 'correct' 需补拖 / 'out_of_range' 读数异常放弃
    max_step 防止坐标系不符或读数异常导致的大幅乱拖。
    """
    delta = round(float(target_left) - float(jl_now), 2)
    if abs(delta) < tol:
        return 0.0, 'ok'
    if abs(delta) > max_step:
        return 0.0, 'out_of_range'
    return delta, 'correct'


def ts_ms():
    return time.strftime('%H:%M:%S') + '.%03d' % (int(time.time() * 1000) % 1000)

def setstate(phase, msg=''):
    s = {'phase': phase, 'msg': msg, 'ts': ts_ms()}
    with io.open(STATUS, 'w', encoding='utf-8') as f:
        json.dump(s, f, ensure_ascii=False, indent=2)
    print('[%s] %s %s' % (s['ts'], phase, msg), flush=True)

result = {'started_at': time.strftime('%Y-%m-%d %H:%M:%S'), 'browser_engine': BROWSER_ENGINE}
captured = {'body': None, 'at': None, 'count': 0}
events = []
yidun = {'get': 0, 'fp': '', 'check': [], 'raw_validate': ''}
HOLD_AT_SLIDER = False   # --stop-at-slider 命中后保持浏览器停在滑块现场，跳过一切写结果/验证动作

def ev(kind, detail):
    events.append({'ts': ts_ms(), 'kind': kind, 'detail': detail})

def do_search(pg, kw):
    try:
        inp = pg.locator('input.searchKey').first
        inp.fill(kw); inp.press('Enter'); pg.wait_for_timeout(650)
        return True
    except Exception:
        return False

def auto_drag(pg, label=''):
    st = pg.evaluate(DOM_STATE)
    # 图片已加载但滑块尚未可见是瞬态，先有界等待再放弃
    if st['nw'] > 0 and not st['sliderVis']:
        for _ in range(5):
            pg.wait_for_timeout(300)
            st = pg.evaluate(DOM_STATE)
            if st['sliderVis']:
                break
    if not (st['nw'] > 0 and st['sliderVis']):
        return False, 'no img nw=%s sv=%s' % (st['nw'], st['sliderVis'])
    subprocess.run(['curl', '-s', '--max-time', '12', '-H', 'Referer: ' + config.ORIGIN + '/',
                    st['src'], '-o', BG], check=False, capture_output=True)
    g = detect_gap(BG)
    gap = g.get('gap_x')
    if not gap:
        return False, 'gap fail'
    # 低置信度/无双边对不拖，避免误检浪费一轮
    if g.get('method') != 'pair' or (g.get('confidence') or 0) < GAP_MIN_CONF:
        return False, 'gap_low_conf conf=%s method=%s gap=%s' % (
            g.get('confidence'), g.get('method'), gap)
    try:
        jl = int(float(str(st.get('jl') or '0px').replace('px', '').strip()))
    except Exception:
        jl = 0
    eh = ((st.get('sw') or 40) - (st.get('jw') or 61)) / 2.0
    dist = gap - jl - eh
    # 用 DOM_STATE 里可见实例的坐标，避免 locator.first 取到隐藏残留元素
    vb = st.get('vis_box') or {}
    if vb.get('w', 0) > 0:
        sx, sy = vb['x'] + vb['w'] / 2, vb['y'] + vb['h'] / 2
    else:
        box = pg.locator('.yidun_slider:visible').first.bounding_box()
        if not box:
            return False, 'no box'
        sx, sy = box['x'] + box['width'] / 2, box['y'] + box['height'] / 2
    pg.mouse.move(sx, sy); pg.mouse.down()
    for k in range(1, 25):
        pr = k / 24
        eased = 1 - (1 - pr) ** 2.2
        pg.mouse.move(sx + dist * eased + random.uniform(-0.2, 0.2),
                      sy + random.choice([0, 0, 0, 1, -1]))
        pg.wait_for_timeout(random.randint(8, 16))

    # 闭合校正（纯增强，不改已验证的粗拖主轨迹）：
    # 粗拖 dist = gap - jl - eh 已把 extra/2（eh = (sw-jw)/2 = -10.5）补偿在
    # 鼠标位移上；源码 jigsaw.left = dragX + extra/2 ⇒ 拼图块左边缘此时已≈gap。
    # 校正读的是拼图块 style.left（拼图块坐标系），不是鼠标位移，故目标就是 gap。
    # 若沿用 gap-eh = gap+10.5 会再推 10.5px —— 正是"滑到位后又漂移"的根因。
    # 粗拖后读 jigsaw.style.left，差多少补多少（鼠标位移与拼图 left 非严格 1:1 时，
    # 迭代补拖会自然收敛），最多 6 次、误差 <CORR_TOL(0.6)px 即止。两道安全阀：
    #   ① style.left 未随拖动变化（位移走 transform）→ 读数无效，退回原粗拖结果；
    #   ② 单次差 >60px → 坐标系不符/读数异常，放弃补拖。
    jl_target = gap
    corrections = []
    cur_x = sx + dist
    jl_last = jl
    for ci in range(1, 7):
        pg.wait_for_timeout(350)  # 等 CSS 过渡走完再读，避免读到动画中间态
        s2 = pg.evaluate(DOM_STATE)
        raw = s2.get('jl')
        if raw is None:
            break
        jl_last = raw
        try:
            jl_now = float(str(raw).replace('px', '').strip())
        except (ValueError, TypeError):
            break
        if ci == 1 and abs(jl_now - jl) < 0.5 and abs(jl_target - jl) > 1.5:
            corrections.append({'n': ci, 'jl': round(jl_now, 1), 'delta': 0,
                                'status': 'left_not_live'})
            break
        delta, status = calc_correction(jl_now, jl_target)
        corrections.append({'n': ci, 'jl': round(jl_now, 1), 'delta': delta, 'status': status})
        if status != 'correct':   # ok / out_of_range 均停止补拖
            break
        cur_x += delta
        pg.mouse.move(cur_x, sy)
    pg.mouse.up()
    ev('DRAG', {'label': label, 'gap': gap, 'conf': g.get('confidence'),
                'method': g.get('method'), 'edges': g.get('edges'),
                'dist': round(dist, 1), 'jl_start': jl, 'jl_target': round(jl_target, 1),
                'jl_final': jl_last, 'corrections': corrections})
    return True, 'gap=%s conf=%s dist=%s corr=%s' % (
        gap, g.get('confidence'), round(dist, 1), [c['status'] for c in corrections])

def _cookie_rank(dom):
    """同名 cookie 的取值优先级：应用页实际域 dian.ysbang.cn 最高，精确子域次之，宽域(.ysbang.cn，注入)最低。"""
    d = dom or ''
    if d == 'dian.ysbang.cn':
        return 3
    if d.startswith('.'):
        return 1
    return 2


def _dedup_ysbang_cookies(ctx):
    """按 cookie 作用域去重：同名 Token 取更具体/更高优先级域的值，消除遍历顺序依赖（D1）。
    真实场景中应用页把刷新后的新 Token 写在 dian.ysbang.cn，注入的旧 Token 在 .ysbang.cn。"""
    best = {}
    for c in ctx.cookies():
        dom = c.get('domain', '')
        if not dom.endswith('ysbang.cn'):
            continue
        name = c['name']
        prev = best.get(name)
        if prev is None or _cookie_rank(dom) >= prev['_rank']:
            best[name] = {'name': name, 'value': c['value'], 'domain': dom, '_rank': _cookie_rank(dom)}
    return [{'name': v['name'], 'value': v['value']} for v in best.values()]


def export_session(ctx, validate_ok, store_switch=None, page_store='?'):
    # 注入 cookie(.ysbang.cn) 与页面写入 cookie(dian.ysbang.cn) 可能同名（Token），
    # 按 cookie 作用域域优先级去重，避免依赖 ctx.cookies() 的遍历顺序而导出旧 Token（D1）
    cookies = _dedup_ysbang_cookies(ctx)
    ck = {x['name']: x['value'] for x in cookies}
    cred = cookie_str_from(cookies)
    sess = {
        'cookie_str': cred, 'cookies': cookies,
        'body_token': ck.get('Token', ''),
        'captured_at': time.strftime('%Y-%m-%d %H:%M:%S'),
        'origin': 'scripts/unlock.py (live slider + pure HTTP submit)',
        'validate_ok': bool(validate_ok),
        'page_store': page_store,
        'store_switch': store_switch or {'requested': False},
        'note': '当次真值放行后导出；validate 有时效/会话绑定，过期需重跑本工具。'
    }
    json.dump(sess, io.open(SESSION, 'w', encoding='utf-8'), ensure_ascii=False, indent=2)
    return sess

def http_verify(cred_str, body_token, kw='三金片'):
    c = YsbClient(cookie_str=cred_str, body_token=body_token)
    try:
        d = c.search(kw, page=1, pagesize=5, first_search=True)
        return {'ok': True, 'code': config.SUCCESS_CODE, 'rows': len(d.get('wholesales') or []),
                'queryNum': d.get('queryNum')}
    except Exception as e:
        return {'ok': False, 'error': str(e)[:200]}


def switch_store_in_ctx(ctx, target_store_id, store_title=None, address=None, user_name=None):
    """放行前切到指定采购药店，确保导出会话的店铺与目标询价任务一致。

    用浏览器当前会话的 rcfp/Token 走纯 HTTP 两步切店（与 ysb.client 同链路）。
    返回 {'requested':True,'store_id':...,'ok':bool,'code':str,'message':str,'page_store':str}
    """
    cookies = _dedup_ysbang_cookies(ctx)
    ck = {x['name']: x['value'] for x in cookies}
    cred = cookie_str_from(cookies)
    c = YsbClient(cookie_str=cred, body_token=ck.get('Token', ''))
    si = {'storeId': int(target_store_id)}
    if store_title:
        si['storeTitle'] = store_title
    if address:
        si['address'] = address
    r = c.switch_store(int(target_store_id), store_info=si, user_name=user_name)
    page_store = '?'
    try:
        page_store = ctx.pages[0].evaluate(
            "()=>{const e=document.querySelector('.chain-headquarters');"
            "return e?e.textContent.trim():'?';}") if ctx.pages else '?'
    except Exception:
        pass
    return {'requested': True, 'store_id': int(target_store_id),
            'ok': bool(r.get('ok')), 'code': r.get('code', ''),
            'message': str(r.get('message', ''))[:200], 'page_store': page_store}


def _inject_credential_cookies(ctx, cred_path):
    """把纯 HTTP 凭证的 cookie 注入浏览器上下文，省掉风控阶段的二次扫码。

    返回注入条数（0 表示文件缺失/无有效 cookie；不打印 cookie 值）。
    """
    if not cred_path:
        return 0
    try:
        with io.open(cred_path, encoding='utf-8-sig') as f:
            d = json.load(f)
    except Exception:
        return 0
    pairs = []
    for c in (d.get('cookies') or []):
        if isinstance(c, dict) and c.get('name') and c.get('value') is not None:
            pairs.append((str(c['name']), str(c['value'])))
    if not pairs and d.get('cookie_str'):
        for part in str(d['cookie_str']).split(';'):
            if '=' in part:
                k, v = part.strip().split('=', 1)
                if k:
                    pairs.append((k, v))
    seen, cookies = set(), []
    for k, v in pairs:
        if k in seen:
            continue
        seen.add(k)
        cookies.append({'name': k, 'value': v, 'domain': '.ysbang.cn', 'path': '/'})
    if not cookies:
        return 0
    try:
        ctx.add_cookies(cookies)
    except Exception:
        # 回退：部分环境下 domain 注入失败时改用 url 绑定
        url_cookies = [{'name': c['name'], 'value': c['value'],
                        'url': config.ORIGIN + '/'} for c in cookies]
        ctx.add_cookies(url_cookies)
    return len(cookies)


def _sync_credential(cred_path, sess):
    """放行成功后把导出会话写回凭证位，供后续纯 HTTP / worker 直接读取。

    原子写入（临时文件 + os.replace）统一由 ysb.credential.save 负责，此处不重复实现。
    """
    data = dict(sess or {})
    now = int(time.time())
    data.setdefault('ok', True)
    data.setdefault('authenticated', True)
    data['source'] = 'captcha_unlock_sync'
    data['createdAt'] = now
    data['validatedAt'] = now
    save_credential(cred_path, data)


def parse_args():
    ap = argparse.ArgumentParser(description='40060 现场求解放行 + 会话导出（可选：放行前切到目标药店）')
    ap.add_argument('--store-id', type=int, default=None,
                    help='放行前切到的目标 storeId；不传则沿用当前会话店铺')
    ap.add_argument('--store-title', default=None, help='目标药店名（写入 storeInfo）')
    ap.add_argument('--address', default=None, help='目标药店地址（写入 storeInfo）')
    ap.add_argument('--user', default=None, help='切换账号名（可选）')
    ap.add_argument('--stop-at-slider', action='store_true',
                    help='测试模式：触发40060后只等滑块可见，截图落状态即停；不拖动、不提交、不导出')
    ap.add_argument('--profile-dir', default=None,
                    help='浏览器独立 profile 目录（默认 TEMP/ysb_captcha_unlock_edge；多实例必须各用各的）')
    ap.add_argument('--port', type=int, default=config.PORT_BASE,
                    help='CDP 调试端口（默认 %d；多实例必须不同）' % config.PORT_BASE)
    ap.add_argument('--runtime-dir', default=None,
                    help='状态/结果/会话/bg 文件输出目录（默认 .runtime/captcha/；多实例各用各的）')
    ap.add_argument('--credential', default=None,
                    help='纯 HTTP 凭证路径：启动后注入 cookie 免扫码（profile 无登录态时用）')
    ap.add_argument('--sync-credential', default=None,
                    help='放行成功后将导出会话写回该凭证路径（可传与 --credential 相同）')
    ap.add_argument('--headless', action='store_true', help='无头模式运行 Edge（成功率受服务端裁决影响）')
    ap.add_argument('--login-timeout', type=int, default=config.LOGIN_TIMEOUT,
                    help='后台/注入模式登录检测窗口秒数（默认 %d；worker 传小值快速失败）'
                         % config.LOGIN_TIMEOUT)
    return ap.parse_args()

def main():
    global HOLD_AT_SLIDER, PROFILE, PORT, RUNTIME_DIR, STATUS, OUT, SESSION, BG, WAIT_LOGIN
    args = parse_args()
    HOLD_AT_SLIDER = args.stop_at_slider
    PROFILE = os.path.abspath(args.profile_dir) if args.profile_dir else PROFILE
    PORT = int(args.port)
    if args.runtime_dir:
        RUNTIME_DIR = os.path.abspath(args.runtime_dir)
        os.makedirs(RUNTIME_DIR, exist_ok=True)
        STATUS = os.path.join(RUNTIME_DIR, 'unlock_status.json')
        OUT = os.path.join(RUNTIME_DIR, 'unlock_result.json')
        SESSION = os.path.join(RUNTIME_DIR, 'ysb_session.json')
        BG = os.path.join(RUNTIME_DIR, 'unlock_bg.jpg')
    os.makedirs(RUNTIME_DIR, exist_ok=True)
    WAIT_LOGIN = max(5, int(args.login_timeout))
    try:
        with sync_playwright() as p:
            ctx = p.chromium.launch_persistent_context(
                channel='msedge', user_data_dir=PROFILE, headless=bool(args.headless), no_viewport=True,
                args=['--remote-debugging-port=%d' % PORT, '--no-first-run',
                      '--no-default-browser-check', '--start-maximized',
                      '--disable-blink-features=AutomationControlled'])
            pg = ctx.pages[0] if ctx.pages else ctx.new_page()
            if args.credential:
                n_inj = _inject_credential_cookies(ctx, args.credential)
                result['cookie_injected'] = n_inj
                setstate('COOKIE_INJECTED', 'injected=%d from credential (values redacted)' % n_inj)

            # 拦截 checkCaptchaResult：记录真 body 后 abort，保持服务端锁定态供纯 HTTP 重放
            def intercept(route):
                pd = route.request.post_data
                captured['count'] += 1
                if captured['body'] is None:
                    captured['body'] = pd
                    captured['at'] = ts_ms()
                    setstate('INTERCEPTED', '真body已拦截 len=%d' % len(pd or ''))
                try:
                    route.abort()
                except Exception:
                    pass
            pg.route(re.compile(r'.*checkCaptchaResult.*'), intercept)

            def on_resp(r):
                u = r.url
                if any(k in u for k in ['getWholesaleList', 'getRegularSearchPurchaseListForPc',
                                        'getClassifyWholesaleList']):
                    try:
                        ev('SEARCH', {'code': str(r.json().get('code'))})
                    except Exception:
                        pass
                if 'dun.163.com' in u and '/api/v3/get' in u:
                    yidun['get'] += 1
                    q = {k: v[0] for k, v in parse_qs(urlparse(u).query).items()}
                    if q.get('fp'):
                        yidun['fp'] = q['fp']
                if 'dun.163.com' in u and '/api/v3/check' in u:
                    t = r.text()
                    vm = re.search(r'"validate"\s*:\s*"([^"]+)"', t)
                    fr = re.search(r'"result"\s*:\s*(true|false)', t)
                    if vm:
                        yidun['raw_validate'] = vm.group(1)
                    yidun['check'].append({'result': fr.group(1) if fr else None})
                    ev('YIDUN_CHECK', {'result': fr.group(1) if fr else None})
            pg.on('response', on_resp)

            # 1) 打开并等待登录
            setstate('BROWSER_OPEN', 'Edge已打开，若显示账户登录请点扫码tab，然后扫码')
            pg.goto(config.ORIGIN + '/#/indexContent', wait_until='domcontentloaded', timeout=60000)
            pg.wait_for_timeout(2500)
            # 打开后立即尝试切到扫码tab，避免用户面对账户密码页无从下手
            try:
                if pg.locator('.ScavengingLogin').count() > 0:
                    pg.locator('.ScavengingLogin').first.click(timeout=5000)
            except Exception:
                pass
            setstate('WAIT_LOGIN', '请在 Edge 扫码登录（%ds，窗口已切到扫码tab）' % WAIT_LOGIN)
            logged_in = False
            store = '?'
            deadline = time.time() + WAIT_LOGIN
            while time.time() < deadline:
                try:
                    url = pg.evaluate('()=>location.href')
                    inp = pg.evaluate("()=>!!document.querySelector('input.searchKey')")
                except Exception:
                    url, inp = '?', False
                if inp and '/indexContent' in url:
                    logged_in = True
                    try:
                        store = pg.evaluate(
                            "()=>{const e=document.querySelector('.chain-headquarters');"
                            "return e?e.textContent.trim():'?';}")
                    except Exception:
                        pass
                    break
                pg.wait_for_timeout(3000)
            if not logged_in and not (args.headless or args.credential):
                try:
                    if pg.locator('.ScavengingLogin').count() > 0:
                        pg.locator('.ScavengingLogin').first.click(timeout=5000)
                except Exception:
                    pass
                setstate('WAIT_LOGIN_2', '仍在等待扫码（第2个窗口 %ds），请尽快扫' % WAIT_LOGIN)
                dl = time.time() + WAIT_LOGIN
                while time.time() < dl and not logged_in:
                    pg.wait_for_timeout(3000)
                    try:
                        logged_in = bool(pg.evaluate(
                            "()=>!!document.querySelector('input.searchKey')"))
                    except Exception:
                        pass
            result['logged_in'] = logged_in
            result['page_store'] = store
            if not logged_in:
                setstate('LOGIN_TIMEOUT', '未检测到登录，终止')
                result['verdict'] = {'ok': False, 'reason': 'login_timeout'}
                return

            setstate('LOGIN_OK', 'store=%s' % store)

            # 1.5) 放行前切到目标药店（可选）：确保导出会话店铺与目标询价任务一致
            store_switch = {'requested': False}
            if args.store_id:
                setstate('SWITCH_STORE', '切到目标店 storeId=%s' % args.store_id)
                store_switch = switch_store_in_ctx(
                    ctx, args.store_id, args.store_title, args.address, args.user)
                result['store_switch'] = store_switch
                store = store_switch.get('page_store') or store
                if not store_switch.get('ok'):
                    setstate('SWITCH_STORE_FAILED',
                             'code=%s msg=%s' % (store_switch.get('code'), store_switch.get('message')))
                    result['verdict'] = {'ok': False, 'reason': 'store_switch_failed',
                                         'detail': store_switch}
                    return
                setstate('SWITCH_STORE_OK', 'store=%s' % store)

            # 2) 触发 40060
            hit = 0
            for i in range(1, MAX_SEARCH + 1):
                do_search(pg, KWS[i % len(KWS)])
                codes = [e['detail']['code'] for e in events if e['kind'] == 'SEARCH'][-4:]
                if i % 25 == 0:
                    setstate('SEARCHING', '#%d codes=%s get=%d' % (i, codes, yidun['get']))
                if '40060' in codes or yidun['get'] > 0 or captured['body']:
                    hit = i
                    setstate('TRIGGERED', '#%d 40060' % i)
                    break
            result['triggered'] = bool(hit)
            result['hit_at'] = hit
            if not hit:
                # D2 修复：未触发风控（服务端豁免期）时，浏览器里正是完整可用的登录态，
                # 此时更应导出/回写会话——否则「无风控」场景永远拿不到完整 cookie，纯 HTTP 会 40020。
                setstate('NO_TRIGGER', '搜索 %d 次未触发 40060；导出浏览器完整会话' % MAX_SEARCH)
                sess = export_session(ctx, True, store_switch=store_switch, page_store=store)
                result['session_exported'] = {'body_token': sess['body_token'][:12],
                                              'cookie_names': [x['name'] for x in sess['cookies']]}
                if args.sync_credential:
                    try:
                        _sync_credential(args.sync_credential, sess)
                        result['synced_credential'] = {'ok': True, 'path': args.sync_credential}
                    except Exception as e:
                        result['synced_credential'] = {'ok': False, 'error': str(e)[:160]}
                result['verdict'] = {'ok': True, 'reason': 'no_40060',
                                     'conclusion': '未触发风控（豁免期），已导出完整会话；实际可用性以 self_verify 为准'}
                return

            # 2.5) 测试模式：滑块一出现就停（只读 DOM + 截图，绝不拖动/提交/导出）
            if args.stop_at_slider:
                setstate('WAIT_SLIDER_VISIBLE', '#%d 已触发40060，等待滑块可见（不拖动）' % hit)
                deadline = time.time() + 90
                try:
                    st = pg.evaluate(DOM_STATE)
                except Exception:
                    st = {}
                while time.time() < deadline and not (st.get('sliderVis') and st.get('nw', 0) > 0):
                    pg.wait_for_timeout(300)
                    try:
                        st = pg.evaluate(DOM_STATE)
                    except Exception:
                        pass
                if not (st.get('sliderVis') and st.get('nw', 0) > 0):
                    setstate('SLIDER_NOT_VISIBLE', '90s内未观察到可见滑块；浏览器保留现场')
                    result['verdict'] = {'ok': False, 'reason': 'slider_not_visible'}
                    return
                snap = {'ts': time.strftime('%Y-%m-%d %H:%M:%S'), 'hit_at': hit,
                        'page_store': store, 'engine': BROWSER_ENGINE,
                        'get_count': yidun['get'], 'dom': st}
                with io.open(os.path.join(RUNTIME_DIR, 'slider_probe.json'), 'w', encoding='utf-8') as f:
                    json.dump(snap, f, ensure_ascii=False, indent=2)
                try:
                    pg.screenshot(path=os.path.join(RUNTIME_DIR, 'slider_visible.png'))
                except Exception:
                    pass
                setstate('SLIDER_VISIBLE', '#%d 滑块已出现，已停止（未拖动/未提交/未导出）' % hit)
                HOLD_AT_SLIDER = True
                while True:                      # 保持浏览器停在滑块现场，等待用户明确指令
                    pg.wait_for_timeout(1000)

            # 3) 自动拖动（失败可手动补滑）
            st = pg.evaluate(DOM_STATE)
            dl = time.time() + 8
            while time.time() < dl and not (st['nw'] > 0 and st['sliderVis']):
                pg.wait_for_timeout(300)
                st = pg.evaluate(DOM_STATE)
            auto_ok = False
            for rnd in range(1, MAX_DRAG + 1):
                if captured['body']:
                    auto_ok = True
                    break
                st = pg.evaluate(DOM_STATE)
                if not (st['nw'] > 0 and st['sliderVis']):
                    do_search(pg, KWS[rnd % len(KWS)])
                    dl2 = time.time() + 5
                    while time.time() < dl2:
                        st = pg.evaluate(DOM_STATE)
                        if st['nw'] > 0 and st['sliderVis']:
                            break
                        pg.wait_for_timeout(300)
                did, info = auto_drag(pg, 'auto#%d' % rnd)
                setstate('AUTO_DRAG', '#%d %s | %s' % (rnd, 'done' if did else 'skip', info))
                if did:
                    pg.wait_for_timeout(1300)
                if captured['body']:
                    auto_ok = True
                    break
            result['auto_drag_ok'] = auto_ok
            if not auto_ok:
                setstate('WAIT_USER_DRAG', '自动未过，请在 Edge 手动滑（%ds）' % MANUAL_WAIT)
                dl = time.time() + MANUAL_WAIT
                while time.time() < dl and captured['body'] is None:
                    pg.wait_for_timeout(3000)

            # 4) 纯 HTTP 提交真 body + 复搜确认 + 导出会话
            if not captured['body']:
                setstate('NO_REAL_BODY', '未捕获真 body，终止')
                result['verdict'] = {'ok': False, 'reason': 'no_real_body'}
                return

            setstate('GOT_REAL_BODY', 'len=%d at=%s' % (len(captured['body']), captured['at']))
            cookies = [{'name': x['name'], 'value': x['value']} for x in ctx.cookies()
                       if x['domain'].endswith('ysbang.cn')]
            ck = {x['name']: x['value'] for x in cookies}
            if 'Token' not in ck or 'rcfp' not in ck:
                setstate('NO_COOKIE', '会话缺 Token/rcfp')
                result['verdict'] = {'ok': False, 'reason': 'no_cookie'}
                return
            cred_str = 'rcfp=%s; Token=%s' % (ck['rcfp'], ck['Token'])
            c = YsbClient(cookie_str=cred_str, body_token=ck['Token'])
            try:
                body = json.loads(captured['body'])
            except Exception:
                body = None
            result['captured_body'] = body

            setstate('HTTP_SUBMIT', '纯HTTP重放真body（当次真值+同会话）')
            # 放行判定统一走 YsbClient.submit_captcha_body（JSON 解析判定，不用字符串匹配）
            ok_flag, submit_resp = c.submit_captcha_body(body)
            result['http_submit'] = {'accepted': bool(ok_flag), 'response': submit_resp}
            setstate('HTTP_SUBMIT_DONE', submit_resp[:160])

            # 复核：走 YsbClient.search，与正式询价同一条链路。
            # 失败时从结构化异常取 code，不再手搓请求体（避免与 client 逻辑分叉）。
            try:
                c.search('三金片', page=1, pagesize=config.PAGESIZE, first_search=True)
                probe = {'code': config.SUCCESS_CODE, 'message': ''}
            except YsbError as e:
                probe = {'code': e.code, 'message': e.message[:120]}
            except Exception as e:
                probe = {'code': 'ERR', 'message': str(e)[:120]}
            result['probe_after'] = probe

            sess = export_session(ctx, ok_flag and probe.get('code') == config.SUCCESS_CODE,
                                  store_switch=store_switch, page_store=store)
            result['session_exported'] = {'body_token': sess['body_token'][:12],
                                          'cookie_names': [x['name'] for x in sess['cookies']]}

            passed = ok_flag and probe.get('code') == config.SUCCESS_CODE
            if passed and args.sync_credential:
                try:
                    _sync_credential(args.sync_credential, sess)
                    result['synced_credential'] = {'ok': True, 'path': args.sync_credential}
                except Exception as e:
                    result['synced_credential'] = {'ok': False, 'error': str(e)[:160]}
            result['verdict'] = {
                'ok': passed,
                'http_submitted': ok_flag,
                'probe_after': probe,
                'conclusion': '放行成功，会话已导出，后续可纯 HTTP 取数' if passed else
                              '提交或复搜未通过——检查真值时效/会话是否变更，必要时重跑本工具'
            }
            setstate('VERDICT', result['verdict']['conclusion'][:120])
            pg.wait_for_timeout(3000)  # 短暂保持供核查
    except Exception as e:
        import traceback
        result['fatal'] = traceback.format_exc()[-2000:]
        setstate('FATAL', str(e)[:160])
    finally:
        if HOLD_AT_SLIDER:
            print('HOLD at slider — 未拖动、未提交、未导出', flush=True)
            return
        # 5) 纯 HTTP 自验证（浏览器关闭不影响）
        try:
            s = json.load(io.open(SESSION, encoding='utf-8'))
            result['self_verify'] = http_verify(s['cookie_str'], s.get('body_token', ''))
        except Exception as e:
            result['self_verify'] = {'ok': False, 'error': str(e)[:160]}
        result['events'] = events   # 落盘每轮 DRAG/SEARCH/YIDUN_CHECK，便于失败归因
        with io.open(OUT, 'w', encoding='utf-8') as f:
            json.dump(result, f, ensure_ascii=False, indent=2)
        setstate('DONE', 'result -> unlock_result.json ; session -> ysb_session.json')
        print('DONE', flush=True)

if __name__ == '__main__':
    main()
