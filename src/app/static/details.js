import { btn, el, dialog, icon, noticeLink, days, labels, show, sources, sourceIcons, badge, statusButtons } from './ui.js';
import { bindPickers } from './picker.js';
import {
  fmt,
  esc,
  weekday,
  iso,
  timeLabel,
  localDate,
  result,
  evidence,
  verdicts,
  statusText,
  alerts,
  schoolStatus,
  dateKeys,
  dateNames,
  timestamp,
  canMerge,
} from './model.js';

export function history(change, selected = false) {
  const { before, after } = change;
  const fields = {
    action: 'Hoạt động',
    due: 'Hạn',
    start: 'Bắt đầu',
    event_date: 'Diễn ra',
    source_status: 'Trạng thái từ trường',
    status_review: 'Xác minh trạng thái',
    audience: 'Đối tượng',
    channel: 'Kênh',
    conditions: 'Điều kiện',
    documents: 'Hồ sơ',
    decision: 'Áp dụng',
    status: 'Trạng thái',
  };
  const value = (entry, key) => {
    if (key === 'decision') return labels[verdicts.indexOf(entry.decision.label)];
    if (key === 'status') return statusText[entry.status];
    if (key === 'source_status') return schoolStatus[entry[key]];
    if (key === 'status_review') return entry.status_review ? 'Cần kiểm tra' : 'Đã xử lý';
    if (Object.values(dateKeys).includes(key)) return entry[key] ? fmt(localDate(entry[key])) : '—';
    return String(entry[key]) || '—';
  };
  const changes = before
    ? Object.entries(fields)
        .map(([key, name]) => {
          const a = value(before, key),
            b = value(after, key);
          return a === b
            ? ''
            : '<div>' + name + ' · <del>' + esc(a) + '</del> → <ins>' + esc(b) + '</ins></div>';
        })
        .join('')
    : '';
  const kind = {
    created: 'Đã thêm',
    ignored: 'Tin cũ không áp dụng',
    merged: 'Đã gộp',
    revised: 'Trường cập nhật',
    reextracted: 'Trích xuất lại',
    edited: 'Đã sửa',
    reassessed: 'Đánh giá lại',
  };
  return (
    '<div class="history' +
    (selected ? ' selected' : '') +
    '"><b>' +
    kind[change.kind] +
    ' · v' +
    change.version +
    ' · ' +
    timestamp(change.at) +
    '</b>' +
    '<small>' +
    esc(
      [
        after.reference_date && 'Ngày nguồn ' + fmt(localDate(after.reference_date)),
        alerts({ attention: change.alerts }),
        after.event_text,
      ]
        .filter(Boolean)
        .join(' · ')
    ) +
    '</small>' +
    (change.kind === 'ignored' ? '' : changes) +
    '</div>'
  );
}
function highlightedText(notice) {
  const { body, highlights } = notice;
  const spans = [];
  for (const [i, value] of highlights.entries()) {
    if (!value) continue;
    const start = body.indexOf(value);
    if (start < 0 || start !== body.lastIndexOf(value)) continue;
    spans.push({ start, end: start + value.length, kind: i === 1 ? 'dateMark' : 'factMark' });
  }
  let offset = 0,
    html = '';
  for (const span of spans.sort((a, b) => a.start - b.start)) {
    if (span.start < offset) continue;
    html +=
      esc(body.slice(offset, span.start)) +
      '<mark class="' +
      span.kind +
      '">' +
      esc(body.slice(span.start, span.end)) +
      '</mark>';
    offset = span.end;
  }
  return html + esc(body.slice(offset));
}
function sourcePanel(e) {
  const source = e.notice;
  if (!source) return '';
  const origin = sourceName(e);
  return `<article class="original"><span class="tag">${icon(sourceIcons[e.src])}${origin}</span>
 <h2>${esc(source.subject)}</h2>${source.sender ? '<small>' + esc(source.sender) + ' · ' + esc(source.received) + '</small>' : ''}
 <div class="bodyText">${e.task ? evidence(e.task) : highlightedText(source)}</div></article>`;
}

