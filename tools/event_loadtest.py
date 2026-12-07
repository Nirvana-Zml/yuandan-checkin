"""元旦晚会规模的压力测试与稳定性测试。

模拟约 1500 名观众、2 个检票口。对已经启动的 Nginx 入口发真实 HTTP 请求。
不使用 Django 测试客户端，因此测到的是 Nginx + Gunicorn + PostgreSQL 整条链路。

观众打开的是用户页（HTML 走 Gunicorn，CSS/JS 走 Nginx）。
检票是两名检票员各持一个已登录会话，扫码调用 POST /api/checkin，
同时每 4 秒轮询 GET /api/checked-log（与检票页 live_log.js 一致）。

用法：
    # 1. 生成演练名单（不写入数据库）
    python tools/event_loadtest.py --prepare --count 1500 --out data/ny_loadtest_1500.xlsx

    # 2. 导入后再压测
    python tools/event_loadtest.py --base http://127.0.0.1 --roster-name ny_loadtest_1500.xlsx \
        --tickets data/ny_loadtest_1500_tickets.txt

账号密码默认读项目根目录 .env 的 STAFF_1 / STAFF_2，不打印密码。
压测会把这份演练名单全部核销，请不要指向正式名单。
"""
import argparse
import json
import os
import re
import subprocess
import threading
import time
import uuid
import urllib.error
import urllib.parse
import urllib.request
from concurrent.futures import ThreadPoolExecutor
from http.cookiejar import CookieJar
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent

USER_ASSETS = [
    '/static/css/style.css?v=20261203b',
    '/static/css/user_theme.css',
    '/static/js/vendor/qrcode.min.js',
    '/static/js/user_page.js?v=20261206a',
]
CSRF_INPUT_RE = re.compile(r'name="csrfmiddlewaretoken" value="([^"]+)"')
OPTION_RE = re.compile(r'<option value="(\d+)"([^>]*)>([^<]*)</option>')


def load_dotenv(path):
    values = {}
    if not path.is_file():
        return values
    for line in path.read_text(encoding='utf-8').splitlines():
        line = line.strip()
        if not line or line.startswith('#') or '=' not in line:
            continue
        key, value = line.split('=', 1)
        values[key.strip()] = value.strip()
    return values


def percentile(sorted_values, p):
    if not sorted_values:
        return float('nan')
    idx = min(len(sorted_values) - 1, int(round(p / 100.0 * (len(sorted_values) - 1))))
    return sorted_values[idx] * 1000


class Stats:
    def __init__(self):
        self.lock = threading.Lock()
        self.lat = []
        self.results = {}
        self.statuses = {}
        self.errors = 0
        self.count = 0
        self.samples = []

    def record(self, latency, status=0, result=None, error=False, sample=''):
        with self.lock:
            self.count += 1
            self.lat.append(latency)
            self.statuses[status] = self.statuses.get(status, 0) + 1
            if error:
                self.errors += 1
                if sample and len(self.samples) < 8:
                    self.samples.append(sample)
            if result:
                self.results[result] = self.results.get(result, 0) + 1

    def snapshot(self):
        with self.lock:
            lat = sorted(self.lat)
            return {
                'count': self.count,
                'errors': self.errors,
                'p50': percentile(lat, 50),
                'p95': percentile(lat, 95),
                'p99': percentile(lat, 99),
                'max': (lat[-1] * 1000) if lat else float('nan'),
                'statuses': dict(self.statuses),
                'results': dict(self.results),
                'samples': list(self.samples),
            }


