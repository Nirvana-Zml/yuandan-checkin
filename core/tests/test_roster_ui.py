"""检票端名单管理页面测试：导入 / 显示 / 修改 / 导出 / 实时核验列表。"""
import json
from io import BytesIO

from django.contrib.auth import get_user_model
from django.core.files.uploadedfile import SimpleUploadedFile
from django.test import TestCase
from django.urls import reverse
from django.utils import timezone

from core import services
from core.models import Roster, Ticket
from core.tests.support import make_ticket, qr_payload
from core.tests.test_import_export import make_xlsx

RID_1 = '55555555-5555-4555-8555-555555555555'
RID_2 = '66666666-6666-4666-8666-666666666666'

User = get_user_model()


class RosterAuthTests(TestCase):
    """名单相关页面与接口全部要求登录。"""

    def test_pages_require_login(self):
        urls = ['/roster/', reverse('roster_export'),
                '/roster/import', '/roster/add', '/roster/use',
                '/roster/clear', '/roster/drop',
                '/roster/1/edit', '/roster/1/delete']
        for url in urls:
            method = self.client.post if url in ('/roster/import', '/roster/add',
                                                 '/roster/use', '/roster/clear',
                                                 '/roster/drop',
                                                 '/roster/1/edit',
                                                 '/roster/1/delete') else self.client.get
            resp = method(url)
            self.assertEqual(resp.status_code, 302, url)
            self.assertTrue(resp['Location'].startswith('/login/'), url)

    def test_checked_log_requires_login(self):
        resp = self.client.get('/api/checked-log')
        self.assertEqual(resp.status_code, 403)
        self.assertEqual(resp.json()['result'], 'not_logged_in')


class RosterPageTests(TestCase):
    def setUp(self):
        User.objects.create_user('checker_01', password='test-pass-123')
        self.client.login(username='checker_01', password='test-pass-123')

    def test_lists_tickets_and_stats(self):
        make_ticket(student_no='S0001', ticket_no='A0001')
        make_ticket(student_no='S0002', ticket_no='A0002', checked_in=True,
                              checked_in_at=timezone.now(),
                              checked_in_by='checker_01')
        resp = self.client.get('/roster/')
        self.assertEqual(resp.status_code, 200)
        self.assertContains(resp, 'A0001')
        self.assertContains(resp, 'A0002')
        self.assertEqual(resp.context['stats_total'], 2)
        self.assertEqual(resp.context['stats_checked'], 1)
        self.assertEqual(resp.context['stats_unchecked'], 1)
        # 已核验行渲染为锁定按钮，未核验行渲染编辑/删除
        self.assertContains(resp, '已锁定')
        self.assertContains(resp, 'data-act="edit"')

    def test_search_filters(self):
        make_ticket(student_no='S0001', ticket_no='A0001')
        make_ticket(student_no='S0002', ticket_no='B0002')
        resp = self.client.get('/roster/', {'q': 'a000'})
        self.assertContains(resp, 'A0001')
        self.assertNotContains(resp, 'B0002')

    def test_status_filter(self):
        make_ticket(student_no='S0001', ticket_no='A0001')
        make_ticket(student_no='S0002', ticket_no='A0002', checked_in=True,
                              checked_in_at=timezone.now())
        resp = self.client.get('/roster/', {'status': 'unchecked'})
        self.assertContains(resp, 'A0001')
        self.assertNotContains(resp, 'A0002')
        resp = self.client.get('/roster/', {'status': 'checked'})
        self.assertContains(resp, 'A0002')
        self.assertNotContains(resp, 'A0001')

    def test_pagination(self):
        for i in range(120):
            make_ticket(student_no=f'S{i:04d}', ticket_no=f'T{i:04d}')
        resp = self.client.get('/roster/')
        self.assertEqual(len(resp.context['page_obj']), 50)
        resp = self.client.get('/roster/', {'page': 3})
        self.assertEqual(len(resp.context['page_obj']), 20)
        self.assertContains(resp, '第 3 / 3 页')


