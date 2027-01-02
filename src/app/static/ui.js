import { esc, result } from './model.js';
const paths = {
  edit: 'M4 16l12-12a2.9 2.9 0 0 1 4 4L8 20l-5 1zM14 6l4 4',
  bin: 'M3 6h18M9 6V3h6v3M6 6l1 14q0 1 1 1h8q1 0 1-1l1-14M10 10v7m4-7v7',
  plus: 'M12 5v14M5 12h14',
  pin: 'M19 10c0 5-7 12-7 12S5 15 5 10a7 7 0 1 1 14 0M14.5 10a2.5 2.5 0 1 1-5 0 2.5 2.5 0 1 1 5 0',
  repeat: 'M6 6h14l-3-3m3 3-3 3M4 13V9q0-3 3-3m11 12H4l3 3m-3-3 3-3m13-4v4q0 3-3 3',
  calendar:
    'M6 5h12q3 0 3 3v10q0 3-3 3H6q-3 0-3-3V8q0-3 3-3M7 3v4m10-4v4M3 10h18M8 14h.2m3.8 0h.2m3.8 0h.2M8 17h.2m3.8 0h.2',
  inbox: 'M3 12l4-8h10l4 8v6a2 2 0 0 1-2 2H5a2 2 0 0 1-2-2zM3 12h5l2 3h4l2-3h5',
  sources:
    'M4 5h16a1 1 0 0 1 1 1v3a1 1 0 0 1-1 1H4a1 1 0 0 1-1-1V6a1 1 0 0 1 1-1M4 14h16a1 1 0 0 1 1 1v3a1 1 0 0 1-1 1H4a1 1 0 0 1-1-1v-3a1 1 0 0 1 1-1M7 7.5h1M7 16.5h1',
  user: 'M16 8a4 4 0 1 1-8 0 4 4 0 1 1 8 0M4 21v-1q0-5 8-5t8 5v1',
  web: 'M22 12a10 10 0 1 1-20 0 10 10 0 1 1 20 0M2 12h20M12 2q-8 10 0 20 8-10 0-20',
  mail: 'M5 5h14q2 0 2 2v10q0 2-2 2H5q-2 0-2-2V7q0-2 2-2M3 7l9 6 9-6',
  cloud: 'M7 19H6a5 5 0 0 1-1-10 7 7 0 0 1 13-1 5.6 5.6 0 0 1 0 11h-1M9 15l2 2 5-5',
  search: 'M17 10.5a6.8 6.8 0 1 1-13.6 0 6.8 6.8 0 1 1 13.6 0M16 16l5 5',
  bell: 'M5 11a7 7 0 1 1 14 0q0 4 2 6H3q2-2 2-6M10 20q2 2 4 0M12 2v2',
  left: 'M14.5 6L8.5 12l6 6',
  right: 'M9.5 6l6 6-6 6',
  down: 'M6 9l6 6 6-6',
  close: 'M6 6l12 12M6 18L18 6',
  filter:
    'M3 7h3m4 0h11M3 17h11m4 0h3M10 7a2 2 0 1 1-4 0 2 2 0 1 1 4 0M18 17a2 2 0 1 1-4 0 2 2 0 1 1 4 0',
  book: 'M12 6Q8 3 2 5v14q6-2 10 1 4-3 10-1V5Q16 3 12 6v14',
  award: 'M18 9a6 6 0 1 1-12 0 6 6 0 1 1 12 0M8 14l-1 8 5-3 5 3-1-8',
  wallet: 'M20 9V7H6a2 2 0 0 1 0-4h11v4M4 5v14q0 2 2 2h14v-5m1-5h-5a2.5 2.5 0 0 0 0 5h5z',
  open: 'M14 4h6v6m0-6-9 9M18 13v5q0 2-2 2H6q-2 0-2-2V8q0-2 2-2h5',
  flag: 'M5 22V4c5-5 9 5 15 0v10c-6 5-10-5-15 0',
  question:
    'M21 12a9 9 0 1 1-18 0 9 9 0 1 1 18 0M9.5 9a2.6 2.6 0 1 1 4 2.3q-1.5.8-1.5 2.2M12 16.6v.1',
  check: 'M4 12l5 5L20 6',
  arrow: 'M4 12h16m-6-6 6 6-6 6',
  clock: 'M21 12a9 9 0 1 1-18 0 9 9 0 1 1 18 0M12 7v5l3 2',
};
const icon = (name) =>
  '<svg class="i" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><path d="' +
  paths[name] +
  '"/></svg>';
