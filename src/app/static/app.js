import { monitorChanges } from './sync.js';
import { workspace } from './workspace.js';
import {
  request,
  login,
  loggedIn,
  logout,
  clearCredentials,
  importNotice,
  startSession,
  connectWatcher,
  serviceAvailable,
  savedKey,
  rememberKey,
} from './api.js';
import { downloadCalendar } from './calendar.js';
import { calendar, filter, item, reset, visible } from './schedule.js';
import { addDate, detail, reviewMail, removeEvent, chooseMerge } from './details.js';
import { inbox, feeds, importDialog, sourceEvents, schoolNotices } from './pages.js';
import { createEvent } from './personal.js';
import { mountAccounts, sampleAccounts } from './accounts.js';
import {
  alerts,
  anchor,
  dateKeys,
  schoolEvent,
  esc,
  plus,
  iso,
  fmt,
  todayInVietnam,
  timestamp,
} from './model.js';
import { btn, icon, el, dialog, show, notify, names, navIcons, logo, campus } from './ui.js';

const ACCOUNTS = 3, PROFILE = 4;
let board,
  accounts,
  events = [],
  personal = [],
  preferences = [],
  busy = false,
  seen = 0,
  unread = 0;
let now = todayInVietnam(),
  cursor = new Date(now),
  page = 0,
  reviewOpen = false,
  view = 0;
const idleLimit = 60 * 1000;
let automatic = true,
  lastActivity = Date.now(),
  lastCheck = '';
const overrides = new Map();
const find = (id) => events.find((e) => e.id === id);
const revisions = () =>
  board.changes.filter((c) => ['revised', 'merged', 'ignored'].includes(c.kind));
const profileCodes = {
  degree_level: { undergraduate: 'Đại học', master: 'Thạc sĩ', doctoral: 'Tiến sĩ' },
  status: {
    active: 'Đang học',
    on_leave: 'Bảo lưu',
    suspended: 'Đình chỉ',
    defended: 'Đã bảo vệ',
    graduated: 'Đã tốt nghiệp',
  },
};
function profileSelect(key, label) {
  return (
    '<label class="field">' +
    label +
    '<select name="' +
    key +
    '"><option value="">Chưa cung cấp</option>' +
    Object.entries(profileCodes[key])
      .map(
        ([value, text]) =>
          '<option value="' +
          value +
          '" ' +
          (board.profile[key] === value ? 'selected' : '') +
          '>' +
          text +
          '</option>'
      )
      .join('') +
    '</select></label>'
  );
}
let previousPage = 0,
  previousScroll = 0,
  dirty = false;
