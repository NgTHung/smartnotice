import { btn, icon, show, sources } from './ui.js';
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
 </section></div>`;
}
