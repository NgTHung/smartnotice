import { btn, el, icon, show, sources } from './ui.js';
import { request } from './api.js';
import { bindPickers } from './picker.js';
import {
  anchor,
  schoolStatus,
  alerts,
  esc,
  fmt,
  localDate,
  reviewQueue,
  sourceSummary,
  timestamp,
} from './model.js';
import { item, reviewItem } from './schedule.js';
export function inbox(events, changes) {
  const groups = reviewQueue(events);
  const count = groups.flat().length;
  const queue = groups
    .map((group) => '<div>' + group.map((e) => reviewItem(e)).join('') + '</div>')
    .join('');
  const rows = changes
    .slice()
    .reverse()
    .map((c) => {
      const date = anchor(c.after),
        prev = c.before && anchor(c.before);
      const latest =
        c.kind === 'ignored'
          ? 'Đã bỏ qua tin cũ'
          : ['postponed', 'cancelled'].includes(c.after.source_status)
            ? schoolStatus[c.after.source_status]
            : date
              ? fmt(localDate(date))
              : 'Chưa rõ ngày';
      const old = prev && prev !== date && c.kind !== 'ignored' ? fmt(localDate(prev)) + ' → ' : '';
      return btn(
        'change:' + c.seq,
        '<span class="fill"><b>' +
          esc(c.after.action) +
          '</b><small>' +
          (c.kind === 'reextracted' ? 'Trích xuất lại · ' : '') +
          old +
          latest +
          ' · ' +
          timestamp(c.at) +
          (c.alerts?.length ? ' · ' + alerts({ attention: c.alerts }) : '') +
          ' · ' +
          esc(c.after.audience.join(', ')) +
          '</small></span>' +
          icon('right'),
        'item'
      );
    });
  return `<div class="wide mailbox"><h1>Hộp tin</h1>
 ${queue ? '<section class="card attention"><div class="spread"><h2 class="row">Cần chú ý <span class="counter">' + count + '</span></h2><span>Sự kiện cần kiểm tra</span></div><div class="items">' + queue + '</div></section>' : '<section class="card row clearInbox">' + icon('check') + 'Không có sự kiện cần kiểm tra</section>'}
 ${rows.length ? '<h2 class="sectionTitle">Thay đổi gần đây</h2><div class="card list">' + rows.join('') + '</div>' : ''}
 <div class="spread"><h3>Tất cả thông báo</h3>${btn('search', icon('search') + 'Tìm kiếm', 'link')}</div><br>
 <div class="card list">${
   events
     .filter((e) => e.task)
     .map((e) => item(e))
     .join('') || '<p class="empty">Chưa có thông báo</p>'
 }</div></div>`;
}
function sourceCard(board, source, index) {
  const { imported, sample, last, pending } = sourceSummary(board, source);
  const count = imported + sample;
  return `<section class="sourceCard">
 <div class="spread"><h3 class="row">${icon(source === 'web' ? 'web' : 'mail')}${sources[index]}</h3>
 ${count ? btn('source:' + index, 'Xem ' + count + ' hoạt động' + icon('right'), 'link', 'Xem ' + count + ' hoạt động từ ' + sources[index]) : ''}</div>
 <p class="sub">${imported} hoạt động đã nhập${sample ? ' · ' + sample + ' hoạt động mẫu' : ''}</p>
 ${last ? '<small>Cập nhật gần nhất lúc ' + timestamp(last) + '</small>' : ''}
 ${pending ? btn('receive:' + source, 'Mô phỏng nhận tin (' + pending + ')', 'soft') : ''}
 </section>`;
}

export function sourceEvents(events, index) {
  show(
    sources[index],
    events
      .filter((e) => e.src === index)
      .map((e) => item(e))
      .join('')
  );
}

const schoolStates = {
  starting: 'Đang kiểm tra lần đầu',
  ok: 'Đã cập nhật',
  error: 'Không thể kết nối',
  stale: 'Chưa cập nhật được, đang hiển thị tin cũ',
  blocked: 'Trang trường không cho phép thu thập tự động',
};

function noticeLink(url, title) {
  const link = new URL(url);
  if (!['https:', 'http:'].includes(link.protocol)) return esc(title);
  return `<a href="${esc(link.href)}" target="_blank" rel="noopener noreferrer">${esc(title)}</a>`;
}

function schoolNotice(notice) {
  const facts = notice.published ? ['Ngày đăng ' + fmt(localDate(notice.published))] : [];
  if (notice.date_status === 'missing') facts.push('Thiếu ngày đăng');
  if (notice.date_status === 'conflict') facts.push('Ngày đăng mâu thuẫn');
  if (notice.date_status === 'invalid') facts.push('Có ngày không hợp lệ');
  if (notice.revision > 1) facts.push('Cập nhật ' + timestamp(notice.changed_at));
  if (notice.warnings.includes('attachment_context_review')) facts.push('Có tệp đính kèm');
  if (notice.removed) facts.push('Trường đã gỡ tin');
  return `<li>${noticeLink(notice.url, notice.title)}<br><small>${esc(facts.join(' · '))}</small></li>`;
}

