import {request, sessions, startSession, connectWatcher, savedKey, rememberKey} from './api.js';
import {downloadCalendar, feedLinks} from './calendar.js';

const $ = selector => document.querySelector(selector);
const modal = $('#modal');
const labels = {APPLIES: 'Applies', UNCLEAR: 'Check eligibility', NOT_APPLIES: 'Doesn’t apply'};
const sources = {web: 'Web', email: 'Mail'};
const schoolStatus = {unknown: 'School status unconfirmed', scheduled: 'On schedule', postponed: 'Postponed', cancelled: 'Cancelled by school'};
const alerts = {date_added: 'Date added', earlier: 'Moved earlier', later: 'Rescheduled', postponed: 'Postponed',
  cancelled: 'Cancelled', resumed: 'Back on schedule', removed: 'Date removed', edit_overridden: 'School changed your date'};
const dateNames = {due: 'Deadline', start: 'Starts', event_date: 'Takes place'};
const titles = {created: 'Added', revised: 'Source updated', reextracted: 'Extractor changed', edited: 'Edited', reassessed: 'Reassessed',
  ignored: 'Older notice ignored', merged: 'Merged update'};
const schoolStates = {starting: 'First check in progress', ok: 'Up to date', error: 'Unavailable',
  stale: 'Last check failed, earlier notices shown', blocked: 'The site does not allow automated reading'};
const answers = {yes: 'Có', no: 'Không', unsure: 'Chưa chắc'};
const profileNames = {degree_level: 'Degree level', major: 'Major', program: 'Program', status: 'Study status'};
let profileOptions;
let board, selected, filter = 'All', timer, busy = false;
// The opened task and the alerts it had, shown until the user leaves it.
let viewed;

function el(tag, className, ...children) {
  const node = document.createElement(tag);
  node.className = className;
  node.append(...children);
  return node;
}

function button(label, click, style = '') {
  const node = el('button', style, label);
  node.type = 'button';
  node.onclick = click;
  return node;
}

function notify(message) {
  clearTimeout(timer);
  $('#toast').textContent = message;
  $('#toast').hidden = false;
  timer = setTimeout(() => $('#toast').hidden = true, 4200);
}

let importing = false;
const pendingReads = new Map();

function markSeen(task) {
  pendingReads.set(task.id, {version: task.version, session: sessions});
  flushReads();
}

function flushReads() {
  if (busy) return;
  for (const [id, read] of pendingReads) {
    pendingReads.delete(id);
    if (read.session !== sessions) continue;
    const task = board.events.find(t => t.id === id);
    if (!task?.attention.length || task.version !== read.version) continue;
    run(() => request('events/' + id + '/seen', 'POST', {version: read.version}), null, () => true);
    return;
  }
}

let refreshAfterImport = false;

async function run(action, message, keepDialog = () => false) {
  const owner = modal.open ? $('#dialog-body').firstElementChild : null;
  if (busy) {
    const wait = 'Another request is still running. Wait for it to finish, then try again.';
    if (modal.open) $('.error').textContent = wait;
    else notify(wait);
    return false;
  }
  busy = true;
  try {
    const next = await action();
    if (next) {
      board = next;
      if (!keepDialog() && owner && owner === $('#dialog-body').firstElementChild) modal.close();
      render();
    }
    if (message) notify(message);
    return true;
  } catch (error) {
    if (modal.open) $('.error').textContent = error.message;
    else notify(error.message);
    return false;
  } finally {
    busy = false;
    flushReads();
    if (refreshAfterImport) {
      refreshAfterImport = false;
      refreshTimeline();
    }
  }
}

// Refresh a background result without taking ownership of the current dialog.
async function refreshTimeline() {
  const previous = board;
  try {
    const next = await request('timeline');
    if (busy) refreshAfterImport = true;
    else if (previous === board) {
      board = next;
      render();
    }
  } catch (error) {
    notify(error.message);
  }
}

