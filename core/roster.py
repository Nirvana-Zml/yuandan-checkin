"""名单导入/导出共享逻辑 —— 管理命令（import_roster / export_roster）与
检票端名单管理页面（/roster/）复用同一套规则：

- 一个 Excel 文件是一份名单，名称取文件名；
- 表头必须含姓名、学号、票号三列，其余列忽略；学号票号一律按文本处理、保留前导零；
- 文件内票号重复、字段缺失、格式不符 -> 报告错误行并阻止整次导入；
- 与该名单中已有票号重复：学号一致则跳过（保留既有签到记录），不一致视为错误；
- 其他名单里的同票号互不影响；
- 重新导入绝不清空、不覆盖已有签到记录。
"""
from django.core.exceptions import ValidationError
from django.db import transaction
from django.utils import timezone

from core.models import Ticket
from core.validators import clean_field

NAME_HEADERS = {'姓名', 'name', 'xingming'}
STUDENT_HEADERS = {'学号', 'student_no', 'studentno', 'xuehao'}
TICKET_HEADERS = {'票号', 'ticket_no', 'ticketno', 'piaohao'}


class RosterImportError(Exception):
    """文件级致命错误（文件不存在 / 无法读取 / 表头缺列 / 空表）。"""


def file_roster_name(filename: str) -> str:
    """从上传名或路径取出文件名，作为这份名单的名称。"""
    name = (filename or '').replace('\\', '/').split('/')[-1].strip()
    if not name:
        raise RosterImportError('文件名为空')
    return name[-200:]


def _norm_header(value) -> str:
    return str(value).strip().lower().replace(' ', '').replace('-', '_')


def _cell_text(value) -> str:
    """Excel 单元格转文本：数值去掉 .0；只清理首尾空白，不改大小写不补零。"""
    if value is None:
        return ''
    if isinstance(value, float) and value.is_integer():
        return str(int(value))
    if isinstance(value, int):
        return str(value)
    return str(value).strip()