export function addNotice(submit, available) {
  show('Thêm thông báo', `<form id="notice" class="stack">
    <p class="hint">Chỉ nhập thông báo web công khai hoặc dữ liệu mẫu. Nội dung có thể được gửi đến dịch vụ AI khi bạn yêu cầu tạo câu hỏi. Không dán thư riêng.</p>
    <label class="field">Mã luồng tin<input name="stream" value="course" required maxlength="64" pattern="[a-z0-9_\\-]+"></label>
    <small>Giữ nguyên mã luồng và tên hoạt động để cập nhật việc đã có.</small>
    <label class="field">Ngày đăng (nếu đã xác minh)<input name="reference_date" type="date"></label>
    <label class="side"><input name="use_bamibert" type="checkbox" ${available ? '' : 'disabled'}>
      ${available ? 'Dùng BamiBERT để đọc văn bản tự do' : 'Máy chủ chưa cấu hình BamiBERT'}</label>
    ${available ? '<small>Chỉ chọn khi dùng dữ liệu mẫu hoặc nội dung đã được duyệt để gửi đến Hugging Face. Dịch vụ nhận văn bản đã xử lý và ngày đăng.</small>' : ''}
    <label class="field">Nội dung<textarea name="text" required rows="5" maxlength="16000" placeholder="Đăng ký hội thảo | K24 | Hạn 26/12/2026 | Moodle"></textarea></label>
    <button class="primary">Thêm vào lịch</button>
    <p class="alert" role="alert"></p></form><p role="status"></p>`);
  const form = el('#notice');
  bindPickers(form);
  const {stream, text, reference_date, use_bamibert} = form.elements;
  const example = text.placeholder;
  use_bamibert.onchange = () => {
    text.maxLength = use_bamibert.checked ? 12000 : 16000;
    text.placeholder = use_bamibert.checked ? 'Sinh viên nộp hồ sơ học bổng trước ngày 25/12/2026.' : example;
  };
  form.onsubmit = event => {
    event.preventDefault();
    if (text.value.length > text.maxLength) {
      form.querySelector('.alert').textContent = 'BamiBERT nhận tối đa 12.000 ký tự.';
      return;
    }
    submit({
      kind:'web', stream:stream.value, text:text.value, reference_date:reference_date.value || null,
      ...(use_bamibert.checked && {use_bamibert:true}),
    }, form);
  };
}

export async function schoolNotices(submit) {
  const schools = await request('sources');
  const sections = await Promise.all(schools.map(async (school) => {
    const notices = await request('sources/' + encodeURIComponent(school.id) + '/notices');
    const facts = [];
    if (school.paused_until) facts.push('Tạm dừng đến ' + timestamp(school.paused_until));
    if (!school.paused_until || school.state !== 'starting') facts.push(schoolStates[school.state]);
    if (school.code) facts.push(school.code.replaceAll('_', ' '));
    if (school.last_success) facts.push('Lần cập nhật gần nhất ' + timestamp(school.last_success));
    for (const [reason, count] of Object.entries(school.skipped)) {
      facts.push('Bỏ qua ' + count + ' (' + reason.replaceAll('_', ' ') + ')');
    }
    return `<section class="stack"><h3>${noticeLink(school.listing_url, school.institution)}</h3>
      <small>${esc(facts.join(' · '))}</small>
      ${notices.length ? '<ul class="stack">' + notices.map(schoolNotice).join('') + '</ul>' : '<p>Chưa có thông báo.</p>'}</section>`;
  }));
  show('Thông báo từ trường', schools.length
    ? `<form id="readPage" class="stack">
        <label class="field">Địa chỉ thông báo từ trang trường được hỗ trợ<input name="url" type="url" maxlength="2000" required placeholder="https://"></label>
        <button class="primary">Đọc trang và thêm vào lịch</button></form><p role="status"></p>` +
      '<p class="hint">Ngày đăng chưa được xác minh. Hãy xem bài gốc trước khi sử dụng. Tin này không tự thêm vào lịch.</p>' + sections.join('')
    : '<p class="hint">Máy chủ chưa theo dõi trang thông báo nào.</p>');
  if (schools.length) el('#readPage').onsubmit = event => {
    event.preventDefault();
    submit({kind:'url', url:event.target.elements.url.value.trim()}, event.target);
  };
}

export function feeds(board, automatic, lastCheck) {
  return `<div class="wide sources"><div class="spread"><h1>Nguồn tin</h1>${btn('refresh', icon('repeat') + 'Làm mới lịch', 'box')}</div>
 <section class="card panelBox">
 <div class="spread">
 <div><label class="row"><input id="automatic" class="check" type="checkbox" ${automatic ? 'checked' : ''}>Tự cập nhật lịch</label>
 <small id="lastCheck">${esc(lastCheck)}</small></div>
 <div class="row">${btn('health', 'Kiểm tra máy chủ', 'link')}<span id="health" role="status"></span></div>
 </div>
 ${['web', 'email'].map((source, index) => sourceCard(board, source, index)).join('')}
 <div class="actions">${btn('sync', icon('calendar') + 'Đồng bộ lịch', 'box')}
 ${btn('addNotice', 'Thêm thông báo', 'box')}
 ${btn('schools', icon('web') + 'Thông báo từ trường', 'box')}
 <a href="/openapi.json" target="_blank" rel="noopener">OpenAPI ↗</a></div>
 </section></div>`;
}