async function importNotice(submit, action) {
  if (importing || busy) {
    $('.error').textContent = 'Wait for the current request before importing another notice.';
    return;
  }
  $('.error').textContent = '';
  importing = true;
  try {
    const next = await action();
    if (modal.open && submit.isConnected) {
      filter = 'All';
      selected = next.changes.at(-1)?.event_id;
      board = next;
      modal.close();
      render();
    } else {
      notify('Import complete');
      if (busy) refreshAfterImport = true;
      else await refreshTimeline();
    }
  } catch (error) {
    if (modal.open && submit.isConnected) $('.error').textContent = error.message;
    else notify(error.message);
  } finally {
    importing = false;
  }
}

function dialog(title, ...body) {
  $('.error').textContent = '';
  $('#dialog-body').replaceChildren(el('h2', '', title), ...body);
  modal.showModal();
}

function form(submit, ...fields) {
  const node = el('form', '', ...fields);
  node.onsubmit = event => {
    event.preventDefault();
    submit(new FormData(node));
  };
  return node;
}

function year(value) {
  const input = el('input', '');
  return Object.assign(input, {type:'number', min:1900, max:2100, name:'cohort',
    value:value || '', placeholder:'2024', ariaLabel:'Admission year'});
}

function dateLabel(day) {
  if (!day) return 'Unscheduled';
  return new Date(day + 'T00:00:00').toLocaleDateString('en-GB', {day:'numeric',month:'short',year:'numeric'});
}

// Order and display a task by its deadline, then event date, then start date.
const anchor = task => task.due || task.event_date || task.start;

function changesFor(task) {
  const ids = new Set([task.id, ...task.merged]);
  return board.changes.filter(change => ids.has(change.event_id));
}

function alertsOf(task) {
  return viewed?.id === task.id ? [...new Set([...viewed.alerts, ...task.attention])] : task.attention;
}

function previousDate(task) {
  const moved = changesFor(task).filter(c => c.before && ['revised', 'reextracted', 'merged'].includes(c.kind)
    && anchor(c.before) && anchor(c.before) !== anchor(c.after)).at(-1);
  return moved && anchor(moved.before);
}

function badge(task) {
  if (task.status !== 'open') return el('span', 'badge', task.status);
  if (['postponed', 'cancelled'].includes(task.source_status)) {
    return el('span', 'badge ' + task.source_status, schoolStatus[task.source_status]);
  }
  return el('span', 'badge ' + task.decision.label, labels[task.decision.label]);
}

// The badge already names a postponement or cancellation.
const fresh = task => alertsOf(task).filter(alert => alert !== task.source_status);

function chips(list) {
  return el('div', 'alerts', ...list.map(alert => el('span', 'alert ' + alert, alerts[alert])));
}

function highlight(text, spans) {
  const quote = el('div', 'quote');
  const points = Array.from(text);
  const bounds = [...spans].sort((a, b) => a.start - b.start);
  let start = bounds[0].start;
  let end = Math.max(...bounds.map(span => span.end));
  while (start > 0 && points[start - 1] !== '\n') start--;
  while (end < points.length && points[end] !== '\n') end++;
  let offset = start;
  for (const span of bounds) {
    if (span.end <= offset) continue;
    quote.append(points.slice(offset, span.start).join(''),
      el('mark', span.label, points.slice(Math.max(offset, span.start), span.end).join('')));
    offset = span.end;
  }
  quote.append(points.slice(offset, end).join(''));
  return quote;
}

function entry(change) {
  const {before, after} = change;
  const posted = after.reference_date ? ' · posted ' + dateLabel(after.reference_date) : '';
  const item = el('li', change.kind, el('strong', '', titles[change.kind] + ' · v' + change.version),
    el('small', '', ' ' + sources[after.source] + posted));
  if (change.alerts.length) item.append(chips(change.alerts));
  if (change.kind === 'ignored') {
    item.append(el('div', 'muted', 'Posted before the current notice, so its date ' +
      dateLabel(anchor(after)) + ' was not applied.'));
  } else if (!before) {
    item.append(el('div', '', 'Date · ' + dateLabel(anchor(after))));
  } else {
    const fields = {due: 'Deadline', start: 'Starts', event_date: 'Takes place',
      status_review: 'Status review', source_status: 'School status', audience: 'Audience', channel: 'Channel',
      conditions: 'Conditions', documents: 'Documents', status: 'Status', decision: 'Eligibility'};
    const show = (record, key) => {
      if (key === 'status_review') return record.status_review ? 'Needs check' : 'Checked';
      if (key === 'decision') return labels[record.decision.label];
      if (key === 'source_status') return schoolStatus[record.source_status];
      if (key in dateNames) return record[key] ? dateLabel(record[key]) : '—';
      return String(record[key]) || '—';
    };
    for (const [key, label] of Object.entries(fields)) {
      const from = show(before, key), to = show(after, key);
      if (from !== to) item.append(el('div', '', label + ' · ', el('del', '', from), ' → ', el('ins', '', to)));
    }
  }
  if (['created', 'revised', 'reextracted', 'merged', 'ignored'].includes(change.kind) && after.event_text) {
    item.append(el('div', 'source', after.event_text));
  }
  return item;
}