function sourceFacts(task) {
  const facts = [
    ['Ngày nguồn', task.reference_date && fmt(localDate(task.reference_date))],
    ['Luồng tin', [task.stream, ...task.merged_streams].join(', ')],
    ['Trích xuất', task.extractor],
    ['Điều kiện', task.conditions.join(' · ')],
    ['Hồ sơ cần nộp', task.documents.join(' · ')],
  ];
  for (const [key, name] of Object.entries(dateNames)) {
    const stated = task.source_dates[key];
    if (!stated && !task.edited.includes(key)) continue;
    const original = stated?.date ? fmt(localDate(stated.date)) : 'Chưa rõ ngày';
    facts.push([
      name,
      original +
        (stated?.inferred ? ' (năm suy ra)' : '') +
        (task.edited.includes(key)
          ? task[key] ? ' → Bạn sửa thành ' + fmt(localDate(task[key])) : ' → Bạn xác nhận không có ngày'
          : ''),
    ]);
  }
  return (
    '<dl class="sourceFacts">' +
    facts
      .filter(([, value]) => value)
      .map(([name, value]) => '<dt>' + name + '</dt><dd>' + esc(value) + '</dd>')
      .join('') +
    '</dl>'
  );
}

// A merged task can come from several pages. The current notice is the one to check.
function currentPage(task) {
  const url = task.page_urls?.[task.notice_stream];
  return url ? noticeLink(url, 'Mở trang gốc', 'open') : '';
}
function sourceLinks(task) {
  const others = Object.entries(task?.page_urls || {})
    .filter(([stream]) => stream !== task.notice_stream)
    .map(([, url]) => noticeLink(url, 'Mở trang của thông báo đã gộp', 'open'));
  const links = [task && currentPage(task), ...others].filter(Boolean);
  return links.length ? '<div class="pageLinks">' + links.join('') + '</div>' : '';
}
function disclosure(e) {
  const source = e.notice;
  if (!source) return '';
  const name = e.src === 0 ? 'thông báo' : 'email';
  return `${sourceLinks(e.task)}<details class="notice"><summary>${icon('book')}Xem nội dung ${name}${icon('down')}</summary>
 <div class="noticeText">${e.task ? evidence(e.task) : highlightedText(source)}</div>
 ${e.task ? sourceFacts(e.task) : ''}
 <small>${sourceName(e)}${e.corrected ? ' · Nội dung nguồn được giữ nguyên' : ''}</small></details>`;
}
function sourceName(e) {
  if (!e.task) return 'Nội dung email đã nhập';
  return (
    'Nội dung đã xử lý' +
    (e.task.source === 'email' ? ' · Đã tự động lọc thông tin cá nhân' : '') +
    (e.task.synthetic ? ' · Dữ liệu mẫu' : '') +
    (e.task.privacy_review_required ? ' · Cần duyệt riêng tư' : '')
  );
}
function mailLocation(e) {
  return e.place || '';
}
function reasonToCheck(e) {
  return e.task.question?.prompt || e.condition || 'Cần đối chiếu điều kiện trong thông báo.';
}
export function addDate(e, save) {
  show(
    'Bổ sung ngày',
    `<h2>${esc(e.title)}</h2>
    ${e.task.source_status === 'scheduled' ? '' : `<p class="hint">${schoolStatus[e.task.source_status]}. Ngày bạn chọn chỉ cập nhật lịch của bạn.</p>`}
    ${disclosure(e)}
    <form id="addDate" class="stack">
      <label class="field">Loại thời gian<select name="kind">
        ${Object.entries(dateKeys).map(([kind, key]) => `<option value="${kind}">${dateNames[key]}</option>`).join('')}
      </select></label>
      <label class="field">Ngày<input type="date" name="date" required></label>
      <p class="alert" role="alert"></p>
      <div class="actions">${btn('close', 'Hủy', 'box')}<button class="primary">${icon('calendar')} Cập nhật lịch</button></div>
    </form>`
  );
  const form = el('#addDate');
  bindPickers(form);
  form.onsubmit = (event) => {
    event.preventDefault();
    save(e, { kind: form.elements.kind.value, day: localDate(form.elements.date.value) });
  };
}

