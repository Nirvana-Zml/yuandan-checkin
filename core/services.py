"""核验事务逻辑（方案第四部分：双入口防重复与保存规则）。

每次核验在一个事务内完成：
1. 先按 request_id 查幂等记录 —— 已处理过的请求返回原结果；
2. select_for_update 锁定票记录（PostgreSQL 行锁）；
3. 学号不一致 / 票不存在 -> 无该学生信息；
4. 已签到 -> 返回首次记录（同一请求的并发重试识别为“该请求已处理”）；
5. 未签到 -> 写入签到状态、服务器时间、检票员、请求ID，提交后才返回成功。

两入口同时扫同一张票：只有一个事务能成功；另一个等待行锁后读到已签到状态。
"""
import logging

from django.db import IntegrityError, transaction
from django.core.exceptions import MultipleObjectsReturned
from django.utils import timezone

from core.models import Ticket

logger = logging.getLogger('core.checkin')

RESULT_SUCCESS = 'success'
RESULT_NOT_FOUND = 'not_found'
RESULT_ALREADY_CHECKED_IN = 'already_checked_in'
RESULT_ALREADY_PROCESSED = 'already_processed'
RESULT_REQUEST_MISMATCH = 'request_mismatch'


def _info(ticket: Ticket) -> dict:
    return {
        'name': ticket.name,
        'student_no': ticket.student_no,
        'ticket_no': ticket.ticket_no,
        'checked_in_at': ticket.checked_in_at,
        'checked_in_by': ticket.checked_in_by,
    }


def process_checkin(username: str, student_no: str, ticket_no: str, request_id: str,
                    roster_id=None):
    """执行一次核验。返回 (result, info)。调用方负责鉴权与入参校验。

    roster_id 给定时只在这一份名单里查找。未给定时按票号查找
    （仅一份名单时不会歧义）。
    """
    with transaction.atomic():
        # 1) 幂等：该 request_id 曾成功核验过
        prev = Ticket.objects.filter(request_id=request_id).first()
        if prev is not None:
            if (prev.ticket_no == ticket_no
                    and prev.student_no == student_no
                    and prev.checked_in_by == username):
                return RESULT_ALREADY_PROCESSED, _info(prev)
            # 同一请求ID换票/换人 —— 拒绝并提示核对，绝不出票
            logger.warning('request_id 复用不一致: id=%s 原票=%s 本次=%s/%s 操作员=%s',
                           request_id, prev.ticket_no, student_no, ticket_no, username)
            return RESULT_REQUEST_MISMATCH, _info(prev)

        # 2) 锁定该票记录；另一入口并发时在此等待
        locked = Ticket.objects.select_for_update()
        if roster_id is not None:
            locked = locked.filter(roster_id=roster_id)
        try:
            ticket = locked.get(ticket_no=ticket_no)
        except (Ticket.DoesNotExist, MultipleObjectsReturned):
            return RESULT_NOT_FOUND, {}

        if ticket.student_no != student_no:
            return RESULT_NOT_FOUND, {}

        if ticket.checked_in:
            # 行锁等待期间同请求的另一连接已提交：识别为该请求已处理
            if ticket.request_id == request_id and ticket.checked_in_by == username:
                return RESULT_ALREADY_PROCESSED, _info(ticket)
            return RESULT_ALREADY_CHECKED_IN, _info(ticket)

        # 3) 首次核验成功：写入签到状态、时间、检票员、请求ID
        ticket.checked_in = True
        ticket.checked_in_at = timezone.now()
        ticket.checked_in_by = username
        ticket.request_id = request_id
        ticket.save(update_fields=[
            'checked_in', 'checked_in_at', 'checked_in_by', 'request_id', 'updated_at',
        ])
        logger.info('签到成功: ticket=%s student=%s operator=%s request_id=%s',
                    ticket_no, student_no, username, request_id)
        return RESULT_SUCCESS, _info(ticket)


def process_checkin_safe(username, student_no, ticket_no, request_id, roster_id=None):
    """带唯一约束冲突兜底的核验入口。

    同一 request_id 的两个请求在不同票上并发提交时，第二个会触发
    request_id 唯一约束（IntegrityError）。此处回滚后按已处理返回。
    """
    try:
        return process_checkin(username, student_no, ticket_no, request_id,
                               roster_id=roster_id)
    except IntegrityError:
        with transaction.atomic():
            prev = Ticket.objects.filter(request_id=request_id).first()
        if prev is not None:
            if (prev.ticket_no == ticket_no and prev.student_no == student_no
                    and prev.checked_in_by == username):
                return RESULT_ALREADY_PROCESSED, _info(prev)
            return RESULT_REQUEST_MISMATCH, _info(prev)
        raise