class Session:
    def __init__(self, base):
        self.base = base.rstrip('/')
        self.jar = CookieJar()
        self.opener = urllib.request.build_opener(
            urllib.request.HTTPCookieProcessor(self.jar))

    def get(self, path, timeout=20):
        start = time.monotonic()
        try:
            with self.opener.open(self.base + path, timeout=timeout) as resp:
                body = resp.read()
                code = resp.status
            return code, time.monotonic() - start, body, None
        except urllib.error.HTTPError as exc:
            return exc.code, time.monotonic() - start, exc.read(), None
        except Exception as exc:
            return 0, time.monotonic() - start, b'', repr(exc)

    def post_form(self, path, fields, timeout=20):
        data = urllib.parse.urlencode(fields).encode()
        req = urllib.request.Request(self.base + path, data=data, method='POST')
        return self._open(req, timeout)

    def _open(self, req, timeout):
        start = time.monotonic()
        try:
            with self.opener.open(req, timeout=timeout) as resp:
                body = resp.read()
                code = resp.status
            return code, time.monotonic() - start, body, None
        except urllib.error.HTTPError as exc:
            return exc.code, time.monotonic() - start, exc.read(), None
        except Exception as exc:
            return 0, time.monotonic() - start, b'', repr(exc)

    def cookie_header(self):
        return '; '.join(f'{c.name}={c.value}' for c in self.jar)

    def csrf_cookie(self):
        for c in self.jar:
            if c.name == 'csrftoken':
                return c.value
        return ''


def frozen_get(base, cookie, path, timeout=20):
    req = urllib.request.Request(base.rstrip('/') + path, method='GET')
    if cookie:
        req.add_header('Cookie', cookie)
    start = time.monotonic()
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            body = resp.read()
            code = resp.status
        return code, time.monotonic() - start, body, None
    except urllib.error.HTTPError as exc:
        return exc.code, time.monotonic() - start, exc.read(), None
    except Exception as exc:
        return 0, time.monotonic() - start, b'', repr(exc)


def frozen_post_json(base, cookie, csrf, path, obj, timeout=15):
    req = urllib.request.Request(
        base.rstrip('/') + path,
        data=json.dumps(obj).encode(),
        method='POST',
        headers={
            'Content-Type': 'application/json',
            'Accept': 'application/json',
            'X-CSRFToken': csrf,
            'Cookie': cookie,
        },
    )
    start = time.monotonic()
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            body = resp.read()
            code = resp.status
        return code, time.monotonic() - start, body, None
    except urllib.error.HTTPError as exc:
        return exc.code, time.monotonic() - start, exc.read(), None
    except Exception as exc:
        return 0, time.monotonic() - start, b'', repr(exc)


def login(base, username, password):
    session = Session(base)
    code, _, body, err = session.get('/login/')
    if err or code != 200:
        raise SystemExit(f'打开登录页失败：HTTP {code} {err}')
    match = CSRF_INPUT_RE.search(body.decode('utf-8', 'replace'))
    if not match:
        raise SystemExit('登录页没有 CSRF 字段')
    code, _, body, err = session.post_form('/login/', {
        'username': username,
        'password': password,
        'csrfmiddlewaretoken': match.group(1),
        'next': '/checkin/',
    })
    if err or code != 200:
        raise SystemExit(f'{username} 登录失败：HTTP {code} {err}')
    return session


def select_roster(session, roster_name):
    code, _, body, err = session.get('/checkin/')
    if err or code != 200:
        raise SystemExit(f'打开检票页失败：HTTP {code} {err}')
    text = body.decode('utf-8', 'replace')
    match = CSRF_INPUT_RE.search(text)
    if not match:
        raise SystemExit('检票页没有 CSRF 字段')
    roster_id = None
    for value, _attrs, label in OPTION_RE.findall(text):
        if label.startswith(roster_name):
            roster_id = value
            break
    if roster_id is None:
        raise SystemExit(f'检票页找不到名单 {roster_name}，请先导入')
    code, _, body, err = session.post_form('/roster/use', {
        'roster_id': roster_id,
        'csrfmiddlewaretoken': match.group(1),
        'next': '/checkin/',
    })
    if err or code != 200:
        raise SystemExit(f'选择名单失败：HTTP {code} {err}')
    code, _, body, err = session.get('/checkin/')
    text = body.decode('utf-8', 'replace')
    selected = False
    for value, attrs, _label in OPTION_RE.findall(text):
        if value == roster_id and 'selected' in attrs:
            selected = True
    if not selected:
        raise SystemExit(f'名单 {roster_name} 未能选中')
    csrf = session.csrf_cookie()
    if not csrf:
        raise SystemExit('没有 csrftoken')
    return roster_id, session.cookie_header(), csrf