export function reviewMail(e, save) {
  const personal = e.src >= 2,
    meeting = personal || e.kind === 'event';
  const issue = !e.day ? 'Hãy bổ sung ngày theo thông báo. ' : '';
  const notes = personal
    ? e.series
      ? 'Chỉ thay đổi buổi này trong chuỗi.'
      : ''
    : issue + (result(e) === 1 ? reasonToCheck(e) : '');
  const source = sourcePanel(e);
  show(
    'Chỉnh sửa sự kiện',
    `<div class="reviewLayout">
 ${source}
 <form id="reviewMail" class="stack ${source ? '' : 'singleEdit'}">
 ${source ? '<h3>Chi tiết trên lịch</h3>' : ''}
 ${notes ? '<p class="reviewReason">' + esc(notes) + '</p>' : ''}
 <label class="field">Tên sự kiện<input name="title" required value="${esc(e.title)}"></label>
 <label class="field">Hoạt động chính<input name="action" required value="${esc(e.action)}"></label>
 <div class="pair"><label class="field">Loại thời gian<select name="kind">${personal ? '<option value="day">Cả ngày</option>' : '<option value="deadline">Hạn chót</option><option value="start" ' + (e.kind === 'start' ? 'selected' : '') + '>Bắt đầu</option>'}<option value="event" ${meeting && (!personal || e.from) ? 'selected' : ''}>Diễn ra</option></select></label>
 <label class="field uncertain">Ngày<input type="date" name="date" required value="${e.day ? iso(e.day) : ''}"></label></div>
 ${personal ? '' : '<div id="originalDate" hidden></div>'}
 <div class="pair"><label class="field"><span id="hourLabel">Bắt đầu</span><input type="time" name="from" value="${e.from || ''}"></label>
 <label class="field" id="endHour">Kết thúc<input type="time" name="to" value="${e.to || ''}"></label></div>
 <label class="field uncertain">Vị trí<input name="place" placeholder="Chưa rõ vị trí" value="${esc(personal ? e.where : mailLocation(e))}"></label>
 <p role="alert" class="alert"></p>
 <div class="actions">${btn('returnDetail:' + e.id, 'Hủy', 'box')}<button class="primary">${icon('calendar')} Cập nhật lịch</button></div>
 </form></div>`
  );
  const f = el('#reviewMail');
  const refreshPickers = bindPickers(f);
  function syncKind() {
    const deadline = f.kind.value === 'deadline',
      allDay = f.kind.value === 'day';
    f.from.closest('.pair').hidden = allDay;
    f.from.disabled = allDay;
    f.from.required = f.to.required = personal && !allDay;
    el('#hourLabel').textContent = deadline ? 'Giờ hết hạn' : 'Bắt đầu';
    el('#endHour').hidden = deadline;
    f.to.disabled = deadline || allDay;
    if (!personal) {
      const sourceDate = e.task.source_dates[dateKeys[f.kind.value]];
      const original = el('#originalDate');
      const input = f.elements.date;
      const syncOriginal = () => {
        original.hidden = !sourceDate?.date || sourceDate.date === input.value;
      };
      input.oninput = syncOriginal;
      syncOriginal();
      if (sourceDate?.date) {
        original.innerHTML = btn(
          'useDate',
          'Dùng ngày nguồn ' +
            fmt(localDate(sourceDate.date)) +
            (sourceDate.inferred ? ' (năm suy ra)' : ''),
          'link'
        );
        original.firstElementChild.onclick = (ev) => {
          ev.stopPropagation();
          input.value = sourceDate.date;
          syncOriginal();
          refreshPickers();
          f.querySelector('.pickerField').focus();
        };
      }
    }
    refreshPickers();
  }
  syncKind();
  f.kind.onchange = () => {
    if (!personal) f.elements.date.value = e.task[dateKeys[f.kind.value]] || '';
    syncKind();
  };
  f.onsubmit = (ev) => {
    ev.preventDefault();
    const d = Object.fromEntries(new FormData(f)),
      error = f.querySelector('.alert');
    const title = d.title.trim(),
      action = d.action.trim(),
      day = localDate(d.date);
    if (!title || !action) {
      error.textContent = 'Nhập tên sự kiện và hoạt động chính.';
      return;
    }
    if (d.to && (!d.from || d.to <= d.from)) {
      error.textContent = 'Cần giờ bắt đầu và giờ kết thúc muộn hơn trong cùng ngày.';
      return;
    }
    save(e, {
      title,
      short: title,
      action,
      day,
      kind: d.kind,
      from: d.from || '',
      to: d.to || '',
      corrected: true,
      [personal ? 'where' : 'place']: d.place.trim(),
    });
  };
}
const choices = {yes: 'Có', no: 'Không', unsure: 'Chưa chắc'};

