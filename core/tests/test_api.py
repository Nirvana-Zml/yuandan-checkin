"""接口与页面测试 —— 对应方案第七部分验收表。"""
import json

from django.contrib.auth import get_user_model
from django.test import Client, TestCase
from django.utils import timezone

from core.models import Roster, Ticket
from core.tests.support import make_ticket, qr_payload

User = get_user_model()

RID_A = '11111111-1111-4111-8111-111111111111'
RID_B = '22222222-2222-4222-8222-222222222222'
RID_C = '33333333-3333-4333-8333-333333333333'


def qr(student, ticket, name='测试'):
    return qr_payload(student, ticket, name)


class UserPageTests(TestCase):
    """用户端页面。"""

    def test_index_renders(self):
        resp = self.client.get('/')
        self.assertEqual(resp.status_code, 200)
        for text in ('姓名', '学号', '票号', '生成二维码'):
            self.assertContains(resp, text)

    def test_no_roster_leak(self):
        """用户页不下载初始名单、不显示任何票数据（方案第二部分）。"""
        make_ticket(student_no='ZZSECRET01', ticket_no='A000SECRET')
        resp = self.client.get('/')
        self.assertNotContains(resp, 'A000SECRET')
        self.assertNotContains(resp, 'ZZSECRET01')

    def test_healthz(self):
        self.assertEqual(self.client.get('/healthz').status_code, 200)


class AuthTests(TestCase):
    def test_checkin_page_requires_login(self):
        resp = self.client.get('/checkin')
        self.assertEqual(resp.status_code, 302)
        self.assertTrue(resp['Location'].startswith('/login/'))

    def test_api_rejects_anonymous(self):
        """未登录调用检票接口被拒绝，且不能获取名单。"""
        resp = self.client.post('/api/checkin',
                                data=json.dumps({'payload': '{}', 'request_id': RID_A}),
                                content_type='application/json')
        self.assertEqual(resp.status_code, 403)
        self.assertEqual(resp.json()['result'], 'not_logged_in')

    def test_login_and_logout_flow(self):
        User.objects.create_user('checker_01', password='test-pass-123')
        resp = self.client.post('/login/', {'username': 'checker_01',
                                            'password': 'test-pass-123'})
        self.assertEqual(resp.status_code, 302)
        self.assertEqual(resp['Location'], '/checkin/')
        page = self.client.get('/checkin')
        self.assertEqual(page.status_code, 200)
        self.assertContains(page, '手动核验')
        self.assertContains(page, 'id="manual-student"')
        self.assertContains(page, 'id="manual-ticket"')

        resp = self.client.post('/logout/')
        self.assertEqual(resp.status_code, 302)
        resp = self.client.post('/api/checkin',
                                data=json.dumps({'payload': '{}', 'request_id': RID_A}),
                                content_type='application/json')
        self.assertEqual(resp.status_code, 403)

    def test_login_bad_password(self):
        User.objects.create_user('checker_01', password='test-pass-123')
        resp = self.client.post('/login/', {'username': 'checker_01',
                                            'password': 'wrong-pass'})
        self.assertEqual(resp.status_code, 200)
        self.assertContains(resp, '用户名或密码不正确')

    def test_csrf_required_on_api(self):
        """修改操作启用 CSRF 校验（方案第三部分）。"""
        User.objects.create_user('checker_01', password='test-pass-123')
        csrf_client = Client(enforce_csrf_checks=True)
        csrf_client.login(username='checker_01', password='test-pass-123')
        resp = csrf_client.post('/api/checkin',
                                data=json.dumps({'payload': '{}', 'request_id': RID_A}),
                                content_type='application/json')
        self.assertEqual(resp.status_code, 403)


