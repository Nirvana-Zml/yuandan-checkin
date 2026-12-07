"""视图：用户页、检票页、登录/退出、核验接口、名单管理、实时核验列表、健康检查。"""
import json
import logging
from functools import wraps
from urllib.parse import quote as url_quote

from django.conf import settings
from django.contrib.auth import authenticate, login, logout
from django.core.exceptions import ValidationError
from django.core.paginator import Paginator
from django.db.models import Count, Q
from django.http import HttpResponse, JsonResponse
from django.shortcuts import redirect, render
from django.utils import timezone
from django.views.decorators.csrf import ensure_csrf_cookie
from django.views.decorators.http import require_GET, require_POST

from core import roster, services
from core.models import Roster, Ticket
from core.validators import (PayloadError, clean_field, parse_qr_payload,
                             validate_request_id)

logger = logging.getLogger('core.views')


def _fmt(dt):
    if not dt:
        return None
    return timezone.localtime(dt).strftime('%Y-%m-%d %H:%M:%S')


def _result_json(result, info, message, status=200):
    data = {
        'result': result,
        'message': message,
        'name': info.get('name', ''),
        'student_no': info.get('student_no', ''),
        'ticket_no': info.get('ticket_no', ''),
        'checked_in_at': _fmt(info.get('checked_in_at')),
        'checked_in_by': info.get('checked_in_by', ''),
    }
    return JsonResponse(data, status=status)


# ---------------------------------------------------------------------------
# 页面
# ---------------------------------------------------------------------------
def index(request):
    """用户端：填写学号票号，在本机浏览器生成二维码（不提交服务器）。"""
    return render(request, 'index.html', {'rules': settings.FIELD_RULES})


@ensure_csrf_cookie
def checkin_page(request):
    """检票端：登录后显示扫码输入框，并选定当前要核验的名单文件。"""
    if not request.user.is_authenticated:
        return redirect('/login/?next=/checkin/')
    return render(request, 'checkin.html', {
        'operator': request.user.username,
        'rules': settings.FIELD_RULES,
        **_roster_page_context(request),
    })


def login_view(request):
    if request.user.is_authenticated:
        return redirect('/checkin/')
    error = ''
    if request.method == 'POST':
        username = (request.POST.get('username') or '').strip()
        password = request.POST.get('password') or ''
        user = authenticate(request, username=username, password=password)
        if user is not None and user.is_active:
            login(request, user)
            nxt = request.POST.get('next') or ''
            # 只允许站内跳转，防开放重定向
            if nxt.startswith('/') and not nxt.startswith('//'):
                return redirect(nxt)
            return redirect('/checkin/')
        error = '用户名或密码不正确'
        logger.warning('登录失败: username=%r ip=%s', username,
                       request.META.get('REMOTE_ADDR', ''))
    return render(request, 'login.html', {'error': error,
                                          'next': request.GET.get('next', '')})


@require_POST
def logout_view(request):
    logout(request)
    return redirect('/login/')


def healthz(request):
    return JsonResponse({'status': 'ok'})