def prepare(count, out_path):
    from openpyxl import Workbook

    out_path = Path(out_path)
    out_path.parent.mkdir(parents=True, exist_ok=True)
    n_students = max(1, count * 3 // 4)
    rows = []
    ticket_no = 0
    for i in range(1, n_students + 1):
        ticket_no += 1
        rows.append((f'宾客{i:04d}', f'002026{i:04d}', f'N{ticket_no:06d}'))
    extra = 0
    while len(rows) < count:
        extra += 1
        src = rows[(extra - 1) % n_students]
        ticket_no += 1
        rows.append((src[0], src[1], f'N{ticket_no:06d}'))
    rows = rows[:count]

    wb = Workbook()
    ws = wb.active
    ws.title = '抢票名单'
    ws.append(['姓名', '学号', '票号'])
    for col in ('A', 'B', 'C'):
        ws.column_dimensions[col].number_format = '@'
    for row in rows:
        ws.append(list(row))
    wb.save(out_path)

    txt_path = out_path.with_name(out_path.stem + '_tickets.txt')
    with txt_path.open('w', encoding='utf-8') as handle:
        for row in rows:
            handle.write(','.join(row) + '\n')
    print(f'已生成 {count} 条：{out_path}')
    print(f'票号清单：{txt_path}')


def load_tickets(path):
    pairs = []
    with open(path, encoding='utf-8') as handle:
        for line in handle:
            line = line.strip()
            if not line:
                continue
            name, student, ticket = line.split(',', 2)
            pairs.append((name, student, ticket))
    if len(pairs) < 100:
        raise SystemExit(f'票号清单只有 {len(pairs)} 条，至少需要 100 条')
    return pairs


def new_request_id():
    return str(uuid.uuid4())


class Outcome:
    def __init__(self):
        self.lock = threading.Lock()
        self.success = {}
        self.duplicate_success = []
        self.replay_ids = []

    def note_success(self, ticket, request_id):
        with self.lock:
            if ticket in self.success:
                self.duplicate_success.append(ticket)
            else:
                self.success[ticket] = request_id
                if len(self.replay_ids) < 200:
                    self.replay_ids.append((ticket, request_id))


def parse_result(body):
    try:
        return json.loads(body.decode('utf-8')).get('result', 'bad_json')
    except Exception:
        return 'bad_json'


def do_checkin(base, cookie, csrf, pair, request_id, stats, outcome, timeout):
    name, student, ticket = pair
    payload = f'{name},{student},{ticket}'
    code, latency, body, err = frozen_post_json(
        base, cookie, csrf, '/api/checkin',
        {'payload': payload, 'request_id': request_id}, timeout=timeout)
    if err or code == 0:
        stats.record(latency, status=0, error=True, sample=f'{ticket} {err}')
        return 'network'
    result = parse_result(body)
    # 业务结果（含已签到、无此人）都是接口正常工作。5xx / 非 JSON 才算失败。
    failed = code >= 500 or result in ('bad_json', 'server_error', 'bad_request')
    stats.record(latency, status=code, result=result, error=failed,
                 sample=f'{ticket} HTTP {code} {result}' if failed else '')
    if result == 'success':
        outcome.note_success(ticket, request_id)
    return result


def open_user_page(base, stats, timeout, html_stats=None):
    """一名观众打开用户页：先 HTML，再依次拉静态资源。

    stats 记整页（HTML + 4 个静态文件，串行，偏保守）。
    html_stats 只记 GET /，用来对照「页面 p95 < 500ms」。
    """
    html_code, html_lat, _body, err = frozen_get(base, '', '/', timeout=timeout)
    html_failed = bool(err) or html_code != 200
    if html_stats is not None:
        html_stats.record(
            html_lat, status=html_code, error=html_failed,
            sample=f'HTML HTTP {html_code} {err or ""}' if html_failed else '')
    failed = html_failed
    sample = f'HTML HTTP {html_code} {err or ""}' if html_failed else ''
    total = html_lat
    for path in USER_ASSETS:
        code, latency, _body, asset_err = frozen_get(base, '', path, timeout=timeout)
        total += latency
        if asset_err or code != 200:
            failed = True
            if len(sample) < 180:
                sample += f' | {path} HTTP {code} {asset_err or ""}'
    stats.record(total, status=200 if not failed else 0, error=failed, sample=sample)
    return html_lat, failed


def burst(n, fn):
    barrier = threading.Barrier(n)
    errors = []

    def worker():
        try:
            barrier.wait(timeout=120)
            fn()
        except Exception as exc:
            errors.append(repr(exc))

    threads = [threading.Thread(target=worker, daemon=True) for _ in range(n)]
    started = time.monotonic()
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()
    return time.monotonic() - started, errors


def sustain(rate, duration, fn, workers):
    pool = ThreadPoolExecutor(max_workers=workers)
    futures = []
    deadline = time.monotonic() + duration
    next_t = time.monotonic()
    interval = 1.0 / rate
    while time.monotonic() < deadline:
        futures.append(pool.submit(fn))
        next_t += interval
        delay = next_t - time.monotonic()
        if delay > 0:
            time.sleep(delay)
        else:
            next_t = time.monotonic()
    for future in futures:
        future.result()
    pool.shutdown(wait=True)


def paced_calls(n, rate, fn):
    interval = 1.0 / rate if rate else 0
    for _ in range(n):
        start = time.monotonic()
        fn()
        if interval:
            delay = interval - (time.monotonic() - start)
            if delay > 0:
                time.sleep(delay)


def print_stats(title, stats, wall=None):
    snap = stats.snapshot()
    achieved = ''
    if wall and wall > 0 and snap['count']:
        achieved = f'，实际 {snap["count"] / wall:.1f} 次/秒，用时 {wall:.1f}s'
    print(f'—— {title}{achieved} ——')
    print(f'  次数 {snap["count"]}，失败 {snap["errors"]}，'
          f'p50 {snap["p50"]:.0f}ms，p95 {snap["p95"]:.0f}ms，'
          f'p99 {snap["p99"]:.0f}ms，最大 {snap["max"]:.0f}ms')
    if snap['statuses']:
        print('  HTTP：' + ', '.join(f'{k}={v}' for k, v in sorted(snap['statuses'].items())))
    if snap['results']:
        print('  结果：' + ', '.join(f'{k}={v}' for k, v in sorted(snap['results'].items())))
    for sample in snap['samples']:
        print(f'  失败样例：{sample}')
    return snap


def run_load(args, pairs):
    print(f'登录两名检票员并选中名单 {args.roster_name}')
    operators = []
    for username, password in ((args.user1, args.pass1), (args.user2, args.pass2)):
        session = login(args.base, username, password)
        roster_id, cookie, csrf = select_roster(session, args.roster_name)
        operators.append({'username': username, 'cookie': cookie, 'csrf': csrf})
        print(f'  {username} 已选中名单 id={roster_id}')

    outcome = Outcome()
    timeout = args.timeout
    report = {}

    # 预留：双口同扫、同一请求重试。其余给正常核销。
    race_pairs = pairs[:60]
    retry_pairs = pairs[60:80]
    normal_pairs = pairs[80:]
    cursor = {'i': 0}
    cursor_lock = threading.Lock()

    def take_pair():
        with cursor_lock:
            if cursor['i'] >= len(normal_pairs):
                return None
            pair = normal_pairs[cursor['i']]
            cursor['i'] += 1
            return pair

    def checkin_new(op, stats):
        pair = take_pair()
        if pair is None:
            return 'empty'
        return do_checkin(args.base, op['cookie'], op['csrf'], pair,
                          new_request_id(), stats, outcome, timeout)

    # ------------------------------------------------------------------
    # 1. 观众打开用户页
    # ------------------------------------------------------------------
    print('\n== 1. 观众打开用户页 ==')
    print('模型：1500 人在约 1 分钟内点开链接（25 人/秒），'
          '另测群消息导致的同时打开。')

    warm = Stats()
    for _ in range(5):
        open_user_page(args.base, warm, timeout)
    print_stats('预热 5 次打开（不计入结论）', warm)

    sustain_stats = Stats()
    sustain_html = Stats()
    wall0 = time.monotonic()
    sustain(25, 60, lambda: open_user_page(
        args.base, sustain_stats, timeout, sustain_html), workers=80)
    report['page_sustain'] = print_stats(
        '持续打开整页：目标 25 人/秒 × 60 秒（约 1500 人在 1 分钟内打开）',
        sustain_stats, wall=time.monotonic() - wall0)
    report['page_sustain_html'] = print_stats(
        '其中仅 GET /', sustain_html, wall=time.monotonic() - wall0)

    bursts = []
    for n in (100, 300, 800, 1500):
        stats = Stats()
        html_stats = Stats()
        print(f'同时打开 {n} 人……', flush=True)
        wall, errors = burst(
            n, lambda s=stats, h=html_stats: open_user_page(args.base, s, timeout, h))
        snap = print_stats(f'同时打开 {n} 人（整页）', stats, wall=wall)
        html_snap = print_stats(f'同时打开 {n} 人（仅 GET /）', html_stats, wall=wall)
        if errors:
            print(f'  线程异常 {len(errors)}：{errors[:3]}')
        bursts.append({
            'n': n, **snap, 'html_p95': html_snap['p95'], 'html_errors': html_snap['errors'],
            'thread_errors': len(errors), 'wall': wall,
        })
        if snap['count'] and snap['errors'] / snap['count'] > 0.05:
            print('  失败率超过 5%，不再加大同时打开人数。')
            break
        time.sleep(2)
    report['page_bursts'] = bursts

    # ------------------------------------------------------------------
    # 2. 两个检票口按人的速度核销
    # ------------------------------------------------------------------
    print('\n== 2. 两个检票口核销 ==')
    print('模型：每人约 2 秒扫完，两口合计约 1 次/秒。'
          '验收压力取 5 次/秒（大约是人工峰值的 5 倍）。')

    human = Stats()
    wall0 = time.monotonic()
    threads = []
    for op in operators:
        threads.append(threading.Thread(
            target=paced_calls,
            args=(20, 0.5, lambda op=op: checkin_new(op, human)),
            daemon=True))
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()
    report['human'] = print_stats(
        '人工速度：每口 0.5 次/秒 × 20 次', human, wall=time.monotonic() - wall0)

    stress = Stats()
    wall0 = time.monotonic()
    threads = []
    for op in operators:
        threads.append(threading.Thread(
            target=paced_calls,
            args=(100, 2.5, lambda op=op: checkin_new(op, stress)),
            daemon=True))
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()
    report['stress_5ps'] = print_stats(
        '压力速度：两口合计 5 次/秒 × 40 秒（200 张）',
        stress, wall=time.monotonic() - wall0)

    # ------------------------------------------------------------------
    # 3. 两个口同时扫同一张票；同一请求超时重试
    # ------------------------------------------------------------------
    print('\n== 3. 双口抢同一张票、同一请求重试 ==')
    race_stats = Stats()
    race_bad = []
    race_lock = threading.Lock()

    def race_one(pair):
        barrier = threading.Barrier(2)
        results = [None, None]

        def go(i):
            barrier.wait(timeout=30)
            op = operators[i]
            results[i] = do_checkin(
                args.base, op['cookie'], op['csrf'], pair, new_request_id(),
                race_stats, outcome, timeout)

        threads = [threading.Thread(target=go, args=(i,), daemon=True) for i in (0, 1)]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join()
        ok = sorted(r for r in results if r) == ['already_checked_in', 'success']
        if not ok:
            with race_lock:
                if len(race_bad) < 10:
                    race_bad.append((pair[2], results))

    wall0 = time.monotonic()
    with ThreadPoolExecutor(max_workers=4) as pool:
        list(pool.map(race_one, race_pairs))
    report['race'] = print_stats(
        f'双口同时扫同一张票 × {len(race_pairs)}', race_stats,
        wall=time.monotonic() - wall0)
    print(f'  不符合「一次成功、一次已签到」的票：{len(race_bad)}')
    for ticket, results in race_bad:
        print(f'  异常票 {ticket}：{results}')
    report['race_bad'] = len(race_bad)

    retry_stats = Stats()
    retry_bad = []

    def retry_one(pair):
        barrier = threading.Barrier(2)
        rid = new_request_id()
        results = [None, None]

        def go(i):
            barrier.wait(timeout=30)
            op = operators[0]
            results[i] = do_checkin(
                args.base, op['cookie'], op['csrf'], pair, rid,
                retry_stats, outcome, timeout)

        threads = [threading.Thread(target=go, args=(i,), daemon=True) for i in (0, 1)]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join()
        ok = sorted(r for r in results if r) == ['already_processed', 'success']
        if not ok:
            retry_bad.append((pair[2], results))

    wall0 = time.monotonic()
    for pair in retry_pairs:
        retry_one(pair)
    report['retry'] = print_stats(
        f'同一 request_id 并发重试 × {len(retry_pairs)}', retry_stats,
        wall=time.monotonic() - wall0)
    print(f'  不符合「一次成功、一次已处理」的票：{len(retry_bad)}')
    for ticket, results in retry_bad:
        print(f'  异常票 {ticket}：{results}')
    report['retry_bad'] = len(retry_bad)

    # ------------------------------------------------------------------
    # 4. 把剩余票尽快核完（容量）
    # ------------------------------------------------------------------
    print('\n== 4. 剩余票一次性核完（6 路并发，对标 Gunicorn 3×2 线程）==')
    drain = Stats()
    remaining_before = len(normal_pairs) - cursor['i']

    def drain_worker():
        while True:
            if checkin_new(operators[0] if threading.get_ident() % 2 == 0 else operators[1],
                           drain) == 'empty':
                return

    wall0 = time.monotonic()
    threads = [threading.Thread(target=drain_worker, daemon=True) for _ in range(6)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()
    wall = time.monotonic() - wall0
    report['drain'] = print_stats(
        f'核完剩余约 {remaining_before} 张', drain, wall=wall)
    report['drain_left'] = len(normal_pairs) - cursor['i']

    # ------------------------------------------------------------------
    # 5. 稳定性：持续 3 分钟混合流量
    # ------------------------------------------------------------------
    print('\n== 5. 稳定性：持续混合流量 ==')
    soak_s = args.soak
    print(f'持续 {soak_s:.0f} 秒：用户页 10 人/秒，两口继续扫（已签到票 + 不存在的票），'
          f'两页每 4 秒拉一次实时名单，每 5 秒探一次 /healthz。')
    page_soak = Stats()
    page_soak_html = Stats()
    scan_soak = Stats()
    poll_soak = Stats()
    health_soak = Stats()
    stop = threading.Event()

    checked_pairs = [p for p in pairs if p[2] in outcome.success]

    def loop_until(fn):
        while not stop.is_set():
            fn()

    def rescan():
        if not checked_pairs:
            return
        pair = checked_pairs[int(time.monotonic() * 1000) % len(checked_pairs)]
        do_checkin(args.base, operators[0]['cookie'], operators[0]['csrf'],
                   pair, new_request_id(), scan_soak, outcome, timeout)

    def missing():
        fake = ('无名', '999999999', f'Z{int(time.monotonic() * 1000) % 1000000:06d}')
        do_checkin(args.base, operators[1]['cookie'], operators[1]['csrf'],
                   fake, new_request_id(), scan_soak, outcome, timeout)

    def replay():
        with outcome.lock:
            if not outcome.replay_ids:
                return
            ticket, rid = outcome.replay_ids[int(time.monotonic() * 1000) % len(outcome.replay_ids)]
        pair = next(p for p in pairs if p[2] == ticket)
        do_checkin(args.base, operators[0]['cookie'], operators[0]['csrf'],
                   pair, rid, scan_soak, outcome, timeout)

    def poll(op, stats):
        code, latency, body, err = frozen_get(
            args.base, op['cookie'], '/api/checked-log', timeout=timeout)
        failed = bool(err) or code != 200
        result = None
        if not failed:
            try:
                result = json.loads(body.decode('utf-8')).get('result')
            except Exception:
                failed = True
                result = 'bad_json'
        stats.record(latency, status=code, result=result, error=failed,
                     sample=f'poll HTTP {code} {err or ""}' if failed else '')

    def health():
        code, latency, _body, err = frozen_get(args.base, '', '/healthz', timeout=timeout)
        failed = bool(err) or code != 200
        health_soak.record(latency, status=code, error=failed,
                           sample=f'healthz HTTP {code} {err or ""}' if failed else '')

    workers = [
        threading.Thread(target=lambda: sustain(
            10, soak_s, lambda: open_user_page(
                args.base, page_soak, timeout, page_soak_html), workers=30),
            daemon=True),
        threading.Thread(target=lambda: paced_calls(
            int(soak_s * 2), 2, rescan), daemon=True),
        threading.Thread(target=lambda: paced_calls(
            int(soak_s * 0.5), 0.5, missing), daemon=True),
        threading.Thread(target=lambda: paced_calls(
            int(soak_s * 0.5), 0.5, replay), daemon=True),
        threading.Thread(target=lambda: paced_calls(
            max(1, int(soak_s / 4)), 0.25, lambda: poll(operators[0], poll_soak)),
            daemon=True),
        threading.Thread(target=lambda: paced_calls(
            max(1, int(soak_s / 4)), 0.25, lambda: poll(operators[1], poll_soak)),
            daemon=True),
        threading.Thread(target=lambda: paced_calls(
            max(1, int(soak_s / 5)), 0.2, health), daemon=True),
    ]
    wall0 = time.monotonic()
    for thread in workers:
        thread.start()
    for thread in workers:
        thread.join()
    wall = time.monotonic() - wall0
    report['soak_page'] = print_stats('稳定性期间用户页（整页）', page_soak, wall=wall)
    report['soak_page_html'] = print_stats('稳定性期间仅 GET /', page_soak_html, wall=wall)
    report['soak_scan'] = print_stats('稳定性期间核销（重复/不存在/重试）', scan_soak, wall=wall)
    report['soak_poll'] = print_stats('稳定性期间实时名单', poll_soak, wall=wall)
    report['soak_health'] = print_stats('稳定性期间 /healthz', health_soak, wall=wall)

    # 饱和探测：超过晚会流量，看延迟什么时候变差
    print('\n== 6. 容量余量：12 路并发重复核销 20 秒 ==')
    sat = Stats()
    stop_at = time.monotonic() + 20

    def sat_worker(op):
        while time.monotonic() < stop_at:
            if not checked_pairs:
                return
            pair = checked_pairs[int(time.monotonic() * 1_000_000) % len(checked_pairs)]
            do_checkin(args.base, op['cookie'], op['csrf'], pair,
                       new_request_id(), sat, outcome, timeout)

    wall0 = time.monotonic()
    threads = [
        threading.Thread(target=sat_worker, args=(operators[i % 2],), daemon=True)
        for i in range(12)
    ]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()
    report['saturate'] = print_stats(
        '12 路并发重复核销', sat, wall=time.monotonic() - wall0)

    print('\n== 正确性 ==')
    print(f'  成功核销的不同票号：{len(outcome.success)}')
    print(f'  同一票号被成功核销超过一次：{len(outcome.duplicate_success)}')
    if outcome.duplicate_success:
        print(f'  重复票号样例：{outcome.duplicate_success[:10]}')
    report['unique_success'] = len(outcome.success)
    report['duplicate_success'] = len(outcome.duplicate_success)
    report['expected_success'] = len(pairs)
    return report


def main():
    parser = argparse.ArgumentParser(description='元旦晚会规模压测')
    parser.add_argument('--prepare', action='store_true', help='只生成演练名单，不发请求')
    parser.add_argument('--count', type=int, default=1500)
    parser.add_argument('--out', default='data/ny_loadtest_1500.xlsx')
    parser.add_argument('--base', default='http://127.0.0.1')
    parser.add_argument('--tickets', default='data/ny_loadtest_1500_tickets.txt')
    parser.add_argument('--roster-name', default='ny_loadtest_1500.xlsx')
    parser.add_argument('--user1', default='')
    parser.add_argument('--pass1', default='')
    parser.add_argument('--user2', default='')
    parser.add_argument('--pass2', default='')
    parser.add_argument('--soak', type=float, default=180, help='稳定性阶段秒数')
    parser.add_argument('--timeout', type=float, default=20)
    args = parser.parse_args()

    if args.prepare:
        prepare(args.count, args.out)
        return

    env = load_dotenv(ROOT / '.env')
    args.user1 = args.user1 or env.get('STAFF_1_USERNAME', 'checker_01')
    args.pass1 = args.pass1 or env.get('STAFF_1_PASSWORD', '')
    args.user2 = args.user2 or env.get('STAFF_2_USERNAME', 'checker_02')
    args.pass2 = args.pass2 or env.get('STAFF_2_PASSWORD', '')
    if not args.pass1 or not args.pass2:
        raise SystemExit('缺少检票员密码（.env 的 STAFF_1_PASSWORD / STAFF_2_PASSWORD）')

    pairs = load_tickets(args.tickets)
    seen = set()
    for _name, _student, ticket in pairs:
        if ticket in seen:
            raise SystemExit(f'清单里票号重复：{ticket}')
        seen.add(ticket)
    print(f'目标 {args.base}，演练票 {len(pairs)} 张，稳定性 {args.soak:.0f} 秒')
    started = time.strftime('%Y-%m-%d %H:%M:%S')
    report = run_load(args, pairs)
    print(f'\n开始时间 {started}，结束时间 {time.strftime("%Y-%m-%d %H:%M:%S")}')
    # 给后续核对用的一行机器可读摘要（不含账号）
    brief = {
        'unique_success': report['unique_success'],
        'duplicate_success': report['duplicate_success'],
        'expected_success': report['expected_success'],
        'race_bad': report['race_bad'],
        'retry_bad': report['retry_bad'],
        'page_sustain_errors': report['page_sustain']['errors'],
        'page_sustain_p95': round(report['page_sustain']['p95'], 1),
        'page_html_errors': report['page_sustain_html']['errors'],
        'page_html_p95': round(report['page_sustain_html']['p95'], 1),
        'bursts': [
            {'n': b['n'], 'errors': b['errors'], 'p95': round(b['p95'], 1),
             'html_errors': b['html_errors'], 'html_p95': round(b['html_p95'], 1)}
            for b in report['page_bursts']
        ],
        'human_p95': round(report['human']['p95'], 1),
        'stress_p95': round(report['stress_5ps']['p95'], 1),
        'stress_errors': report['stress_5ps']['errors'],
        'drain_p95': round(report['drain']['p95'], 1),
        'drain_errors': report['drain']['errors'],
        'soak_page_errors': report['soak_page']['errors'],
        'soak_scan_errors': report['soak_scan']['errors'],
        'soak_poll_errors': report['soak_poll']['errors'],
        'soak_health_errors': report['soak_health']['errors'],
        'saturate_p95': round(report['saturate']['p95'], 1),
        'saturate_count': report['saturate']['count'],
        'saturate_errors': report['saturate']['errors'],
    }
    print('SUMMARY ' + json.dumps(brief, ensure_ascii=False))


if __name__ == '__main__':
    main()