function pick(name, options, empty, value) {
  const node = el('select', '', new Option(empty, ''), ...options.map(o => new Option(o.label, o.value)));
  // Keep a stored value that the list does not offer.
  if (value && !options.some(o => o.value === value)) node.append(new Option(value, value));
  return Object.assign(node, {name, value: value || ''});
}

function sendAnswer(task, field, value) {
  return run(() => request('events/' + task.id + '/answer', 'POST', {version: task.version, field, value}),
    'Answer saved').then(done => done && $('#detail').focus({preventScroll: true}));
}

function confirmation(task) {
  const lean = task.decision.lean || task.prediction?.lean;
  return el('div', '', lean ? el('p', '', 'Gợi ý của mô hình: ' +
      (lean === 'APPLIES' ? 'có thể áp dụng' : 'có thể không áp dụng')) : '',
    el('div', 'actions', ...Object.entries(answers).map(([value, label]) =>
      button(label, () => sendAnswer(task, 'applies', value)))));
}

// Return the question or recorded answer of an open task, or nothing when it is decided.
function eligibility(task) {
  const {question} = task;
  const node = el('div', 'question');
  const confirm = () => {
    node.replaceChildren(el('strong', '', 'Việc này có áp dụng cho bạn không?'), confirmation(task));
    node.querySelector('button').focus();
  };
  if (task.confirmation) {
    node.append(el('strong', '', 'Bạn đã trả lời: ' + answers[task.confirmation]),
      el('div', 'actions', button('Đổi câu trả lời', confirm)));
  } else if (question && question.field !== 'applies') {
    const typed = question.field === 'cohort';
    const input = typed ? year() : pick(question.field, question.options, 'Chọn');
    Object.assign(input, {required: true, ariaLabel: question.prompt});
    node.append(el('strong', '', question.prompt),
      el('p', '', 'Câu trả lời được lưu vào hồ sơ và dùng cho mọi việc.'),
      form(() => sendAnswer(task, question.field, typed ? Number(input.value) : input.value),
        el('div', 'actions', input, el('button', 'primary', 'Trả lời'))),
      button('Chỉ trả lời cho việc này', confirm));
  } else if (task.decision.label === 'UNCLEAR') {
    node.append(el('strong', '', question ? question.prompt : 'Việc này có áp dụng cho bạn không?'),
      confirmation(task));
  } else {
    return null;
  }
  return node;
}

function decidedBy(task) {
  const automatic = ({provider, label, confidence}, named) => {
    if (provider === 'mail-recipient') {
      return label === 'UNCLEAR' ? 'Thư không nêu đối tượng nhưng có điều kiện'
        : 'Áp dụng vì thư được gửi cho bạn; thư không nêu đối tượng';
    }
    return provider + (named ? ' · ' + labels[label] : '')
      + (confidence == null ? '' : ' · ' + (confidence * 100).toFixed(1) + '%');
  };
  if (task.decision.provider !== 'student') return automatic(task.decision);
  return 'Bạn đã xác nhận' + (task.prediction ? ' · ' + automatic(task.prediction, true) : '');
}

