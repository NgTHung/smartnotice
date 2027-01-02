import {request, openDemo, closeDemo, enter, logout, loggedIn, bearer, forgetLogin, copyToken, oldKey,
  forgetOldKey} from './api.js';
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
// What the service offers, and the account behind the login of this tab.
let service, account;
// The opened task and the alerts it had, shown until the user leaves it.
let viewed;
// The task in the detail pane with its evidence and history, the board it belongs to and what the pane shows.
let detail, detailBoard, painted;
// The task version whose checklist is being written, and the versions where that failed.
let asking, unasked = new Set();

function el(tag, className, ...children) {
  const node = document.createElement(tag);
  node.className = className;
  node.append(...children.filter(child => child || child === 0));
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

const importing = new Set();
const pendingReads = new Map();

function markSeen(task) {
  pendingReads.set(task.id, {version: task.version, session: bearer()});
  flushReads();
}

function flushReads() {
  if (busy) return;
  for (const [id, read] of pendingReads) {
    pendingReads.delete(id);
    if (!board || read.session !== bearer()) continue;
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
    if (modal.open) $('#modal .error').textContent = wait;
    else notify(wait);
    return false;
  }
  busy = true;
  try {
    const next = await action();
    if (next) {
      board = next;
      if (!keepDialog() && owner && owner === $('#dialog-body').firstElementChild) modal.close();
      show('workspace');
      render();
    }
    if (message) notify(typeof message === 'function' ? message() : message);
    return true;
  } catch (error) {
    fail(error, modal.open && !keepDialog());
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
  const started = bearer();
  if (importing.has(started) || busy) {
    $('#modal .error').textContent = 'Wait for the current request before importing another notice.';
    return;
  }
  $('#modal .error').textContent = '';
  importing.add(started);
  try {
    const next = await action();
    if (started !== bearer()) return;
    notify(next.changed.length ? 'Notice added' : 'Nothing changed. This notice was added before.');
    if (modal.open && submit.isConnected) {
      filter = 'All';
      selected = next.changed.at(-1) ?? selected;
      board = next;
      modal.close();
      render();
    } else {
      if (busy) refreshAfterImport = true;
      else await refreshTimeline();
    }
  } catch (error) {
    if (started !== bearer()) return;
    fail(error, modal.open && submit.isConnected);
  } finally {
    importing.delete(started);
  }
}

function fail(error, inDialog = false) {
  if (error.code === 'login_required') showLogin('login', 'Your login ended. Log in again.');
  else if (error.code === 'workspace_required' && loggedIn()) showStorageNotice();
  else if (inDialog) $('#modal .error').textContent = error.message;
  else if (!$('#welcome').hidden) $('#welcome .error').textContent = error.message;
  else notify(error.message);
}

function dialog(title, ...body) {
  $('#modal .error').textContent = '';
  $('#dialog-body').replaceChildren(el('h2', '', title), ...body);
  if (!modal.open) modal.showModal();
}

function show(view) {
  $('#welcome').hidden = view !== 'welcome';
  $('#workspace').hidden = view !== 'workspace';
  for (const id of ['#profile', '#import', '#account']) $(id).hidden = view !== 'workspace';
}

function welcome(title, ...body) {
  if (modal.open) modal.close();
  board = selected = viewed = detail = detailBoard = painted = asking = null;
  unasked = new Set();
  // The next person at this browser must not find the previous timeline in the page.
  for (const id of ['#timeline', '#detail', '#counts', '#feeds', '#tabs']) $(id).replaceChildren();
  filter = 'All';
  $('#welcome .error').textContent = '';
  $('#welcome-body').replaceChildren(el('h2', '', title), ...body.filter(Boolean));
  $('#storage').textContent = 'SmartNotice';
  show('welcome');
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

function alertsOf(task) {
  return viewed?.id === task.id ? [...new Set([...viewed.alerts, ...task.attention])] : task.attention;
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

const version = task => task.id + ' ' + task.version;

// Ask the server for one checklist at a time. The user can answer or leave the task meanwhile.
async function askChecklist() {
  if (asking || !detail?.checklist_available || unasked.has(version(detail.task))) return;
  const {task} = detail;
  const own = asking = {version: version(task)};
  paint();
  try {
    await request('events/' + task.id + '/checklist', 'POST', {version: task.version});
  } catch (error) {
    if (asking !== own) return;
    unasked.add(own.version);
    if (['login_required', 'workspace_required'].includes(error.code)) return fail(error);
  }
  if (asking !== own) return; // The user logged out meanwhile.
  asking = null;
  // The answer can belong to a task or board that is no longer shown, so load the detail again.
  detailBoard = null;
  if (selected) showDetail(selected);
}

// Tell why an unclear task has no checklist yet.
function checklistState(task) {
  if (asking?.version === version(task)) {
    const line = el('p', 'muted', 'Đang soạn câu hỏi chi tiết từ thông báo…');
    line.setAttribute('role', 'status');
    return line;
  }
  if (!detail.checklist_available || !unasked.has(version(task))) return '';
  return el('p', 'muted', 'Chưa tạo được câu hỏi chi tiết. Bạn vẫn có thể trả lời chung. ', button('Thử lại', () => {
    unasked.delete(version(task));
    askChecklist();
  }, 'link'));
}

function requirements(task) {
  return [['Đối tượng', task.audience], ['Điều kiện', task.conditions]].filter(([, texts]) => texts.length)
    .map(([name, texts]) => el('p', '', el('b', '', name + ': '), texts.join(' · ')));
}

// Ask one item. An answer from the profile shows as text until the student changes it.
function itemField(item, stored, known) {
  const choices = el('div', 'actions', ...Object.entries(answers).map(([value, label]) => el('label', 'choice',
    Object.assign(el('input', ''), {type: 'radio', name: item.id, value, checked: stored === value}), label)));
  const node = el('fieldset', '', el('legend', '', item.question), el('p', 'muted', '“' + item.quote + '”'));
  if (stored || !known) {
    node.append(choices);
  } else {
    const line = el('p', '', answers[known] + ', theo hồ sơ ', button('Đổi', () => {
      line.replaceWith(choices);
      choices.querySelector('input').focus();
    }, 'link'));
    node.append(line);
  }
  return node;
}

// List each item once. With several routes, an item of all routes comes first, and any
// other shared item stands in its first route.
function routeGroups({items, routes}, draw) {
  if (routes.length === 1) return items.map(draw);
  const byId = Object.fromEntries(items.map(item => [item.id, item]));
  const common = items.filter(item => routes.every(route => route.includes(item.id)));
  const shown = new Set(common.map(item => item.id));
  const groups = common.length ? [el('b', '', 'Yêu cầu chung'), ...common.map(draw)] : [];
  groups.push(el('b', '', 'Bạn cần đáp ứng một trong các nhóm sau'));
  routes.forEach((route, i) => {
    const group = el('div', 'route', el('b', '', 'Nhóm ' + (i + 1)));
    const own = route.filter(id => !common.includes(byId[id]));
    if (!own.length) group.append(el('p', '', 'Không có yêu cầu thêm.'));
    for (const id of own) {
      group.append(shown.has(id) ? el('p', '', 'Như câu hỏi ở trên: ' + byId[id].question) : draw(byId[id]));
      shown.add(id);
    }
    groups.push(group);
  });
  return groups;
}

function checklistForm(task, confirm) {
  const {checklist} = task;
  const draw = item => itemField(item, checklist.answers[item.id], detail.profile_answers[item.id]);
  return [el('strong', '', 'Bạn có đáp ứng các yêu cầu này không?'), ...requirements(task),
    form(data => run(() => request('events/' + task.id + '/checklist', 'PUT', {version: task.version,
      checklist: checklist.id, answers: Object.fromEntries(data)}), 'Answer saved')
      .then(done => done && $('#detail').focus({preventScroll: true})),
    ...routeGroups(checklist, draw),
    el('div', 'actions', el('button', 'primary', 'Xem kết quả'), button('Trả lời chung cho việc này', confirm))),
    el('p', 'muted', 'Câu hỏi do AI soạn từ thông báo công khai. Hồ sơ và câu trả lời không được gửi đi.')];
}

function checklistResult(task, change, confirm) {
  const {checklist} = task;
  const draw = item => {
    const stored = checklist.answers[item.id], known = detail.profile_answers[item.id];
    const given = stored ? answers[stored] : known ? answers[known] + ', theo hồ sơ' : 'Chưa trả lời';
    return el('p', '', item.question + ' ', el('b', '', given));
  };
  const open = task.decision.label === 'UNCLEAR';
  return [el('strong', '', open ? 'Chưa đủ thông tin để kết luận.' : 'Câu trả lời của bạn'),
    ...routeGroups(checklist, draw),
    el('div', 'actions', button('Đổi câu trả lời', change), open && button('Trả lời chung cho việc này', confirm))];
}

// Return the question or recorded answer of an open task, or nothing when it is decided.
function eligibility(task) {
  const {question, checklist} = task;
  const node = el('div', 'question');
  const confirm = () => {
    node.replaceChildren(el('strong', '', 'Việc này có áp dụng cho bạn không?'), confirmation(task));
    node.querySelector('button').focus();
  };
  const direct = ['yes', 'no'].includes(task.confirmation);
  const open = task.decision.label === 'UNCLEAR' || task.decision.provider === 'student-checklist';
  if (task.decision.provider === 'mail-recipient') {
    node.append(el('strong', '', 'Việc này áp dụng vì thư được gửi cho bạn.'),
      el('div', 'actions', button('Không áp dụng cho tôi', () => sendAnswer(task, 'applies', 'no'))));
  } else if (checklist && !checklist.outdated && !direct && open) {
    const change = () => {
      node.replaceChildren(...checklistForm(task, confirm));
      node.querySelector('input,button').focus();
    };
    node.append(...(checklist.submitted ? checklistResult(task, change, confirm) : checklistForm(task, confirm)));
  } else if (task.confirmation) {
    node.append(el('strong', '', 'Bạn đã trả lời: ' + answers[task.confirmation]),
      el('div', 'actions', button('Đổi câu trả lời', confirm)), checklistState(task));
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
      confirmation(task), checklistState(task));
  } else {
    return null;
  }
  return node;
}

function decidedBy(task) {
  const automatic = ({provider, label, confidence}, named) => {
    if (provider === 'mail-recipient') return 'Áp dụng vì thư được gửi cho bạn';
    return provider + (named ? ' · ' + labels[label] : '')
      + (confidence == null ? '' : ' · ' + (confidence * 100).toFixed(1) + '%');
  };
  const own = {student: 'Bạn đã xác nhận', 'student-checklist': 'Theo câu trả lời của bạn'}[task.decision.provider];
  return (own || automatic(task.decision)) + (task.prediction ? ' · ' + automatic(task.prediction, true) : '');
}

// Load the selected task. The list has no evidence or history, because notices can be long.
async function showDetail(id) {
  const pane = $('#detail'), wanted = board;
  if (detail?.task.id !== id) {
    detail = detailBoard = painted = null;
    pane.replaceChildren(id ? el('p', 'muted', 'Loading…') : '');
  }
  if (!id || detailBoard === board) return paint();
  try {
    const next = await request('events/' + id);
    if (selected !== id || board !== wanted) return;
    detail = next;
    detailBoard = board;
    paint();
    askChecklist();
  } catch (error) {
    if (selected !== id || board !== wanted) return;
    if (!detail) pane.replaceChildren(el('p', 'muted', 'The details did not load. Refresh to try again.'));
    fail(error);
  }
}

// Redraw only what changed, so an answer being typed survives an update elsewhere.
function paint() {
  if (!detail) return;
  const key = version(detail.task);
  const content = JSON.stringify([detail, alertsOf(detail.task), asking?.version === key, unasked.has(key)]);
  if (content === painted) return;
  // The pressed button disappears, so keep keyboard users in the pane.
  const focused = $('#detail').contains(document.activeElement);
  details(detail.task, detail.changes);
  if (focused) $('#detail').focus({preventScroll: true});
  painted = content;
}

function details(task, changes) {
  const pane = $('#detail');
  pane.replaceChildren();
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
    const text = task.extractor === 'bamibert-space' && !task.status_verified && anchor(task)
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
  actions.append(button('Remove task', () => confirmRemoval(task), 'danger'));
  pane.append(actions, el('div', 'block', el('h3', '', 'Timeline of changes'),
    el('ol', 'versions', ...changes.toReversed().map(entry))));
}

function render() {
  const {events, profile, pending_feeds: pending} = board;
  if (viewed && viewed.id !== selected) viewed = null;
  const open = events.filter(t => t.status === 'open');
  const filters = {All:events, 'For me':open.filter(t => t.decision.label === 'APPLIES'),
    'To review':open.filter(t => t.decision.label === 'UNCLEAR' || t.suggestion || t.status_review || t.extraction_review),
    Changed:events.filter(t => alertsOf(t).length),
    Closed:events.filter(t => t.status !== 'open')};
  const owned = loggedIn();
  $('#mode').textContent = owned ? 'Signed in as ' + account : 'Demo · Invented notices';
  $('#storage').textContent = owned ? 'Stored in your account' : 'Demo timeline, not stored';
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
      selected = next.changed.at(-1) ?? selected;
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
    const old = alertsOf(task).some(a => a === 'earlier' || a === 'later') && task.moved_from;
    if (old) card.append(el('div', 'moved', el('del', '', dateLabel(old)), ' → ', el('ins', '', dateLabel(anchor(task)))));
    card.append(el('div','muted',[...task.audience, ...task.channel].join(' · ')));
    if (task.suggestion) card.append(el('div', 'muted hint', 'Possible update of “' + task.suggestion.action + '”'));
    list.append(el('div','entry',date,card));
  }
  showDetail(selected);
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

function confirmRemoval(task) {
  dialog('Remove task', el('p', '', 'This deletes “' + task.action + '” with its evidence and history. It cannot be ' +
    'undone. Adding the same notice again does not restore the task, but a changed notice adds it as a new one.'),
    el('div', 'actions', button('Remove task', () => run(() =>
      request('events/' + task.id + '?version=' + task.version, 'DELETE'), 'Task removed'), 'danger')));
}

const refresh = (path, method) => async () => {
  await request(path, method);
  return request('timeline');
};

function renameCalendar() {
  const name = Object.assign(el('input', ''), {required: true, pattern: '[a-z0-9\\-]{12,40}', maxLength: 40,
    title: '12 to 40 lowercase letters without accents, digits or hyphens', autocapitalize: 'none', spellcheck: false,
    placeholder: 'lich-hoc-cua-toi'});
  dialog('Change calendar link',
    el('p', 'muted', 'Three random letters are added to the name. Anyone who guesses the link can read your task names and dates, ' +
      'so avoid your name or student ID. ' +
      'With a new name, the old link stops working and calendar apps need the new one. The current name keeps the link.'),
    form(() => run(async () => {
      await request('calendar', 'PUT', {name: name.value});
      return request('timeline');
    }, 'Link saved').then(done => done && $('#account').onclick()),
    el('label', '', 'Link name (12 to 40 lowercase letters, digits or hyphens)', name),
    el('button', 'primary', 'Save link')));
}

function calendarSection() {
  if (!board.calendar) {
    return el('div', 'block', el('h3', '', 'Calendar link'),
      el('p', 'muted', 'Create a link that calendar apps subscribe to. Date changes then reach your ' +
        'calendar without another import.'),
      el('div', 'actions', button('Create link', () => run(refresh('calendar', 'POST'),
        'Link created').then(done => done && $('#account').onclick()), 'primary')));
  }
  const {http, webcal} = feedLinks(board.calendar);
  const open = Object.assign(el('a', 'button primary', 'Open in calendar app'), {href: webcal});
  return el('div', 'block', el('h3', '', 'Calendar link'),
    el('p', 'muted', 'Anyone with this link can read the task names and dates. Create a new link to disable the old one.'),
    Object.assign(el('input', ''), {readOnly: true, value: http, ariaLabel: 'Calendar link'}),
    el('div', 'actions', open,
      button('Copy link', () => run(() => navigator.clipboard.writeText(http), 'Link copied')),
      button('Change link', renameCalendar),
      button('New link', () => run(refresh('calendar/rotate', 'POST'), 'Old link disabled')),
      button('Remove link', () => run(refresh('calendar', 'DELETE'), 'Calendar link removed'))));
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

const bamibertProgress = 'Extracting with BamiBERT. This can take a few minutes…';

const bamibertHosts = {worker: 'a computer of the SmartNotice team', space: 'Hugging Face'};

function bamibertOption() {
  const remote = Object.assign(el('input', ''), {type: 'checkbox', disabled: !board.bamibert_available});
  const [first, fallback] = board.bamibert_hosts.map(host => bamibertHosts[host]);
  const text = board.bamibert_available
    ? 'Use BamiBERT. The redacted text and the publication date go to ' + first + '. ' +
      (fallback ? 'If it gives no usable answer, they also go to ' + fallback + '. ' : '') +
      'It reads up to ' + board.bamibert_text_limit.toLocaleString('en-GB') + ' characters. ' +
      'Use this only for public or invented notices.'
    : 'BamiBERT is not configured on this server.';
  return {remote, label: el('label', '', remote, text)};
}

$('#import').onclick = () => {
  const stream = Object.assign(el('input',''), {value:'course',required:true,pattern:'[a-z0-9_\\-]{1,64}'});
  const text = Object.assign(el('textarea',''),{required:true,maxLength:16000,
    value:'Đăng ký hội thảo | K24 | Hạn 26/12/2026 | Moodle'});
  const {remote, label} = bamibertOption();
  const submit = el('button','primary','Import notice');
  const progress = el('p','muted');
  progress.setAttribute('role','status');
  const published = Object.assign(el('input',''), {type:'date'});
  const demoText = text.value;
  const example = 'Sinh viên nộp hồ sơ học bổng trước ngày 25/12/2026.';
  const limit = text.maxLength;
  remote.onchange = () => {
    text.maxLength = remote.checked ? board.bamibert_text_limit : limit;
    if (text.value === (remote.checked ? demoText : example)) text.value = remote.checked ? example : demoText;
  };
  const allowed = loggedIn() && service.checklists
    ? 'Only add public web text. It can be sent to an AI service to prepare questions. Do not paste private mail. '
    : 'Use invented web text. ';
  dialog('Add notice',el('p','muted',allowed + 'Keep the stream and action identical to revise a task. ' +
    'Date fields start with Hạn, Bắt đầu or Diễn ra. A field such as Tạm hoãn or Hủy reports a change of plan.'),
    form(() => importNotice(submit, async () => {
      const fields = [submit, stream, remote, text, published];
      fields.forEach(field => { field.disabled = true; });
      progress.textContent = remote.checked ? bamibertProgress : 'Importing…';
      try {
        const next = await request('notices','POST',{
          kind:'web', stream:stream.value, text:text.value,
          use_bamibert:remote.checked, reference_date:published.value || null
        });
        return next;
      } finally {
        fields.forEach(field => { field.disabled = false; });
        remote.disabled = !board?.bamibert_available;
        progress.textContent = '';
      }
    }), el('label','','Stream ID',stream),
      label,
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
  const {remote, label} = bamibertOption();
  const submit = el('button', 'primary', 'Read page');
  const progress = el('p', 'muted');
  progress.setAttribute('role', 'status');
  // Reading takes too long to hold the busy lock, so the user can work in other dialogs.
  const node = form(async () => {
    const started = bearer();
    const shown = () => modal.open && node.isConnected;
    const fields = [submit, url, remote];
    fields.forEach(field => { field.disabled = true; });
    $('#modal .error').textContent = '';
    progress.textContent = remote.checked ? bamibertProgress : 'Reading the page. This can take half a minute…';
    try {
      const added = await request('notices', 'POST', {
        kind: 'url', url: url.value.trim(), use_bamibert: remote.checked
      });
      const changed = added.changed.at(-1);
      while (busy) await new Promise(resolve => setTimeout(resolve, 100));
      if (started !== bearer()) return;
      // Another action can have changed the timeline since the server answered.
      await run(async () => {
        const next = await request('timeline');
        if (changed && shown()) {
          filter = 'All';
          selected = changed;
        }
        return next;
      }, changed ? 'School page read' : 'Nothing changed on this page', () => !shown());
    } catch (error) {
      if (started !== bearer()) return;
      fail(error, shown());
    } finally {
      fields.forEach(field => { field.disabled = false; });
      remote.disabled = !board?.bamibert_available;
      progress.textContent = '';
    }
  }, el('label', '', 'Add tasks from a page of these schools', url), label, progress, submit);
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

const startDemo = empty => run(() => openDemo(empty));

function field(label, name, options) {
  return el('label', '', label, Object.assign(el('input', ''), {name, required: true, ...options}));
}

function showLogin(route, message = '') {
  const creating = route === 'register';
  const link = (text, target) => button(text, () => showLogin(target), 'link');
  const password = field('Password', 'password', {type: 'password', maxLength: 128,
    autocomplete: creating ? 'new-password' : 'current-password', ...(creating && {minLength: 12})});
  const username = field('Username', 'username', {maxLength: 64, autocomplete: 'username', autocapitalize: 'none',
    ...(creating && {minLength: 3, maxLength: 32, pattern: '[A-Za-z0-9._\\-]+'})});
  welcome(creating ? 'Create an account' : 'Log in',
    message && el('p', '', message),
    creating && el('p', 'muted', 'Choose a name that does not identify you: 3 to 32 letters without accents, digits, ' +
      '“.”, “_” or “-”. The password needs at least 12 characters. If you forget it, only the operator of this ' +
      'service can reset it. The account is deleted after 12 hours if you do not accept the storage notice, ' +
      'which comes next.'),
    form(data => run(async () => {
      await enter(route, data.get('username'), data.get('password'));
      return openAccount();
    }), username, password, el('button', 'primary', creating ? 'Create account' : 'Log in')),
    service.registration && (creating ? el('p', 'muted', 'Already registered? ', link('Log in', 'login'))
      : el('p', 'muted', 'New here? ', link('Create an account', 'register'))),
    el('p', 'muted', 'Or ', button('try the demo', () => startDemo(false), 'link'),
      ' with invented notices. It needs no account and stores nothing.'));
}

// Return the timeline of the logged-in account, or ask for consent to store one.
async function openAccount() {
  try {
    const {username, workspace} = await request('me');
    account = username;
    if (workspace) return await request('timeline');
    showStorageNotice();
  } catch (error) {
    if (error.code !== 'storage_unavailable') throw error;
    showUnreadable(error.message);
  }
}

// The login works, but the service cannot load the timeline. Without this page, the user could not leave.
function showUnreadable(message) {
  welcome('Your timeline did not open', el('p', '', message),
    el('p', 'muted', 'Try again first. If this continues, ask the operator of this service, who may be able to ' +
      'restore your data. Deleting it cannot be undone, but lets you start with an empty timeline.'),
    el('div', 'actions', button('Try again', () => run(openAccount), 'primary'), button('Log out', leave),
      button('Delete stored data', confirmDataDeletion, 'danger')));
}

// Raise TERMS_VERSION in workspaces.py when this text changes its meaning.
function storageNotice() {
  return [
    el('p', '', 'SmartNotice keeps your timeline on this server, so it opens on all your devices. It stores:'),
    el('ul', '', el('li', '', 'the text of notices you add, after automatic removal of personal details'),
      el('li', '', 'your tasks, their history and your answers'),
      el('li', '', 'your student profile and calendar link'),
      el('li', '', 'the names of paired computers and the times of their last uploads')),
    el('p', '', 'This data is encrypted on disk, except the names of paired computers and the times of their uploads. ' +
      'The operator of the server can read all of it. Automatic removal can miss personal details, so check a notice before you add it.'),
    el('p', '', 'If you connect mail, the program on your computer removes personal details and sends the remaining text ' +
      'and date here. A computer of the SmartNotice team reads the text to find tasks. If it cannot answer, Hugging Face reads it. ' +
      'Mail is not used for research or training.'),
    el('p', '', 'A task and its history are deleted 90 days after its last date or change. ' +
      'All data is deleted 180 days after your last login or after you accepted this notice, whichever is later, ' +
      'or at once when you delete it under Account. ' +
      'Backups of the server can keep it longer. Your username and login times stay until you delete the account.'),
  ];
}

function showStorageNotice() {
  welcome('Store your timeline', ...storageNotice(),
    el('div', 'actions', button('Accept and continue', () => run(() =>
      request('workspace', 'PUT', {terms_version: service.terms_version})).then(done => done && oldKey() && showMove()), 'primary'),
    button('Log out', leave)));
}

const leave = () => run(async () => {
  await logout();
  showLogin('login');
}, 'Logged out');

function moveForm() {
  const key = field('Workspace key', 'key', {minLength: 16, maxLength: 64, value: oldKey() || ''});
  return form(data => run(async () => {
    const next = await request('workspace/import', 'POST', {key: data.get('key').trim()});
    forgetOldKey();
    return next;
  }, 'Timeline moved to your account'), key, el('button', 'primary', 'Move to my account'));
}

function showMove() {
  dialog('Move your saved timeline', el('p', 'muted', 'This browser remembers a timeline that an earlier version ' +
    'saved. Move it to your account now, or later from the Account menu while your timeline is empty.'), moveForm());
}

function confirmDataDeletion() {
  dialog('Delete stored data', el('p', '', 'This deletes your tasks, their history, your profile and your calendar ' +
    'link. It cannot be undone. Your account stays.'),
    el('div', 'actions', button('Delete stored data', () => run(async () => {
      await request('workspace', 'DELETE');
      showStorageNotice();
    }, 'Stored data deleted'), 'danger')));
}

function confirmAccountDeletion() {
  dialog('Delete account', el('p', '', 'This deletes the account ' + account + ' and all its stored data. ' +
    'It cannot be undone.'),
    form(data => run(async () => {
      await request('me', 'DELETE', {password: data.get('password')});
      forgetLogin();
      showLogin('login');
    }, 'Account deleted'), field('Password', 'password', {type: 'password', autocomplete: 'current-password'}),
    el('button', 'danger', 'Delete account')));
}

function mailSection() {
  return el('div', 'block', button('Connect mail', showMail));
}

function showMail({currentTarget: opener}) {
  const session = bearer();
  const body = el('div', '');
  const pairing = el('div', '');
  pairing.setAttribute('role', 'status');
  let computers;

  const current = (owner = body) => modal.open && owner.isConnected && session === bearer();
  const send = (action, owner = body) => run(async () => {
    if (!current(owner)) return;
    const timeline = board;
    const message = $('#modal .error');
    message.textContent = '';
    try {
      await action();
    } catch (error) {
      // The API clears an ended login before throwing. Check that its timeline is still shown.
      if (error.code === 'login_required' && !bearer() && board === timeline) fail(error);
      else if (current(owner)) message.textContent = error.message;
    }
  });

  async function issueCode() {
    pairing.replaceChildren();
    const {code} = await request('agents/pairing-codes', 'POST');
    if (!current()) return;
    pairing.append(el('p', '', 'Pairing code: ', el('strong', '', code)),
      el('p', 'muted', 'Works once within ten minutes.'),
      el('div', 'source',
        el('div', '', el('code', '', 'smartnotice agent pair ' + location.origin)),
        el('div', '', el('code', '', 'smartnotice agent connect folder <path>')),
        el('div', '', el('code', '', 'smartnotice agent run'))),
      el('p', 'muted', 'Refresh the timeline after the first upload.'));
  }

  function showTerms() {
    const accept = button('Accept', () => send(async () => {
      await request('workspace', 'PUT', {terms_version: service.terms_version});
      if (!current()) return;
      showComputers();
      await issueCode();
    }), 'primary');
    body.replaceChildren(...storageNotice(), el('div', 'actions', accept));
    dialog('Store your timeline', body);
    const title = $('#dialog-body h2');
    title.tabIndex = -1;
    title.focus();
  }

  function showComputers(focusRefresh = false) {
    const newCode = button('New code', () => send(async () => {
      try {
        await issueCode();
      } catch (error) {
        if (error.code !== 'terms_outdated') throw error;
        if (current()) showTerms();
      }
    }), 'primary');

    const refreshComputers = button('Refresh', () => send(async () => {
      const next = await request('agents');
      if (!current()) return;
      if (next.length > computers.length) pairing.replaceChildren();
      computers = next;
      showComputers(true);
    }));
    const rows = computers.map(({id, name, last_upload}) => {
      const revoke = button('Revoke', () => send(async () => {
        await request('agents/' + encodeURIComponent(id), 'DELETE');
        if (!current()) return;
        computers = computers.filter(computer => computer.id !== id);
        showComputers();
      }), 'danger');
      revoke.ariaLabel = 'Revoke ' + name;
      const lastUpload = last_upload
        ? 'Last upload · ' + new Date(last_upload).toLocaleString('en-GB') : 'No upload yet';
      return el('li', 'row', el('div', '', el('strong', '', name), el('div', 'muted', lastUpload)), revoke);
    });
    body.replaceChildren(el('div', 'actions', newCode), pairing,
      el('div', 'block', el('div', 'row', el('h3', '', 'Paired computers'), refreshComputers),
        rows.length ? el('ul', 'paired-computers', ...rows) : el('p', 'muted', 'No paired computers.')));
    dialog('Connect mail', body);
    (focusRefresh ? refreshComputers : newCode).focus();
  }

  send(async () => {
    computers = await request('agents');
    if (current(opener)) showComputers();
  }, opener);
}

function watcherSection() {
  if (!['localhost', '127.0.0.1'].includes(location.hostname)) return '';
  return el('div', 'block', el('h3', '', 'Local watcher'),
    el('p', 'muted', 'The token gives full access to this timeline. Paste it only into tools/watch.py.'),
    el('div', 'actions', button('Copy token', () => run(async () => {
      await copyToken();
      modal.close();
    }, 'Token copied'))));
}

$('#account').onclick = () => {
  if (loggedIn()) {
    dialog(account, el('div', 'actions', button('Log out', leave)), calendarSection(),
      board.events.length ? '' : el('div', 'block', el('h3', '', 'Move a saved timeline'), moveForm()),
      mailSection(), watcherSection(),
      el('div', 'block', el('h3', '', 'Your data'), el('div', 'actions',
        button('Delete stored data', confirmDataDeletion, 'danger'),
        button('Delete account', confirmAccountDeletion, 'danger'))));
    return;
  }
  dialog('Demo', el('p', 'muted', 'The demo ends when you leave the page or after 30 minutes without use.'),
    el('div', 'actions', button('Restart demo', () => startDemo(false)), button('Start empty', () => startDemo(true))),
    service.accounts ? el('div', 'block', el('h3', '', 'Keep a timeline'),
      el('p', 'muted', 'An account stores your own timeline and gives you a calendar link.'),
      el('div', 'actions', ...['login', 'register'].filter(r => r === 'login' || service.registration).map(route =>
        button(route === 'login' ? 'Log in' : 'Create account', () => closeDemo().then(() => showLogin(route)))))) : '',
    watcherSection());
};
$('.close').onclick = () => modal.close();
// The close event fires late, so a dialog reopened in the meantime keeps its content.
modal.onclose = () => {
  if (!modal.open) $('#dialog-body').replaceChildren();
};

async function boot() {
  let failure;
  const opened = await run(async () => {
    try {
      service = await request('auth');
      if (!service.accounts) return await openDemo(false);
      if (loggedIn()) return await openAccount();
      showLogin('login');
    } catch (error) {
      failure = error;
      throw error;
    }
  });
  // The other failures already show the login or the storage notice.
  if (opened || ['login_required', 'workspace_required'].includes(failure?.code)) return;
  welcome('SmartNotice did not open', el('p', 'muted', failure?.message || 'Request failed'),
    button('Try again', boot, 'primary'));
}
boot();
