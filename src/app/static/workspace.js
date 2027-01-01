import { request, oldKey, forgetOldKey, loggedIn } from './api.js';
import { feedLinks } from './calendar.js';
import { btn, dialog, el, icon, show } from './ui.js';
import { esc } from './model.js';

export function workspace(board, run, render, offerMove = false) {
  if (!loggedIn()) return show('Đồng bộ lịch', '<p>Liên kết lịch chỉ dành cho tài khoản đã đăng nhập. Trong phiên mẫu, bạn có thể tải từng sự kiện.</p>');
  const links = board.calendar && feedLinks(board.calendar);
  const settings = links
    ? `<p>Ai có liên kết đều có thể đọc tên và ngày của các việc trong lịch. Đổi liên kết sẽ vô hiệu hóa địa chỉ cũ.</p>
      <input class="input" readonly aria-label="Liên kết lịch" value="${esc(links.http)}">
      <div class="syncActions"><a href="${esc(links.webcal)}">Mở ứng dụng lịch</a>
      ${btn('copyLink', 'Sao chép liên kết', 'box')}${btn('rotate', 'Đổi liên kết', 'box')}${btn('stop', 'Ngừng chia sẻ', 'box')}</div>`
    : `<p class="hint">Lịch trường được lưu trong tài khoản. Lịch tự nhập chỉ ở trong thẻ này.</p>
      ${btn('saveCalendar', 'Tạo liên kết', 'primary')}`;
  show(offerMove ? 'Tìm thấy lịch cũ trên trình duyệt này' : 'Đồng bộ lịch', `${settings}
    <details class="notice"><summary>Đặt tên liên kết${icon('down')}</summary>
      <form class="stack" id="calendarName">
        <label class="field">Tên liên kết<input name="name" required minlength="12" maxlength="40"
          pattern="[a-z0-9\\-]{12,40}" autocapitalize="none" spellcheck="false" placeholder="lich-hoc-cua-toi"></label>
        <small>Dùng 12–40 ký tự gồm chữ thường không dấu, chữ số hoặc dấu gạch nối. Hệ thống thêm ba chữ cái ngẫu nhiên.</small>
        <p class="hint">Ai đoán được liên kết đều có thể đọc tên công việc và ngày. Hãy chọn tên khó đoán, tránh dùng họ tên hoặc mã sinh viên.</p>
        ${links ? '<small>Đổi tên sẽ vô hiệu hóa liên kết cũ. Bạn cần đăng ký lại trong ứng dụng lịch. Lưu cùng tên giữ nguyên liên kết.</small>' : ''}
        <button class="primary">Lưu liên kết</button>
      </form>
    </details>
    ${!links && !board.events.length ? `<form class="stack" id="move">
      <label class="field">Khóa lịch cũ<input type="password" name="key" required minlength="16"
        maxlength="64" autocomplete="off" value="${esc(oldKey() || '')}"></label>
      <small>Chuyển lịch và liên kết sang tài khoản này sẽ xóa bản lưu cũ. Khóa cũ sẽ hết hiệu lực.</small>
      <button class="box">Chuyển lịch vào tài khoản</button></form>` : ''}
    <p role="status"></p>`);
  const on = (action, fn) => {
    const button = el('dialog [data-act=' + action + ']');
    if (button) button.onclick = event => {
      event.stopPropagation();
      fn();
    };
  };
  on('copyLink', () => run(() => navigator.clipboard.writeText(links.http), () => {
    el('dialog [role=status]').textContent = 'Đã sao chép';
  }));
  function update(path, method, body) {
    el('dialog [role=status]').textContent = '';
    run(async () => {
      const link = await request(path, method, body).catch(error => {
        if (method === 'PUT' && error.code === 'conflict') error.code = 'calendar_taken';
        throw error;
      });
      board.calendar = link?.path || null;
    }, () => {
      render();
      workspace(board, run, render);
      if (method === 'PUT') el('dialog [role=status]').textContent = 'Đã lưu liên kết';
    });
  }
  el('#calendarName').onsubmit = event => {
    event.preventDefault();
    update('calendar', 'PUT', {name: event.target.elements.name.value});
  };
  on('saveCalendar', () => update('calendar', 'POST'));
  on('rotate', () => {
    if (confirm('Vô hiệu hóa liên kết cũ và tạo liên kết mới?')) update('calendar/rotate', 'POST');
  });
  on('stop', () => {
    if (confirm('Vô hiệu hóa liên kết? Lịch trong tài khoản vẫn được giữ lại.')) update('calendar', 'DELETE');
  });
  const move = el('#move');
  if (offerMove) move.elements.key.focus();
  if (move) move.onsubmit = event => {
    event.preventDefault();
    const key = move.elements.key.value.trim();
    run(async () => {
      const next = await request('workspace/import', 'POST', {key});
      if (key === oldKey()) forgetOldKey();
      return next;
    }, () => {
      dialog.close();
      render();
    }, true);
  };
}