export function questions(task) {
  const {question, checklist, confirmation, decision} = task;
  let html = '';
  if (question && question.field !== 'applies') {
    const input = question.options.length
      ? `<select name="value" required><option value="">Chọn</option>${question.options.map(option =>
          `<option value="${esc(option.value)}">${esc(option.label)}</option>`).join('')}</select>`
      : '<input name="value" type="number" min="1900" max="2100" required>';
    html += `<form id="answer" class="stack"><label class="field">${esc(question.prompt)}${input}</label>
      <small>Câu trả lời cập nhật hồ sơ và áp dụng cho toàn bộ lịch.</small>
      <button class="primary">Đánh giá lại</button></form>`;
  }
  if (task.checklist_available) {
    html += `<p class="hint">Tạo câu hỏi bằng AI sẽ gửi nội dung thông báo web đến dịch vụ AI. Hồ sơ, thư và câu trả lời được giữ lại trên máy chủ.</p>
      ${btn('makeChecklist', 'Tạo câu hỏi theo điều kiện', 'box')}<small id="checklistStatus" role="status"></small>`;
  }
  if (checklist && !checklist.outdated && !['yes', 'no'].includes(confirmation) &&
      (decision.label === 'UNCLEAR' || decision.provider === 'student-checklist')) {
    const fields = checklist.items.map((item, i) => {
      const known = task.profile_answers[item.id];
      const routes = checklist.routes.flatMap((route, index) => route.includes(item.id) ? [index + 1] : []);
      return `<label class="field">${i+1}. ${esc(item.question)}
        ${checklist.routes.length > 1 ? '<small>Nhóm ' + routes.join(', ') + '</small>' : ''}
        <small>“${esc(item.quote)}”</small><select name="${esc(item.id)}">
        <option value="">${known ? choices[known] + ' (theo hồ sơ)' : 'Chưa trả lời'}</option>
        ${Object.entries(choices).map(([key, text]) =>
          `<option value="${key}" ${checklist.answers[item.id] === key ? 'selected' : ''}>${text}</option>`).join('')}
        </select></label>`;
    });
    html += `<form id="checklist" class="stack"><h3>Câu hỏi do AI soạn</h3>
      ${checklist.routes.length > 1 ? '<p>Bạn cần đáp ứng đầy đủ một trong các nhóm điều kiện.</p>' : ''}
      ${fields.join('')}<button class="primary">Lưu câu trả lời</button></form>`;
  }
  if (decision.provider === 'mail-recipient') {
    html += '<p>Việc này áp dụng vì thư được gửi cho bạn.</p>';
  }
  if (task.prediction) html += '<small>Dự đoán ban đầu · ' + labels[verdicts.indexOf(task.prediction.label)] + '</small>';
  const lean = !['yes', 'no'].includes(confirmation) && (decision.lean || task.prediction?.lean);
  if (lean) html += '<p class="hint">Gợi ý của mô hình: ' +
    (lean === 'APPLIES' ? 'có thể áp dụng' : 'có thể không áp dụng') + '</p>';
  if (confirmation) html += '<p>Bạn đã trả lời · ' + choices[confirmation] + '</p>';
  if (decision.label === 'UNCLEAR' || confirmation || ['mail-recipient', 'student-checklist'].includes(decision.provider)) {
    const prompt = question?.field === 'applies' ? question.prompt : 'Việc này có áp dụng cho bạn không?';
    html += `<p>${esc(prompt)}</p><div class="syncActions">
      ${Object.entries(choices).map(([key, label]) =>
        btn('confirm:' + key, decision.provider === 'mail-recipient' && key === 'no' ? 'Không áp dụng cho tôi' : label, 'box')).join('')}</div>`;
  }
  return html;
}

