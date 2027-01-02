import { parseRoute, updateHistory, viewHash } from './routes.js';
import { monitorChanges } from './sync.js';
import { workspace } from './workspace.js';
import { signIn, storageNotice } from './auth.js';
import {
  request, loggedIn, logout, enter, closeDemo, openDemo, forgetLogin,
  serviceAvailable, expandBoard, copyToken, bearer, lastSeen, rememberSeen, oldKey,
} from './api.js';
import { downloadCalendar } from './calendar.js';
import { calendar, filter, item, reset, visible } from './schedule.js';
import { addDate, detail, reviewMail, removeEvent, chooseMerge } from './details.js';
import { inbox, feeds, sourceEvents, schoolNotices, addNotice } from './pages.js';
import { createEvent } from './personal.js';
import { mailAgents } from './agents.js';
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
import { btn, icon, el, dialog, show, notify, names, navIcons, logo, campus, profileFields } from './ui.js';

const PROFILE = 3;
const extractionTimeout = 'Phân tích thông báo quá thời gian cho phép. Vui lòng thử lại.';
let service, username, pendingProfile, retrySaved, pendingNavigation = false;
let board,
  events = [],
  personal = [],
  preferences = [],
  busy = false,
  seen = 0,
  unread = 0;
let now = todayInVietnam(),
  cursor = new Date(now),
  browsedMonth = null,
  page = 0,
  reviewOpen = false,
  view = 0;
const idleLimit = 60 * 1000;
let automatic = true,
  lastActivity = Date.now(),
  lastCheck = '';
const overrides = new Map();
const expandedNotices = new Map();
document.addEventListener('toggle', ({ target }) => {
  if (target.isConnected && target.dataset.notice) {
    expandedNotices.set(target.dataset.notice, target.open);
  }
}, true);
const importing = new Set();
const asking = new Set();
let refreshAfterImport = false;
const find = (id) => events.find((e) => e.id === id);
const revisions = () =>
  board.changes.filter((c) => ['revised', 'reextracted', 'merged', 'ignored'].includes(c.kind));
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
  return `<form id="account">
 <section class="identity card">${campus}<span class="avatar">SV</span><div><h1 tabindex="-1">${esc(username || 'Sinh viên')}</h1>
 <small>${loggedIn() ? 'Đang lưu lịch trường' : 'Phiên mẫu · Không lưu dữ liệu'}</small></div></section>
 <section class="panel card"><h3>Hồ sơ sinh viên</h3>
 <p class="sub">Thông tin này giúp đánh giá các việc áp dụng cho bạn.</p>
 <div class="fields">${profileFields(service.options, board.profile, false)}</div></section>
 <section class="panel card"><div class="spread prefTop"><h3>Yêu cầu riêng</h3>${btn('newPref', icon('plus') + 'Thêm yêu cầu', 'soft')}</div>
 <p class="sub">Ghi chú riêng trong thẻ này. Nguồn tin chưa phân loại chủ đề nên yêu cầu chưa tự lọc lịch.</p>
 <div id="preferences"><p class="missing">Chưa có yêu cầu riêng.</p>${preferences.map(preferenceRow).join('')}</div>
 <div class="recover" hidden><small>Đã xóa yêu cầu khỏi bản nháp.</small>${btn('restorePref', 'Hoàn tác', 'link')}</div>
 <p class="alert" role="alert"></p></section>
 ${loggedIn() ? `<section class="panel card"><h3>Quản lý tài khoản</h3>
 <div class="syncActions">${btn('mailAgents', 'Kết nối email', 'box')}${btn('sync', 'Đồng bộ lịch', 'box')}${btn('clearCalendar', 'Xóa lịch', 'trash')}
 ${btn('deleteData', 'Xóa toàn bộ dữ liệu', 'trash')}${btn('deleteAccount', 'Xóa tài khoản', 'trash')}</div></section>` : ''}
 ${loggedIn() || ['localhost', '127.0.0.1'].includes(location.hostname) ? `<details class="panel card">
   <summary>Công cụ dòng lệnh</summary><p>Mã truy cập cho phép đọc và thay đổi toàn bộ lịch. Chỉ dán vào tools/watch.py trên máy của bạn.</p>
   ${btn('copyToken', 'Sao chép mã truy cập', 'box')}</details>` : ''}
 <div class="actions">${loggedIn() ? btn('logout', 'Đăng xuất', 'box') :
   (service.accounts ? btn('login', service.registration ? 'Đăng nhập / Đăng ký' : 'Đăng nhập', 'box') : '') +
   btn('restart', 'Mở lại lịch mẫu', 'box') + btn('start', 'Mở lịch trống', 'box')}
 ${btn('back', 'Quay lại', 'box')}<button class="primary">Lưu hồ sơ</button></div></form>`;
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
function currentHash(event = null, destination = page) {
  return viewHash({page: destination, demo: !loggedIn(), view, cursor, browsedMonth, reviewOpen, event});
}

