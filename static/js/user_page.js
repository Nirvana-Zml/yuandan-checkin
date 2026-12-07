/* 用户端：填写姓名、学号、票号 -> 本机生成二维码。
   二维码原文是一行标准 CSV：姓名,学号,票号。
   全部在浏览器完成，不向服务器提交任何字段。 */
(function () {
  'use strict';

  var form = document.getElementById('qr-form');
  var nameInput = document.getElementById('full-name');
  var studentInput = document.getElementById('student-no');
  var ticketInput = document.getElementById('ticket-no');
  var errBox = document.getElementById('form-error');
  var result = document.getElementById('result');
  var qrBox = document.getElementById('qrcode');

  function checkField(input, label) {
    var value = input.value.trim();
    if (!value) { return label + '不能为空'; }
    var max = parseInt(input.getAttribute('maxlength') || '0', 10);
    if (max && value.length > max) { return label + '长度超过' + max + '个字符'; }
    var pattern = input.getAttribute('pattern');
    if (pattern && !(new RegExp('^(?:' + pattern + ')$')).test(value)) {
      return label + '格式不正确：' + (input.getAttribute('title') || '');
    }
    return null;
  }

  function csvField(value) {
    if (/[",\r\n]/.test(value)) {
      return '"' + value.replace(/"/g, '""') + '"';
    }
    return value;
  }

  form.addEventListener('submit', function (event) {
    event.preventDefault();
    var errs = [
      checkField(nameInput, '姓名'),
      checkField(studentInput, '学号'),
      checkField(ticketInput, '票号'),
    ].filter(Boolean);

    if (errs.length) {
      errBox.textContent = errs[0];
      errBox.hidden = false;
      result.hidden = true;
      return;
    }
    errBox.hidden = true;

    var fullName = nameInput.value.trim();
    var studentNo = studentInput.value.trim();
    var ticketNo = ticketInput.value.trim();
    var payload = [fullName, studentNo, ticketNo].map(csvField).join(',');

    qrBox.innerHTML = '';
    try {
      new QRCode(qrBox, {
        text: payload,
        width: 280,
        height: 280,
        correctLevel: QRCode.CorrectLevel.M,
      });
    } catch (err) {
      errBox.textContent = '二维码生成失败，请检查姓名、学号、票号后重试';
      errBox.hidden = false;
      result.hidden = true;
      return;
    }

    document.getElementById('show-name').textContent = fullName;
    document.getElementById('show-student').textContent = studentNo;
    document.getElementById('show-ticket').textContent = ticketNo;
    result.hidden = false;
    result.scrollIntoView({ behavior: 'smooth', block: 'nearest' });
  });
})();