function extractionReview(task) {
  const status = task.status_review ? `<section class="hint">
    <b>Xác minh trạng thái</b>
    <p>BamiBERT không xác định được sự kiện có bị hoãn hoặc hủy. Hãy đối chiếu thông báo gốc rồi chọn trạng thái trường đã xác nhận.</p>
    ${currentPage(task)}
    <div class="syncActions">${['scheduled', 'postponed', 'cancelled'].map(value =>
      btn('verify:' + value, schoolStatus[value], 'box')).join('')}</div></section>` : '';
  if (!task.extraction_review) return status;
  const dates = task.review_dates.map(key => `<form class="stack disputed" data-key="${key}">
    <label class="field">${dateNames[key]}<input type="date" name="date" required value="${task[key] || ''}"></label>
    <div class="actions"><button class="primary">Xác nhận ngày</button>
      <button type="button" class="box">Không có ngày này</button></div>
    <p class="alert" role="alert"></p></form>`);
  return status + `<section class="hint"><b>Ngày mâu thuẫn</b>
    <p>Đối chiếu từng mốc với thông báo gốc. Xác nhận ngày đang hiển thị, chọn ngày khác hoặc xác nhận không có ngày.</p>
    ${currentPage(task)}
    ${dates.join('')}</section>`;
}

function dateFacts(e) {
  const row = (label, day, note = '') => {
    const date = day ? days[weekday(day)] + ', ' + fmt(day) : 'Chưa rõ ngày';
    return `<dt>${icon('clock')}${label}</dt><dd>${date}${note ? '<small>' + esc(note) + '</small>' : ''}</dd>`;
  };
  if (!e.task) return row('Thời gian', e.day, timeLabel(e));
  return ['start', 'event_date', 'due']
    .filter(key => e.task[key])
    .map(key => {
      const primary = key === dateKeys[e.kind];
      const hours = primary && e.from ? e.from + (e.to ? ' – ' + e.to : '') : '';
      const edited = !primary && e.task.edited.includes(key) ? 'Đã sửa' : '';
      return row(dateNames[key], localDate(e.task[key]), hours || edited);
    })
    .join('') || row('Thời gian', null);
}