# ---------------------------------------------------------------------------
# 核验接口 POST /api/checkin
# ---------------------------------------------------------------------------
@require_POST
def api_checkin(request):
    if not request.user.is_authenticated:
        return JsonResponse({'result': 'not_logged_in',
                             'message': '登录已过期，请重新登录'}, status=403)

    # 检票员身份取自登录会话，绝不接受客户端提交的操作人（方案第三部分）
    username = request.user.username

    try:
        body = json.loads(request.body.decode('utf-8'))
    except (json.JSONDecodeError, UnicodeDecodeError):
        return JsonResponse({'result': 'bad_request', 'message': '请求格式错误'},
                            status=400)
    if not isinstance(body, dict):
        return JsonResponse({'result': 'bad_request', 'message': '请求格式错误'},
                            status=400)

    try:
        request_id = validate_request_id(body.get('request_id'))
    except PayloadError:
        return JsonResponse({'result': 'bad_request', 'message': 'request_id 无效'},
                            status=400)

    # 二维码原文解析失败与“无该学生信息”在检票端显示完全一致（方案验收表）
    try:
        student_no, ticket_no = parse_qr_payload(body.get('payload'))
    except PayloadError as exc:
        logger.info('二维码解析失败: operator=%s request_id=%s reason=%s',
                    username, request_id, exc)
        return _result_json('invalid_payload', {}, '无该学生信息')

    active = current_roster(request)
    if active is None:
        return _result_json('no_roster', {}, '请先选择名单')

    try:
        result, info = services.process_checkin_safe(
            username, student_no, ticket_no, request_id, roster_id=active.id)
    except Exception:
        logger.exception('核验处理异常: operator=%s ticket=%s request_id=%s',
                         username, ticket_no, request_id)
        return JsonResponse({'result': 'server_error',
                             'message': '网络异常，请重试'}, status=500)

    messages = {
        services.RESULT_SUCCESS: '签到成功',
        services.RESULT_NOT_FOUND: '无该学生信息',
        services.RESULT_ALREADY_CHECKED_IN: '已签到，请勿重复入场',
        services.RESULT_ALREADY_PROCESSED: '该请求已处理',
        services.RESULT_REQUEST_MISMATCH: '请求ID与已处理记录不一致，请勿放行并联系负责人',
    }
    status = 200
    if result == services.RESULT_REQUEST_MISMATCH:
        status = 409
    return _result_json(result, info, messages.get(result, '处理失败'), status)


# ---------------------------------------------------------------------------
# 名单管理（检票端页面，全部需登录）
# ---------------------------------------------------------------------------
ROSTER_PAGE_SIZE = 50   # 名单页每页条数
LATEST_COUNT = 50        # 实时核验列表返回的最近条数
MAX_IMPORT_ERRORS_SHOWN = 30
XLSX_MIME = 'application/vnd.openxmlformats-officedocument.spreadsheetml.sheet'
ACTIVE_ROSTER_SESSION = 'active_roster_id'


def roster_choices():
    return (Roster.objects.annotate(ticket_count=Count('tickets'))
            .order_by('-created_at', 'name'))


def current_roster(request):
    """当前检票/管理使用的名单。

    会话里已选且仍存在则用它。只有一份名单时自动选上，
    有多份且还没选则返回 None，强制先选择文件。
    """
    rid = request.session.get(ACTIVE_ROSTER_SESSION)
    if rid:
        found = Roster.objects.filter(pk=rid).first()
        if found is not None:
            return found
        request.session.pop(ACTIVE_ROSTER_SESSION, None)
    only = list(Roster.objects.order_by('id')[:2])
    if len(only) == 1:
        request.session[ACTIVE_ROSTER_SESSION] = only[0].id
        return only[0]
    return None


def _safe_next(raw, default):
    nxt = raw or ''
    if nxt.startswith('/') and not nxt.startswith('//'):
        return nxt
    return default


def _roster_page_context(request):
    active = current_roster(request)
    return {
        'rosters': roster_choices(),
        'active': active,
    }


def _staff_only(view):
    @wraps(view)
    def wrapped(request, *args, **kwargs):
        if not request.user.is_authenticated:
            return redirect('/login/?next=' + url_quote(request.path))
        return view(request, *args, **kwargs)
    return wrapped


def _flash(request, kind: str, text: str):
    """一次性操作提示，写进会话，名单页下一次渲染时显示并清除。"""
    request.session['roster_flash'] = {'kind': kind, 'text': text}


def _stats(roster=None):
    qs = Ticket.objects.all()
    if roster is not None:
        qs = qs.filter(roster=roster)
    return qs.aggregate(
        total=Count('id'),
        checked=Count('id', filter=Q(checked_in=True)))