class RosterManageTests(TestCase):
    def setUp(self):
        User.objects.create_user('checker_01', password='test-pass-123')
        self.client.login(username='checker_01', password='test-pass-123')

    def test_add_entry(self):
        resp = self.client.post('/roster/add',
                                {'name': '张三', 'student_no': 'S0001', 'ticket_no': 'A0001'},
                                follow=True)
        self.assertContains(resp, '已添加')
        self.assertTrue(Ticket.objects.filter(ticket_no='A0001',
                                              student_no='S0001').exists())

    def test_add_duplicate_ticket_blocked(self):
        make_ticket(student_no='S0001', ticket_no='A0001')
        resp = self.client.post('/roster/add',
                                {'name': '李四', 'student_no': 'S0009', 'ticket_no': 'A0001'},
                                follow=True)
        self.assertContains(resp, '已存在于名单')
        self.assertEqual(Ticket.objects.filter(ticket_no='A0001').count(), 1)
        self.assertEqual(Ticket.objects.get(ticket_no='A0001').student_no, 'S0001')

    def test_add_invalid_field_blocked(self):
        resp = self.client.post('/roster/add',
                                {'name': '张三', 'student_no': 'S 001', 'ticket_no': 'A0001'},
                                follow=True)
        self.assertContains(resp, '添加失败')
        self.assertEqual(Ticket.objects.count(), 0)

    def test_edit_entry(self):
        t = make_ticket(student_no='S0001', ticket_no='A0001')
        resp = self.client.post(f'/roster/{t.id}/edit',
                                {'name': '王五', 'student_no': 'S0011', 'ticket_no': 'B0001'},
                                follow=True)
        self.assertContains(resp, '已修改')
        t.refresh_from_db()
        self.assertEqual((t.name, t.student_no, t.ticket_no), ('王五', 'S0011', 'B0001'))

    def test_edit_to_duplicate_ticket_blocked(self):
        make_ticket(student_no='S0001', ticket_no='A0001')
        t = make_ticket(student_no='S0002', ticket_no='A0002')
        self.client.post(f'/roster/{t.id}/edit',
                        {'name': '李四', 'student_no': 'S0002', 'ticket_no': 'A0001'})
        t.refresh_from_db()
        self.assertEqual(t.ticket_no, 'A0002')  # 原值未变

    def test_edit_checked_in_blocked(self):
        t = make_ticket(student_no='S0001', ticket_no='A0001',
                                  checked_in=True, checked_in_at=timezone.now(),
                                  checked_in_by='checker_01')
        self.client.post(f'/roster/{t.id}/edit',
                         {'name': '张三', 'student_no': 'S0099', 'ticket_no': 'Z0009'})
        t.refresh_from_db()
        self.assertEqual((t.student_no, t.ticket_no), ('S0001', 'A0001'))
        self.assertTrue(t.checked_in)

    def test_edit_missing_record_flashes_error(self):
        resp = self.client.post('/roster/99999/edit',
                               {'student_no': 'S0001', 'ticket_no': 'A0001'},
                               follow=True)
        self.assertContains(resp, '记录不存在')

    def test_delete_entry(self):
        t = make_ticket(student_no='S0001', ticket_no='A0001')
        resp = self.client.post(f'/roster/{t.id}/delete', follow=True)
        self.assertContains(resp, '已删除')
        self.assertFalse(Ticket.objects.filter(ticket_no='A0001').exists())

    def test_delete_checked_in_blocked(self):
        t = make_ticket(student_no='S0001', ticket_no='A0001',
                                  checked_in=True, checked_in_at=timezone.now())
        resp = self.client.post(f'/roster/{t.id}/delete', follow=True)
        self.assertContains(resp, '不可删除')
        self.assertTrue(Ticket.objects.filter(ticket_no='A0001').exists())