class CheckinApiTests(TestCase):
    def setUp(self):
        self.user = User.objects.create_user('checker_01', password='test-pass-123')
        self.client.login(username='checker_01', password='test-pass-123')
        # 同一学号两张票 + 另一学号一张票
        make_ticket(student_no='002026001', ticket_no='A000123')
        make_ticket(student_no='002026001', ticket_no='A000124')
        make_ticket(student_no='002026002', ticket_no='B000200')

    def post(self, payload_text, rid, url='/api/checkin'):
        return self.client.post(url,
                                data=json.dumps({'payload': payload_text,
                                                 'request_id': rid}),
                                content_type='application/json')

    def test_success(self):
        resp = self.post(qr('002026001', 'A000123'), RID_A)
        self.assertEqual(resp.status_code, 200)
        data = resp.json()
        self.assertEqual(data['result'], 'success')
        self.assertEqual(data['message'], '签到成功')
        self.assertEqual(data['checked_in_by'], 'checker_01')
        t = Ticket.objects.get(ticket_no='A000123')
        self.assertTrue(t.checked_in)
        self.assertIsNotNone(t.checked_in_at)
        self.assertEqual(t.request_id, RID_A)

    def test_url_with_trailing_slash(self):
        self.assertEqual(
            self.post(qr('002026002', 'B000200'), RID_C, url='/api/checkin/').json()['result'],
            'success')

    def test_student_ticket_mismatch(self):
        """学号、票号都存在但不对应 -> 无该学生信息。"""
        resp = self.post(qr('002026002', 'A000123'), RID_A)
        self.assertEqual(resp.json()['result'], 'not_found')
        self.assertFalse(Ticket.objects.get(ticket_no='A000123').checked_in)

    def test_unknown_ticket(self):
        self.assertEqual(self.post(qr('002026001', 'A999999'), RID_A).json()['result'],
                         'not_found')

    def test_unknown_student(self):
        self.assertEqual(self.post(qr('999999999', 'A000123'), RID_A).json()['result'],
                         'not_found')

    def test_invalid_payload_shows_same_message(self):
        """码格式无效与查无名单弹出完全一致的“无该学生信息”。"""
        cases = [
            'hello',                                         # 不是三列 CSV
            '002026001,A000123',                             # 缺姓名列
            '张三,002026001,A000123,extra',                  # 多余列
            '{"student_no":"002026001","ticket_no":"A000123"}',  # 旧 JSON
            '张三,002 6001,A000123',                         # 学号含空格
            '  ',                                            # 空
        ]
        for payload_text in cases:
            resp = self.post(payload_text, RID_A)
            data = resp.json()
            self.assertIn(data['result'], ('invalid_payload', 'not_found'), payload_text)
            self.assertEqual(data['message'], '无该学生信息', payload_text)

    def test_already_checked_in(self):
        self.post(qr('002026001', 'A000123'), RID_A)
        first_at = Ticket.objects.get(ticket_no='A000123').checked_in_at
        resp = self.post(qr('002026001', 'A000123'), RID_B)
        data = resp.json()
        self.assertEqual(data['result'], 'already_checked_in')
        self.assertEqual(data['message'], '已签到，请勿重复入场')
        # 保留首次记录
        self.assertEqual(Ticket.objects.get(ticket_no='A000123').checked_in_at, first_at)

    def test_retry_same_request_id(self):
        """超时重试沿用同一ID：返回原记录，不产生第二次签到。"""
        self.post(qr('002026001', 'A000123'), RID_A)
        first_at = Ticket.objects.get(ticket_no='A000123').checked_in_at
        resp = self.post(qr('002026001', 'A000123'), RID_A)
        data = resp.json()
        self.assertEqual(data['result'], 'already_processed')
        self.assertEqual(data['message'], '该请求已处理')
        self.assertEqual(data['checked_in_at'],
                         timezone.localtime(first_at).strftime('%Y-%m-%d %H:%M:%S'))
        t = Ticket.objects.get(ticket_no='A000123')
        self.assertEqual(t.request_id, RID_A)
        self.assertEqual(t.checked_in_at, first_at)

    def test_request_id_reused_with_different_ticket(self):
        self.post(qr('002026001', 'A000123'), RID_A)
        resp = self.post(qr('002026001', 'A000124'), RID_A)
        self.assertEqual(resp.status_code, 409)
        self.assertEqual(resp.json()['result'], 'request_mismatch')
        # 第二张票绝不能被误签
        self.assertFalse(Ticket.objects.get(ticket_no='A000124').checked_in)

    def test_request_id_reused_by_other_operator(self):
        self.post(qr('002026001', 'A000123'), RID_A)
        User.objects.create_user('checker_02', password='test-pass-456')
        c2 = Client()
        c2.login(username='checker_02', password='test-pass-456')
        resp = c2.post('/api/checkin',
                       data=json.dumps({'payload': qr('002026001', 'A000123'),
                                        'request_id': RID_A}),
                       content_type='application/json')
        self.assertEqual(resp.json()['result'], 'request_mismatch')

    def test_bad_request_id(self):
        resp = self.post(qr('002026001', 'A000123'), 'short')
        self.assertEqual(resp.status_code, 400)

    def test_operator_comes_from_session(self):
        """操作人取自登录会话，不由客户端填写。"""
        resp = self.post(qr('002026002', 'B000200'), RID_C)
        self.assertEqual(resp.json()['checked_in_by'], 'checker_01')
        self.assertEqual(Ticket.objects.get(ticket_no='B000200').checked_in_by,
                         'checker_01')

    def test_leading_zero_strict_compare(self):
        """前导零按字符串严格比较：2026001 不等于 002026001。"""
        resp = self.post(qr('2026001', 'A000123'), RID_A)
        self.assertEqual(resp.json()['result'], 'not_found')

    def test_multi_ticket_same_student(self):
        """同一学号多张票，逐票核验，互不影响。"""
        self.assertEqual(self.post(qr('002026001', 'A000123'), RID_A).json()['result'],
                         'success')
        t124 = Ticket.objects.get(ticket_no='A000124')
        self.assertFalse(t124.checked_in)
        self.assertEqual(self.post(qr('002026001', 'A000124'), RID_B).json()['result'],
                         'success')

    def test_whitespace_trimmed(self):
        """首尾空白被清理。"""
        resp = self.post('  ' + qr('002026001', 'A000123') + '  ', RID_A)
        self.assertEqual(resp.json()['result'], 'success')

    def test_quoted_name_with_comma(self):
        """姓名含逗号时按标准 CSV 加引号，核验仍只看学号和票号。"""
        resp = self.post(qr('002026001', 'A000123', name='张,三'), RID_A)
        self.assertEqual(resp.json()['result'], 'success')
        self.assertEqual(qr('002026001', 'A000123', name='张,三'),
                         '"张,三",002026001,A000123')

    def test_name_is_not_compared(self):
        """不同姓名、相同学号票号视为同一张票。"""
        self.assertEqual(
            self.post(qr('002026001', 'A000123', name='张三'), RID_A).json()['result'],
            'success')
        resp = self.post(qr('002026001', 'A000123', name='李四'), RID_B)
        self.assertEqual(resp.json()['result'], 'already_checked_in')

    def test_manual_payload_may_omit_name(self):
        """手动核验只填学号和票号，姓名列留空。"""
        resp = self.post(',002026001,A000123', RID_A)
        self.assertEqual(resp.json()['result'], 'success')