function details(task) {
  const pane = $('#detail');
  pane.replaceChildren();
  if (!task) return;
  const dates = Object.entries(dateNames).filter(([key]) => task[key]).map(([key, name]) =>
    el('div', '', el('span', 'muted', name + ' · '), el('strong', '', dateLabel(task[key])),
      task.edited.includes(key) ? el('small', '', ' · Edited') : ''));
  pane.append(el('div', 'row', el('div', 'eyebrow', 'Task details'), badge(task)),
    el('h2', '', task.action),
    el('div', 'dates', ...(dates.length ? dates : [el('div', 'muted', 'No date yet')])),
    el('p', 'muted', (task.inferred ? 'Inferred year · ' : '') + 'Your status · ' + task.status));
  if (task.source_status === 'unknown') {
    pane.append(el('p', 'muted', schoolStatus.unknown));
  }
  if (task.status_review) {
    pane.append(el('div', 'notice',
      el('p', '', 'Check the original notice for cancellation or postponement. BamiBERT cannot confirm school status.'),
      el('p', '', 'What did the school confirm?'),
      el('div', 'row', ...['scheduled', 'postponed', 'cancelled'].map(status =>
        button(schoolStatus[status], () => run(() =>
          request('events/' + task.id + '/seen', 'POST', {
            version: task.version, confirm_status_review: true, verified_status: status
          })))))));
  }
  if (task.extraction_review) {
    const fields = task.review_dates.map(key => dateNames[key]).join(', ') || 'dates';
    pane.append(el('p', 'notice', 'Conflicting dates. Use Edit task to confirm ' + fields + '.'));
  }
  if (fresh(task).length) pane.append(chips(fresh(task)));
  const path = 'events/' + task.id;
  if (['postponed', 'cancelled'].includes(task.source_status)) {
    const text = task.extractor === 'bamibert-space' && anchor(task)
      ? 'The previous school status was ' + task.source_status + '. Verify the date with the school before acting.'
      : task.source_status === 'postponed'
      ? 'The school postponed this event. The old date no longer applies; wait for a new notice.'
      : 'The school cancelled this event.';
    pane.append(el('div', 'notice ' + task.source_status, text,
      task.status_text ? el('small', '', ' Source wording: “' + task.status_text + '”.') : ''));
  }
  if (alertsOf(task).includes('edit_overridden')) {
    pane.append(el('div', 'notice', 'The school changed or removed a date you had corrected, so your edit no longer applies.'));
  }
  if (task.suggestion) {
    const merge = () => run(async () => {
      const next = await request(path + '/merge', 'POST', {version: task.version, into: task.suggestion.event_id});
      selected = task.suggestion.event_id;
      filter = 'All';
      return next;
    }, 'Notice merged');
    pane.append(el('div', 'question', el('strong', '', 'Is this an update to “' + task.suggestion.action + '”?'),
      el('p', '', 'Merging applies this notice to that task and keeps both histories.'),
      el('div', 'actions', button('Merge', merge, 'primary'),
        button('Keep separate', () => run(() => request(path + '/separate', 'POST', {version: task.version}))))));
  }
  const asked = task.status === 'open' && eligibility(task);
  if (asked) pane.append(asked);
  pane.append(el('div','block', el('div','eyebrow', sources[task.source] + ' evidence'),
    highlight(task.text, task.spans),
    el('small','',decidedBy(task) + (task.synthetic ? ' · Synthetic notice' : ' · Privacy review required'))));
  for (const notice of task.basis) {
    pane.append(el('div', 'block', el('div', 'eyebrow', 'Earlier notice'), highlight(notice.text, notice.spans),
      el('small', '', 'Audience, channel or conditions missing from the latest notice come from here.')));
  }
  const actions = el('div','actions block',button('Edit task', () => editTask(task)));
  if (anchor(task) && task.status === 'open' && task.decision.label === 'APPLIES') {
    actions.append(button('Export .ics', () => run(() => downloadCalendar(task)), 'primary'));
  }
  pane.append(actions, el('div', 'block', el('h3', '', 'Timeline of changes'),
    el('ol', 'versions', ...changesFor(task).reverse().map(entry))));
}

