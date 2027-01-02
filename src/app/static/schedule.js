import {
  days,
  views,
  symbols,
  sources,
  sourceIcons,
  statusButtons,
  labels,
  icon,
  campus,
  btn,
  empty,
  show,
  el,
  dialog,
  select,
  check,
} from './ui.js';
import {
  alerts,
  anchor,
  plus,
  weekday,
  dateKeys,
  dateNames,
  fmt,
  dm,
  iso,
  esc,
  result,
  timeLabel,
  reviewReasons,
  reviewQueue,
  statusText,
} from './model.js';
let changed = false,
  scope = '',
  tab = 0,
  state = '',
  origin = sources.map(() => true);
export function reset() {
  changed = false;
  origin.fill(true);
  scope = '';
  tab = 0;
  state = '';
}
function cohorts(e) {
  return e.who?.match(/\bK\d{2,4}\b/gi)?.map((k) => k.toUpperCase()) || [];
}
export function visible(e) {
  return (
    (!changed || e.task?.attention.length > 0) &&
    origin[e.src] &&
    (!scope || cohorts(e).includes(scope)) &&
    (!state || state === (e.task?.status || (e.done ? 'done' : 'open'))) &&
    (!tab || (tab === 2 && (e.task?.suggestion || e.task?.status_review || e.task?.extraction_review)) ||
      tab === (e.task ? result(e) + 1 : 1))
  );
}
export function item(e, mode = 'full') {
  const updates = e.task?.attention?.filter((kind) => kind !== e.task.source_status);
  const details = [
    mode === 'full' ? (e.day ? fmt(e.day) : 'Chưa rõ ngày') : null,
    timeLabel(e),
    updates?.length ? alerts({ attention: updates }) : null,
    e.task?.suggestion ? 'Có thể trùng' : null,
    e.place ?? e.where,
    e.done ? statusText[e.task?.status || 'done'] : null,
  ].filter(Boolean);
  const symbol = e.task && e.kind !== 'event' ? 'flag' : symbols[e.cat];
  const tag =
    e.task && !e.done
      ? '<span class="tag ' +
        ['yes', 'maybe', 'no'][result(e)] +
        '">' +
        labels[result(e)] +
        '</span>'
      : '';
  return btn(
    'event:' + e.id,
    `<span class="tile">${icon(symbol)}</span>
 <span class="fill"><b>${esc(e.title)}</b><small>${esc(details.join(' · '))}${tag}</small></span>${icon('right')}`,
    'item e' + e.cat
  );
}
function list(shown, view) {
  let previous;
  return shown
    .map((e) => {
      const group =
        view === 3 && previous !== +e.day
          ? '<h3 class="group">' + days[weekday(e.day)] + ', ' + fmt(e.day) + '</h3>'
          : '';
      previous = +e.day;
      if (!e.task)
        return (
          group +
          item(e, 'brief') +
          '<div class="manage">' +
          btn((e.done ? 'open:' : 'done:') + e.id, e.done ? 'Mở lại' : 'Hoàn thành', 'link') +
          '</div>'
        );
      return (
        group +
        item(e, 'brief') +
        '<div class="manage">' +
        statusButtons(e) +
        (anchor(e.task) ? btn('export:' + e.id, 'Tải .ics', 'link') : '') +
        '</div>'
      );
    })
    .join('');
}
function month(data, cursor, now, selected) {
  const first = new Date(cursor);
  first.setDate(1);
  const start = plus(first, -weekday(first));
  const last = new Date(first);
  last.setMonth(first.getMonth() + 1, 0);
  const count = Math.ceil((weekday(first) + last.getDate()) / 7) * 7;
  return `<div class="grid">${days.map((v, i) => `<div class="weekday"><span class="desktop">${v}</span><span class="mobile">${i < 6 ? 'T' + (i + 2) : 'CN'}</span></div>`).join('')}
 ${Array.from({ length: count }, (_, i) => {
   const d = plus(start, i),
     list = data.filter((e) => +e.day === +d);
   return `<div class="cell ${i % 7 > 4 ? 'weekend' : ''} ${+d === +selected ? 'pick' : ''} ${d.getMonth() !== cursor.getMonth() ? 'other' : ''}">
  ${btn('day:' + d.getTime(), '<span>' + d.getDate() + '</span>', 'date ' + (+d === +now ? 'today' : ''), days[weekday(d)] + ', ' + fmt(d) + ', ' + list.length + ' việc')}
  ${list
    .slice(0, 2)
    .map((e) =>
      btn(
        'event:' + e.id,
        (result(e) === 1 ? icon('question') : result(e) === 2 ? icon('close') : '') +
          (e.from ? '<strong>' + esc(e.from) + '</strong>' : '') +
          '<span>' +
          esc((e.task?.attention.length ? '• ' : '') + e.short) +
          '</span>',
        'event e' + e.cat + (e.src >= 2 ? ' personal' : '') + (e.done ? ' muted' : ''),
        e.title + ' · ' + (e.src >= 2 ? 'Cá nhân' : labels[result(e)])
      )
    )
    .join('')}
  ${list.length > 2 ? btn('more:' + d.getTime(), '+' + (list.length - 2) + ' việc', 'more') : ''}
  <div class="dots">${list
    .slice(0, 3)
    .map((e) => '<i class="e' + e.cat + '"></i>')
    .join('')}</div></div>`;
 }).join('')}</div>`;
}
function dayCaption(day, now) {
  const name = days[weekday(day)];
  return +day === +now ? ['Hôm nay', name + ', ' + dm(day)] : [name, fmt(day)];
}
function agenda(data, selected, now) {
  const [title, date] = dayCaption(selected, now);
  const events = data.filter((e) => e.day && +e.day === +selected);
  return `<aside class="agenda card" aria-label="Sự kiện ngày ${fmt(selected)}">
 <div class="heading"><h3>${title}</h3><time datetime="${iso(selected)}">${date}</time></div>
 <div class="items">${events.map((e) => item(e, 'brief')).join('') || '<p class="empty">Không có sự kiện trong ngày này.</p>'}</div></aside>`;
}
function dayHeading(cursor, now) {
  const [title, date] = dayCaption(cursor, now);
  return `<div class="scene">${campus}<h3>${title}</h3><p>${date}</p></div>`;
}
function weekly(start, shown, cursor) {
  return (
    '<div class="list">' +
    Array.from({ length: 7 }, (_, i) => {
      const day = plus(start, i),
        tasks = shown.filter((e) => +e.day === +day);
      return `<div class="weekrow">${btn('more:' + day.getTime(), days[i] + '<small>' + dm(day) + '</small>', +day === +cursor ? 'current' : '')}<div>${tasks.map((e) => item(e, 'nextWeek')).join('') || '<small>Không có việc</small>'}</div></div>`;
    }).join('') +
    '</div>'
  );
}
function visibleEvents(events) {
  return events
    .filter(visible)
    .sort(
      (a, b) =>
        a.day - b.day ||
        (a.from || '99').localeCompare(b.from || '99') ||
        a.title.localeCompare(b.title, 'vi') ||
        a.id.localeCompare(b.id)
    );
}
export function reviewItem(e, calendarRow = false) {
  const details = [reviewReasons(e)];
  if (!calendarRow && e.day) details.unshift(dateNames[dateKeys[e.kind]] + ' ' + fmt(e.day));
  if (calendarRow) {
    details.unshift(sources[e.src]);
    if (e.day) details.push(fmt(e.day));
    if (e.task.source_status !== 'scheduled') details.push(timeLabel(e));
  }
  return btn(
    'event:' + e.id,
    `<span class="tile">${icon(sourceIcons[e.src])}</span>
     <span class="fill"><b>${esc(e.title)}</b><small>${esc(details.filter(Boolean).join(' · '))}</small></span>
     ${calendarRow && !e.day ? '' : '<span class="openReview">Kiểm tra' + icon('right') + '</span>'}`,
    'item e' + e.cat
  );
}

