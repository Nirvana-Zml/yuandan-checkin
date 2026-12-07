/* 检票页实时已核验名单：轮询 /api/checked-log（与核验接口同一会话鉴权）。
   - 每 4 秒拉取最新核验记录与统计，双入口（两名检票员）核验都会出现；
   - 页面隐藏时暂停轮询，恢复可见立即刷新一次（省资源、不掉数据）；
   - 新出现的票高亮闪现；首次加载整列表不闪烁；
   - 登录过期（403）跳转登录页；网络异常静默待下个周期重试。 */
(function () {
  'use strict';

  var POLL_MS = 4000;

  var listEl = document.getElementById('live-list');
  var checkedEl = document.getElementById('live-checked');
  var totalEl = document.getElementById('live-total');
  var seen = {};
  var booted = false;   // 首次渲染不标“新”
  var timer = null;

  function rowEl(entry, fresh) {
    var li = document.createElement('li');
    if (fresh) { li.className = 'fresh'; }
    var top = document.createElement('div');
    top.className = 'live-row-top';
    var ticket = document.createElement('b');
    ticket.textContent = entry.ticket_no || '';
    var stu = document.createElement('span');
    stu.className = 'live-stu';
    stu.textContent = (entry.name ? entry.name + ' ' : '') + (entry.student_no || '');
    top.appendChild(ticket);
    top.appendChild(stu);
    var meta = document.createElement('div');
    meta.className = 'live-meta';
    meta.textContent = (entry.checked_in_at || '') + ' · ' +
      (entry.checked_in_by || '');
    li.appendChild(top);
    li.appendChild(meta);
    return li;
  }

  function render(data) {
    checkedEl.textContent = data.checked;
    totalEl.textContent = data.total;
    while (listEl.firstChild) { listEl.removeChild(listEl.firstChild); }

    var latest = data.latest || [];
    if (!latest.length) {
      var empty = document.createElement('li');
      empty.className = 'live-empty';
      empty.textContent = '暂无核验记录';
      listEl.appendChild(empty);
      booted = true;
      return;
    }
    var frag = document.createDocumentFragment();
    for (var i = 0; i < latest.length; i++) {
      var e = latest[i];
      var fresh = booted && !seen.hasOwnProperty(e.ticket_no);
      seen[e.ticket_no] = true;
      frag.appendChild(rowEl(e, fresh));
    }
    listEl.appendChild(frag);
    booted = true;
  }

  function tick() {
    fetch('/api/checked-log', {
      credentials: 'same-origin',
      headers: { 'Accept': 'application/json' },
    }).then(function (resp) {
      if (resp.status === 403) {
        window.location.href = '/login/?next=/checkin/';
        throw new Error('登录已过期');
      }
      if (!resp.ok) { throw new Error('HTTP ' + resp.status); }
      return resp.json();
    }).then(render).catch(function () {
      /* 网络异常：保持现状，下个周期重试 */
    });
  }

  function start() {
    if (timer === null) { timer = setInterval(tick, POLL_MS); }
  }

  function stop() {
    if (timer !== null) { clearInterval(timer); timer = null; }
  }

  document.addEventListener('visibilitychange', function () {
    if (document.hidden) { stop(); }
    else { tick(); start(); }
  });

  tick();
  start();
})();
