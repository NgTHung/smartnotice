const pad = (n) => String(n).padStart(2, '0'),
  dm = (d) => pad(d.getDate()) + '/' + pad(d.getMonth() + 1);
const fmt = (d) => dm(d) + '/' + d.getFullYear(),
  weekday = (d) => (d.getDay() + 6) % 7;
function plus(d, n) {
  const date = new Date(d);
  date.setDate(date.getDate() + n);
  return date;
}
const esc = (s) =>
  String(s)
    .replaceAll('&', '&amp;')
    .replaceAll('<', '&lt;')
    .replaceAll('>', '&gt;')
    .replaceAll('"', '&quot;');
const iso = (d) =>
  String(d.getFullYear()).padStart(4, '0') + '-' + pad(d.getMonth() + 1) + '-' + pad(d.getDate());
const localDate = (value) => new Date(value + 'T00:00:00');
export function todayInVietnam(instant = new Date()) {
  const date = new Intl.DateTimeFormat('sv-SE', { timeZone: 'Asia/Ho_Chi_Minh' }).format(instant);
  return localDate(date);
}
const vietnamTime = new Intl.DateTimeFormat('vi-VN', {
  timeZone: 'Asia/Ho_Chi_Minh',
  hour: '2-digit',
  minute: '2-digit',
  day: '2-digit',
  month: '2-digit',
  year: 'numeric',
});
export function timestamp(value) {
  return vietnamTime.format(new Date(value));
}

export function accountInputError(accounts, username, password, confirmation) {
  if (username !== undefined) {
    if (!/^[a-z0-9._-]{3,32}$/.test(username))
      return ['username', 'Dùng 3–32 ký tự gồm chữ cái a–z, chữ số, dấu chấm, gạch dưới hoặc gạch ngang.'];
    if (accounts.some((a) => a.username === username))
      return ['username', 'Tên đăng nhập này đã được sử dụng.'];
  }
  const length = [...password].length;
  if (length < 12 || length > 128) return ['password', 'Mật khẩu phải có từ 12 đến 128 ký tự.'];
  if (password !== confirmation) return ['confirmation', 'Mật khẩu xác nhận chưa khớp.'];
  return null;
}

export function sourceSummary(board, source) {
  const tasks = board.events.filter((task) => task.source === source);
  const sample = tasks.filter((task) => task.synthetic).length;
  const last = board.changes.findLast(
    (change) =>
      change.after.source === source && ['created', 'revised', 'merged'].includes(change.kind)
  );
  return {
    sample,
    imported: tasks.length - sample,
    last: last?.at,
    pending: board.pending_feeds.filter((kind) => kind === source).length,
  };
}

export const verdicts = ['APPLIES', 'UNCLEAR', 'NOT_APPLIES'];
export const result = (e) => (e.task ? verdicts.indexOf(e.task.decision.label) : -1);
export const statusText = { open: 'Chưa xong', done: 'Đã xong', cancelled: 'Đã hủy' };
export const dateKeys = { deadline: 'due', event: 'event_date', start: 'start' };
export const anchor = (task) => task.due || task.event_date || task.start;
export const schoolStatus = {
  scheduled: 'Theo lịch',
  postponed: 'Trường tạm hoãn',
  cancelled: 'Trường đã hủy',
};
export function alerts(task) {
  const names = {
    earlier: 'Dời sớm',
    later: 'Dời muộn',
    postponed: 'Tạm hoãn',
    cancelled: 'Đã hủy',
    resumed: 'Tiếp tục',
    removed: 'Đã bỏ ngày',
    edit_overridden: 'Trường đã thay đổi ngày bạn sửa',
  };
  return (task.attention || []).map((k) => names[k]).join(' · ');
}
export function canMerge(source, target) {
  if (!source || !target || source.id === target.id) return false;
  const streams = new Set([source.stream, ...source.merged_streams]);
  return ![target.stream, ...target.merged_streams].some((stream) => streams.has(stream));
}

export function schoolEvent(task, override, tasks) {
  if (task.suggestion && tasks) {
    const id = task.suggestion.event_id;
    const target = tasks.find((t) => t.id === id || t.merged.includes(id));
    const suggestion = canMerge(task, target) ? { event_id: target.id, action: target.action } : null;
    task = { ...task, suggestion };
  }
  const title = task.action;
  const date = anchor(task);
  const kind = task.due
    ? 'deadline'
    : task.event_date
      ? 'event'
      : task.start
        ? 'start'
        : 'deadline';
  const fields = override?.doc === task.doc_id ? override.fields : null;
  return {
    id: task.id,
    task,
    notice: { subject: task.action },
    title,
    short: title,
    action: title,
    kind,
    day: date ? localDate(date) : null,
    src: task.source === 'web' ? 0 : 1,
    cat: 0,
    who: task.audience.join(', '),
    where: task.channel.join(' · '),
    condition: task.conditions.join(' · '),
    done: task.status !== 'open',
    ...(fields && (!fields.kind || task[dateKeys[fields.kind]] === iso(fields.day)) ? fields : {}),
  };
}
export function evidence(task) {
  const points = Array.from(task.text);
  let cursor = 0,
    html = '';
  for (const span of [...task.spans].sort((a, b) => a.start - b.start)) {
    if (
      span.start < 0 ||
      span.end > points.length ||
      span.start >= span.end ||
      points.slice(span.start, span.end).join('') !== span.text
    )
      return esc(task.text) + '<p class="alert">Cần kiểm tra vị trí trích dẫn.</p>';
    if (span.end <= cursor) continue;
    html +=
      esc(points.slice(cursor, span.start).join('')) +
      '<mark class="' +
      (span.label === 'TIME' ? 'dateMark' : 'factMark') +
      '">' +
      esc(points.slice(Math.max(cursor, span.start), span.end).join('')) +
      '</mark>';
    cursor = span.end;
  }
  return html + esc(points.slice(cursor).join(''));
}
export function reviewQueue(events) {
  const groups = new Map();
  for (const e of events) {
    if (e.src !== 1 || result(e) !== 1 || e.corrected || e.done) continue;
    if (!groups.has(e.task.doc_id)) groups.set(e.task.doc_id, []);
    groups.get(e.task.doc_id).push(e);
  }
  return [...groups.values()].sort(
    (a, b) => Math.min(...a.map((e) => +e.day)) - Math.min(...b.map((e) => +e.day))
  );
}
function timeLabel(e) {
  if (e.src >= 2) return e.from ? e.from + ' – ' + e.to : 'Cả ngày';
  if (e.task?.source_status && e.task.source_status !== 'scheduled')
    return schoolStatus[e.task.source_status];
  if (!e.day) return '';
  if (e.kind === 'start') return 'Bắt đầu' + (e.from ? ' · ' + e.from : '');
  if (e.kind === 'event') return e.from ? e.from + (e.to ? ' – ' + e.to : '') : 'Chưa rõ giờ';
  return e.from ? 'Hạn lúc ' + e.from : 'Hạn chót';
}
export { pad, dm, fmt, weekday, plus, esc, iso, localDate, timeLabel };