function navigate(replace = false) {
  if (!pendingNavigation) updateHistory(currentHash(), replace);
  render();
}

function leaveDemo(hash, push = false) {
  return run(async () => {
    await closeDemo();
    if (push) updateHistory(loggedIn() ? '#calendar' : hash);
    if (loggedIn()) return openAccount();
    entry(hash === '#register', '', !push);
  }, opened);
}

function restoreRoute() {
  const route = parseRoute(location.hash, now);
  if (!board) {
    if (loggedIn() || !service) return;
    if (route?.demo || !service.accounts) return run(() => openDemo(false), opened);
    return entry(location.hash === '#register', '', true);
  }
  const toAccount = !loggedIn() && service.accounts &&
    (route ? !route.demo : ['#login', '#register'].includes(location.hash));
  const toDemo = loggedIn() && route?.demo;
  const unsaved = dirty || el('dialog[open] form[data-edited]') ||
    ((toAccount || toDemo) && (personal.length || preferences.length || overrides.size));
  if (unsaved && !confirm('Bỏ thay đổi chưa lưu để chuyển trang?')) {
    updateHistory(currentHash(dialog.open ? dialog.dataset.event : null));
    return;
  }
  el('.wheelPicker')?.close();
  dialog.close();
  if (toAccount) return leaveDemo(location.hash);
  if (toDemo) return run(async () => {
    const next = await openDemo(false);
    clearSession();
    username = null;
    return next;
  }, opened);
  if (route?.page === PROFILE && page !== PROFILE) {
    previousPage = page;
    previousScroll = window.scrollY;
  }
  page = route?.page ?? 0;
  dirty = false;
  deleted.length = 0;
  if (route?.page === 0) ({ view, cursor, browsedMonth, reviewOpen } = route);
  render();
  const event = route?.event && events.find(
    e => e.task && (e.id === route.event || e.task.merged.includes(route.event))
  );
  updateHistory(currentHash(event?.id), true);
  if (event) openDetail(event, undefined, true);
  else if (route?.event) notify('Không tìm thấy sự kiện trong lịch này.');
}

window.addEventListener('popstate', () => {
  if (busy) pendingNavigation = true;
  else restoreRoute();
});