function render() {
  const {events, profile, pending_feeds: pending} = board;
  if (viewed && viewed.id !== selected) viewed = null;
  const open = events.filter(t => t.status === 'open');
  const filters = {All:events, 'For me':open.filter(t => t.decision.label === 'APPLIES'),
    'To review':open.filter(t => t.decision.label === 'UNCLEAR' || t.suggestion || t.status_review || t.extraction_review),
    Changed:events.filter(t => alertsOf(t).length),
    Closed:events.filter(t => t.status !== 'open')};
  $('#mode').textContent = events.some(t => t.synthetic) ? 'Student workspace · Demo' : 'Student workspace';
  $('#mode').textContent += board.calendar ? ' · Saved' : '';
  $('#storage').textContent = board.calendar ? 'Saved workspace' : 'Session-only workspace';
  $('#counts').textContent = open.length + ' open tasks · ' + filters['To review'].length + ' need review · '
    + filters.Changed.length + ' changed';
  $('#profile').textContent = profile.cohort ? 'K' + String(profile.cohort).slice(-2) : 'Profile';
  $('#feed-label').textContent = pending.length ? 'Demo feed updates' : 'Sources';
  $('#feeds').replaceChildren();
  const remaining = {};
  for (const source of pending) remaining[source] = (remaining[source] || 0) + 1;
  for (const [source, count] of Object.entries(remaining)) {
    $('#feeds').append(button(sources[source] + ' +' + count, () => run(async () => {
      const next = await request('watchers/' + source + '/poll', 'POST');
      selected = next.changes.at(-1).event_id;
      filter = 'All';
      return next;
    }, 'Notice updated'), 'live'));
  }
  $('#feeds').append(button('School notices', showSchools), button('↻ Refresh', () => run(() => request('timeline'), 'Timeline refreshed')));
  $('#tabs').replaceChildren();
  for (const key of Object.keys(filters)) {
    const tab = button(key + '  ' + filters[key].length, () => { filter = key; viewed = null; render(); });
    tab.setAttribute('aria-pressed', key === filter);
    $('#tabs').append(tab);
  }
  const list = $('#timeline');
  list.replaceChildren();
  const shown = filters[filter];
  if (!shown.some(t => t.id === selected)) selected = shown[0]?.id;
  if (!shown.length) list.append(el('p','muted',events.length ? 'No tasks in this view.' : 'Add a notice to start tracking.'));
  for (const task of shown) {
    const [day, month] = dateLabel(anchor(task)).split(' ');
    const date = el('div','date',el('strong','',anchor(task) ? day : '–'),el('span','',anchor(task) ? month : 'TBD'));
    const card = button('', () => {
      selected = task.id;
      viewed = {id: task.id, alerts: alertsOf(task)};
      render();
      $('#detail').focus({preventScroll:true});
      if (matchMedia('(max-width:850px)').matches) $('#detail').scrollIntoView();
      // Opening a changed task counts as seeing its alerts.
      if (task.attention.length) markSeen(task);
    },'card');
    card.setAttribute('aria-current', selected === task.id);
    card.append(el('div','card-head',el('small','',sources[task.source] + ' · v' + task.version), badge(task)));
    if (fresh(task).length) card.append(chips(fresh(task)));
    card.append(el('h3','',task.action));
    const old = alertsOf(task).some(a => a === 'earlier' || a === 'later') && previousDate(task);
    if (old) card.append(el('div', 'moved', el('del', '', dateLabel(old)), ' → ', el('ins', '', dateLabel(anchor(task)))));
    card.append(el('div','muted',[...task.audience, ...task.channel].join(' · ')));
    if (task.suggestion) card.append(el('div', 'muted hint', 'Possible update of “' + task.suggestion.action + '”'));
    list.append(el('div','entry',date,card));
  }
  details(shown.find(t => t.id === selected));
}

