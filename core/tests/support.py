"""测试里建票：未指定名单时归入同一份「测试名单」。"""
import csv
from io import StringIO

from core.models import Roster, Ticket


def qr_payload(student, ticket, name='测试'):
    """标准 CSV 一行：姓名,学号,票号。"""
    buf = StringIO()
    csv.writer(buf, lineterminator='').writerow([name, student, ticket])
    return buf.getvalue()


def make_ticket(**kwargs):
    if 'roster' not in kwargs and 'roster_id' not in kwargs:
        kwargs['roster'], _ = Roster.objects.get_or_create(name='测试名单')
    return Ticket.objects.create(**kwargs)