const deleted = [];
function preferenceRow(content = '') {
  return `<div class="pref">
 <label class="field">Nội dung yêu cầu<textarea class="input" rows="1" required data-content placeholder="Ví dụ Không quan tâm các hoạt động hiến máu">${esc(content)}</textarea></label>
 ${btn('removePref', icon('bin'), 'removePref', 'Xóa yêu cầu ' + (content || 'mới'))}
 </div>`;
}
function account() {
  const profile = board.profile;
  return `<form id="account">
 <section class="identity card">${campus}<span class="avatar">SV</span><div><h1 tabindex="-1">Sinh viên</h1><small>${board.calendar ? 'Đang lưu lịch trường' : 'Chỉ lưu trong phiên'}</small></div></section>
 <section class="panel card"><h3>Hồ sơ sinh viên</h3>
 <p class="sub">Quy tắc minh họa chỉ dùng năm nhập học để xét đối tượng.</p>
 <div class="fields"><label class="field">Năm nhập học<input name="cohort" type="number" min="1900" max="2100" value="${profile.cohort ?? ''}"></label>${profileSelect('degree_level', 'Bậc học')}
 <label class="field">Ngành học<input name="major" maxlength="60" value="${esc(profile.major ?? '')}"></label>
 <label class="field">Chương trình<input name="program" maxlength="60" value="${esc(profile.program ?? '')}"></label>
 ${profileSelect('status', 'Tình trạng học tập')}</div></section>
 <section class="panel card"><div class="spread prefTop"><h3>Yêu cầu riêng</h3>${btn('newPref', icon('plus') + 'Thêm yêu cầu', 'soft')}</div>
 <p class="sub">Ghi chú riêng trong thẻ này. Nguồn tin chưa phân loại chủ đề nên yêu cầu chưa tự lọc lịch.</p>
 <div id="preferences"><p class="missing">Chưa có yêu cầu riêng.</p>${preferences.map(preferenceRow).join('')}</div>
 <div class="recover" hidden><small>Đã xóa yêu cầu khỏi bản nháp.</small>${btn('restorePref', 'Hoàn tác', 'link')}</div>
 <p class="alert" role="alert"></p></section>
 <details class="card panelBox"><summary>Quản lý phiên</summary><div class="actions">
 ${btn('sync', 'Đồng bộ lịch', 'box')}${btn('clear', 'Xóa hồ sơ', 'box')}${btn('demo', 'Mở phiên mẫu', 'box')}${btn('blank', 'Mở phiên trống', 'box')}${btn('end', 'Kết thúc phiên', 'box')}
 ${loggedIn() ? btn('logout', 'Đăng xuất', 'box') : ''}</div>
 ${['localhost', '127.0.0.1'].includes(location.hostname) ? '<p class="hint">Token cấp quyền điều khiển toàn bộ phiên. Chỉ dùng với tools/watch.py trên máy của bạn.</p>' + btn('copy', 'Sao chép token', 'link') : ''}</details>
 <div class="actions">${btn('back', 'Quay lại', 'box')}<button class="primary">Lưu hồ sơ</button></div></form>`;
}
function updatePreferences(cmd, b) {
  const rows = el('#preferences');
  if (cmd === 'newPref') {
    rows.insertAdjacentHTML('beforeend', preferenceRow());
    rows.lastElementChild.querySelector('textarea').focus();
  } else if (cmd === 'removePref') {
    const row = b.closest('.pref');
    deleted.push({ row, index: [...rows.children].indexOf(row) });
    row.remove();
  } else {
    const { row, index } = deleted.pop();
    rows.insertBefore(row, rows.children[index] || null);
    row.querySelector('textarea').focus();
  }
  dirty = true;
  el('#account .alert').textContent = '';
  el('#account .recover').hidden = !deleted.length;
  if (cmd === 'removePref') el('[data-act=restorePref]').focus();
}
function leaveAccount(destination) {
  const back = destination === previousPage;
  page = destination;

  deleted.length = 0;
  dirty = false;
  render();
  window.scrollTo(0, back ? previousScroll : 0);
  if (back) el('[data-act=account]').focus({ preventScroll: true });
}
function nav(mobile = false) {
  return `<nav class="${mobile ? 'mobileNav' : ''}" aria-label="Điều hướng">${names.map((n, i) => btn('page:' + i, icon(navIcons[i]) + (mobile && !i ? 'Lịch' : n) + (i === 1 && unread ? '<span class="counter">' + unread + '</span>' : ''), i === page ? 'active' : '')).join('')}</nav>`;
}
function render() {
  if (!board) return;
  events = board.events
    .map((task) => schoolEvent(task, overrides.get(task.id), board.events))
    .concat(personal);
  if (page === 1) seen = board.changes.at(-1)?.seq || 0;
  unread = board.changes.filter(
    (c) => c.seq > seen && ['created', 'revised', 'merged', 'ignored'].includes(c.kind)
  ).length;
  const content = [
    () => calendar(events, cursor, view, now, reviewOpen),
    () => inbox(events, revisions()),
    () => feeds(board, automatic, lastCheck),
    () => '<section id="accounts"></section>',
    account,
  ][page]();
  const footer = `<footer>${board.events.some((t) => t.synthetic) ? 'Có thông báo mẫu · ' : ''}${board.calendar ? 'Lịch trường đã lưu · Lịch cá nhân chỉ ở thẻ này' : 'Dữ liệu chỉ lưu trong phiên'}</footer>`;
  el('#app').innerHTML = `
 <header><div class="top row"><div class="brand">${logo}SmartNotice</div>${nav()}
 <div class="fill"></div>
 ${page < ACCOUNTS ? btn('search', icon('search'), 'icon', 'Tìm kiếm sự kiện') + btn('add', icon('plus') + 'Thêm', 'primary', 'Thêm sự kiện') : ''}
 ${btn('account', '<span class="avatar">SV</span>', page === PROFILE ? 'user selected' : 'user', 'Tài khoản sinh viên')}
 </div></header>
 <main>${content}${page === ACCOUNTS ? '' : footer}</main>${nav(true)}`;
  if (page === ACCOUNTS) mountAccounts(el('#accounts'), (accounts ??= sampleAccounts()));
  for (const button of document.querySelectorAll('.grid .date')) {
    button.tabIndex = button.closest('.pick') ? 0 : -1;
    if (button.classList.contains('today')) button.setAttribute('aria-current', 'date');
  }
  for (const button of document.querySelectorAll('.toolbar .segments button'))
    button.setAttribute('aria-pressed', String(button.classList.contains('on')));
}
function clearSession(message, signIn = false) {
  board = null;
  accounts = null;
  automatic = true;
  lastCheck = '';
  lastActivity = Date.now();
  personal = [];
  events = [];
  preferences = [];
  deleted.length = 0;
  overrides.clear();
  seen = 0;
  page = view = previousPage = previousScroll = 0;
  reviewOpen = false;
  dirty = false;
  reset();
  dialog.close();
  dialog.replaceChildren();
  el('#message').textContent = '';
  if (signIn) {
    el('#app').innerHTML = `<main class="signin"><section class="card panelBox">
      <div class="brand">${logo}SmartNotice</div>
      <h1>Đăng nhập</h1>
      <p role="status">${esc(message)}</p>
      <form id="login" class="stack" method="post">
        <label class="field">Tên đăng nhập<input name="username" autocomplete="username" maxlength="64" required></label>
        <label class="field">Mật khẩu<input name="password" type="password" autocomplete="current-password" maxlength="128" required></label>
        <button class="primary">Đăng nhập</button>
      </form></section></main>`;
    return;
  }
  el('#app').innerHTML =
    '<main class="wide"><section class="card panelBox"><h1>SmartNotice</h1><p>' +
    esc(message) +
    '</p><div class="actions">' +
    (savedKey() ? btn('retry', 'Mở lại lịch đã lưu', 'box') : '') +
    btn('start', 'Mở phiên trống', 'box') +
    btn('restart', 'Mở phiên mẫu', 'primary') +
    (loggedIn() ? btn('logout', 'Đăng xuất', 'box') : '') +
    '</div></section></main>';
}

