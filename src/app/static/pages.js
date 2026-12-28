import { btn, icon, el, dialog, show, sources } from './ui.js';
import { request } from './api.js';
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
import { item } from './schedule.js';
import { reasonToCheck } from './details.js';
export function inbox(events, changes) {
  const groups = reviewQueue(events);
  const queue = groups
    .map(
      (group) =>
        '<div>' +
        group
          .map((e) =>
            btn(
              (e.task.suggestion ? 'event:' : 'reviewMail:') + e.id,
              '<span class="tile">' +
                icon('mail') +
                '</span><span class="fill"><b>' +
                esc(e.title) +
                '</b><small>' +
                esc(
                  e.task.suggestion
                    ? 'Kiểm tra thông báo trùng'
                    : !e.day
                      ? 'Thiếu ngày'
                      : reasonToCheck(e)
                ) +
                '</small></span><span class="openReview">Kiểm tra' +
                icon('right') +
                '</span>',
              'item'
            )
          )
          .join('') +
        '</div>'
    )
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
          : c.after.source_status !== 'scheduled'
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
 ${queue ? '<section class="card attention"><div class="spread"><h2 class="row">Cần chú ý <span class="counter">' + groups.length + '</span></h2><span>Email cần kiểm tra</span></div><div class="items">' + queue + '</div></section>' : '<section class="card row clearInbox">' + icon('check') + 'Không có email cần kiểm tra</section>'}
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

function localWatcher() {
  if (!['localhost', '127.0.0.1'].includes(location.hostname)) return '';
  const ready = location.protocol === 'http:' && location.port === '8000';
  return `<details id="watcher" class="card panelBox"><summary>Theo dõi nguồn trên máy này</summary>
 <p class="hint">Công cụ chạy trong terminal và gửi thông báo có cấu trúc vào lịch. Chỉ dùng trang được phép thu thập hoặc thư mục .eml có sự đồng ý cho tất cả email.</p>
 <p>Trong thư mục dự án, thay các giá trị mẫu rồi chạy một trong hai lệnh sau.</p>
 <code>uv run python tools/watch.py --url https://example.invalid/notice --selector article</code>
 <code>uv run python tools/watch.py --mail "path/to/approved-eml" --consent-ref consent-001</code>
 ${ready ? '<p>Dán token khi công cụ hỏi. Token cho phép truy cập toàn bộ phiên. Không chia sẻ với người khác.</p>' + btn('copy', 'Sao chép token phiên', 'box') : '<p>Công cụ chỉ gửi tới http://127.0.0.1:8000. Mở lịch tại địa chỉ đó để lấy token của phiên tương ứng.</p>'}
 <small>Công cụ kiểm tra mỗi 60 giây. Thêm <code>--once</code> để chạy một lần hoặc nhấn Ctrl+C để dừng.</small>
 </details>`;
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

export async function schoolNotices() {
  const schools = await request('sources');
  const sections = await Promise.all(schools.map(async (school) => {
    const notices = await request('sources/' + encodeURIComponent(school.id) + '/notices');
    const facts = [schoolStates[school.state]];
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
    ? '<p class="hint">Ngày đăng chưa được xác minh. Hãy xem bài gốc trước khi sử dụng. Tin này không tự thêm vào lịch.</p>' + sections.join('')
    : '<p class="hint">Máy chủ chưa theo dõi trang thông báo nào.</p>');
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
 <div class="actions">${btn('schools', icon('web') + 'Thông báo từ trường', 'box')}
 <a href="/openapi.json" target="_blank" rel="noopener">OpenAPI ↗</a></div>
 </section>
 <details id="structured" class="card panelBox"><summary>Nhập thông báo có cấu trúc</summary><p class="hint">Chỉ dùng nội dung được phép. Dữ liệu được gửi tới máy chủ của phiên để xử lý.</p>
 ${btn('web', 'Văn bản web', 'box')} ${btn('emailImport', 'Email .eml', 'box')}</details>
 ${localWatcher()}</div>`;
}
export function importDialog(mail, ingest) {
  show(
    'Nhập thông báo',
    `<form id="import" class="stack">
 <label class="field">Mã luồng không định danh<input required name="stream" maxlength="64" pattern="[a-z0-9_\\-]{1,64}" placeholder="hoc_vu"></label>
 ${
   mail
     ? '<label class="field">Tệp .eml<input type="file" name="file" accept=".eml" required></label><small>Máy chủ nhận toàn bộ tệp, gồm tiêu đề và tệp đính kèm. Chỉ gửi email có sự đồng ý, tối đa 525.000 byte.</small><label class="field">Mã tham chiếu đồng ý không định danh<input required name="consent" maxlength="60" autocomplete="off"></label>'
     : '<label class="field">Văn bản có cấu trúc<textarea class="input" rows="5" name="text" required maxlength="16000" placeholder="Đăng ký học phần | K24, K25 | Hạn 22/12/2026 | Cổng đào tạo"></textarea></label><label class="field">Ngày đăng đã xác minh (nếu có)<input name="published" type="date"></label>'
 }
 <p class="alert" role="alert"></p><button class="primary">Nhập vào lịch</button></form>`
  );
  el('#import').onsubmit = (ev) => {
    ev.preventDefault();
    const f = ev.target,
      stream = f.stream.value;
    if (!mail)
      return ingest({
        kind: 'web',
        stream,
        text: f.text.value,
        reference_date: f.published.value || null,
      });
    ingest({ kind: 'email', stream, consent_ref: f.consent.value, eml: f.file.files[0] });
  };
}