class RosterImportUITests(TestCase):
    def setUp(self):
        User.objects.create_user('checker_01', password='test-pass-123')
        self.client.login(username='checker_01', password='test-pass-123')

    def upload(self, content, name='roster.xlsx'):
        return self.client.post(
            '/roster/import',
            {'file': SimpleUploadedFile(name, content)},
            follow=True)

    def test_upload_imports(self):
        resp = self.upload(make_xlsx([
            ('002026001', 'A000123'),
            ('002026002', 'B000200'),
        ]))
        self.assertContains(resp, '新增 2')
        self.assertEqual(Ticket.objects.count(), 2)
        self.assertEqual(Ticket.objects.get(ticket_no='A000123').student_no,
                         '002026001')  # 前导零保留

    def test_upload_errors_block_all(self):
        resp = self.upload(make_xlsx([
            ('002026001', 'A000123'),
            ('002026009', 'A000123'),  # 文件内重复
        ]))
        self.assertContains(resp, '导入已阻止')
        self.assertEqual(Ticket.objects.count(), 0)

    def test_upload_reimport_preserves_checkins(self):
        self.upload(make_xlsx([('002026001', 'A000123')]), name='one.xlsx')
        t = Ticket.objects.get(ticket_no='A000123')
        t.checked_in = True
        t.checked_in_by = 'checker_01'
        t.save()
        resp = self.upload(make_xlsx([
            ('002026001', 'A000123'),
            ('002026002', 'B000200'),
        ]), name='one.xlsx')
        self.assertContains(resp, '新增 1')
        self.assertContains(resp, '跳过 1')
        self.assertTrue(Ticket.objects.get(ticket_no='A000123').checked_in)

    def test_upload_not_excel_rejected(self):
        resp = self.upload(b'this is not an excel file', name='bad.xlsx')
        self.assertContains(resp, '导入失败')
        self.assertEqual(Ticket.objects.count(), 0)

    def test_upload_no_file_flashes_error(self):
        resp = self.client.post('/roster/import', {}, follow=True)
        self.assertContains(resp, '请选择')


class RosterExportUITests(TestCase):
    def setUp(self):
        User.objects.create_user('checker_01', password='test-pass-123')
        self.client.login(username='checker_01', password='test-pass-123')

    def test_export_download(self):
        make_ticket(student_no='002026001', ticket_no='A000123',
                              checked_in=True, checked_in_at=timezone.now(),
                              checked_in_by='checker_01')
        make_ticket(student_no='002026001', ticket_no='A000124')

        resp = self.client.get(reverse('roster_export'))
        self.assertEqual(resp.status_code, 200)
        self.assertEqual(resp['Content-Type'],
                         'application/vnd.openxmlformats-officedocument'
                         '.spreadsheetml.sheet')
        self.assertIn('attachment', resp['Content-Disposition'])

        from openpyxl import load_workbook
        wb = load_workbook(BytesIO(resp.content))
        rows = list(wb.active.iter_rows(values_only=True))
        self.assertEqual(rows[0],
                         ('姓名', '学号', '票号', '是否签到', '签到时间', '检票员'))
        by_ticket = {r[2]: r for r in rows[1:]}
        self.assertEqual(by_ticket['A000123'][1], '002026001')
        self.assertEqual(by_ticket['A000123'][3], '是')
        self.assertEqual(by_ticket['A000124'][3], '否')


class CheckedLogTests(TestCase):
    def setUp(self):
        User.objects.create_user('checker_01', password='test-pass-123')
        self.client.login(username='checker_01', password='test-pass-123')
        make_ticket(student_no='S0001', ticket_no='A0001')
        make_ticket(student_no='S0002', ticket_no='A0002')

    def test_checked_log_content(self):
        services.process_checkin('checker_01', 'S0001', 'A0001', RID_1)
        resp = self.client.get('/api/checked-log')
        self.assertEqual(resp.status_code, 200)
        data = resp.json()
        self.assertEqual(data['result'], 'ok')
        self.assertEqual(data['total'], 2)
        self.assertEqual(data['checked'], 1)
        self.assertEqual(len(data['latest']), 1)
        entry = data['latest'][0]
        self.assertEqual(entry['ticket_no'], 'A0001')
        self.assertEqual(entry['student_no'], 'S0001')
        self.assertEqual(entry['checked_in_by'], 'checker_01')
        self.assertTrue(entry['checked_in_at'])

    def test_checked_log_order_and_dual_entry(self):
        """双检票口先后核验：最新的一次排在最前。"""
        services.process_checkin('checker_01', 'S0001', 'A0001', RID_1)
        services.process_checkin('checker_02', 'S0002', 'A0002', RID_2)
        resp = self.client.get('/api/checked-log')
        data = resp.json()
        self.assertEqual(data['checked'], 2)
        self.assertEqual(data['latest'][0]['ticket_no'], 'A0002')
        self.assertEqual(data['latest'][0]['checked_in_by'], 'checker_02')
        self.assertEqual(data['latest'][1]['ticket_no'], 'A0001')