function expired(error) {
  const signIn = error.code === 'login_required' || error.code === 'invalid_credentials';
  clearCredentials(signIn);
  const message = signIn
    ? error.code === 'invalid_credentials'
      ? 'Tên đăng nhập hoặc mật khẩu chưa đúng.'
      : 'Dùng tài khoản được cấp để mở lịch sinh viên.'
    : 'Phiên đã hết hạn.';
  clearSession(message, signIn);
}

async function run(action, success) {
  if (busy) return;
  busy = true;
  const root = dialog.open ? dialog : el('#app');
  root.inert = true;
  root.setAttribute('aria-busy', 'true');
  try {
    const next = await action();
    if (next) board = next;
    success?.(next);
  } catch (error) {
    if (error.status === 401) return expired(error);
    if (error.sessionReplaced) return clearSession('Chưa tải được lịch của phiên mới.');
    if (!board && error.status === 404 && savedKey()) {
      rememberKey(null);
      clearSession('Lịch đã lưu đã hết hạn hoặc bị xóa.');
      return;
    }
    let msg =
      {
        mail_size: 'Chọn tệp .eml có nội dung, tối đa 525.000 byte.',
        consent_required: 'Nhập mã tham chiếu đồng ý.',
        too_many_attempts: 'Đã thử đăng nhập quá nhiều lần. Vui lòng thử lại sau.',
        rate_limited: 'Đã mở quá nhiều phiên. Vui lòng thử lại sau.',
        session_full: 'Phiên đã đầy. Hãy lưu lịch trước khi mở phiên mới.',
        no_events: 'Đọc được thông báo nhưng không tìm thấy hoạt động. Kiểm tra lại nội dung.',
        model_invalid_output: 'Kết quả phân tích không hợp lệ. Hãy báo cho quản trị viên.',
        model_unavailable: 'Chưa thể phân tích thông báo. Vui lòng thử lại sau.',
        storage_unavailable: 'Chưa lưu được lịch trên máy chủ. Hãy thử lại sau.',
        busy: 'Máy chủ đang xử lý yêu cầu khác. Hãy thử lại sau ít giây.',
      }[error.code] ||
      {
        404: 'Không tìm thấy lịch hoặc sự kiện. Kiểm tra lại khóa.',
        503: 'Dịch vụ đang bận hoặc chưa bật lưu lịch.',
        413: 'Tệp quá lớn.',
        422: 'Kiểm tra định dạng và các trường đã nhập.',
        409: 'Có xung đột. Kiểm tra mã luồng hoặc phiên bản thông báo.',
      }[error.status] ||
      (error.name === 'NotReadableError' ? 'Không đọc được tệp.' : 'Chưa thể kết nối. Hãy thử lại.');
    if (!board) return clearSession(msg, !!el('#login') && !loggedIn());
    const conflict = error.status === 409 && error.code === 'conflict';
    const staleMerge = el('#mergeForm') && (error.status === 404 || conflict);
    if (staleMerge || (conflict && !el('#import') && !el('#reopen'))) {
      try {
        board = await request('timeline');
        render();
        if (staleMerge) {
          const source = find(dialog.dataset.event);
          return show(
            'Chưa thể gộp công việc',
            '<p>Lịch đã thay đổi. Hãy kiểm tra lại hai công việc trước khi gộp.</p><div class="actions">' +
              (source
                ? btn('chooseMerge:' + source.id, 'Chọn lại', 'primary')
                : btn('close', 'Đóng', 'box')) +
              '</div>'
          );
        }
        msg = 'Thông báo đã thay đổi. Mở lại sự kiện để đối chiếu trước khi lưu.';
        if (dialog.open) {
          const updated = board.events.find((t) => t.id === dialog.dataset.event);
          const panel = el('dialog .original');
          if (updated) {
            msg += ' Hạn mới trên máy chủ: ' + (updated.due || 'Chưa rõ ngày') + '.';
            if (panel) {
              panel.querySelector('h2').textContent = 'Nguồn mới · ' + updated.action;
              panel.querySelector('.bodyText').textContent = updated.text;
            }
          }
          const save = el('dialog form button:not([type=button])');
          if (save) save.disabled = true;
        }
      } catch (reloadError) {
        if (reloadError.status === 401) {
          expired(reloadError);
          return;
        }
      }
    }
    if (dialog.open) {
      let alert = el('dialog .alert');
      if (!alert) {
        alert = document.createElement('p');
        alert.className = 'alert';
        alert.role = 'alert';
        dialog.append(alert);
      }
      alert.textContent = msg;
      alert.scrollIntoView({ block: 'nearest' });
    } else notify(msg);
  } finally {
    root.inert = false;
    root.removeAttribute('aria-busy');
    busy = false;
  }
}
function openSession(demo, key, credentials) {
  run(
    async () => {
      if (credentials) await login(credentials);
      const next = await startSession(demo, key);
      clearSession('Đang mở lịch…');
      if (key) rememberKey(key);
      return next;
    },
    (next) => {
      checked();
      now = todayInVietnam();
      const first = next.events.map(anchor).find(Boolean);
      cursor =
        first && first.slice(0, 7) !== iso(now).slice(0, 7)
          ? new Date(first + 'T00:00:00')
          : new Date(now);
      render();
      window.scrollTo(0, 0);
    }
  );
}
function showDay(day) {
  reviewOpen = false;
  cursor = new Date(day);
  page = 0;
  if (innerWidth <= 760) view = 2;
  dialog.close();
  render();
  window.scrollTo(0, 0);
}
function saveEdit(e, fields) {
  const apply = () => {
    if (!e.task) Object.assign(e, fields);
    else if (fields.corrected) overrides.set(e.id, { doc: e.task.doc_id, fields });
    if (!visible(e)) reset();
    showDay(fields.day);
    notify('Đã cập nhật lịch ngày ' + fmt(fields.day));
  };
  if (!e.task) return apply();
  const due = iso(fields.day);
  const field = dateKeys[fields.kind];
  const patch = due !== e.task[field];
  run(async () => {
    if (patch) return request('events/' + e.id, 'PATCH', { version: e.task.version, [field]: due });
    const latest = await request('timeline');
    if (latest.events.find((t) => t.id === e.id)?.version !== e.task.version)
      throw Object.assign(new Error('changed'), { status: 409, code: 'conflict' });
    return latest;
  }, apply);
}
function resolveMerge(e, into) {
  const cmd = into ? 'merge' : 'separate';
  return run(
    () => request('events/' + e.id + '/' + cmd, 'POST', { version: e.task.version, into }),
    (next) => {
      render();
      const change = into && next.changes.at(-1);
      openDetail(find(change?.event_id || e.id), change?.seq);
    }
  );
}
function openDetail(e, seq) {
  if (!e) return;
  if (e.task?.attention.length) {
    run(() => request('events/' + e.id + '/seen', 'POST', { version: e.task.version }), render);
  }
  dialog.dataset.event = e.id;
  detail(
    e,
    board.changes,
    (event, value) =>
      run(
        () =>
          request('events/' + event.id + '/answer', 'POST', {
            version: event.task.version,
            field: event.task.question.field,
            value,
          }),
        () => {
          render();
          openDetail(find(event.id));
        }
      ),
    seq
  );
}
function changeSession(action) {
  const text =
    action === 'clear'
      ? 'Xóa hồ sơ và yêu cầu riêng, đánh giá lại mọi thông báo?'
      : board.calendar
        ? 'Lịch đã lưu vẫn còn trên máy chủ. Bạn sẽ mất dữ liệu chỉ lưu trong thẻ.'
        : 'Bạn sẽ mất lịch, hồ sơ, yêu cầu riêng và lịch sử của phiên hiện tại.';
  show(
    'Xác nhận',
    '<p>' +
      text +
      '</p><div class="actions">' +
      btn('close', 'Quay lại', 'box') +
      btn('confirm:' + action, 'Xác nhận', 'primary') +
      '</div>'
  );
}
function confirmAction(action) {
  if (action === 'logout') return run(logout, () => clearSession('Đã đăng xuất.', true));
  if (action === 'clear')
    return run(
      () => request('profile', 'PUT', {}),
      () => {
        preferences = [];
        dirty = false;
        deleted.length = 0;
        dialog.close();
        render();
      }
    );
  if (action === 'end')
    return run(
      () => request('session', 'DELETE'),
      () => clearSession('Đã kết thúc phiên.')
    );
  openSession(action === 'demo');
}
function receive(next) {
  const task = next.events.find((t) => t.id === next.changes.at(-1)?.event_id);
  reset();
  dialog.close();
  if (task && anchor(task)) cursor = new Date(anchor(task) + 'T00:00:00');
  page = 1;
  render();
  notify('Đã cập nhật Hộp tin');
}
function search() {
  show(
    'Tìm sự kiện trong toàn bộ phiên',
    '<input class="input" aria-label="Tên sự kiện" placeholder="Nhập tên sự kiện"><div id="results"></div>'
  );
  const q = dialog.querySelector('input');
  q.oninput = () => {
    el('#results').innerHTML =
      events
        .filter((e) =>
          [e.title, e.action, e.task?.text]
            .join(' ')
            .toLowerCase()
            .includes(q.value.trim().toLowerCase())
        )
        .map((e) => item(e))
        .join('') || '<p class="empty">Không tìm thấy sự kiện phù hợp.</p>';
  };
  q.focus();
  q.oninput();
}
document.addEventListener('click', (ev) => {
  const b = ev.target.closest('[data-act]');
  if (!b) return;
  const [cmd, arg] = b.dataset.act.split(':'),
    i = Number(arg),
    e = find(arg);
  if (busy) return;
  if (cmd === 'restart' || cmd === 'start') return openSession(cmd === 'restart');
  if (cmd === 'retry') return openSession(false, savedKey());
  if (cmd === 'logout') return board ? changeSession(cmd) : confirmAction(cmd);
  if (!board) return;
  if (cmd === 'sync') {
    if (dirty) return notify('Hãy lưu hồ sơ trước khi đồng bộ.');
    return workspace(board, run, openSession, render);
  }
  if (cmd === 'chooseMerge') return chooseMerge(e, events, (into) => resolveMerge(e, into));
  if (cmd === 'merge') return resolveMerge(e, e.task.suggestion.event_id);
  if (cmd === 'separate') return resolveMerge(e);
  if (['clear', 'end', 'demo', 'blank'].includes(cmd)) return changeSession(cmd);
  if (cmd === 'confirm') return confirmAction(arg);
  if (cmd === 'copy')
    return run(async () => {
      await connectWatcher();
      notify('Đã sao chép token');
    });
  if (cmd === 'change') {
    const id = board.changes.find((c) => c.seq === i).event_id;
    return openDetail(find(id) || events.find((v) => v.task?.merged.includes(id)), i);
  }
  if (cmd === 'source') return sourceEvents(events, i);
  if (cmd === 'schools') return run(schoolNotices);
  if (cmd === 'health') return checkService(b);
  if (cmd === 'refresh')
    return run(
      () => request('timeline'),
      () => {
        checked();
        render();
        notify('Đã làm mới lịch');
      }
    );
  if (cmd === 'receive') return run(() => request('watchers/' + arg + '/poll', 'POST'), receive);
  if (cmd === 'web' || cmd === 'emailImport')
    return importDialog(cmd === 'emailImport', (body) => {
      let eventId;
      run(async () => {
        const result = await importNotice(body, board);
        eventId = result.eventId;
        return result.board;
      }, (next) => {
        if (eventId) return receive(next);
        dialog.close();
        render();
        notify('Không có hoạt động hoặc thay đổi mới.');
      });
    });
  if (e && !e.task && ['done', 'open'].includes(cmd)) {
    e.done = cmd === 'done';
    render();
    return;
  }
  if (cmd === 'export' && e?.task && anchor(e.task)) {
    return run(
      () => downloadCalendar(e.task),
      () => notify('Bản xuất một lần. Tải lại nếu ngày thay đổi.')
    );
  }
  if (['open', 'done', 'cancelled'].includes(cmd))
    return run(
      () => request('events/' + e.id, 'PATCH', { version: e.task.version, status: cmd }),
      () => {
        render();
        if (dialog.open) openDetail(find(e.id));
      }
    );
  if (['manual', 'email', 'sample', 'backMail'].includes(cmd)) return;
  if (cmd === 'account') {
    if (page === PROFILE) return;
    previousPage = page;
    previousScroll = window.scrollY;
    page = PROFILE;
    render();
    window.scrollTo(0, 0);
    el('#account h1').focus({ preventScroll: true });
    return;
  }
  if (['newPref', 'removePref', 'restorePref'].includes(cmd)) return updatePreferences(cmd, b);
  if (cmd === 'discard') {
    dialog.close();
    return leaveAccount(i);
  }
  if (page === PROFILE && (cmd === 'back' || cmd === 'page')) {
    const destination = cmd === 'back' ? previousPage : i;
    if (!dirty) return leaveAccount(destination);
    return show(
      'Bỏ thay đổi chưa lưu?',
      `<p>Hồ sơ và yêu cầu đã lưu sẽ được giữ nguyên.</p><div class="actions">${btn('discard:' + destination, 'Bỏ thay đổi', 'box')}${btn('close', 'Tiếp tục sửa', 'primary')}</div>`
    );
  }
  if (cmd === 'add')
    return createEvent(cursor, (entries) => {
      personal.push(...entries);
      reset();
      showDay(entries[0].day);
      notify('Đã thêm ' + entries.length + ' hoạt động trong thẻ này');
    });
  if (cmd === 'remove') return removeEvent(e);
  if (cmd === 'close') return dialog.close();
  if (cmd === 'reviewMail' || cmd === 'edit' || cmd === 'addDate') {
    dialog.dataset.event = e.id;
    if (cmd === 'addDate') return addDate(e, saveEdit);
    return reviewMail(e, cmd === 'edit', saveEdit);
  }
  if (cmd === 'returnDetail') {
    openDetail(e);
    if (el('dialog .notice')) el('dialog .notice').open = true;
    return;
  }
  if (cmd === 'event') return openDetail(e);
  if (cmd === 'filter') return filter(events, render);
  if (cmd === 'search') return search();
  dialog.close();
  switch (cmd) {
    case 'toggleReview':
      reviewOpen = !reviewOpen;
      break;
    case 'delete':
      personal = personal.filter((v) => v.id !== e.id);
      notify('Đã xóa sự kiện');
      break;
    case 'series':
      personal = personal.filter((v) => v.series !== e.series);
      notify('Đã xóa chuỗi sự kiện');
      break;
    case 'page':
      page = i;
      if (page === 1) unread = 0;
      break;
    case 'view':
      view = i;
      break;
    case 'move':
      if (view === 1 || view === 2) cursor = plus(cursor, i * (view === 1 ? 7 : 1));
      else {
        const d = cursor.getDate();
        cursor = new Date(cursor.getFullYear(), cursor.getMonth() + i, 1);
        cursor.setDate(
          Math.min(d, new Date(cursor.getFullYear(), cursor.getMonth() + 1, 0).getDate())
        );
      }
      break;
    case 'now':
      cursor = new Date(now);
      break;
    case 'day':
      cursor = new Date(i);
      if (innerWidth <= 760) view = 2;
      break;
    case 'more':
      cursor = new Date(i);
      view = 2;
      break;
    case 'reset':
      reset();
      break;
  }
  render();
  if (cmd === 'page') window.scrollTo(0, 0);
  if (cmd === 'day' && view === 2) window.scrollTo(0, 0);
  else el('[data-act="' + b.dataset.act + '"]')?.focus({ preventScroll: true });
});
document.addEventListener('input', (ev) => {
  if (!ev.target.closest('#account')) return;
  dirty = true;
  const row = ev.target.closest('.pref');
  if (!row) return;
  el('#account .alert').textContent = '';
  const content = row.querySelector('[data-content]').value;
  row
    .querySelector('button')
    .setAttribute('aria-label', 'Xóa yêu cầu ' + (content.trim() || 'mới'));
});
document.addEventListener('submit', (ev) => {
  if (ev.target.id === 'login') {
    ev.preventDefault();
    return openSession(true, null, Object.fromEntries(new FormData(ev.target)));
  }
  if (ev.target.id !== 'account') return;
  ev.preventDefault();
  const form = ev.target;
  const inputs = [...form.querySelectorAll('[data-content]')];
  const missing = inputs.find((v) => !v.value.trim());
  if (missing) {
    el('#account .alert').textContent = 'Nhập nội dung hoặc xóa yêu cầu còn trống.';
    missing.focus();
    return;
  }
  const profile = Object.fromEntries(
    [...new FormData(form)].map(([key, value]) => [
      key,
      key === 'cohort' ? Number(value) || null : value.trim() || null,
    ])
  );
  const save = () => {
    preferences = inputs.map((v) => v.value.trim());
    leaveAccount(previousPage);
    notify('Đã lưu hồ sơ và yêu cầu riêng trong phiên');
  };
  if (Object.keys(profile).every((key) => profile[key] === board.profile[key])) save();
  else run(() => request('profile', 'PUT', profile), save);
});
dialog.addEventListener('close', () => {
  if (!dialog.open) dialog.replaceChildren();
});
document.addEventListener('keydown', (ev) => {
  if (!board || busy || ev.defaultPrevented) return;
  if (ev.target.matches('.grid .date')) {
    const delta = { ArrowLeft: -1, ArrowRight: 1, ArrowUp: -7, ArrowDown: 7 }[ev.key];
    if (delta || ev.key === 'Enter') {
      ev.preventDefault();
      cursor = new Date(Number(ev.target.dataset.act.split(':')[1]));
      if (delta) cursor = plus(cursor, delta);
      else view = 2;
      render();
      el(delta ? '.grid .pick .date' : '[data-act="view:2"]')?.focus();
      return;
    }
  }
  if (ev.key === '/' && page < ACCOUNTS && !dialog.open && !ev.target.matches('input,select,textarea')) {
    ev.preventDefault();
    search();
  }
});
dialog.oncancel = (ev) => {
  if (busy) ev.preventDefault();
};
async function checkService(button) {
  const output = el('#health');
  button.disabled = true;
  output.textContent = 'Đang kiểm tra…';
  const ok = await serviceAvailable().catch(() => false);
  output.className = 'tag ' + (ok ? 'yes' : 'maybe');
  output.textContent = ok ? 'Đang hoạt động' : 'Không thể kết nối';
  button.disabled = false;
}