export function detail(e, changes, submit, seq) {
  const task = e.task, personal = !task;
  const location = personal ? e.where : mailLocation(e);
  show(
    `<span class="tag e${e.cat}">${icon(sourceIcons[e.src])}${sources[e.src]}</span>`,
    `
 <h2>${esc(e.title)}</h2>
 ${disclosure(e)}
 <dl class="facts"><dt>${icon('flag')}Hoạt động chính</dt><dd>${esc(e.action)}</dd>
 ${dateFacts(e)}
 <dt>${icon('pin')}Vị trí</dt><dd>${esc(location || 'Chưa rõ vị trí')}</dd>
 ${!personal && e.where ? '<dt>' + icon('web') + 'Kênh</dt><dd>' + esc(e.where) + '</dd>' : ''}
 ${e.series ? '<dt>' + icon('repeat') + 'Lặp lại</dt><dd>Hằng tuần đến ' + fmt(e.until) + '</dd>' : ''}</dl>
 ${
   personal
     ? ''
     : `
 ${task.source_status !== 'scheduled' ? '<p class="hint">' + esc(
   task.extractor === 'bamibert-space' && !task.status_verified && e.day && ['postponed', 'cancelled'].includes(task.source_status)
     ? 'Trạng thái trước đó: ' + schoolStatus[task.source_status] + '. Hãy xác minh lại ngày với trường.'
     : [schoolStatus[task.source_status], task.status_text].filter(Boolean).join(' · ')
 ) + '</p>' : ''}
 ${alerts(task) ? '<p class="hint">' + esc(alerts(task)) + '</p>' : ''}
 <div class="spread">${badge(e)}<small>${esc(e.who)}</small></div>
 <small>${task.decision.provider === 'demo-rules' ? 'Quy tắc minh họa' : esc(task.decision.provider)}${task.decision.confidence == null ? '' : ' · Độ tin cậy phân loại ' + (task.decision.confidence * 100).toFixed(1) + '%'} · ${statusText[task.status]}${task.inferred ? ' · Năm suy ra' : ''}${task.edited.includes(dateKeys[e.kind]) ? ' · Bạn đã sửa ngày' : ''}</small>
 ${e.condition ? '<p class="hint">' + esc(e.condition) + '</p>' : ''}
 ${!e.done ? questions(task) : ''}
 `
 }
 ${e.corrected ? '<div class="row mailMark">' + icon('check') + 'Bạn đã cập nhật chi tiết trong phiên</div>' : ''}
 ${task ? extractionReview(task) : ''}
 ${task?.basis.map(basis => '<details class="notice"><summary>Thông báo trước đó</summary><div class="noticeText">' + evidence(basis) + '</div></details>').join('') || ''}
 ${task?.suggestion ? '<div class="hint">Thông báo này cập nhật “' + esc(task.suggestion.action) + '”? Gộp để áp dụng thay đổi và giữ lịch sử cả hai việc.<div class="syncActions">' + btn('merge:' + e.id, 'Gộp thông báo', 'primary') + btn('separate:' + e.id, 'Giữ riêng', 'box') + '</div></div>' : ''}
 ${
   personal
     ? ''
     : '<details class="notice" ' +
       (seq ? 'open' : '') +
       '><summary>Lịch sử thay đổi' +
       icon('down') +
       '</summary>' +
       changes
         .filter((c) => c.event_id === e.id || task.merged.includes(c.event_id))
         .reverse()
         .map((c) => history(c, c.seq === seq))
         .join('') +
       '</details>'
 }
 ${task && !e.day ? `<div class="manage">${btn('addDate:' + e.id, 'Bổ sung ngày', 'soft')}${statusButtons(e)}</div>` : ''}
 <div class="actions detailButtons">${personal
   ? btn('remove:' + e.id, 'Xóa', 'trash')
   : btn('removeTask:' + e.id, 'Xóa', 'trash') + btn('chooseMerge:' + e.id, 'Gộp với công việc khác', 'box')}
 ${btn('edit:' + e.id, icon('edit') + 'Chỉnh sửa', 'primary')}</div>`
  );
  for (const button of dialog.querySelectorAll('[data-act^="verify:"]')) {
    button.onclick = ev => {
      ev.stopPropagation();
      submit('seen', 'POST', {confirm_status_review:true, verified_status:button.dataset.act.split(':')[1]});
    };
  }
  for (const form of dialog.querySelectorAll('.disputed')) {
    const key = form.dataset.key;
    form.querySelector('button[type=button]').onclick = () => submit('', 'PATCH', {[key]:null});
    bindPickers(form);
    form.onsubmit = ev => {
      ev.preventDefault();
      submit('', 'PATCH', {[key]:form.elements.date.value});
    };
  }
  const answer = el('#answer'), checklist = el('#checklist');
  if (answer) answer.onsubmit = ev => {
    ev.preventDefault();
    const field = task.question.field, value = answer.elements.value.value;
    submit('answer', 'POST', {field, value: field === 'cohort' ? Number(value) : value});
  };
  if (checklist) checklist.onsubmit = ev => {
    ev.preventDefault();
    const answers = Object.fromEntries([...new FormData(checklist)].filter(([, value]) => value));
    submit('checklist', 'PUT', {checklist:task.checklist.id, answers});
  };
  for (const button of document.querySelectorAll('dialog [data-act^="confirm:"], dialog [data-act="makeChecklist"]'))
    button.onclick = ev => {
      ev.stopPropagation();
      const value = button.dataset.act.split(':')[1];
      if (value) submit('answer', 'POST', {field:'applies', value});
      else submit('checklist', 'POST', {});
    };
  if (seq) el('dialog .selected')?.scrollIntoView({ block: 'nearest' });
}
function mergeSummary(e) {
  const date = e.day ? dateNames[dateKeys[e.kind]] + ' ' + fmt(e.day) : 'Chưa rõ ngày';
  return `<span class="fill"><b>${esc(e.title)}</b>
    <small>${esc(date)} · ${sources[e.src]} · ${esc(e.task.stream)}</small></span>`;
}

