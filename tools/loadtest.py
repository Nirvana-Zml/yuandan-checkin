"""验收压测脚本（方案第七部分：每秒5页面 + 每秒5核销，持续可设时长）。

用法（容器内，经 nginx 入口）：
    python tools/loadtest.py --base http://nginx/ \
        --tickets /app/data/初始名单示例_tickets.txt \
        --username checker_01 --password <密码> --duration 300

也可在宿主机对发布端口运行：--base http://服务器IP/ ...
输出：请求计数、p50/p95/p99 延迟、各结果计数、重复核销成功次数（必须为0）。
"""
import argparse
import json
import random
import re
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from http.cookiejar import CookieJar

CSRF_INPUT_RE = re.compile(r'name="csrfmiddlewaretoken" value="([^"]+)"')


class Session:
    """带 Cookie 的极简 HTTP 会话（仅 stdlib）。"""

    def __init__(self, base):
        self.base = base.rstrip('/')
        self.jar = CookieJar()
        self.opener = urllib.request.build_opener(
            urllib.request.HTTPCookieProcessor(self.jar))

    def get(self, path, timeout=15):
        start = time.monotonic()
        with self.opener.open(self.base + path, timeout=timeout) as resp:
            body = resp.read()
            code = resp.status
        return code, time.monotonic() - start, body

    def post_form(self, path, fields, timeout=15):
        data = urllib.parse.urlencode(fields).encode()
        req = urllib.request.Request(self.base + path, data=data, method='POST')
        return self._send(req, timeout)

    def post_json(self, path, obj, csrf, timeout=15):
        req = urllib.request.Request(self.base + path,
                                     data=json.dumps(obj).encode(),
                                     method='POST',
                                     headers={'Content-Type': 'application/json',
                                              'X-CSRFToken': csrf,
                                              'Accept': 'application/json'})
        return self._send(req, timeout)

    def _send(self, req, timeout):
        start = time.monotonic()
        try:
            with self.opener.open(req, timeout=timeout) as resp:
                body = resp.read()
                code = resp.status
            return code, time.monotonic() - start, body, None
        except urllib.error.HTTPError as e:
            body = e.read()
            return e.code, time.monotonic() - start, body, None
        except Exception as exc:  # 网络错误等
            return 0, time.monotonic() - start, b'', repr(exc)

    def csrf_cookie(self):
        for c in self.jar:
            if c.name == 'csrftoken':
                return c.value
        return ''


def login(session, username, password):
    code, _, body = session.get('/login/')
    match = CSRF_INPUT_RE.search(body.decode('utf-8'))
    if not match:
        raise SystemExit('登录页未找到 CSRF 字段，无法继续')
    code, latency, body, err = session.post_form('/login/', {
        'username': username, 'password': password,
        'csrfmiddlewaretoken': match.group(1), 'next': '/checkin/',
    })
    if err or code != 200:
        raise SystemExit(f'登录失败：HTTP {code} {err}')
    # 登录成功后访问检票页，触发 csrftoken cookie
    code, _, _ = session.get('/checkin/')
    if code != 200:
        raise SystemExit('登录后无法访问 /checkin/')


def percentile(sorted_values, p):
    if not sorted_values:
        return float('nan')
    idx = min(len(sorted_values) - 1, int(round(p / 100.0 * (len(sorted_values) - 1))))
    return sorted_values[idx] * 1000  # 毫秒


class Stats:
    def __init__(self):
        self.lock = threading.Lock()
        self.lat = []
        self.results = {}
        self.errors = 0
        self.http_errors = 0
        self.count = 0

    def record(self, latency, result=None, error=False):
        with self.lock:
            self.count += 1
            self.lat.append(latency)
            if error:
                self.errors += 1
            if result:
                self.results[result] = self.results.get(result, 0) + 1