const logo = `<svg viewBox="0 0 36 36" aria-hidden="true"><rect x="1" y="2" width="34" height="33" rx="10" fill="#245de3"/><path d="M10 12h16M10 18h10M10 24h4m4-1 3 3 6-8" fill="none" stroke="white" stroke-width="2.5" stroke-linecap="round" stroke-linejoin="round"/></svg>`;
const campus = `<svg aria-hidden="true" viewBox="0 0 300 132" fill="none">
<circle cx="253" cy="49" r="26" fill="#ffd984"/>
<path d="M126 62h53q-4-7-12-6-8-15-20 0-14-2-21 6M246 37h51q-2-6-12-5-6-13-19-1-14-1-20 6M71 97h54q-7-10-21-7-7-15-20-2-7-1-13 9" fill="#fff"/>
<path d="M152 31q4-1 7 3 1-6 7-7m7-9q4-1 6 2 1-4 5-5M127 77q3-1 5 2 0-3 4-4" stroke="#628adb" stroke-width="1.5" stroke-linecap="round"/>
<path d="M0 110Q36 85 87 104T201 91Q255 64 300 79V132H0" fill="#c6dbff"/>
<path d="M0 105q62 31 130-4t170-8v39H0" fill="#9bbdf4"/>
<path d="M113 82h176v50H113z" fill="#fffdf1"/><path d="M110 84h183l-12-14H123z" fill="#507cca"/>
<path d="M116 85h174v4H116z" fill="#bdd5fb"/>
<path d="M125 96h45m63 0h46m-154 16h45m63 0h46" stroke="#6391df" stroke-width="9" stroke-dasharray="5 5"/>
<path d="M186 79V43h35v36" fill="#fffef2"/><path d="M186 46h7v31h-7m28-31h7v31h-7" fill="#a3c3f9"/>
<path d="M183 45l20-21 21 21z" fill="#235db9"/><path d="M203 24l21 21h-7z" fill="#173f95"/>
<path d="M203 26V9" stroke="#2053a8" stroke-width="1.6"/><path d="M204 9l15 4-15 5" fill="#f56a51"/>
<circle cx="203.5" cy="57" r="8" fill="white" stroke="#305eb0" stroke-width="2"/>
<path d="M203 52v5l4 1" stroke="#305eb0" stroke-width="1.5"/>
<path d="M166 87l37-19 38 19v43h-75z" fill="#fffdec"/>
<path d="M163 87l40-20 41 20" stroke="#2957af" stroke-width="4"/>
<path d="M171 91h65v3h-65zm-2 33h68v4h-68z" fill="#618de0"/>
<path d="M179 95v28m12-28v28m25-28v28m12-28v28" stroke="#8eb3f0" stroke-width="6"/>
<path d="M198 124v-18a5.5 5.5 0 0 1 11 0v18" fill="#32599c"/>
<path d="M0 126q84-11 167 2h75l58-7v11H0" fill="#5c8ddd"/>
${[
  [15, 126, 0.85],
  [42, 128, 0.55],
  [99, 130, 0.64],
  [139, 127, 0.94],
  [265, 130, 1.2],
  [289, 125, 0.63],
]
  .map(
    ([x, y, s], i) =>
      `<g transform="translate(${x},${y}) scale(${s})"><path d="M0-50c-15 0-26 36-4 38 25 2 18-37 4-38" fill="${i % 2 ? '#447bcd' : '#649be3'}"/><path d="M0-35V0m0-19-6-7m6 1 6-6" stroke="#244da3" stroke-width="2"/></g>`
  )
  .join('')}
<path d="M0 114q14-10 27 2 14-5 19 9 17-10 23 0 13-11 24-1 10-9 26 2 10-17 24-7 15-6 22 13H0m234 0q10-20 24-11 9-11 22-4 7-11 20-9v24" fill="#2c60ba"/>
</svg>`;
const names = ['Lịch', 'Hộp tin', 'Nguồn tin'],
  navIcons = ['calendar', 'inbox', 'sources'];
const symbols = ['book', 'award', 'wallet', 'flag'];
const sources = ['Website trường', 'Email trường', 'Tự thêm', 'Email tự nhập'],
  sourceIcons = ['web', 'mail', 'user', 'mail'];
const views = ['Tháng', 'Tuần', 'Ngày', 'Danh sách'],
  labels = ['Dành cho tôi', 'Cần kiểm tra', 'Không áp dụng'];
const days = ['Thứ Hai', 'Thứ Ba', 'Thứ Tư', 'Thứ Năm', 'Thứ Sáu', 'Thứ Bảy', 'Chủ Nhật'];
const el = (s) => document.querySelector(s),
  dialog = el('dialog');
export function noticeLink(url, title, symbol = '') {
  const link = new URL(url);
  if (!['https:', 'http:'].includes(link.protocol)) return esc(title);
  return `<a href="${esc(link.href)}" target="_blank" rel="noopener noreferrer">${symbol && icon(symbol)}${esc(title)}</a>`;
}
const badge = (e) =>
  `<span class="tag ${['yes', 'maybe', 'no'][result(e)]}">${icon(['check', 'question', 'close'][result(e)])}${labels[result(e)]}</span>`;