function leaveAccount(destination, backButton = false) {
  const back = destination === previousPage;
  deleted.length = 0;
  dirty = false;
  if (backButton && history.state?.previous === currentHash(null, destination)) return history.back();
  page = destination;
  navigate(backButton);
  window.scrollTo(0, back ? previousScroll : 0);
  if (back) el('[data-act=account]').focus({ preventScroll: true });
}
function nav(mobile = false) {
  return `<nav class="${mobile ? 'mobileNav' : ''}" aria-label="Điều hướng">${names.map((n, i) => btn('page:' + i, icon(navIcons[i]) + (mobile && !i ? 'Lịch' : n) + (i === 1 && unread ? '<span class="counter">' + unread + '</span>' : ''), i === page ? 'active' : '')).join('')}</nav>`;
}
function selectDay(day) {
  cursor = new Date(day);
  browsedMonth = null;
}
function render() {
  if (!board) return;
  document.title = (names[page] || 'Tài khoản') + ' · SmartNotice';
  events = board.events
    .map((task) => schoolEvent(task, overrides.get(task.id), board.events))
    .concat(personal);
  if (page === 1) {
    seen = board.last_change;
    rememberSeen(seen);
  }
  unread = board.changes.filter(
    (c) => c.seq > seen && ['created', 'revised', 'reextracted', 'merged', 'ignored'].includes(c.kind)
  ).length;
  const content = [
    () => calendar(events, browsedMonth ?? cursor, view, now, reviewOpen, cursor),
    () => inbox(events, revisions(), expandedNotices),
    () => feeds(board, automatic, lastCheck),
    account,
  ][page]();
  const footer = `<footer>${board.events.some((t) => t.synthetic) ? 'Có thông báo mẫu · ' : ''}${loggedIn() ? 'Lịch trường đã lưu · Lịch cá nhân chỉ ở thẻ này' : 'Dữ liệu chỉ lưu trong phiên'}</footer>`;
  el('#app').innerHTML = `
 <header><div class="top row">${btn('page:0', logo + 'SmartNotice', 'brand', 'SmartNotice – Về trang chủ')}${nav()}
 <div class="fill"></div>
 ${page !== PROFILE ? btn('search', icon('search'), 'icon', 'Tìm kiếm sự kiện') + btn('add', icon('plus') + 'Thêm', 'primary', 'Thêm sự kiện') : ''}
 ${btn('account', '<span class="avatar">SV</span>', page === PROFILE ? 'user selected' : 'user', 'Tài khoản sinh viên')}
 </div></header>
 <main>${content}${footer}</main>${nav(true)}`;
  const tabStop = el('.grid .pick .date') ?? el('.grid .cell:not(.other) .date');
  for (const button of document.querySelectorAll('.grid .date')) {
    button.tabIndex = button === tabStop ? 0 : -1;
    button.setAttribute('aria-pressed', String(!!button.closest('.pick')));
    if (button.classList.contains('today')) button.setAttribute('aria-current', 'date');
  }
  for (const button of document.querySelectorAll('.toolbar .segments button'))
    button.setAttribute('aria-pressed', String(button.classList.contains('on')));
}
function clearSession(message = '') {
  board = retrySaved = null;
  asking.clear();
  refreshAfterImport = false;
  automatic = true;
  lastCheck = '';
  lastActivity = Date.now();
  personal = [];
  events = [];
  preferences = [];
  deleted.length = 0;
  overrides.clear();
  expandedNotices.clear();
  seen = 0;
  page = view = previousPage = previousScroll = 0;
  reviewOpen = false;
  dirty = false;
  reset();
  dialog.close();
  dialog.replaceChildren();
  el('#message').textContent = '';
  document.title = 'SmartNotice · Lịch sinh viên';
  showRetry(message);
}

function showRetry(message, title = 'SmartNotice', resettable = false) {
  el('#app').innerHTML = `<main class="wide"><section class="card panelBox"><h1>${esc(title)}</h1>
    <p role="status">${esc(message)}</p><div class="actions">${btn('retry', 'Thử lại', 'primary')}
    ${loggedIn() ? btn('signOut', 'Đăng xuất', 'box') : ''}
    ${resettable ? btn('deleteData', 'Xóa toàn bộ dữ liệu', 'trash') : ''}</div></section></main>`;
}

function entry(register = false, message = '', keepTarget = false) {
  clearSession(message);
  username = pendingProfile = null;
  if (!service?.accounts) return;
  register = register && service.registration;
  const target = keepTarget && parseRoute(location.hash, now);
  updateHistory(target && !target.demo ? viewHash(target) : register ? '#register' : '#login', true);
  signIn(service, register, authenticate, message);
}

function expired(error) {
  if (error.code === 'workspace_required') {
    clearSession();
    storageNotice(username);
  } else entry(false, 'Phiên đã hết hạn. Vui lòng mở lại lịch.', true);
}

