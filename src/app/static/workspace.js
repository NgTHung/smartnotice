import { request, oldKey, forgetOldKey, loggedIn } from './api.js';
import { feedLinks } from './calendar.js';
import { btn, dialog, el, show } from './ui.js';
import { esc } from './model.js';

export function workspace(board, run, render) {
  if (!loggedIn()) return show('Đồng bộ lịch', '<p>Liên kết lịch chỉ dành cho tài khoản đã đăng nhập. Trong phiên mẫu, bạn có thể tải từng sự kiện.</p>');
  const links = board.calendar && feedLinks(board.calendar);
  const settings = links
    ? `<p>Ai có liên kết đều có thể đọc tên và ngày của các việc trong lịch. Đổi liên kết sẽ vô hiệu hóa địa chỉ cũ.</p>
      <input class="input" readonly aria-label="Liên kết lịch" value="${esc(links.http)}">
      <div class="syncActions"><a href="${esc(links.webcal)}">Mở ứng dụng lịch</a>
      ${btn('copyLink', 'Sao chép liên kết', 'box')}${btn('rotate', 'Đổi liên kết', 'box')}${btn('stop', 'Ngừng chia sẻ', 'box')}</div>`
    : `<p class="hint">Lịch trường được lưu trong tài khoản. Lịch tự nhập chỉ ở trong thẻ này.</p>
      ${btn('saveCalendar', 'Tạo liên kết', 'primary')}`;
  show('Đồng bộ lịch', `${settings}
    ${!links && !board.events.length ? `<form class="stack" id="move">
      <label class="field">Khóa lịch cũ<input type="password" name="key" required minlength="16"
        maxlength="64" autocomplete="off" value="${esc(oldKey() || '')}"></label>
      <small>Chuyển lịch và liên kết sang tài khoản này sẽ xóa bản lưu cũ. Khóa cũ sẽ hết hiệu lực.</small>
      <button class="box">Chuyển lịch vào tài khoản</button></form>` : ''}
    <p class="alert" role="status"></p>`);
  const on = (action, fn) => {
    const button = el('dialog [data-act=' + action + ']');
    if (button) button.onclick = event => {
      event.stopPropagation();
      fn();
    };
  };
  on('copyLink', () => run(() => navigator.clipboard.writeText(links.http), () => {
    el('dialog .alert').textContent = 'Đã sao chép';
  }));
  function update(path, method) {
    run(async () => {
      const link = await request(path, method);
      board.calendar = link?.path || null;
    }, () => {
      render();
      workspace(board, run, render);
    });
  }
  on('saveCalendar', () => update('calendar', 'POST'));
  on('rotate', () => {
    if (confirm('Vô hiệu hóa liên kết cũ và tạo liên kết mới?')) update('calendar/rotate', 'POST');
  });
  on('stop', () => {
    if (confirm('Vô hiệu hóa liên kết? Lịch trong tài khoản vẫn được giữ lại.')) update('calendar', 'DELETE');
  });
  const move = el('#move');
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
    });
  };
}
