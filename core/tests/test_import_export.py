"""名单导入/导出命令测试（方案第二部分）。"""
import tempfile
from io import BytesIO, StringIO
from pathlib import Path

from django.core.management import call_command
from django.core.management.base import CommandError
from django.test import TestCase

from core.models import Roster, Ticket
from core.tests.support import make_ticket


def make_xlsx(rows, headers=('姓名', '学号', '票号'), numeric_cells=False):
    from openpyxl import Workbook
    wb = Workbook()
    ws = wb.active
    ws.append(list(headers))
    for row in rows:
        values = list(row)
        # 旧用例只写学号、票号时，补上姓名列，对应默认三列表头
        if len(values) == 2 and list(headers)[:3] == ['姓名', '学号', '票号']:
            values = ['测试', *values]
        if numeric_cells:
            values[1] = int(values[1])
        ws.append(values)
    bio = BytesIO()
    wb.save(bio)
    return bio.getvalue()


def write_temp(data: bytes, name: str) -> str:
    path = Path(tempfile.gettempdir()) / name
    path.write_bytes(data)
    return str(path)


class ImportRosterTests(TestCase):
    def run_import(self, data, name='roster.xlsx', **kw):
        path = write_temp(data, name)
        out = StringIO()
        kw.setdefault('stdout', out)
        call_command('import_roster', path, **kw)
        return out.getvalue()

    def test_import_success(self):
        out = self.run_import(make_xlsx([
            ('002026001', 'A000123'),
            ('002026001', 'A000124'),
            ('002026002', 'B000200'),
        ]))
        self.assertIn('新增 3', out)
        self.assertEqual(Ticket.objects.count(), 3)
        t = Ticket.objects.get(ticket_no='A000123')
        self.assertEqual(t.student_no, '002026001')
        self.assertFalse(t.checked_in)

    def test_dry_run_writes_nothing(self):
        out = self.run_import(make_xlsx([('002026001', 'A000123')]), dry_run=True)
        self.assertIn('预检', out)
        self.assertEqual(Ticket.objects.count(), 0)

    def test_duplicate_ticket_in_file_blocks_all(self):
        """票号在文件内重复 -> 阻止导入并输出错误行。"""
        with self.assertRaises(CommandError):
            self.run_import(make_xlsx([
                ('002026001', 'A000123'),
                ('002026009', 'A000123'),
            ]))
        self.assertEqual(Ticket.objects.count(), 0)

    def test_missing_field_blocks_all(self):
        with self.assertRaises(CommandError):
            self.run_import(make_xlsx([
                ('002026001', 'A000123'),
                ('', 'A000124'),
            ]))
        self.assertEqual(Ticket.objects.count(), 0)

    def test_bad_charset_blocks_all(self):
        with self.assertRaises(CommandError):
            self.run_import(make_xlsx([
                ('002026001', 'A000123'),
                ('002 6002', 'A000124'),  # 空格不属于允许字符
            ]))
        self.assertEqual(Ticket.objects.count(), 0)

    def test_header_missing(self):
        with self.assertRaises(CommandError):
            self.run_import(make_xlsx([('002026001', 'A000123')],
                                      headers=('姓名', '票号')))

    def test_name_column_required(self):
        with self.assertRaises(CommandError):
            self.run_import(make_xlsx([('002026001', 'A000123')],
                                      headers=('学号', '票号')))

    def test_extra_columns_ignored(self):
        """姓名、学号、票号之外的列不入库，列顺序不限。"""
        out = self.run_import(make_xlsx(
            [('一班', '张三', 'A区', '002026001', 'A000123')],
            headers=('班级', '姓名', '座位', '学号', '票号')))
        self.assertIn('新增 1', out)
        t = Ticket.objects.get(ticket_no='A000123')
        self.assertEqual((t.name, t.student_no), ('张三', '002026001'))

    def test_english_headers(self):
        out = self.run_import(make_xlsx([('张三', '002026001', 'A000123')],
                                        headers=('name', 'student_no', 'ticket_no')))
        self.assertIn('新增 1', out)

    def test_numeric_cells_keep_value_without_padding(self):
        """Excel 数值单元格：按实际值导入，不补零。"""
        self.run_import(make_xlsx([('2026001', 'A000123')], numeric_cells=True))
        self.assertEqual(Ticket.objects.get(ticket_no='A000123').student_no, '2026001')

    def test_reimport_preserves_checkins(self):
        """重新导入不清空已有签到记录。"""
        self.run_import(make_xlsx([
            ('002026001', 'A000123'),
            ('002026002', 'B000200'),
        ]), name='first.xlsx')
        t = Ticket.objects.get(ticket_no='A000123')
        t.checked_in = True
        t.checked_in_by = 'checker_01'
        t.save()

        out = self.run_import(make_xlsx([
            ('002026001', 'A000123'),
            ('002026002', 'B000200'),
            ('002026003', 'C000300'),
        ]), name='first.xlsx')
        self.assertIn('新增 1', out)
        self.assertIn('跳过', out)
        t = Ticket.objects.get(ticket_no='A000123')
        self.assertTrue(t.checked_in)          # 签到状态保留
        self.assertEqual(t.checked_in_by, 'checker_01')
        self.assertEqual(Ticket.objects.count(), 3)

    def test_reimport_conflicting_student(self):
        """同一份名单里已有票号但学号不同 -> 阻止导入。"""
        same = Roster.objects.create(name='roster.xlsx')
        make_ticket(roster=same, student_no='002026001', ticket_no='A000123')
        with self.assertRaises(CommandError):
            self.run_import(make_xlsx([('002026099', 'A000123')]))


class ExportRosterTests(TestCase):
    def test_export(self):
        from django.utils import timezone
        t1 = make_ticket(student_no='002026001', ticket_no='A000123',
                                   checked_in=True,
                                   checked_in_at=timezone.now(),
                                   checked_in_by='checker_01')
        make_ticket(student_no='002026001', ticket_no='A000124')

        out_path = write_temp(b'', 'export.xlsx')
        out = StringIO()
        call_command('export_roster', out_path, stdout=out)
        self.assertIn('已签到 1', out.getvalue())

        from openpyxl import load_workbook
        wb = load_workbook(out_path)
        ws = wb.active
        rows = list(ws.iter_rows(values_only=True))
        self.assertEqual(rows[0], ('姓名', '学号', '票号', '是否签到', '签到时间', '检票员'))
        by_ticket = {r[2]: r for r in rows[1:]}
        # 前导零以文本完整保留
        self.assertEqual(by_ticket['A000123'][1], '002026001')
        self.assertEqual(by_ticket['A000123'][3], '是')
        self.assertEqual(by_ticket['A000123'][5], 'checker_01')
        self.assertIn(t1.checked_in_at.strftime('%Y-%m-%d'),
                      by_ticket['A000123'][4])
        self.assertEqual(by_ticket['A000124'][3], '否')