function editTask(task) {
  const inputs = Object.keys(dateNames).map(key =>
    Object.assign(el('input',''), {type:'date', name:key, value:task[key] || ''}));
  const status = el('select','',...['open','done','cancelled'].map(s => new Option(s,s)));
  status.name = 'status';
  status.value = task.status;
  const confirmations = [];
  for (const input of inputs.filter(field => task.review_dates.includes(field.name))) {
    const label = dateNames[input.name];
    const keep = Object.assign(el('input', ''), {type:'checkbox', name:'confirm-' + input.name});
    const absent = Object.assign(el('input', ''), {type:'checkbox', name:'absent-' + input.name});
    if (input.value) {
      confirmations.push(el('label', '', keep, ' Confirm current ' + label.toLowerCase() + ' (' + input.value + ')'));
      input.oninput = () => { keep.checked = false; keep.disabled = input.value !== task[input.name]; };
    }
    absent.onchange = () => {
      if (absent.checked) keep.checked = false;
      keep.disabled = absent.checked || input.value !== task[input.name];
      input.disabled = absent.checked;
    };
    confirmations.push(el('label', '', absent, ' Confirm no date for “' + label + '”'));
  }
  dialog('Edit task', form(data => {
    const patch = {version:task.version, status:data.get('status')};
    for (const input of inputs) {
      if (data.has('absent-' + input.name)) {
        patch[input.name] = null;
      } else if (input.value && (input.value !== task[input.name] || data.has('confirm-' + input.name))) {
        patch[input.name] = input.value;
      }
    }
    run(() => request('events/' + task.id,'PATCH',patch), 'Task saved');
  }, ...inputs.map(input => el('label', '', dateNames[input.name], input)),
    ...confirmations, el('label','','Status',status), el('button','primary','Save task')));
}

function showKey(key, path) {
  const {webcal} = feedLinks(path);
  const field = Object.assign(el('input', ''), {readOnly: true, value: key, ariaLabel: 'Workspace key'});
  const open = Object.assign(el('a', 'button primary', 'Open in calendar app'), {href: webcal});
  dialog('Keep your workspace key', el('p', 'muted', 'This browser remembers the key. Copy it to open the ' +
    'timeline elsewhere or to run tools/watch.py --workspace. It is shown only once.'), field,
    el('div', 'actions', open, button('Copy key', () => run(() => navigator.clipboard.writeText(key), 'Key copied'))));
}

function calendarSection() {
  if (!board.calendar) {
    const create = () => {
      let link;
      run(async () => {
        link = await request('calendar', 'POST');
        rememberKey(link.key);
        return request('timeline');
      }, 'Calendar link created').then(done => done && showKey(link.key, link.path));
    };
    return el('div', 'block', el('h3', '', 'Calendar link'),
      el('p', 'muted', 'Save this timeline on the server to get a link that calendar apps subscribe to. ' +
        'Date changes then reach your calendar without another import. The server keeps your notices, ' +
        'history and profile until you stop saving, or for 90 days without use.'),
      el('div', 'actions', button('Save and create link', create, 'primary')));
  }
  const {http, webcal} = feedLinks(board.calendar);
  const open = Object.assign(el('a', 'button primary', 'Open in calendar app'), {href: webcal});
  return el('div', 'block', el('h3', '', 'Calendar link'),
    el('p', 'muted', 'Anyone with this link can read the task names and dates. Create a new link to disable the old one.'),
    Object.assign(el('input', ''), {readOnly: true, value: http, ariaLabel: 'Calendar link'}),
    el('div', 'actions', open,
      button('Copy link', () => run(() => navigator.clipboard.writeText(http), 'Link copied')),
      button('New link', () => run(async () => {
        await request('calendar/rotate', 'POST');
        return request('timeline');
      }, 'Old link disabled')),
      button('Stop saving', () => run(async () => {
        await request('calendar', 'DELETE');
        rememberKey(null);
        return request('timeline');
      }, 'Saved copy deleted'))));
}

$('#profile').onclick = () => run(async () => {
  profileOptions ??= await request('profile-options');
  const {profile} = board;
  const picks = Object.entries(profileNames).map(([name, label]) =>
    el('label', '', label, pick(name, profileOptions[name], 'Chưa cung cấp', profile[name])));
  dialog('Student profile',
    el('p', 'muted', 'Your profile helps decide which tasks apply. Every field is optional, and an empty one is not used.'),
    form(data => run(() => request('profile', 'PUT', {
      cohort: Number(data.get('cohort')) || null,
      ...Object.fromEntries(Object.keys(profileNames).map(name => [name, data.get(name) || null])),
    }), 'Profile saved'),
    el('label', '', 'Admission year', year(profile.cohort)), ...picks, el('button', 'primary', 'Save profile')));
});

