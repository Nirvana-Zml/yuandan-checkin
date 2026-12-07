/* 名单管理页：编辑 / 删除弹窗（服务端校验并回跳提示，本文件只负责交互）。
   - 编辑：弹窗预填该行学号/票号，POST 到 /roster/<id>/edit；
   - 删除：二次确认后 POST 到 /roster/<id>/delete；
   - 已核验行由服务端渲染为“已锁定”，本页不会出现其编辑/删除按钮。 */
(function () {
  'use strict';

  var overlay = document.getElementById('modal');
  var titleEl = document.getElementById('modal-title');
  var detailEl = document.getElementById('modal-detail');
  var formEl = document.getElementById('modal-form');
  var fieldsEl = document.getElementById('modal-fields');
  var nameEl = document.getElementById('edit-name');
  var studentEl = document.getElementById('edit-student');
  var ticketEl = document.getElementById('edit-ticket');
  var okEl = document.getElementById('modal-ok');
  var cancelEl = document.getElementById('modal-cancel');

  /* 同时改 hidden 和行内 display：样式表里的 display:flex 会压过
     没有 !important 的 hidden，只改属性时弹窗会一直盖在页面上。 */
  function open() {
    overlay.hidden = false;
    overlay.style.display = 'flex';
  }
  function close() {
    overlay.hidden = true;
    overlay.style.display = 'none';
  }

  function buttons() {
    var nodes = [];
    var all = document.querySelectorAll('[data-act]');
    for (var i = 0; i < all.length; i++) { nodes.push(all[i]); }
    return nodes;
  }

  buttons().forEach(function (btn) {
    btn.addEventListener('click', function () {
      var act = btn.getAttribute('data-act');
      var id = btn.getAttribute('data-id');
      var person = btn.getAttribute('data-person');
      var student = btn.getAttribute('data-student');
      var ticket = btn.getAttribute('data-ticket');

      if (act === 'edit') {
        titleEl.textContent = '编辑名单记录';
        detailEl.textContent = '修改后保存即生效；已核验记录不可修改。';
        fieldsEl.hidden = false;
        nameEl.value = person || '';
        studentEl.value = student;
        ticketEl.value = ticket;
        formEl.action = '/roster/' + id + '/edit';
        okEl.textContent = '保存修改';
        okEl.className = 'btn btn-primary';
        open();
      } else if (act === 'clear') {
        titleEl.textContent = '清空这份名单的签到？';
        detailEl.textContent = '「' + (btn.getAttribute('data-name') || '') +
          '」里的票都保留，签到状态全部改回未核验，之后可以重新扫码。';
        fieldsEl.hidden = true;
        formEl.action = '/roster/clear';
        okEl.textContent = '确认清空';
        okEl.className = 'btn btn-danger';
        open();
      } else if (act === 'drop') {
        titleEl.textContent = '删除整份名单？';
        detailEl.textContent = '将删除「' + (btn.getAttribute('data-name') || '') +
          '」及其全部票，包括已核验记录。此操作不能恢复。';
        fieldsEl.hidden = true;
        formEl.action = '/roster/drop';
        okEl.textContent = '确认删除';
        okEl.className = 'btn btn-danger';
        open();
      } else if (act === 'delete') {
        titleEl.textContent = '删除这条记录？';
        detailEl.textContent = (person ? person + ' / ' : '') +
          '学号 ' + student + ' / 票号 ' + ticket +
          '。删除后该票将无法核验，确定继续？';
        fieldsEl.hidden = true;
        formEl.action = '/roster/' + id + '/delete';
        okEl.textContent = '确认删除';
        okEl.className = 'btn btn-danger';
        open();
      }
    });
  });

  var importFile = document.getElementById('import-file');
  var importName = document.getElementById('import-name');
  if (importFile && importName) {
    importFile.addEventListener('change', function () {
      var chosen = importFile.files && importFile.files[0];
      importName.textContent = chosen ? chosen.name : '未选择文件';
    });
  }

  cancelEl.addEventListener('click', close);
  overlay.addEventListener('click', function (event) {
    if (event.target === overlay) { close(); }
  });
  document.addEventListener('keydown', function (event) {
    if (event.key === 'Escape' && !overlay.hidden) { close(); }
  });
})();
