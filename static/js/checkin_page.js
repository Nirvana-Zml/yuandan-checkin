/* 检票端：扫码输入 -> 提交后端核验 -> 横幅展示结果，自动等待下一次扫码。
   2026-12-03 起按用户要求改为无弹窗流程：
   - 核验成功：绿色横幅「核验成功」，8 秒后自动隐藏；
   - 核验失败：红色横幅「核验失败 + 原因」，10 秒后自动隐藏；
   - 无论成功失败，横幅出现后立即恢复扫码状态，无需点任何按钮；
   - 每次扫描生成新的 request_id；请求在途时新扫码提示稍候重扫；
   - 网络异常按「核验失败：网络异常」提示，重新扫码即可 ——
     若上次实际已成功，重扫会返回「已签到」拦截，幂等保护防止二次签到；
   - 扫码框失去焦点时提示「请点击扫码框」。 */
(function () {
  'use strict';

  var CSRF = document.querySelector('meta[name="csrf-token"]').content;
  var form = document.getElementById('scan-form');
  var input = document.getElementById('scan-input');
  var manualForm = document.getElementById('manual-form');
  var manualStudent = document.getElementById('manual-student');
  var manualTicket = document.getElementById('manual-ticket');
  var blurHint = document.getElementById('blur-hint');
  var banner = document.getElementById('banner');
  var bannerMain = document.getElementById('banner-main');
  var bannerSub = document.getElementById('banner-sub');

  var busy = false;           // 上一张票的请求仍在处理中
  var hideBannerTimer = null;

  function focusInput() {
    setTimeout(function () { input.focus(); }, 0);
  }

  function showBanner(type, main, sub, autoHideMs) {
    clearTimeout(hideBannerTimer);
    banner.className = 'banner ' + type;
    bannerMain.textContent = main;
    bannerSub.textContent = sub || '';
    banner.hidden = false;
    if (autoHideMs) {
      hideBannerTimer = setTimeout(function () { banner.hidden = true; }, autoHideMs);
    }
  }

  function finishScan() {
    busy = false;
    input.value = '';
    manualStudent.value = '';
    manualTicket.value = '';
    focusInput();
  }

  function fieldError(el, label) {
    var value = el.value.trim();
    if (!value) { return label + '不能为空'; }
    var max = parseInt(el.getAttribute('maxlength') || '0', 10);
    if (max && value.length > max) { return label + '长度超过' + max + '个字符'; }
    var pattern = el.getAttribute('pattern');
    if (pattern && !(new RegExp('^(?:' + pattern + ')$')).test(value)) {
      return label + '格式不正确：' + (el.getAttribute('title') || '');
    }
    return null;
  }

  function csvField(value) {
    if (/[",\r\n]/.test(value)) {
      return '"' + value.replace(/"/g, '""') + '"';
    }
    return value;
  }

  function newRequestId() {
    if (window.crypto && window.crypto.randomUUID) {
      return window.crypto.randomUUID();
    }
    function s4() {
      return Math.floor((1 + Math.random()) * 0x10000)
        .toString(16).substring(1);
    }
    return s4() + s4() + '-' + s4() + '-4' + s4().substring(1) + '-8' +
      s4().substring(1) + '-' + s4() + s4() + s4();
  }

  form.addEventListener('submit', function (event) {
    event.preventDefault();
    var raw = input.value;
    input.value = '';
    if (!raw.trim()) { return; }
    if (busy) {
      showBanner('warn', '请稍候重扫',
                 '正在处理上一张票，请等结果横幅出来后再重新扫码。', 4000);
      focusInput();
      return;
    }
    busy = true;
    send(raw, newRequestId());
  });

  manualForm.addEventListener('submit', function (event) {
    event.preventDefault();
    var studentErr = fieldError(manualStudent, '学号');
    var ticketErr = fieldError(manualTicket, '票号');
    if (studentErr || ticketErr) {
      showBanner('err', '无法核验', studentErr || ticketErr, 6000);
      (studentErr ? manualStudent : manualTicket).focus();
      return;
    }
    if (busy) {
      showBanner('warn', '请稍候',
                 '正在处理上一张票，请等结果横幅出来后再核验。', 4000);
      return;
    }
    busy = true;
    send([
      '',
      manualStudent.value.trim(),
      manualTicket.value.trim(),
    ].map(csvField).join(','), newRequestId());
  });

  function send(payload, requestId) {
    var controller = new AbortController();
    var timer = setTimeout(function () { controller.abort(); }, 10000);
    fetch('/api/checkin', {
      method: 'POST',
      credentials: 'same-origin',
      headers: {
        'Content-Type': 'application/json',
        'Accept': 'application/json',
        'X-CSRFToken': CSRF,
      },
      body: JSON.stringify({ payload: payload, request_id: requestId }),
      signal: controller.signal,
    }).then(function (resp) {
      clearTimeout(timer);
      return resp.json().then(function (data) {
        handleResult(resp.status, data);
      }, function () {
        throw new Error('响应不是有效JSON');
      });
    }).catch(function () {
      clearTimeout(timer);
      networkFail();
    });
  }

  function networkFail() {
    showBanner('err', '核验失败：网络异常',
               '结果未确认，请对刚出示的票重新扫码核对；' +
               '若上次已成功，会提示「已签到」而不会二次签到。', 10000);
    finishScan();
  }

  function handleResult(status, data) {
    var result = data && data.result;

    if (status === 403 && result === 'not_logged_in') {
      window.location.href = '/login/?next=/checkin/';
      return;
    }

    switch (result) {
      case 'success':
        showBanner('ok', '核验成功',
                   '姓名 ' + (data.name || '') +
                   '　学号 ' + data.student_no + '　票号 ' + data.ticket_no +
                   '　' + (data.checked_in_by || '') + ' ' + (data.checked_in_at || ''),
                   8000);
        finishScan();
        return;

      case 'no_roster':
        showBanner('warn', '请先选择名单',
                   '在上方选择要核验的名单文件后再扫码。', 6000);
        finishScan();
        return;

      case 'not_found':
      case 'invalid_payload':
        // 两种情况提示完全一致（方案验收表）
        showBanner('err', '核验失败：无该学生信息',
                   '名单中没有这组学号和票号。', 10000);
        finishScan();
        return;

      case 'already_checked_in':
        showBanner('err', '核验失败：已签到，请勿重复入场',
                   '首次签到时间：' + (data.checked_in_at || '未知') +
                   '　检票员：' + (data.checked_in_by || '未知'), 10000);
        finishScan();
        return;

      case 'already_processed':
        showBanner('err', '核验失败：该请求已处理',
                   '原处理时间：' + (data.checked_in_at || '未知') +
                   '　检票员：' + (data.checked_in_by || '未知'), 10000);
        finishScan();
        return;

      case 'request_mismatch':
        showBanner('err', '核验失败：请求异常，请勿放行',
                   '该请求ID与已处理记录不一致，请联系负责人核对。', 10000);
        finishScan();
        return;

      default:
        showBanner('err', '核验失败：' + ((data && data.message) || '未知错误'),
                   '请重新扫码；若持续失败请联系负责人。', 10000);
        finishScan();
        return;
    }
  }

  // 扫码框失焦提示；恢复焦点后隐藏
  input.addEventListener('blur', function () {
    setTimeout(function () {
      var active = document.activeElement;
      blurHint.hidden = !!(active && manualForm.contains(active));
    }, 0);
  });
  input.addEventListener('focus', function () { blurHint.hidden = true; });
  blurHint.addEventListener('click', function () { input.focus(); });
  window.addEventListener('focus', focusInput);

  focusInput();
})();