async function run(action, success, writesBoard = false) {
  if (busy) return;
  busy = true;
  const root = dialog.open ? dialog : el('#app');
  root.inert = true;
  root.setAttribute('aria-busy', 'true');
  const waiting = setTimeout(() => {
    root.insertAdjacentHTML('afterbegin', '<p class="waiting" role="status">Đang xử lý, vui lòng chờ…</p>');
  }, 300);
  let saved;
  try {
    const next = await action();
    if (writesBoard) saved = next;
    if (next) board = await expandBoard(next, board ?? retrySaved?.previous);
    saved = retrySaved = null;
    success?.(board);
  } catch (error) {
    if (['login_required', 'session_required', 'workspace_required'].includes(error.code)) return expired(error);
    if (saved || (retrySaved && action !== logout)) {
      retrySaved ??= {previous: board, success, changed: saved.changed};
      board = null;
      dialog.close();
      return showRetry('Chưa tải lại được lịch. Thử lại để xem dữ liệu mới nhất.', 'Đã lưu thay đổi');
    }
    let msg =
      {
        registration_closed: 'Máy chủ đã đóng đăng ký.',
        invalid_credentials: 'Tên đăng nhập hoặc mật khẩu không đúng.',
        calendar_taken: 'Liên kết này đã được sử dụng. Hãy thử lại hoặc chọn tên khác.',
        too_many_attempts: 'Đã thử đăng nhập quá nhiều lần. Vui lòng thử lại sau.',
        rate_limited: 'Đã đạt giới hạn yêu cầu. Vui lòng thử lại sau.',
        session_full: 'Lịch đã đầy. Hãy xóa bớt công việc.',
        agents_full: 'Tài khoản đã kết nối năm máy tính. Hãy ngắt kết nối một máy trước.',
        page_rejected: 'Địa chỉ không thuộc nguồn được hỗ trợ hoặc trang không cho phép đọc.',
        page_unavailable: 'Chưa đọc được trang. Hãy thử lại sau.',
        no_events: 'Đọc được thông báo nhưng không tìm thấy hoạt động. Kiểm tra lại nội dung.',
        extraction_timeout: extractionTimeout,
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
    const conflict = error.status === 409 && error.code === 'conflict';
    if (!dialog.open && el('.authStatus')) {
      if (conflict && el('#register')) msg = 'Tên đăng nhập đã được sử dụng.';
      if (conflict && el('[data-act=accept]')) msg = 'Điều khoản đã thay đổi. Tải lại trang để đọc lại.';
      el('.authStatus').textContent = msg;
      return;
    }
    if (!board && !dialog.open) return clearSession(msg);
    const staleMerge = el('#mergeForm') && (error.status === 404 || conflict);
    if (board && (staleMerge || (conflict && dialog.open && dialog.dataset.event))) {
      try {
        board = await expandBoard(await request('timeline'), board);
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
    clearTimeout(waiting);
    el('.waiting')?.remove();
    root.inert = false;
    root.removeAttribute('aria-busy');
    busy = false;
    if (pendingNavigation) {
      pendingNavigation = false;
      restoreRoute();
    }
  }
}
function opened(next) {
  if (!next) return;
  seen = Math.min(lastSeen(), next.last_change);
  checked();
  now = todayInVietnam();
  selectDay(now);
  if (!pendingNavigation) restoreRoute();
  window.scrollTo(0, 0);
}

async function openAccount() {
  clearSession('Đang mở tài khoản…');
  const me = await request('me');
  username = me.username;
  if (!me.workspace) return storageNotice(username);
  try {
    return await request('timeline');
  } catch (error) {
    if (error.code !== 'storage_unavailable') throw error;
    showRetry('Hãy thử lại hoặc liên hệ quản trị viên để khôi phục dữ liệu. Chỉ xóa lịch nếu bạn muốn bắt đầu lại. Không thể hoàn tác.',
      'Không đọc được lịch đã lưu', true);
  }
}

function authenticate(route, name, password, profile) {
  run(async () => {
    await enter(route, name, password);
    pendingProfile = profile;
    return openAccount();
  }, opened);
}

function boot() {
  run(async () => {
    const [auth, options] = await Promise.all([request('auth'), request('profile-options')]);
    service = {...auth, options};
    if (!service.accounts) forgetLogin();
    if (!service.accounts || parseRoute(location.hash, now)?.demo) return openDemo(false);
    if (loggedIn()) return openAccount();
    entry(location.hash === '#register', '', true);
  }, opened);
}

function confirmClearing() {
  show('Xóa lịch', `<form class="stack"><p>Mọi công việc từ trường cùng nội dung thông báo và lịch sử sẽ bị xóa. Không thể hoàn tác.</p>
    <p>Hồ sơ, liên kết lịch và các máy tính đã kết nối được giữ lại. Sự kiện cá nhân vẫn ở trong thẻ này.</p>
    <p class="hint">Công việc có thể xuất hiện lại khi bạn hoặc chương trình theo dõi trường gửi lại thông báo. Email đã gửi từ máy tính kết nối sẽ không tự gửi lại.</p>
    <p class="alert" role="alert"></p>
    <div class="actions">${btn('close', 'Hủy', 'box')}<button class="trash">Xóa lịch</button></div></form>`);
  el('dialog form').onsubmit = event => {
    event.preventDefault();
    run(() => request('events', 'DELETE'), () => {
      overrides.clear();
      expandedNotices.clear();
      dialog.close();
      render();
      notify('Đã xóa lịch. Hồ sơ của bạn được giữ lại.');
    }, true);
  };
}
function confirmDeletion(account) {
  const label = account ? 'Xóa tài khoản' : 'Xóa toàn bộ dữ liệu';
  show(label, `<form class="stack"><p>${account ? 'Tài khoản và mọi phiên đăng nhập sẽ bị xóa.' : 'Tài khoản vẫn được giữ lại.'}
    Lịch, thông báo, lịch sử, hồ sơ, liên kết lịch và kết nối với các máy tính sẽ bị xóa. Không thể hoàn tác.</p>
    ${account ? '<label class="field">Nhập lại mật khẩu<input type="password" autocomplete="current-password" name="password" required maxlength="128"></label>' : ''}
    <p class="alert" role="alert"></p>
    <div class="actions">${btn('close', 'Hủy', 'box')}<button class="trash">${label}</button></div></form>`);
  const form = el('dialog form');
  form.onsubmit = event => {
    event.preventDefault();
    const password = form.elements.password?.value;
    form.reset();
    run(() => account ? request('me', 'DELETE', {password}) : request('workspace', 'DELETE'), () => {
      if (account) {
        forgetLogin();
        entry(false, 'Đã xóa tài khoản.');
      } else {
        rememberSeen(0);
        clearSession();
        storageNotice(username);
      }
    });
  };
}
function showDay(day) {
  reviewOpen = false;
  selectDay(day);
  page = 0;
  if (innerWidth <= 760) view = 2;
  dialog.close();
  navigate(!!parseRoute(location.hash, now)?.event);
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
  }, apply, patch);
}
function resolveMerge(e, into) {
  const cmd = into ? 'merge' : 'separate';
  return run(
    () => request('events/' + e.id + '/' + cmd, 'POST', { version: e.task.version, into }),
    (next) => {
      render();
      const change = into && next.changes.findLast(c => c.event_id === into);
      openDetail(find(change?.event_id || e.id), change?.seq);
    }, true
  );
}
function checklistButton(message = '') {
  const button = el('dialog [data-act=makeChecklist]');
  if (!button) return;
  button.disabled = asking.has(dialog.dataset.event);
  el('#checklistStatus').textContent = button.disabled ? 'Đang tạo câu hỏi… Bạn có thể đóng cửa sổ này.' : message;
}

async function backgroundDetail({id, version, doc_id}, route) {
  const token = bearer();
  const checklist = route === 'checklist';
  let message = '';
  if (checklist) {
    if (asking.has(id)) return;
    asking.add(id);
    checklistButton();
  }
  try {
    const result = await request('events/' + id + '/' + route, 'POST', {version});
    if (!board || token !== bearer()) return;
    const task = board.events.find(t => t.id === id);
    if (task?.version !== version || task.doc_id !== doc_id) return;
    if (!checklist) {
      const updated = result.events.find(t => t.id === id);
      if (updated?.version !== version) return;
      task.attention = updated.attention;
      if (page !== PROFILE) render();
      return;
    }
    if (result.task.id !== id || result.task.version !== version || result.task.doc_id !== doc_id) return;
    const fields = {checklist: result.task.checklist, checklist_available: result.checklist_available,
      profile_answers: result.profile_answers};
    Object.assign(task, fields);
    Object.assign(find(id).task, fields);
    if (dialog.open && dialog.dataset.event === id && el('dialog [data-act=makeChecklist]') &&
        !busy && !el('dialog form[data-edited]')) openDetail(find(id), undefined, true);
    else message = 'Đã tạo câu hỏi. Mở lại sự kiện để xem.';
  } catch (error) {
    if (!board || error.stale) return;
    if (error.status === 401 || error.code === 'workspace_required') return expired(error);
    if (find(id)?.task?.version !== version) return;
    if (checklist) message = 'Chưa tạo được câu hỏi. Hãy thử lại.';
    else if (error.status !== 409) notify('Chưa đánh dấu được thông báo đã xem.');
  } finally {
    if (checklist && token === bearer()) {
      asking.delete(id);
      if (dialog.open && dialog.dataset.event === id) checklistButton(message);
      else if (message) notify(message);
    }
  }
}

function openDetail(e, seq, restoring = false) {
  if (!e) return;
  if (e.task && !restoring && !pendingNavigation)
    updateHistory(currentHash(e.id), !!parseRoute(location.hash, now)?.event);
  if (!restoring && e.task?.attention.length && !busy) backgroundDetail(e.task, 'seen');
  detail(e, board.changes, (route, method, values) => {
    if (route === 'checklist' && method === 'POST') return backgroundDetail(e.task, route);
    const path = 'events/' + e.id + (route ? '/' + route : '');
    return run(() => request(path, method, {version:e.task.version, ...values}), () => {
      render();
      openDetail(find(e.id));
    }, true);
  }, seq);
  dialog.dataset.event = e.id;
  if (asking.has(e.id)) checklistButton();
}
function confirmLogout() {
  show(
    'Đăng xuất?',
    '<p>Lịch trường vẫn được lưu. Sự kiện cá nhân và ghi chú trong thẻ này sẽ mất.</p>' +
    '<div class="actions">' + btn('close', 'Quay lại', 'box') + btn('signOut', 'Đăng xuất', 'primary') + '</div>'
  );
}
async function importNotice(data, form) {
  const token = bearer();
  const progress = el('dialog [role=status]');
  if (busy || importing.has(token)) {
    progress.textContent = 'Đang xử lý yêu cầu trước. Vui lòng chờ.';
    return;
  }
  importing.add(token);
  const alert = el('dialog .alert');
  if (alert) alert.textContent = '';
  progress.textContent = data.use_bamibert
    ? 'BamiBERT đang đọc thông báo. Bạn có thể đóng cửa sổ này và tiếp tục xem lịch.'
    : data.kind === 'url' ? 'Đang đọc trang…' : 'Đang thêm thông báo…';
  form.inert = true;
  try {
    const next = await request('notices', 'POST', data);
    if (token !== bearer() || !board) return;
    if (dialog.open && form.isConnected) return run(() => next, receive, true);
    if (!next.changed.length) return notify('Không có thay đổi mới');
    refreshAfterImport = true;
    checkChanges();
    notify('Đã nhập thông báo. Xem kết quả trong Hộp tin.');
  } catch (error) {
    if (!board || error.stale || (token !== bearer() && error.status !== 401)) return;
    if (dialog.open && form.isConnected) return run(() => Promise.reject(error));
    if (error.status === 401 || error.code === 'workspace_required') return expired(error);
    notify(error.code === 'extraction_timeout' ? extractionTimeout : 'Chưa thể nhập thông báo. Vui lòng thử lại.');
  } finally {
    importing.delete(token);
    form.inert = false;
    progress.textContent = '';
  }
}
function receive(next) {
  const task = next.events.find((t) => t.id === next.changed.at(-1));
  reset();
  dialog.close();
  if (task && anchor(task)) selectDay(anchor(task) + 'T00:00:00');
  page = 1;
  navigate();
  notify(task ? 'Đã cập nhật Hộp tin' : 'Không có thay đổi mới');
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
  if (cmd === 'close') return dialog.close();
  if (cmd === 'retry') {
    if (!retrySaved) return boot();
    return run(async () => ({...await request('timeline'), changed: retrySaved.changed}), retrySaved.success);
  }
  if (cmd === 'login' || cmd === 'register' || cmd === 'restart' || cmd === 'start') {
    if (board && !confirm('Rời phiên này và bỏ dữ liệu mẫu, sự kiện cá nhân và ghi chú trong thẻ?')) return;
    if (cmd === 'login' || cmd === 'register') return leaveDemo('#' + cmd, true);
    const restart = !!board;
    return run(async () => {
      const next = await openDemo(cmd === 'start');
      clearSession('Đang mở lịch mẫu…');
      if (!pendingNavigation) updateHistory(viewHash({page: 0, demo: true, cursor: todayInVietnam()}), restart);
      return next;
    }, opened);
  }
  if (cmd === 'accept') return run(async () => {
    const initial = await request('workspace', 'PUT', {terms_version: service.terms_version});
    if (!pendingProfile) return initial;
    const profile = pendingProfile;
    pendingProfile = null;
    try {
      return await request('profile', 'PUT', profile);
    } catch (error) {
      if (error.status === 401 || error.code === 'workspace_required') throw error;
      notify('Đã tạo lịch. Chưa lưu được hồ sơ, hãy cập nhật ở mục tài khoản.');
      return initial;
    }
  }, next => {
    opened(next);
    if (oldKey() && !next.calendar && !next.events.length) workspace(next, run, render, true);
  }, true);
  if (cmd === 'logout') return confirmLogout();
  if (cmd === 'signOut') return run(logout, () => entry(false, 'Đã đăng xuất.'));
  if (cmd === 'deleteAccount' || cmd === 'deleteData') return confirmDeletion(cmd === 'deleteAccount');
  if (!board) return;
  if (cmd === 'copyToken') return run(copyToken, () => notify('Đã sao chép mã truy cập'));
  if (cmd === 'mailAgents') return run(() => mailAgents(run, service));
  if (cmd === 'clearCalendar')
    return dirty ? notify('Hãy lưu hồ sơ trước khi xóa lịch.') : confirmClearing();
  if (cmd === 'sync') {
    if (dirty) return notify('Hãy lưu hồ sơ trước khi đồng bộ.');
    return workspace(board, run, render);
  }
  if (cmd === 'chooseMerge') {
    chooseMerge(e, events, (into) => resolveMerge(e, into));
    dialog.dataset.event = e.id;
    return;
  }
  if (cmd === 'merge') return resolveMerge(e, e.task.suggestion.event_id);
  if (cmd === 'separate') return resolveMerge(e);
  if (cmd === 'change') {
    const id = board.changes.find((c) => c.seq === i).event_id;
    return openDetail(find(id) || events.find((v) => v.task?.merged.includes(id)), i);
  }
  if (cmd === 'source') return sourceEvents(events, i);
  if (cmd === 'schools') return run(() => schoolNotices(importNotice, board));
  if (cmd === 'addNotice') return addNotice(importNotice, board);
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
  if (cmd === 'receive') return run(() => request('watchers/' + arg + '/poll', 'POST'), receive, true);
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
      }, true
    );
  if (['manual', 'email', 'sample', 'backMail'].includes(cmd)) return;
  if (cmd === 'account') {
    if (page === PROFILE) return;
    previousPage = page;
    previousScroll = window.scrollY;
    page = PROFILE;
    navigate();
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
    if (!dirty) return leaveAccount(destination, cmd === 'back');
    return show(
      'Bỏ thay đổi chưa lưu?',
      `<p>Hồ sơ và yêu cầu đã lưu sẽ được giữ nguyên.</p><div class="actions">${btn('discard:' + destination, 'Bỏ thay đổi', 'box')}${btn('close', 'Tiếp tục sửa', 'primary')}</div>`
    );
  }
  if (cmd === 'add')
    return createEvent(cursor, board, importNotice, (entries) => {
      personal.push(...entries);
      reset();
      showDay(entries[0].day);
      notify('Đã thêm ' + entries.length + ' hoạt động trong thẻ này');
    });
  if (cmd === 'remove') return removeEvent(e);
  if (cmd === 'removeTask' && confirm('Xóa công việc cùng bằng chứng và lịch sử? Không thể hoàn tác.'))
    return run(() => request('events/' + e.id + '?version=' + e.task.version, 'DELETE'), () => {
      dialog.close();
      overrides.delete(e.id);
      render();
    }, true);
  if (cmd === 'removeTask') return;
  if (cmd === 'edit' || cmd === 'addDate') {
    if (cmd === 'addDate') addDate(e, saveEdit);
    else reviewMail(e, saveEdit);
    dialog.dataset.event = e.id;
    return;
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
      if (view === 1 || view === 2) browsedMonth = null;
      break;
    case 'move':
      if (view === 1 || view === 2) selectDay(plus(cursor, i * (view === 1 ? 7 : 1)));
      else {
        const month = browsedMonth ?? cursor;
        browsedMonth = new Date(month.getFullYear(), month.getMonth() + i, 1);
      }
      break;
    case 'now':
      selectDay(now);
      break;
    case 'day':
    case 'more':
      selectDay(i);
      if (cmd === 'more' || innerWidth <= 760) view = 2;
      break;
    case 'reset':
      reset();
      break;
  }
  navigate();
  if (cmd === 'page') window.scrollTo(0, 0);
  if (cmd === 'day' && view === 2) window.scrollTo(0, 0);
  else el('[data-act="' + b.dataset.act + '"]')?.focus({ preventScroll: true });
});
document.addEventListener('input', (ev) => {
  const draft = ev.target.closest('dialog form');
  if (draft) draft.dataset.edited = 'true';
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
    leaveAccount(previousPage, true);
    notify(loggedIn() ? 'Đã lưu hồ sơ. Ghi chú chỉ ở thẻ này.' : 'Đã lưu hồ sơ và ghi chú trong phiên');
  };
  if (Object.keys(profile).every((key) => profile[key] === board.profile[key])) save();
  else run(() => request('profile', 'PUT', profile), save, true);
});
dialog.addEventListener('close', () => {
  if (dialog.open) return;
  dialog.replaceChildren();
  if (refreshAfterImport) checkChanges();
  if (board && !pendingNavigation && parseRoute(location.hash, now)?.event) {
    if (history.state?.previous === currentHash()) history.back();
    else updateHistory(currentHash(), true);
  }
});
document.addEventListener('keydown', (ev) => {
  if (!board || busy || ev.defaultPrevented) return;
  if (ev.target.matches('.grid .date')) {
    const delta = { ArrowLeft: -1, ArrowRight: 1, ArrowUp: -7, ArrowDown: 7 }[ev.key];
    if (delta || ev.key === 'Enter') {
      ev.preventDefault();
      const day = new Date(Number(ev.target.dataset.act.split(':')[1]));
      selectDay(delta ? plus(day, delta) : day);
      if (!delta) view = 2;
      navigate();
      el(delta ? '.grid .pick .date' : '[data-act="view:2"]')?.focus();
      return;
    }
  }
  if (ev.key === '/' && page !== PROFILE && !dialog.open && !ev.target.matches('input,select,textarea')) {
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
    (automatic || refreshAfterImport) &&
    !document.hidden &&
    !busy &&
    !dialog.open &&
    page !== PROFILE &&
    (refreshAfterImport || Date.now() - lastActivity < idleLimit)
      ? board
      : null,
  async read(path, changes) {
    const previous = board;
    const data = await request(path, 'GET', undefined, AbortSignal.timeout(10000));
    if (path !== 'timeline' || previous !== board) return data;
    return expandBoard(data, changes ? previous : null, changes);
  },
  update(next, after) {
    refreshAfterImport = false;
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
    if (error.status === 401 || error.code === 'workspace_required') return expired(error);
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
    if (board && page === 0) {
      updateHistory(currentHash(dialog.open ? dialog.dataset.event : null), true);
      render();
    }
  }
}, 15000);
boot();