$('#import').onclick = () => {
  const stream = Object.assign(el('input',''), {value:'course',required:true,pattern:'[a-z0-9_\\-]{1,64}'});
  const text = Object.assign(el('textarea',''),{required:true,maxLength:16000,
    value:'Đăng ký hội thảo | K24 | Hạn 26/12/2026 | Moodle'});
  const remote = Object.assign(el('input',''), {type:'checkbox', disabled:!board.bamibert_available});
  const submit = el('button','primary','Import notice');
  const progress = el('p','muted');
  progress.setAttribute('role','status');
  const consent = board.bamibert_available
    ? ' Use BamiBERT. Send prepared text and date to Hugging Face only for synthetic examples or content reviewed for privacy and approved for this provider.'
    : ' BamiBERT is not configured on this server.';
  const published = Object.assign(el('input',''), {type:'date'});
  const demoText = text.value;
  const example = 'Sinh viên nộp hồ sơ học bổng trước ngày 25/12/2026.';
  remote.onchange = () => {
    if (text.value === (remote.checked ? demoText : example)) text.value = remote.checked ? example : demoText;
    text.maxLength = remote.checked ? 12000 : 16000;
  };
  dialog('Add notice',el('p','muted','Use synthetic web text. Keep the stream and action identical to revise a task. ' +
    'Date fields start with Hạn, Bắt đầu or Diễn ra. A field such as Tạm hoãn or Hủy reports a change of plan.'),
    form(() => importNotice(submit, async () => {
      const fields = [submit, stream, remote, text, published];
      fields.forEach(field => { field.disabled = true; });
      progress.textContent = remote.checked ? 'Extracting with BamiBERT. This can take a few minutes…' : 'Importing…';
      try {
        const next = await request('notices','POST',{
          kind:'web', stream:stream.value, text:text.value,
          use_bamibert:remote.checked, reference_date:published.value || null
        });
        return next;
      } finally {
        fields.forEach(field => { field.disabled = false; });
        remote.disabled = !board.bamibert_available;
        progress.textContent = '';
      }
    }), el('label','','Stream ID',stream),
      el('label','',remote,consent),
      el('label','','Publication date (optional)',published),
      el('label','','Notice text (demo uses | between fields)',text),
      progress, submit));
};

function schoolNotice(notice) {
  const link = Object.assign(el('a', '', notice.title), {href: notice.url, target: '_blank', rel: 'noopener noreferrer'});
  const facts = notice.published ? ['Posted ' + dateLabel(notice.published)] : [];
  if (notice.date_status === 'missing') facts.push('No posting date');
  if (notice.date_status === 'conflict') facts.push('Dates conflict');
  if (notice.date_status === 'invalid') facts.push(notice.published ? 'Another date is unreadable' : 'Date unreadable');
  if (notice.revision > 1) facts.push('Updated ' + new Date(notice.changed_at).toLocaleString('en-GB'));
  if (notice.warnings.includes('attachment_context_review')) facts.push('Has attachments');
  if (notice.removed) facts.push('Removed by the school');
  return el('li', '', link, el('small', '', facts.join(' · ')));
}

function schoolSection(source, notices) {
  const checked = source.last_success ? ' · ' + new Date(source.last_success).toLocaleString('en-GB') : '';
  const site = Object.assign(el('a', '', new URL(source.listing_url).hostname),
    {href: source.listing_url, target: '_blank', rel: 'noopener noreferrer'});
  const paused = source.paused_until
    ? 'No page is read before ' + new Date(source.paused_until).toLocaleString('en-GB') + '. ' : '';
  return el('div', 'block', el('h3', '', source.institution + ' · ', site),
    // During a pause no first check runs.
    el('p', 'muted', paused + (paused && source.state === 'starting' ? '' : schoolStates[source.state] + checked)),
    notices.length ? el('ul', 'schools', ...notices.map(schoolNotice)) : el('p', 'muted', 'No notice to show yet.'));
}