const btn = (action, content, cls = '', label = '') =>
  `<button type="button" class="${cls}" data-act="${action}" ${label ? 'aria-label="' + esc(label) + '"' : ''}>${content}</button>`;
export function statusButtons(e) {
  return e.task.status === 'open'
    ? btn('done:' + e.id, 'Hoàn thành', 'link') + btn('cancelled:' + e.id, 'Hủy việc', 'link')
    : btn('open:' + e.id, 'Mở lại', 'link');
}
const check = (kind, i, text, checked) =>
  `<label class="side e${i}"><input type="checkbox" data-kind="${kind}" value="${i}" ${checked ? 'checked' : ''}>${text}</label>`;
const empty = (msg = 'Không có việc nào', action = 'reset', label = 'Xóa bộ lọc') =>
  `<div class="empty"><p>${msg}</p>${btn(action, label, 'link')}</div>`;
export function profileFields(options, profile = {}, required = true) {
  const rule = required ? 'required' : '';
  const field = (key, label, placeholder) => {
    const choices = options[key].map(({value, label}) =>
      `<option value="${esc(value)}" ${profile[key] === value ? 'selected' : ''}>${esc(label)}</option>`
    ).join('');
    const input = placeholder
      ? `<input name="${key}" list="${key}-options" maxlength="60" pattern=".*\\S.*"
          placeholder="${placeholder}" value="${esc(profile[key] ?? '')}" ${rule}>
         <datalist id="${key}-options">${choices}</datalist>`
      : `<select name="${key}" ${rule}>
           <option value="">${required ? 'Chọn ' + label.toLowerCase() : 'Chưa cung cấp'}</option>
           ${choices}</select>`;
    return `<label class="field">${label}${input}</label>`;
  };
  return `<label class="field">Năm nhập học<input name="cohort" type="number" inputmode="numeric"
    min="1900" max="2100" placeholder="Ví dụ 2025" value="${profile.cohort ?? ''}" ${rule}></label>
    ${field('degree_level', 'Bậc học')}
    ${field('major', 'Ngành học', 'Ví dụ Kế toán')}
    ${field('program', 'Chương trình', 'Ví dụ Đại trà')}
    ${field('status', 'Tình trạng học tập')}`;
}

function select(key, label, list, v, placeholder = 'Chưa cung cấp') {
  return `<label class="field">${label}<select name="${key}"><option value="">${placeholder}</option>${list.map((s) => `<option ${s === v ? 'selected' : ''}>${esc(s)}</option>`).join('')}</select></label>`;
}
function show(title, body) {
  el('#message').textContent = '';
  delete dialog.dataset.event;
  dialog.innerHTML = `<div class="spread"><h3 id="dialogTitle">${title}</h3>${btn('close', icon('close'), 'icon', 'Đóng')}</div>${body}`;
  if (!dialog.open) dialog.showModal();
  else dialog.querySelector('button').focus();
  dialog.scrollTop = 0;
}
// Name who reads the text before the student sends it.
export function bamibertNotice(board) {
  const hosts = {worker: 'một máy tính của nhóm SmartNotice', space: 'Hugging Face'};
  const [first, fallback] = board.bamibert_hosts.map(host => hosts[host]);
  return `Văn bản đã lọc thông tin cá nhân và ngày đăng được gửi đến ${first}.` +
    (fallback ? ` Nếu không có kết quả dùng được, chúng được gửi tiếp đến ${fallback}.` : '') +
    ` BamiBERT đọc tối đa ${board.bamibert_text_limit.toLocaleString('vi-VN')} ký tự.`;
}
export const bamibertOption = (board, checked = false) =>
  `<label class="side"><input name="use_bamibert" type="checkbox" ${board.bamibert_available ? checked ? 'checked' : '' : 'disabled'}>
    ${board.bamibert_available ? 'Dùng BamiBERT để đọc văn bản tự do' : 'Máy chủ chưa cấu hình BamiBERT'}</label>
  ${board.bamibert_available ? `<small>${bamibertNotice(board)}</small>` : ''}`;
let timeout;
function notify(text) {
  el('#message').textContent = text;
  clearTimeout(timeout);
  timeout = setTimeout(() => (el('#message').textContent = ''), 2800);
}
export {
  icon,
  logo,
  campus,
  names,
  navIcons,
  symbols,
  sources,
  sourceIcons,
  views,
  labels,
  days,
  el,
  dialog,
  badge,
  btn,
  check,
  empty,
  select,
  show,
  notify,
};