function reviewList(events) {
  return events.map((e) => `<div class="row">
    ${reviewItem(e, true)}
    ${e.day ? '' : btn('addDate:' + e.id, 'Bổ sung ngày', 'soft', 'Bổ sung ngày cho ' + e.title)}
  </div>`).join('') || '<p class="empty">Không có sự kiện cần kiểm tra.</p>';
}

export function calendar(events, cursor, view, now, expanded = false, selected = cursor) {
  const data = visibleEvents(events);
  const pending = reviewQueue(events).flat();
  const dayOnly = view === 2;
  const start = plus(cursor, -weekday(cursor)),
    end = plus(start, 6);
  const period = (e) =>
    e.day &&
    (view === 2
      ? +e.day === +cursor
      : view === 1
        ? e.day >= start && e.day <= end
        : e.day.getMonth() === cursor.getMonth() && e.day.getFullYear() === cursor.getFullYear());
  const shown = data.filter(period);
  const heading =
    view === 2
      ? fmt(cursor)
      : view === 1
        ? dm(start) + ' – ' + dm(end)
        : 'Tháng ' + (cursor.getMonth() + 1) + ', ' + cursor.getFullYear();
  const filters =
    origin.filter((x) => !x).length + Number(changed) + Number(!!scope) + Number(!!state);
  return `<div class="toolbar spread"><div class="row"><h2>${heading}</h2>
 ${btn('move:-1', icon('left'), 'icon', 'Kỳ trước')}${btn('move:1', icon('right'), 'icon', 'Kỳ sau')}${btn('now', 'Hôm nay', 'box')}</div>
 <button type="button" class="reviewToggle ${pending.length ? 'pending' : 'clear'}" data-act="toggleReview" aria-controls="reviewEvents" aria-expanded="${expanded}">
   ${icon(pending.length ? 'bell' : 'check')}${pending.length} sự kiện cần kiểm tra${icon('down')}
 </button>
 <div class="tools"><div class="segments">${views.map((name, i) => btn('view:' + i, name, i === view ? 'on' : '')).join('')}</div>
 ${btn('filter', icon('filter') + '<span>Bộ lọc</span>' + (filters || tab ? '<b class="counter">' + (filters + Number(!!tab)) + '</b>' : ''), 'box', 'Bộ lọc')}</div></div>
 ${filters || tab ? `<div class="spread activeFilters"><small>${[changed ? 'Có thay đổi' : '', scope, statusText[state], labels[tab - 1], origin.includes(false) ? 'Đã lọc nguồn' : ''].filter(Boolean).join(' · ')}</small>${btn('reset', 'Xóa bộ lọc', 'link')}</div>` : ''}
 <section class="card" id="reviewEvents" aria-label="Sự kiện cần kiểm tra" ${expanded ? '' : 'hidden'}>
   ${expanded ? reviewList(pending) : ''}
 </section>
 <div class="layout${dayOnly ? ' dayOnly' : ''}"><section class="card">
 ${!view ? month(data.filter((e) => e.day), cursor, now, selected) : view === 1 ? weekly(start, shown, cursor) : '<div class="dayview">' + (view === 2 ? dayHeading(cursor, now) : '') + '<div class="list">' + (list(shown, view) || (filters || tab ? empty('Không có việc phù hợp') : empty('Không có việc trong khoảng này', 'now', 'Về hôm nay'))) + '</div></div>'}
 ${!events.length && !view ? empty('Lịch của bạn đang trống', 'add', 'Thêm sự kiện') : !shown.length && !view ? empty('Không tìm thấy việc trong tháng này', filters || tab ? 'reset' : 'now', filters || tab ? 'Xóa bộ lọc' : 'Về hôm nay') : ''}
 </section>${dayOnly ? '' : agenda(data, selected, now)}</div>`;
}
export function filter(events, render) {
  const codes = [...new Set(events.flatMap(cohorts))].sort();
  show(
    'Bộ lọc lịch',
    `<form id="filters"><div class="fields">${select('scope', 'Khóa được nêu', codes, scope, 'Tất cả khóa')}
 ${select('state', 'Trạng thái', Object.values(statusText), statusText[state], 'Tất cả')}
 ${select('audience', 'Mức áp dụng', labels, labels[tab - 1], 'Tất cả')}</div>
 <p class="sub">Lọc theo khóa ghi trong thông báo. Hồ sơ của bạn giữ nguyên.</p>
 <label class="side"><input type="checkbox" name="changed" ${changed ? 'checked' : ''}>Có thay đổi chưa xem</label>
 <hr><h3>Nguồn thông báo</h3><div class="options">${sources.map((s, i) => check('src', i, s, origin[i])).join('')}</div>
 <div class="actions">${btn('reset', 'Đặt lại', 'box')}<button class="primary">Áp dụng</button></div></form>`
  );
  el('#filters').onsubmit = (ev) => {
    ev.preventDefault();
    const f = ev.target;
    origin = Array.from(f.querySelectorAll('[data-kind=src]'), (v) => v.checked);
    changed = f.changed.checked;
    scope = f.scope.value;
    tab = labels.indexOf(f.audience.value) + 1;
    state = Object.keys(statusText).find((key) => statusText[key] === f.state.value) || '';
    dialog.close();
    render();
  };
}
