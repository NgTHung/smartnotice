import { bamibertNotice, show, btn, icon, el, dialog, days } from './ui.js';
import { pad, weekday, plus, fmt, iso, localDate } from './model.js';
import { bindPickers, lastYear } from './picker.js';
const maxMail = 525000;
let serial = 0;
function readDraft(text) {
  const lines = text
    .split(/\r?\n/)
    .map((s) => s.trim())
    .filter(Boolean);
  const field = (re) =>
    lines
      .find((l) => re.test(l))
      ?.replace(re, '')
      .trim() || '';
  const title = field(/^(tiêu đề|subject|sự kiện|tên sự kiện)\s*:\s*/i) || lines[0] || '';
  const action = field(/^(hoạt động chính|hoạt động|nội dung)\s*:\s*/i);
  const place = field(/^(vị trí|địa điểm|location)\s*:\s*/i);
  const dates = [...text.matchAll(/\b(\d{1,2})[/-](\d{1,2})[/-](\d{4})\b/g)];
  let date = '';
  if (dates.length === 1) {
    const [, d, m, y] = dates[0],
      s = y + '-' + pad(m) + '-' + pad(d);
    if (iso(localDate(s)) === s) date = s;
  }
  const times = [
    ...text.matchAll(
      /\b([01]?\d|2[0-3])[:h]([0-5]\d)\s*(?:-|–|đến)\s*([01]?\d|2[0-3])[:h]([0-5]\d)\b/gi
    ),
  ];
  const t = times.length === 1 ? times[0] : null;
  return {
    title,
    action,
    place,
    date,
    from: t ? pad(t[1]) + ':' + t[2] : '',
    to: t ? pad(t[3]) + ':' + t[4] : '',
  };
}
function importedNotice(body) {
  const draft = readDraft(body);
  const date = draft.date ? body.match(/\b\d{1,2}[/-]\d{1,2}[/-]\d{4}\b/)?.[0] : '';
  return {
    subject: draft.title,
    body,
    highlights: [draft.action, date, draft.place, draft.from, draft.to],
  };
}
function plainMail(raw) {
  const parts = raw.replaceAll('\r\n', '\n').split('\n\n');
  if (parts.length < 2) throw Error();
  const head = parts.shift();
  if (
    /^content-type:\s*(?!\s*text\/plain)\S/im.test(head) ||
    /^content-transfer-encoding:\s*(base64|quoted-printable)/im.test(head) ||
    /^content-disposition:\s*attachment/im.test(head)
  )
    throw Error();
  const subject = head.match(/^Subject:[ \t]*(.+)$/im)?.[1];
  const body = parts.join('\n\n').trim();
  if (!body || body.includes('\uFFFD')) throw Error();
  return (subject && !subject.includes('=?') ? 'Tiêu đề: ' + subject + '\n' : '') + body;
}
// The server reads raw MIME bytes, so pasted text gets the headers that an exported mail has.
function mailBytes(text) {
  return new TextEncoder().encode('Content-Type: text/plain; charset=utf-8\nContent-Transfer-Encoding: 8bit\n\n' + text);
}
function base64(bytes) {
  let binary = '';
  for (const byte of bytes) binary += String.fromCharCode(byte);
  return btoa(binary);
}
export function createEvent(cursor, board, submit, add) {
  const server = board.bamibert_available;
  const initial = cursor.getFullYear() >= 1900 && cursor.getFullYear() <= lastYear ? iso(cursor) : '';
  const exampleMail = server
    ? `Kính gửi sinh viên,\n\nSinh viên khóa 2024 đăng ký học phần trên Cổng thông tin đào tạo trước ngày ${fmt(plus(cursor, 7))}.\n\nTrân trọng.`
    : `Tiêu đề: Buổi thực hành\nHoạt động chính: Thực hành nhóm\nThời gian: ${fmt(cursor)}, 13:30 - 15:00\nVị trí: Phòng học`;
  show(
    'Thêm sự kiện',
    `<div class="stack"><div class="segments">
 ${btn('manual', 'Tự nhập', 'on')}${btn('email', icon('mail') + 'Từ email')}</div>
 <form id="email" class="stack" hidden>
 <label class="field">Nội dung email<textarea class="input" name="mail" rows="6" required placeholder="Dán email hoặc dùng thư mẫu"></textarea></label>
 <div class="spread"><small>Chỉ dùng thư bạn được phép xử lý.</small>${btn('sample', 'Dùng thư mẫu', 'link')}</div>
 <label class="field">Hoặc chọn tệp .eml<input type="file" accept=".eml,message/rfc822" name="file"></label>
 ${server ? `<small>Máy chủ lọc thông tin cá nhân trong thư trước khi trích xuất. ${bamibertNotice(board)}</small>
 <label class="side"><input type="checkbox" name="consent" required>Tôi được phép xử lý thư này và đồng ý gửi như trên</label>`
   : '<small>Chỉ hỗ trợ thư văn bản thuần UTF-8. Khi lưu, nội dung thư được giữ trong thẻ này để bạn đối chiếu.</small>'}
 <p role="alert" class="alert"></p><button class="primary">${server ? 'Đọc email và thêm vào lịch' : 'Xem trước sự kiện'}</button>
 <p role="status"></p></form>
 <form id="create" class="stack">
 <div id="review" hidden><small>Kiểm tra thông tin gợi ý và điền những chỗ còn thiếu.</small>${btn('backMail', 'Sửa nội dung email', 'link')}</div>
 <label class="field">Tên sự kiện<input name="title" placeholder="Ví dụ Cơ sở dữ liệu" required></label>
 <label class="field">Hoạt động chính<input name="action" placeholder="Ví dụ Thực hành truy vấn SQL" required></label>
 <div class="pair"><label class="field">Ngày<input name="date" type="date" min="1900-01-01" max="${lastYear}-12-31" required value="${initial}"></label>
 <label class="side"><input type="checkbox" name="allDay">Cả ngày</label></div>
 <div class="pair" id="hours"><label class="field">Bắt đầu<input type="time" name="from" required></label>
 <label class="field">Kết thúc<input type="time" name="to" required></label></div>
 <label class="field">Vị trí<input name="place" placeholder="Phòng học hoặc địa chỉ trực tuyến"></label>
 <div class="pair"><label class="field">Lặp lại<select name="repeat"><option value="">Không lặp</option><option value="weekly">Hằng tuần</option></select></label>
 <label class="field" hidden id="last">Đến hết ngày<input name="until" type="date" max="${lastYear}-12-31"></label></div>
 <small>Lịch cá nhân chỉ lưu trong thẻ này và mất khi tải lại hoặc kết thúc phiên.</small><small id="summary" hidden></small><p role="alert" class="alert"></p>
 <div class="actions">${btn('close', 'Hủy', 'box')}<button class="primary">Lưu vào lịch</button></div>
 </form></div>`
  );
  const f = el('#create'),
    m = el('#email'),
    review = el('#review'),
    err = f.querySelector('.alert'),
    mailErr = m.querySelector('.alert');
  const refreshPickers = bindPickers(f);
  const field = (k) => f.elements.namedItem(k);
  let manual = null,
    fromMail = false;
  function switchTab(email, preview = false) {
    f.hidden = email && !preview;
    m.hidden = !f.hidden;
    review.hidden = !preview;
    dialog.querySelector('[data-act=manual]').classList.toggle('on', !email);
    dialog.querySelector('[data-act=email]').classList.toggle('on', email);
    if (email && !fromMail)
      manual = Object.fromEntries(
        ['title', 'action', 'place', 'date', 'from', 'to', 'repeat', 'until']
          .map((k) => [k, field(k).value])
          .concat([['allDay', f.allDay.checked]])
      );
    if (!email && fromMail && manual) {
      for (const [key, value] of Object.entries(manual))
        if (key === 'allDay') f.allDay.checked = value;
        else field(key).value = value;
    }
    fromMail = email;
    err.textContent = '';
    sync();
  }
  function sync() {
    el('#hours').hidden = f.allDay.checked;
    f.from.disabled = f.to.disabled = f.allDay.checked;
    const weekly = f.repeat.value === 'weekly';
    el('#last').hidden = !weekly;
    f.until.disabled = !weekly;
    f.until.required = weekly;
    f.until.min = f.date.value;
    refreshPickers();
    const summary = el('#summary');
    summary.hidden = !weekly || !f.date.value;
    if (!summary.hidden) {
      const date = localDate(f.date.value);
      summary.textContent =
        'Mỗi ' + days[weekday(date)].toLowerCase() + ' kể từ ' + fmt(date) + '.';
    }
  }
  dialog.querySelector('[data-act=manual]').onclick = () => switchTab(false);
  dialog.querySelector('[data-act=email]').onclick = () => switchTab(true);
  dialog.querySelector('[data-act=backMail]').onclick = () => switchTab(true);
  dialog.querySelector('[data-act=sample]').onclick = () => {
    m.file.value = '';
    m.mail.required = true;
    m.mail.value = exampleMail;
    mailErr.textContent = '';
  };
  m.file.onchange = async () => {
    const file = m.file.files[0];
    m.mail.required = !file || !server;
    if (!file) return;
    mailErr.textContent = '';
    m.mail.value = '';
    if (server) return;
    try {
      if (file.size > maxMail) throw Error();
      const body = plainMail(await file.text());
      if (file === m.file.files[0]) m.mail.value = body;
    } catch {
      mailErr.textContent = 'Không đọc được tệp này. Hãy dán phần văn bản của email.';
    }
  };
  async function sendMail() {
    const file = m.file.files[0];
    if (file?.size > maxMail) {
      mailErr.textContent = 'Thư vượt quá 525 kB. Hãy dán phần văn bản của email.';
      return;
    }
    let bytes;
    try {
      bytes = file ? new Uint8Array(await file.arrayBuffer()) : mailBytes(m.mail.value);
    } catch {
      mailErr.textContent = 'Không đọc được tệp này. Hãy dán phần văn bản của email.';
      return;
    }
    submit({kind: 'email', eml: base64(bytes), consent_ref: 'dashboard', use_bamibert: true}, m);
  }
  m.mail.oninput = () => {
    m.file.value = '';
    m.mail.required = true;
  };
  m.onsubmit = (ev) => {
    ev.preventDefault();
    if (server && m.file.files[0]) return sendMail();
    if (!m.mail.value.trim()) {
      mailErr.textContent = 'Vui lòng nhập nội dung thư.';
      return;
    }
    if (server) return sendMail();
    const draft = readDraft(m.mail.value);
    f.reset();
    for (const [key, value] of Object.entries(draft)) field(key).value = value;
    switchTab(true, true);
  };
  f.onchange = sync;
  sync();
  f.onsubmit = (ev) => {
    ev.preventDefault();
    const data = Object.fromEntries(new FormData(f)),
      title = data.title.trim(),
      action = data.action.trim();
    if (!title || !action) {
      err.textContent = 'Nhập tên sự kiện và hoạt động chính.';
      return;
    }
    if (!data.allDay && data.to <= data.from) {
      err.textContent = 'Giờ kết thúc phải sau giờ bắt đầu trong cùng ngày.';
      return;
    }
    const first = localDate(data.date),
      last = data.repeat ? localDate(data.until) : first;
    if (last < first) {
      err.textContent = 'Ngày cuối không được trước ngày đầu.';
      return;
    }
    const series = data.repeat ? 'series-' + serial : null;
    const source = fromMail ? importedNotice(m.mail.value) : null;
    const entries = [];
    for (let day = first; day <= last; day = plus(day, 7)) {
      if (entries.length >= 520) {
        err.textContent = 'Hãy chia chuỗi thành từng đợt tối đa 520 buổi.';
        return;
      }
      entries.push({
        id: 'local-' + serial++,
        notice: source,
        day,
        cat: data.repeat ? 0 : 3,
        src: fromMail ? 3 : 2,
        title,
        short: title,
        action,
        where: data.place.trim(),
        from: data.from,
        to: data.to,
        done: false,
        series,
        until: last,
      });
    }
    add(entries);
  };
}