@_staff_only
def roster_page(request):
    """名单管理页：按当前文件名单列表 + 搜索/筛选/分页 + 增删改入口 + 导入/导出。"""
    active = current_roster(request)
    tickets = Ticket.objects.filter(roster=active) if active else Ticket.objects.none()

    q = (request.GET.get('q') or '').strip()
    status = request.GET.get('status') or 'all'
    if q:
        tickets = tickets.filter(Q(name__icontains=q) |
                                 Q(student_no__icontains=q) |
                                 Q(ticket_no__icontains=q))
    if status == 'checked':
        tickets = tickets.filter(checked_in=True)
    elif status == 'unchecked':
        tickets = tickets.filter(checked_in=False)

    paginator = Paginator(tickets, ROSTER_PAGE_SIZE)
    page_obj = paginator.get_page(request.GET.get('page') or 1)

    # 分页链接保留当前搜索/筛选条件
    from urllib.parse import urlencode
    params = {}
    if q:
        params['q'] = q
    if status in ('checked', 'unchecked'):
        params['status'] = status
    query_prefix = '?' + (urlencode(params) + '&page=' if params else 'page=')

    stats = _stats(active) if active else {'total': 0, 'checked': 0}
    ctx = _roster_page_context(request)
    # 上面已经解析过当前名单；上下文再取一次会重复写会话，直接用 active
    ctx['active'] = active
    return render(request, 'roster.html', {
        'operator': request.user.username,
        'page_obj': page_obj,
        'q': q,
        'status': status,
        'query_prefix': query_prefix,
        'stats_total': stats['total'],
        'stats_checked': stats['checked'],
        'stats_unchecked': stats['total'] - stats['checked'],
        'flash': request.session.pop('roster_flash', None),
        **ctx,
    })


@_staff_only
@require_POST
def roster_import(request):
    """网页端导入名单：与命令行共用 core.roster 规则，错误阻止整次导入。"""
    upload = request.FILES.get('file')
    if upload is None:
        _flash(request, 'error', '导入失败：请选择 Excel 名单文件。')
        return redirect('roster')
    try:
        name = roster.file_roster_name(upload.name)
    except roster.RosterImportError as exc:
        _flash(request, 'error', f'导入失败：{exc}')
        return redirect('roster')
    existing = Roster.objects.filter(name=name).first()
    try:
        report = roster.plan_import(
            upload, roster_id=existing.id if existing else None)
    except roster.RosterImportError as exc:
        _flash(request, 'error', f'导入失败：{exc}')
        return redirect('roster')

    if report['errors']:
        lines = [f'名单存在 {len(report["errors"])} 处错误，'
                 f'本次导入已阻止（未写入任何数据）：']
        for row_no, reason in report['errors'][:MAX_IMPORT_ERRORS_SHOWN]:
            lines.append(f'第 {row_no} 行：{reason}')
        if len(report['errors']) > MAX_IMPORT_ERRORS_SHOWN:
            lines.append(f'……其余 {len(report["errors"]) - MAX_IMPORT_ERRORS_SHOWN} '
                         f'处错误未展开，请修正文件后重新导入。')
        _flash(request, 'error', '\n'.join(lines))
        logger.warning('网页端导入被阻止: operator=%s 错误=%s',
                       request.user.username, len(report['errors']))
        return redirect('roster')

    if existing is None:
        existing = Roster.objects.create(name=name)
    added = roster.commit_import(report, existing)
    request.session[ACTIVE_ROSTER_SESSION] = existing.id
    _flash(request, 'ok',
           f'导入完成（{name}）：有效数据行 {report["valid_rows"]}，新增 {added} 条，'
           f'该名单中已存在跳过 {report["skipped_existing"]} 条。')
    logger.info('网页端导入名单: operator=%s file=%s 有效=%s 新增=%s 跳过=%s',
                request.user.username, name, report['valid_rows'], added,
                report['skipped_existing'])
    return redirect('roster')