function checked(error = false) {
  lastCheck = !automatic
    ? 'Đã tắt trong phiên này'
    : error
      ? 'Chưa thể cập nhật lịch. Sẽ tự thử lại.'
      : 'Kiểm tra mỗi 15 giây khi đang dùng · Lần cuối ' + timestamp(Date.now());
  const label = el('#lastCheck');
  if (label) label.textContent = lastCheck;
}

const checkChanges = monitorChanges({
  current: () =>
    automatic &&
    !document.hidden &&
    !busy &&
    !dialog.open &&
    page < ACCOUNTS &&
    Date.now() - lastActivity < idleLimit
      ? board
      : null,
  read: (path) => request(path, 'GET', undefined, AbortSignal.timeout(10000)),
  update(next, after) {
    checked();
    if (!next) return;
    const focused = document.activeElement;
    const action = focused.dataset.act;
    const expanded = [...document.querySelectorAll('main details[open]')].map((node) => node.id);
    board = next;
    render();
    for (const id of expanded) {
      const node = document.getElementById(id);
      if (node) node.open = true;
    }
    const target = action
      ? el('[data-act="' + CSS.escape(action) + '"]')
      : focused.id
        ? document.getElementById(focused.id)
        : null;
    target?.focus({ preventScroll: true });
    const changes = next.changes.filter((change) => change.seq > after);
    const alert = changes.findLast((change) => change.alerts.length);
    notify(
      changes.length +
        ' thay đổi trên lịch' +
        (alert ? ' · ' + alerts({ attention: alert.alerts }) + ' · Xem Hộp tin' : '')
    );
  },
  failed(error) {
    if (error.status === 401) return expired(error);
    checked(true);
  },
});

document.addEventListener('change', (event) => {
  if (event.target.id !== 'automatic') return;
  automatic = event.target.checked;
  if (!automatic) return checked();
  el('#lastCheck').textContent = 'Đang kiểm tra lịch…';
  checkChanges();
});

function activity() {
  const idle = Date.now() - lastActivity >= idleLimit;
  lastActivity = Date.now();
  if (idle) checkChanges();
}
document.addEventListener('pointerdown', activity);
document.addEventListener('keydown', activity);
document.addEventListener('scroll', activity);
window.addEventListener('focus', () => {
  lastActivity = Date.now();
  checkChanges();
});
document.addEventListener('visibilitychange', () => {
  if (!document.hidden) {
    lastActivity = Date.now();
    checkChanges();
  }
});
setInterval(() => {
  checkChanges();
  const today = todayInVietnam();
  if (+today !== +now) {
    if (+cursor === +now) cursor = new Date(today);
    now = today;
    if (board && page === 0) render();
  }
}, 15000);
openSession(true, savedKey());
