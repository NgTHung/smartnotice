import { request, rememberKey, loggedIn } from './api.js';
import { feedLinks } from './calendar.js';
import { btn, el, show } from './ui.js';
import { esc } from './model.js';

export function workspace(board, run, openSession, render, key) {
  const links = board.calendar && feedLinks(board.calendar);
  const settings = links
    ? `
 <p>Ai có liên kết đều có thể đọc tên và ngày của các việc trong lịch. Đổi liên kết sẽ vô hiệu hóa địa chỉ cũ.</p>
 <input class="input" readonly aria-label="Liên kết lịch" value="${esc(links.http)}">
 <div class="syncActions"><a href="${esc(links.webcal)}">Mở ứng dụng lịch</a>
 ${btn('copyLink', 'Sao chép liên kết', 'box')}${btn('rotate', 'Đổi liên kết', 'box')}${btn('stop', 'Ngừng lưu', 'box')}</div>`
    : `
 <p class="hint">Máy chủ lưu thông báo đã xử lý, lịch sử và hồ sơ đến khi bạn ngừng lưu hoặc sau 90 ngày không sử dụng. ${loggedIn() ? 'Hãy giữ khóa để mở lại lịch sau khi đăng nhập. Trình duyệt không lưu khóa.' : 'Trình duyệt sẽ nhớ khóa nếu cho phép lưu trữ.'} Lịch tự nhập chỉ ở trong thẻ này.</p>
 ${btn('saveCalendar', 'Lưu và tạo liên kết', 'primary')}`;
  show(
    'Đồng bộ lịch',
    `
 ${key ? '<p>Khóa truy cập chỉ hiện một lần. Hãy lưu ở nơi an toàn.</p><input class="input" aria-label="Khóa truy cập" readonly value="' + esc(key) + '">' + btn('copyKey', 'Sao chép khóa', 'link') : ''}
 ${settings}
 <form class="stack" id="reopen"><label class="field">Mở lịch đã lưu<input type="password" name="key" required minlength="16" maxlength="64" autocomplete="off" placeholder="Khóa truy cập"></label>
 <small>Mở lịch khác sẽ thay phiên hiện tại và xóa các mục chỉ lưu trong thẻ.</small>
 <button class="box">Mở lịch</button></form>
 <p class="alert" role="alert"></p>`
  );
  const on = (action, fn) => {
    const b = el('dialog [data-act=' + action + ']');
    if (b)
      b.onclick = (ev) => {
        ev.stopPropagation();
        fn();
      };
  };
  const copy = (value) =>
    run(
      () => navigator.clipboard.writeText(value),
      () => {
        el('dialog .alert').textContent = 'Đã sao chép';
      }
    );
  on('copyKey', () => copy(key));
  on('copyLink', () => copy(links.http));
  function update(path, method) {
    let newKey;
    run(
      async () => {
        const link = await request(path, method);
        board.calendar = link?.path || null;
        newKey = link?.key;
        if (newKey || !link) rememberKey(newKey);
        return board;
      },
      () => {
        render();
        workspace(board, run, openSession, render, newKey);
      }
    );
  }
  on('saveCalendar', () => update('calendar', 'POST'));
  on('rotate', () => {
    if (confirm('Vô hiệu hóa liên kết cũ và tạo liên kết mới?')) update('calendar/rotate', 'POST');
  });
  on('stop', () => {
    if (
      confirm(
        'Xóa bản lưu trên máy chủ và vô hiệu hóa liên kết? Lịch trong phiên hiện tại vẫn còn.'
      )
    )
      update('calendar', 'DELETE');
  });
  el('#reopen').onsubmit = (ev) => {
    ev.preventDefault();
    openSession(false, ev.target.elements.key.value.trim());
  };
}