@_staff_only
@require_POST
def roster_add(request):
    """单条添加（如补票、临时嘉宾）。"""
    try:
        person = clean_field('name', request.POST.get('name'))
        student_no = clean_field('student_no', request.POST.get('student_no'))
        ticket_no = clean_field('ticket_no', request.POST.get('ticket_no'))
    except ValidationError as exc:
        _flash(request, 'error', '添加失败：' + exc.messages[0])
        return redirect('roster')
    active = current_roster(request)
    if active is None:
        active, _ = Roster.objects.get_or_create(name='手工添加')
        request.session[ACTIVE_ROSTER_SESSION] = active.id
    if Ticket.objects.filter(roster=active, ticket_no=ticket_no).exists():
        _flash(request, 'error',
               f'添加失败：票号 {ticket_no} 已存在于名单「{active.name}」。')
        return redirect('roster')
    Ticket.objects.create(roster=active, name=person, student_no=student_no,
                          ticket_no=ticket_no)
    _flash(request, 'ok',
           f'已添加到「{active.name}」：{person}，学号 {student_no}，票号 {ticket_no}。')
    logger.info('网页端添加名单: operator=%s %s/%s',
                request.user.username, student_no, ticket_no)
    return redirect('roster')


def _get_ticket_or_flash(request, ticket_id):
    ticket = Ticket.objects.filter(id=ticket_id).first()
    if ticket is None:
        _flash(request, 'error', '记录不存在，可能刚被其他检票员删除。')
    return ticket


@_staff_only
@require_POST
def roster_edit(request, ticket_id):
    """修改未核验记录；已核验记录锁定，保住签到记录这条红线。"""
    ticket = _get_ticket_or_flash(request, ticket_id)
    if ticket is None:
        return redirect('roster')
    if ticket.checked_in:
        _flash(request, 'error',
               f'票号 {ticket.ticket_no} 已核验，为保留签到记录不可修改或删除。')
        return redirect('roster')
    try:
        person = clean_field('name', request.POST.get('name'))
        student_no = clean_field('student_no', request.POST.get('student_no'))
        ticket_no = clean_field('ticket_no', request.POST.get('ticket_no'))
    except ValidationError as exc:
        _flash(request, 'error', '修改失败：' + exc.messages[0])
        return redirect('roster')
    if Ticket.objects.filter(
            roster=ticket.roster, ticket_no=ticket_no).exclude(id=ticket.id).exists():
        _flash(request, 'error',
               f'修改失败：票号 {ticket_no} 已存在于名单「{ticket.roster.name}」。')
        return redirect('roster')

    old = f'{ticket.name}/{ticket.student_no}/{ticket.ticket_no}'
    ticket.name = person
    ticket.student_no = student_no
    ticket.ticket_no = ticket_no
    ticket.save(update_fields=['name', 'student_no', 'ticket_no', 'updated_at'])
    _flash(request, 'ok', f'已修改：{old} → {person}/{student_no}/{ticket_no}。')
    logger.info('网页端修改名单: operator=%s %s -> %s/%s',
                request.user.username, old, student_no, ticket_no)
    return redirect('roster')


@_staff_only
@require_POST
def roster_delete(request, ticket_id):
    """删除未核验记录；已核验记录不可删除。"""
    ticket = _get_ticket_or_flash(request, ticket_id)
    if ticket is None:
        return redirect('roster')
    if ticket.checked_in:
        _flash(request, 'error',
               f'票号 {ticket.ticket_no} 已核验，为保留签到记录不可删除。')
        return redirect('roster')
    ticket.delete()
    _flash(request, 'ok', f'已删除：学号 {ticket.student_no}，票号 {ticket.ticket_no}。')
    logger.info('网页端删除名单: operator=%s %s/%s',
                request.user.username, ticket.student_no, ticket.ticket_no)
    return redirect('roster')


