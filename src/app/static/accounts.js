import { accountInputError, esc, fmt, timestamp, todayInVietnam } from './model.js';
import { btn, dialog, icon, notify, show } from './ui.js';

export function sampleAccounts() {
  return [
    ['minh.k25', '2026-12-20', false],
    ['bao.nguyen', '2026-12-18', false],
    ['linh.k24', '2026-12-15', true],
    ['quang.tran', '2026-12-12', false],
    ['thao.k25', '2026-12-09', false],
    ['duy.pham', '2026-12-02', true],
  ].map(([username, created, disabled]) => ({ username, created: new Date(created), disabled }));
}

const labels = {
  create: 'Tạo tài khoản',
  lock: 'Khóa',
  unlock: 'Mở khóa',
  key: 'Đặt lại mật khẩu',
  bin: 'Xóa',
};

function accountRow({ username, created, disabled, resetAt }) {
  const action = (cmd) =>
    btn(cmd, icon(cmd) + labels[cmd], cmd, labels[cmd] + ' cho ' + username);
  const initials = username.split(/[._-]/).map((part) => part.charAt(0)).join('').slice(0, 2);
  return `<tr data-name="${esc(username)}">
    <th scope="row"><div class="row">
      <span class="avatar" aria-hidden="true">${esc(initials.toUpperCase()) || icon('user')}</span>
      <div>${esc(username)}${resetAt ? `<small>Đã đặt lại mật khẩu lúc ${timestamp(resetAt)}</small>` : ''}</div>
    </div></th>
    <td class="created">${fmt(todayInVietnam(created))}</td>
    <td><span class="tag ${disabled ? 'maybe' : 'yes'}">${disabled ? 'Đã khóa' : 'Hoạt động'}</span></td>
    <td><div class="accountActions">${action(disabled ? 'unlock' : 'lock')}${action('key')}${action('bin')}</div></td>
  </tr>`;
}

export function mountAccounts(root, accounts) {
  const filters = ['Tất cả', 'Hoạt động', 'Đã khóa'];
  let filter = 0;
  root.innerHTML = `<div class="spread accountHeading">
    <div><div class="row"><h1>Quản lý tài khoản</h1><span class="tag no">Bản mẫu</span></div>
      <p class="sub">Chỉ dùng dữ liệu mẫu. Mọi thay đổi sẽ mất khi tải lại trang.</p></div>
    ${btn('create', icon('plus') + labels.create, 'primary')}
  </div>
  <div class="card">
    <div class="spread accountTools">
      <div class="row" role="group" aria-label="Lọc theo trạng thái">
        ${filters.map((name, i) => btn('filter:' + i, name + '<span></span>')).join('')}
      </div>
      <label>${icon('search')}<input class="input" type="search" placeholder="Tìm tên đăng nhập" aria-label="Tìm tên đăng nhập"></label>
    </div>
    <table aria-label="Danh sách tài khoản">
      <thead><tr><th>Tên đăng nhập</th><th>Ngày tạo</th><th>Trạng thái</th><th>Thao tác</th></tr></thead>
      <tbody></tbody>
    </table>
    <p class="empty" role="status"></p>
  </div>`;
  const search = root.querySelector('input');
  const tabs = root.querySelectorAll('.accountTools button');
  const empty = root.querySelector('.empty');
  function refresh() {
    const query = search.value.trim().toLowerCase();
    const matches = accounts.filter((a) => a.username.includes(query));
    const locked = matches.filter((a) => a.disabled).length;
    const counts = [matches.length, matches.length - locked, locked];
    tabs.forEach((button, i) => {
      button.setAttribute('aria-pressed', i === filter);
      button.querySelector('span').textContent = counts[i];
    });
    const rows = matches.filter((a) => !filter || a.disabled === (filter === 2));
    root.querySelector('tbody').innerHTML = rows.map(accountRow).join('');
    empty.hidden = !!rows.length;
    empty.textContent = rows.length
      ? ''
      : accounts.length ? 'Không có tài khoản phù hợp.' : 'Chưa có tài khoản nào.';
  }
  search.oninput = refresh;
  root.onclick = (event) => {
    const button = event.target.closest('button');
    if (!button) return;
    event.stopPropagation();
    const [cmd, id] = button.dataset.act.split(':');
    if (cmd === 'filter') {
      filter = Number(id);
      return refresh();
    }
    const row = button.closest('tr');
    const index = row?.sectionRowIndex ?? 0;
    const account = accounts.find((a) => a.username === row?.dataset.name);
    editAccount(cmd, account, accounts, () => {
      if (cmd === 'create') {
        filter = 0;
        search.value = '';
      }
      refresh();
      const rows = root.querySelectorAll('tbody tr');
      const target = rows[Math.min(index, rows.length - 1)];
      (target?.querySelector(cmd === 'key' ? '.key' : 'button') || search).focus();
    });
  };
  refresh();
}

function editAccount(cmd, account, accounts, onChange) {
  const passwordForm = cmd === 'create' || cmd === 'key';
  const title = labels[cmd] + (passwordForm ? '' : ' tài khoản');
  show(title, `<form id="accountEditor" class="stack" method="dialog" autocomplete="off">
      ${account ? `<p>Tên đăng nhập <strong>${esc(account.username)}</strong></p>` : `
        <label class="field">Tên đăng nhập
          <input name="username" autofocus autocapitalize="none" spellcheck="false" placeholder="Ví dụ như sv_01">
        </label>`}
      ${passwordForm ? `<small>Chỉ nhập mật khẩu mẫu. Trang này không lưu mật khẩu.</small>
        <label class="field">Mật khẩu mới
          <input name="password" type="password" autocomplete="new-password" placeholder="12–128 ký tự" ${account ? 'autofocus' : ''}>
        </label>
        <label class="field">Xác nhận mật khẩu
          <input name="confirmation" type="password" autocomplete="new-password">
        </label><p id="accountError" class="alert" role="alert"></p>` : {
          lock: '<p>Chuyển tài khoản mẫu này sang trạng thái đã khóa?</p>',
          unlock: '<p>Cho tài khoản mẫu này hoạt động trở lại?</p>',
          bin: '<p>Tài khoản sẽ bị xóa khỏi danh sách mẫu. Bạn không thể hoàn tác thao tác này.</p>',
        }[cmd]}
      <div class="actions">${btn('close', 'Hủy', 'box')}
        <button class="primary ${cmd === 'bin' ? 'deleteAccount' : ''}">${title}</button>
      </div>
    </form>`);
  const form = dialog.querySelector('form');
  form.onsubmit = (ev) => {
    ev.preventDefault();
    const fields = form.elements;
    const username = fields.username?.value.trim().toLowerCase();
    if (passwordForm) {
      const error = accountInputError(
        accounts, username, fields.password.value, fields.confirmation.value
      );
      form.querySelector('[aria-describedby]')?.removeAttribute('aria-describedby');
      if (error) {
        const [field, message] = error;
        form.querySelector('.alert').textContent = message;
        fields[field].setAttribute('aria-describedby', 'accountError');
        fields[field].focus();
        return;
      }
    }
    if (cmd === 'create') accounts.unshift({ username, created: new Date(), disabled: false });
    else if (cmd === 'bin') accounts.splice(accounts.indexOf(account), 1);
    else if (cmd === 'key') account.resetAt = new Date();
    else account.disabled = cmd === 'lock';
    form.reset();
    dialog.close();
    onChange();
    notify(`Đã ${labels[cmd].toLowerCase()} ${username ?? account.username}`);
  };
}