def pace_loop(rate, duration, action):
    interval = 1.0 / rate
    deadline = time.monotonic() + duration
    next_t = time.monotonic()
    while time.monotonic() < deadline:
        action()
        next_t += interval
        delay = next_t - time.monotonic()
        if delay > 0:
            time.sleep(delay)
        else:
            next_t = time.monotonic()  # 落后则重置节奏


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument('--base', default='http://nginx/', help='被测地址')
    parser.add_argument('--tickets', required=True, help='tickets.txt 路径')
    parser.add_argument('--username', required=True)
    parser.add_argument('--password', required=True)
    parser.add_argument('--duration', type=float, default=300, help='持续秒数')
    parser.add_argument('--page-rate', type=float, default=5)
    parser.add_argument('--checkin-rate', type=float, default=5)
    parser.add_argument('--timeout', type=float, default=15)
    args = parser.parse_args()

    with open(args.tickets, encoding='utf-8') as f:
        pairs = [line.strip().split(',') for line in f if line.strip()]
    if not pairs:
        raise SystemExit('tickets 文件为空')

    page_stats = Stats()
    checkin_stats = Stats()
    used = set()
    used_lock = threading.Lock()
    success_tickets = set()
    duplicate_success = 0
    dup_lock = threading.Lock()
    random.seed()

    checkin_session = Session(args.base)
    login(checkin_session, args.username, args.password)
    csrf = checkin_session.csrf_cookie()
    if not csrf:
        raise SystemExit('未取得 csrftoken')

    def do_page():
        code, latency, _ = Session(args.base).get('/', timeout=args.timeout)
        page_stats.record(latency, error=(code != 200))
        if code != 200:
            page_stats.http_errors += 1

    def do_checkin():
        nonlocal duplicate_success
        roll = random.random()
        with used_lock:
            if roll < 0.20 and used:       # 20% 已签到的票（预期 already_checked_in）
                student, ticket = random.choice(list(used))
            elif roll < 0.30:              # 10% 不存在的票（预期 not_found）
                student, ticket = '999999999', 'Z%06d' % random.randint(1, 999999)
            else:                          # 70% 未核销票（预期 success）
                student, ticket = pairs[random.randrange(len(pairs))]
                if ticket in used:
                    student, ticket = None, None
        if ticket is None:
            checkin_stats.record(0)
            return
        payload = '压测,%s,%s' % (student, ticket)
        rid = 'lt-%d-%d' % (random.getrandbits(48), time.monotonic_ns())
        code, latency, body, err = checkin_session.post_json(
            '/api/checkin', {'payload': payload, 'request_id': rid},
            csrf, timeout=args.timeout)
        if err:
            checkin_stats.record(latency, error=True)
            return
        try:
            result = json.loads(body).get('result', 'unknown')
        except Exception:
            result = 'bad_json'
        checkin_stats.record(latency, result=result)
        if result == 'success':
            with used_lock:
                used.add((student, ticket))
            with dup_lock:
                if ticket in success_tickets:
                    duplicate_success += 1
                success_tickets.add(ticket)

    threads = [
        threading.Thread(target=pace_loop, args=(args.page_rate, args.duration, do_page),
                         daemon=True),
        threading.Thread(target=pace_loop,
                         args=(args.checkin_rate, args.duration, do_checkin),
                         daemon=True),
    ]
    print(f'开始压测：{args.duration:.0f}s，页面 {args.page_rate}/s，'
          f'核销 {args.checkin_rate}/s，目标 {args.base}')
    for t in threads:
        t.start()
    for t in threads:
        t.join()

    def report(name, stats):
        lat = sorted(stats.lat)
        print(f'—— {name} ——')
        print(f'  请求数 {stats.count}，网络/HTTP错误 {stats.errors}，'
              f'p50 {percentile(lat, 50):.0f}ms，p95 {percentile(lat, 95):.0f}ms，'
              f'p99 {percentile(lat, 99):.0f}ms')
        if stats.results:
            print('  结果分布：' + ', '.join(f'{k}={v}'
                                           for k, v in sorted(stats.results.items())))

    report('用户页 GET /', page_stats)
    report('核销 POST /api/checkin', checkin_stats)
    print(f'重复核销成功次数：{duplicate_success}（验收要求为 0）')
    if duplicate_success > 0:
        raise SystemExit(1)


if __name__ == '__main__':
    main()