function pageForm() {
  const url = Object.assign(el('input', ''), {type: 'url', required: true, maxLength: 2000, placeholder: 'https://'});
  const submit = el('button', 'primary', 'Read page');
  const progress = el('p', 'muted');
  progress.setAttribute('role', 'status');
  // Reading takes too long to hold the busy lock, so the user can work in other dialogs.
  const node = form(async () => {
    const started = sessions;
    const shown = () => modal.open && node.isConnected;
    submit.disabled = true;
    $('.error').textContent = '';
    progress.textContent = 'Reading the page. This can take half a minute…';
    try {
      const added = await request('notices', 'POST', {kind: 'url', url: url.value.trim()});
      // The board already holds what the user did meanwhile. A newer last change is this page's.
      const last = added.changes.at(-1);
      const change = last?.seq > (board.changes.at(-1)?.seq ?? 0) ? last : null;
      while (busy) await new Promise(resolve => setTimeout(resolve, 100));
      if (started !== sessions) return;
      // Another action can have changed the timeline since the server answered.
      await run(async () => {
        const next = await request('timeline');
        if (change && shown()) {
          filter = 'All';
          selected = change.event_id;
        }
        return next;
      }, change ? 'School page read' : 'Nothing changed on this page', () => !shown());
    } catch (error) {
      if (started !== sessions) return;
      if (shown()) $('.error').textContent = error.message;
      else notify(error.message);
    } finally {
      submit.disabled = false;
      progress.textContent = '';
    }
  }, el('label', '', 'Add tasks from a page of these schools', url), progress, submit);
  return node;
}

const showSchools = () => run(async () => {
  const list = await request('sources');
  const notices = await Promise.all(list.map(source => request('sources/' + source.id + '/notices')));
  dialog('School notices', el('p', 'muted', list.length
    ? 'Collected automatically from public pages. Open the original before acting: dates are not verified, ' +
      'and these notices change your timeline only when you add their address here.'
    : 'This server does not follow any school page.'),
    ...(list.length ? [pageForm()] : []),
    el('div', 'school-list', ...list.map((source, i) => schoolSection(source, notices[i]))));
});

function reset(demo, key) {
  if (importing) {
    $('.error').textContent = 'Wait for the notice import before switching workspaces.';
    return;
  }
  return run(async () => {
    const next = await startSession(demo, key);
    if (key) rememberKey(key);
    filter = 'All';
    selected = null;
    return next;
  });
}

$('#session').onclick = () => {
  const key = Object.assign(el('input', ''), {name: 'key', required: true, minLength: 16, ariaLabel: 'Workspace key'});
  const content = el('div','',el('p','muted','Starting over closes this session. A saved workspace stays available with its key.'),
    el('div','actions',button('Restart demo',() => reset(true)),button('Start empty',() => reset(false))),
    calendarSection(),
    el('div', 'block', el('h3', '', 'Open a saved workspace'),
      form(data => reset(false, data.get('key').trim()), key, el('button', '', 'Open'))));
  if (['localhost','127.0.0.1'].includes(location.hostname)) {
    content.append(el('p','muted','Local watcher access grants control of this session. Paste the token only into tools/watch.py.'),
      el('div','actions',button('Copy session token',() => run(async () => {
        await connectWatcher();
        modal.close();
      }, 'Token copied'))));
  }
  dialog('Session tools',content);
};
$('.close').onclick = () => modal.close();
// The close event fires late, so a dialog reopened in the meantime keeps its content.
modal.onclose = () => {
  if (!modal.open) $('#dialog-body').replaceChildren();
};

async function boot() {
  if (busy) return;
  let key = savedKey();
  let failure = {message: ''};
  const open = () => run(() => startSession(!key, key).catch(error => {
    failure = error;
    throw error;
  }));
  let opened = await open();
  // Forget the key only when the server no longer has the workspace, not on a temporary failure.
  if (!opened && key && failure.status === 404) {
    rememberKey(key = null);
    opened = await open();
    if (opened) notify('The saved workspace expired or was deleted. A new demo opened.');
  }
  for (const id of ['#profile', '#import', '#session']) $(id).disabled = !opened;
  if (opened) return;
  $('#timeline').replaceChildren(
    el('p', 'muted', key ? 'Your saved timeline could not be opened. This browser still remembers its key.'
      : 'No timeline could be opened.'),
    el('p', 'muted', failure.message),
    button('Try again', boot, 'primary'));
}
boot();
