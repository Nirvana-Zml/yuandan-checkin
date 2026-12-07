"""学号/票号字段与二维码原文校验 —— 前后端共用规则（settings.FIELD_RULES）。

规则要点：
- 始终按字符串处理，保留前导零；
- 只清理首尾空白，不改大小写、不补零；
- 二维码原文是一行标准 CSV：姓名,学号,票号。姓名不参与名单比对。
"""
import csv
import re
from io import StringIO

from django.conf import settings
from django.core.exceptions import ValidationError


class PayloadError(Exception):
    """二维码原文无法解析为「姓名,学号,票号」这一行 CSV。"""


def clean_field(field: str, value) -> str:
    """按 FIELD_RULES 清洗并校验单个字段，返回清洗后的字符串。"""
    rule = settings.FIELD_RULES[field]
    if value is None:
        raise ValidationError(f'{rule["label"]}不能为空')
    text = str(value).strip()
    if not text:
        raise ValidationError(f'{rule["label"]}不能为空')
    if len(text) > rule['max_length']:
        raise ValidationError(
            f'{rule["label"]}长度超过{rule["max_length"]}个字符：{text!r}')
    if re.fullmatch(rule['pattern'], text) is None:
        raise ValidationError(f'{rule["label"]}含不允许的字符：{text!r}')
    return text


def validate_request_id(request_id) -> str:
    """核验请求ID：8-64位字母数字连字符（UUID 等）。"""
    if not isinstance(request_id, str):
        raise PayloadError('request_id 必须是字符串')
    rid = request_id.strip()
    if re.fullmatch(r'[0-9A-Za-z-]{8,64}', rid) is None:
        raise PayloadError('request_id 格式无效')
    return rid


def parse_qr_payload(raw) -> tuple:
    """解析二维码原文，返回 (student_no, ticket_no)。

    原文须为一行标准 CSV，恰好三列：姓名,学号,票号。
    姓名允许为空（检票端手动核验只填学号和票号），不与名单比对。
    任何不符合约定的情况抛 PayloadError —— 检票端按“无该学生信息”处理。
    """
    if not isinstance(raw, str):
        raise PayloadError('二维码内容不是文本')
    text = raw.lstrip('\ufeff').strip()
    if not text:
        raise PayloadError('二维码内容为空')
    if len(text.encode('utf-8')) > settings.QR_PAYLOAD_MAX_LENGTH:
        raise PayloadError('二维码内容过长')
    if '\n' in text or '\r' in text:
        raise PayloadError('二维码内容含换行')
    try:
        rows = list(csv.reader(StringIO(text)))
    except csv.Error as exc:
        raise PayloadError('二维码内容不是有效CSV') from exc
    if len(rows) != 1 or len(rows[0]) != 3:
        raise PayloadError('二维码字段不完整')
    name, student_raw, ticket_raw = rows[0]
    name = name.strip()
    if name:
        try:
            clean_field('name', name)
        except ValidationError as exc:
            raise PayloadError(f'字段校验未通过：{exc.messages[0]}')
    try:
        student_no = clean_field('student_no', student_raw)
        ticket_no = clean_field('ticket_no', ticket_raw)
    except ValidationError as exc:
        raise PayloadError(f'字段校验未通过：{exc.messages[0]}')
    return student_no, ticket_no