@_staff_only
@require_POST
def roster_use(request):
    """选定当前要检票、要管理的那一份名单文件。"""
    raw = (request.POST.get('roster_id') or '').strip()
    if raw.isdigit():
        found = Roster.objects.filter(pk=int(raw)).first()
        if found is None:
            request.session.pop(ACTIVE_ROSTER_SESSION, None)
            _flash(request, 'error', '这份名单已不存在，请重新选择。')
        else:
            request.session[ACTIVE_ROSTER_SESSION] = found.id
    else:
        request.session.pop(ACTIVE_ROSTER_SESSION, None)
    return redirect(_safe_next(request.POST.get('next'), '/roster/'))


@_staff_only
@require_POST
def roster_clear(request):
    """清空当前名单的签到状态，票本身保留，可以重新核验。"""
    active = current_roster(request)
    if active is None:
        _flash(request, 'error', '请先选择一份名单。')
        return redirect('roster')
    count = Ticket.objects.filter(roster=active, checked_in=True).update(
        checked_in=False, checked_in_at=None, checked_in_by='', request_id=None)
    _flash(request, 'ok', f'已清空「{active.name}」的签到状态，共 {count} 条改回未核验。')
    logger.info('网页端清空签到: operator=%s roster=%s count=%s',
                request.user.username, active.name, count)
    return redirect('roster')


@_staff_only
@require_POST
def roster_drop(request):
    """删除整份名单及其全部票，包括已核验记录。"""
    active = current_roster(request)
    if active is None:
        _flash(request, 'error', '请先选择一份名单。')
        return redirect('roster')
    name = active.name
    total = active.tickets.count()
    active.delete()
    request.session.pop(ACTIVE_ROSTER_SESSION, None)
    _flash(request, 'ok', f'已删除名单「{name}」，共 {total} 条票记录。')
    logger.info('网页端删除整份名单: operator=%s roster=%s total=%s',
                request.user.username, name, total)
    return redirect('roster')


@_staff_only
@require_GET
def roster_export(request):
    """下载当前这份名单（含签到状态）。"""
    from io import BytesIO
    active = current_roster(request)
    if active is None:
        _flash(request, 'error', '请先选择一份名单再导出。')
        return redirect('roster')
    wb, stats = roster.build_export_workbook(active)
    bio = BytesIO()
    wb.save(bio)
    stamp = timezone.localtime().strftime('%Y%m%d_%H%M')
    response = HttpResponse(bio.getvalue(), content_type=XLSX_MIME)
    response['Content-Disposition'] = (
        f'attachment; filename="checkin_roster_{stamp}.xlsx"; '
        f"filename*=UTF-8''{url_quote(f'签到名单_{stamp}.xlsx')}")
    logger.info('网页端导出名单: operator=%s roster=%s total=%s checked=%s',
                request.user.username, active.name, stats['total'], stats['checked'])
    return response


# ---------------------------------------------------------------------------
# 实时已核验列表 GET /api/checked-log（检票页轮询）
# ---------------------------------------------------------------------------
@require_GET
def api_checked_log(request):
    """最新核验记录 + 统计。检票页每几秒拉一次，双入口核验均会体现。"""
    if not request.user.is_authenticated:
        return JsonResponse({'result': 'not_logged_in',
                             'message': '登录已过期，请重新登录'}, status=403)
    active = current_roster(request)
    stats = _stats(active) if active else {'total': 0, 'checked': 0}
    latest = Ticket.objects.none()
    if active is not None:
        latest = (Ticket.objects.filter(roster=active, checked_in=True)
                  .order_by('-checked_in_at', '-id')[:LATEST_COUNT])
    return JsonResponse({
        'result': 'ok',
        'roster': active.name if active else '',
        'total': stats['total'],
        'checked': stats['checked'],
        'latest': [{
            'name': t.name,
            'student_no': t.student_no,
            'ticket_no': t.ticket_no,
            'checked_in_at': _fmt(t.checked_in_at),
            'checked_in_by': t.checked_in_by,
        } for t in latest],
    })
