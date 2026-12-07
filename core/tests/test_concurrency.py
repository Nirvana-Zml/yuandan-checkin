"""双入口并发测试（方案第四部分）。

两个入口同时扫同一张票：仅一个请求成功；另一个等待行锁后读到已签到状态。
需在 PostgreSQL 上运行（Docker Compose 默认环境即 PostgreSQL 17）。
"""
import threading

from django.contrib.auth import get_user_model
from django.db import connections
from django.test import TransactionTestCase

from core.models import Ticket
from core.tests.support import make_ticket
from core.services import (RESULT_ALREADY_CHECKED_IN, RESULT_ALREADY_PROCESSED,
                           RESULT_SUCCESS, process_checkin_safe)

User = get_user_model()

RID_1 = '11111111-1111-4111-8111-111111111111'
RID_2 = '22222222-2222-4222-8222-222222222222'


def run_threads(target, n=2):
    barrier = threading.Barrier(n)
    results = [None] * n

    def worker(i):
        barrier.wait()  # 尽量同时发起
        try:
            results[i] = target()
        finally:
            connections.close_all()

    threads = [threading.Thread(target=worker, args=(i,)) for i in range(n)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    return results


class ConcurrencyTests(TransactionTestCase):
    def setUp(self):
        self.user = User.objects.create_user('checker_01', password='test-pass-123')
        make_ticket(student_no='002026001', ticket_no='A000123')

    def test_two_entraces_same_ticket(self):
        """不同 request_id 并发核验同一票：只成功一次。"""
        results = run_threads(lambda: process_checkin_safe(
            'checker_01', '002026001', 'A000123', RID_1)[0])
        results += run_threads(lambda: process_checkin_safe(
            'checker_01', '002026001', 'A000123', RID_2)[0])
        self.assertIn(RESULT_SUCCESS, results)
        self.assertIn(RESULT_ALREADY_CHECKED_IN, results)
        self.assertEqual(results.count(RESULT_SUCCESS), 1)
        t = Ticket.objects.get(ticket_no='A000123')
        self.assertTrue(t.checked_in)
        self.assertIn(t.request_id, (RID_1, RID_2))

    def test_same_request_id_concurrent(self):
        """同一 request_id 并发（超时重试撞上原请求）：一个成功，一个返回已处理。"""
        results = run_threads(lambda: process_checkin_safe(
            'checker_01', '002026001', 'A000123', RID_1)[0])
        self.assertIn(RESULT_SUCCESS, results)
        self.assertIn(RESULT_ALREADY_PROCESSED, results)
        self.assertEqual(results.count(RESULT_SUCCESS), 1)
        t = Ticket.objects.get(ticket_no='A000123')
        self.assertEqual(t.request_id, RID_1)

    def test_two_operators_two_tickets_no_interference(self):
        """两入口扫不同票互不干扰。"""
        make_ticket(student_no='002026002', ticket_no='B000200')

        def check_a():
            return process_checkin_safe('checker_01', '002026001', 'A000123', RID_1)

        def check_b():
            return process_checkin_safe('checker_01', '002026002', 'B000200', RID_2)

        barrier = threading.Barrier(2)
        results = [None, None]

        def make_worker(fn, i):
            def w():
                barrier.wait()
                try:
                    results[i] = fn()
                finally:
                    connections.close_all()
            return w

        ts = [threading.Thread(target=make_worker(check_a, 0)),
              threading.Thread(target=make_worker(check_b, 1))]
        for t in ts:
            t.start()
        for t in ts:
            t.join()
        self.assertEqual(results[0][0], RESULT_SUCCESS)
        self.assertEqual(results[1][0], RESULT_SUCCESS)