def plan_import(source, sheet=None, roster_id=None) -> dict:
    """预检名单文件（不写库）。source 可为文件路径或文件对象。

    返回报告 dict：
      valid_rows        文件内有效数据行（含库中已存在的行）
      to_add            将新增的条数
      skipped_existing  库中已存在且学号一致而跳过的条数
      errors            [(行号, 原因), ...] 行级错误；非空则调用方必须阻止导入
      pending           [(name, student_no, ticket_no), ...] 待新增行
      name_updates      [(ticket_id, name), ...] 已有票只补姓名，不动签到

    文件级问题抛 RosterImportError。
    """
    try:
        from openpyxl import load_workbook
    except ImportError:  # pragma: no cover - 生产镜像已包含 openpyxl
        raise RosterImportError('缺少 openpyxl，无法处理 Excel 文件')

    if isinstance(source, str):
        from pathlib import Path
        if not Path(source).is_file():
            raise RosterImportError(f'文件不存在：{source}')
    try:
        # 不用 read_only：部分 Excel 把维度写成只有 A 列，只读模式会把学号、票号截掉
        wb = load_workbook(source, data_only=True)
    except Exception as exc:
        raise RosterImportError(f'无法读取 Excel 文件：{exc}')

    try:
        ws = wb[sheet] if sheet else wb.active
        if ws is None:
            raise RosterImportError('找不到工作表')

        rows = ws.iter_rows(values_only=True)
        try:
            header = next(rows)
        except StopIteration:
            raise RosterImportError('工作表为空')

        name_col = student_col = ticket_col = None
        for idx, cell in enumerate(header):
            key = _norm_header(cell) if cell is not None else ''
            if key in NAME_HEADERS and name_col is None:
                name_col = idx
            elif key in STUDENT_HEADERS and student_col is None:
                student_col = idx
            elif key in TICKET_HEADERS and ticket_col is None:
                ticket_col = idx
        if None in (name_col, student_col, ticket_col):
            shown = [str(c).strip() for c in header
                     if c is not None and str(c).strip()]
            raise RosterImportError(
                '表头必须同时包含“姓名”“学号”“票号”三列'
                '（或 name / student_no / ticket_no）。其余列会忽略。'
                f'当前表头：{shown}')

        errors = []      # (行号, 原因)
        to_insert = []  # (行号, name, student_no, ticket_no)
        seen_ticket = {}
        for row_no, row in enumerate(rows, start=2):
            def cell(i):
                return row[i] if i is not None and i < len(row) else None
            raw_name = _cell_text(cell(name_col))
            raw_student = _cell_text(cell(student_col))
            raw_ticket = _cell_text(cell(ticket_col))
            if raw_name == '' and raw_student == '' and raw_ticket == '':
                continue  # 这三列都空则跳过，旁边的其他列不算数据
            try:
                person = clean_field('name', raw_name)
                student_no = clean_field('student_no', raw_student)
                ticket_no = clean_field('ticket_no', raw_ticket)
            except ValidationError as exc:
                errors.append((row_no, '; '.join(exc.messages)))
                continue
            if ticket_no in seen_ticket:
                errors.append((row_no, f'票号 {ticket_no} 与第 {seen_ticket[ticket_no]} 行重复'))
                continue
            seen_ticket[ticket_no] = row_no
            to_insert.append((row_no, person, student_no, ticket_no))

        # 只和这一份名单里已有的票比对（保留既有签到记录，绝不覆盖）
        db_tickets = {}
        if to_insert and roster_id is not None:
            numbers = [t for _, _, _, t in to_insert]
            db_tickets = {
                t.ticket_no: t for t in Ticket.objects.filter(
                    roster_id=roster_id, ticket_no__in=numbers)
            }
        pending = []
        name_updates = []
        skipped_existing = 0
        for row_no, person, student_no, ticket_no in to_insert:
            old = db_tickets.get(ticket_no)
            if old is None:
                pending.append((person, student_no, ticket_no))
            elif old.student_no != student_no:
                errors.append((row_no,
                               f'票号 {ticket_no} 已存在于该名单且学号不同'
                               f'（名单中 {old.student_no} / 文件 {student_no}）'))
            else:
                skipped_existing += 1  # 学号一致：跳过，绝不改签到状态
                if old.name != person:
                    name_updates.append((old.id, person))

        return {
            'valid_rows': len(to_insert),
            'to_add': len(pending),
            'skipped_existing': skipped_existing,
            'errors': errors,
            'pending': pending,
            'name_updates': name_updates,
        }
    finally:
        wb.close()


def commit_import(plan: dict, roster) -> int:
    """按预检结果写入这一份名单（事务）。返回新增条数。"""
    with transaction.atomic():
        Ticket.objects.bulk_create([
            Ticket(roster=roster, name=n, student_no=s, ticket_no=t)
            for n, s, t in plan['pending']
        ])
        for ticket_id, person in plan.get('name_updates', []):
            Ticket.objects.filter(pk=ticket_id).update(name=person)
    return len(plan['pending'])


def build_export_workbook(roster=None):
    """生成含签到状态的最终名单工作簿，返回 (workbook, {'total', 'checked'})。

    输出列：姓名 学号 票号 是否签到 签到时间 检票员；时间为东八区，学号票号按文本写入。
    """
    from openpyxl import Workbook
    wb = Workbook()
    ws = wb.active
    ws.title = '签到名单'
    ws.append(['姓名', '学号', '票号', '是否签到', '签到时间', '检票员'])
    # 学号、票号列按文本格式，避免前导零丢失
    for col in ('B', 'C'):
        ws.column_dimensions[col].number_format = '@'

    total = checked = 0
    tickets = Ticket.objects.all()
    if roster is not None:
        tickets = tickets.filter(roster=roster)
    for t in tickets.iterator():
        total += 1
        checked += 1 if t.checked_in else 0
        ws.append([
            t.name,
            t.student_no,
            t.ticket_no,
            '是' if t.checked_in else '否',
            timezone.localtime(t.checked_in_at).strftime('%Y-%m-%d %H:%M:%S')
            if t.checked_in_at else '',
            t.checked_in_by or '',
        ])
    return wb, {'total': total, 'checked': checked}