export function chooseMerge(source, events, merge) {
  const targets = events.filter((e) => canMerge(source.task, e.task));
  const back = btn('event:' + source.id, 'Quay lại', 'box');
  show(
    'Gộp công việc',
    `<form id="mergeForm" class="stack" method="dialog">
      <div class="mergeSource"><small>Công việc cần gộp</small>${mergeSummary(source)}</div>
      ${targets.length ? `
        <label class="field">Chọn công việc đích
          <input type="search" placeholder="Tìm theo tên hoặc luồng tin">
        </label>
        <div class="mergeChoices" role="radiogroup" aria-label="Công việc đích">
          ${targets.map((e) => `<label class="row">
            <input class="check" type="radio" name="into" value="${esc(e.id)}">
            ${mergeSummary(e)}
            ${source.task.suggestion?.event_id === e.id ? '<span class="tag yes">Đề xuất</span>' : ''}
          </label>`).join('')}
          <p class="empty" role="status" hidden>Không tìm thấy công việc phù hợp.</p>
        </div>
        <small>Công việc đích giữ tên và trạng thái của bạn. Thông báo mới hơn có thể thay đổi hạn chót. Sau khi gộp, bạn không thể tách lại.</small>`
        : '<p>Chưa có công việc phù hợp. Chỉ có thể gộp các công việc từ những luồng tin khác nhau.</p>'}
      <div class="actions">${back}${targets.length ? '<button class="primary" disabled>Xác nhận gộp</button>' : ''}</div>
    </form>`
  );
  if (!targets.length) return;
  const form = el('#mergeForm');
  const search = form.querySelector('input[type=search]');
  const submit = form.querySelector('.primary');
  const selected = () => form.querySelector('input:checked')?.value;
  search.focus();
  search.onkeydown = (event) => {
    if (event.key === 'Enter') event.preventDefault();
  };
  search.oninput = () => {
    const query = search.value.trim().toLowerCase();
    const rows = form.querySelectorAll('.mergeChoices label');
    rows.forEach((row, index) => {
      const { title, task } = targets[index];
      row.hidden = ![title, task.action, task.stream].some((v) => v.toLowerCase().includes(query));
      if (row.hidden) row.querySelector('input').checked = false;
    });
    form.querySelector('.empty').hidden = !!form.querySelector('.mergeChoices label:not([hidden])');
    submit.disabled = !selected();
  };
  form.onchange = () => {
    submit.disabled = !selected();
  };
  form.onsubmit = (event) => {
    event.preventDefault();
    const into = selected();
    if (targets.some((e) => e.id === into)) merge(into);
  };
}

export function removeEvent(e) {
  show(
    'Xóa sự kiện?',
    `<p>${esc(e.title)} · ${fmt(e.day)}</p><div class="actions">
 ${btn('event:' + e.id, 'Quay lại', 'box')}
 ${btn('delete:' + e.id, e.series ? 'Xóa lần này' : 'Xóa', 'box')}
 ${e.series ? btn('series:' + e.id, 'Xóa cả chuỗi', 'box') : ''}</div>`
  );
}