class RosterFileTests(TestCase):
    """一份文件一份名单：互不影响，可整份删除，可清空签到。"""

    def setUp(self):
        User.objects.create_user('checker_01', password='test-pass-123')
        self.client.login(username='checker_01', password='test-pass-123')

    def use(self, roster_obj):
        session = self.client.session
        session['active_roster_id'] = roster_obj.id
        session.save()

    def test_two_files_keep_the_same_ticket_number(self):
        evening = Roster.objects.create(name='晚会.xlsx')
        afternoon = Roster.objects.create(name='午场.xlsx')
        make_ticket(roster=evening, student_no='S1', ticket_no='T1')
        make_ticket(roster=afternoon, student_no='S9', ticket_no='T1')
        self.use(evening)
        resp = self.client.get('/roster/')
        self.assertContains(resp, 'S1')
        self.assertNotContains(resp, 'S9')
        self.assertContains(resp, '晚会.xlsx')

    def test_checkin_uses_only_the_selected_file(self):
        evening = Roster.objects.create(name='晚会.xlsx')
        afternoon = Roster.objects.create(name='午场.xlsx')
        make_ticket(roster=evening, student_no='S1', ticket_no='T1')
        make_ticket(roster=afternoon, student_no='S9', ticket_no='T1')
        self.use(evening)

        def scan(student, rid):
            return self.client.post(
                '/api/checkin',
                data=json.dumps({
                    'payload': qr_payload(student, 'T1', name='测试'),
                    'request_id': rid,
                }),
                content_type='application/json')

        self.assertEqual(scan('S9', RID_2).json()['result'], 'not_found')
        self.assertEqual(scan('S1', RID_1).json()['result'], 'success')
        self.assertTrue(
            Ticket.objects.get(roster=evening, ticket_no='T1').checked_in)
        self.assertFalse(
            Ticket.objects.get(roster=afternoon, ticket_no='T1').checked_in)

    def test_clear_resets_checkin_and_keeps_tickets(self):
        roster_obj = Roster.objects.create(name='晚会.xlsx')
        ticket = make_ticket(
            roster=roster_obj, student_no='S1', ticket_no='T1',
            checked_in=True, checked_in_at=timezone.now(),
            checked_in_by='checker_01', request_id=RID_1)
        self.use(roster_obj)
        resp = self.client.post('/roster/clear', follow=True)
        self.assertContains(resp, '已清空')
        ticket.refresh_from_db()
        self.assertFalse(ticket.checked_in)
        self.assertIsNone(ticket.request_id)
        self.assertEqual(ticket.checked_in_by, '')
        self.assertTrue(Ticket.objects.filter(pk=ticket.pk).exists())

    def test_drop_deletes_file_including_checked_tickets(self):
        roster_obj = Roster.objects.create(name='晚会.xlsx')
        make_ticket(roster=roster_obj, student_no='S1', ticket_no='T1',
                    checked_in=True, checked_in_at=timezone.now(),
                    checked_in_by='checker_01')
        self.use(roster_obj)
        resp = self.client.post('/roster/drop', follow=True)
        self.assertContains(resp, '已删除名单')
        self.assertFalse(Roster.objects.filter(name='晚会.xlsx').exists())
        self.assertEqual(Ticket.objects.count(), 0)
