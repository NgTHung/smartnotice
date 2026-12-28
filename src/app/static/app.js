import {request, startSession, connectWatcher, savedKey, rememberKey, login, logout,
  loggedIn, clearSession, importNotice} from './api.js';
import {downloadCalendar, feedLinks} from './calendar.js';

const $ = selector => document.querySelector(selector);
const modal = $('#modal');
const labels = {APPLIES: 'Applies', UNCLEAR: 'Check eligibility', NOT_APPLIES: 'Doesn’t apply'};
const sources = {web: 'Web', email: 'Mail'};
const schoolStatus = {scheduled: 'On schedule', postponed: 'Postponed', cancelled: 'Cancelled by school'};
const alerts = {earlier: 'Moved earlier', later: 'Rescheduled', postponed: 'Postponed',
  cancelled: 'Cancelled', resumed: 'Back on schedule', removed: 'Date removed', edit_overridden: 'School changed your date'};
const dateNames = {due: 'Deadline', start: 'Starts', event_date: 'Takes place'};
const titles = {created: 'Added', revised: 'Source updated', edited: 'Edited', reassessed: 'Reassessed',
  ignored: 'Older notice ignored', merged: 'Merged update'};
const schoolStates = {starting: 'First check in progress', ok: 'Up to date', error: 'Unavailable',
  stale: 'Last check failed, earlier notices shown', blocked: 'The site does not allow automated reading'};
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

async function run(action, message) {
  if (busy) return false;
  busy = true;
  try {
    const next = await action();
    if (next) {
      board = next;
      modal.close();
      render();
    }
    if (message) notify(message);
    return true;
  } catch (error) {
    if (sessionEnded(error)) return false;
    if (modal.open) $('.error').textContent = error.message;
    else notify(error.message);
    return false;
  } finally {
    busy = false;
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
  const moved = changesFor(task).filter(c => c.before && ['revised', 'merged'].includes(c.kind)
    && anchor(c.before) && anchor(c.before) !== anchor(c.after)).at(-1);
  return moved && anchor(moved.before);
}

function badge(task) {
  if (task.status !== 'open') return el('span', 'badge', task.status);
  if (task.source_status !== 'scheduled') {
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
      source_status: 'School status', audience: 'Audience', channel: 'Channel',
      conditions: 'Conditions', documents: 'Documents', status: 'Status', decision: 'Eligibility'};
    const show = (record, key) => {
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
  if (['created', 'revised', 'merged', 'ignored'].includes(change.kind) && after.event_text) {
    item.append(el('div', 'source', after.event_text));
  }
  return item;
}

function details(task) {
  const pane = $('#detail');
  pane.replaceChildren();
  if (!task) return;
  const confidence = task.decision.confidence;
  const dates = Object.entries(dateNames).filter(([key]) => task[key]).map(([key, name]) =>
    el('div', '', el('span', 'muted', name + ' · '), el('strong', '', dateLabel(task[key])),
      task.edited.includes(key) ? el('small', '', ' · Edited') : ''));
  pane.append(el('div', 'row', el('div', 'eyebrow', 'Task details'), badge(task)),
    el('h2', '', task.action),
    el('div', 'dates', ...(dates.length ? dates : [el('div', 'muted', 'No date yet')])),
    el('p', 'muted', (task.inferred ? 'Inferred year · ' : '') + 'Your status · ' + task.status));
  if (fresh(task).length) pane.append(chips(fresh(task)));
  const path = 'events/' + task.id;
  if (task.source_status !== 'scheduled') {
    const text = task.source_status === 'postponed'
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
  if (task.question && task.status === 'open') {
    const input = year();
    input.required = true;
    pane.append(el('div','question', el('strong','',task.question.prompt),
      el('p','','Your admission year updates eligibility across this session.'),
      form(data => run(() => request(path + '/answer','POST',
        {version:task.version,field:task.question.field,value:Number(data.get('cohort'))}),
        'Eligibility updated'), el('div','actions',input,el('button','primary','Answer')))));
  } else if (task.decision.label === 'UNCLEAR' && task.status === 'open') {
    pane.append(el('div', 'question', 'Review the notice before acting. ',
      task.conditions.join(' · ') || 'Eligibility is unresolved.'));
  }
  pane.append(el('div','block', el('div','eyebrow', sources[task.source] + ' evidence'),
    highlight(task.text, task.spans),
    el('small', '', 'Stream ID · ' + task.stream
      + (task.reference_date ? ' · Posted ' + dateLabel(task.reference_date) : '')),
    el('br', ''),
    el('small','',task.extractor + ' · ' + task.decision.provider
      + (confidence == null ? '' : ' · ' + (confidence*100).toFixed(1) + '%')
      + (task.synthetic ? ' · Synthetic notice' : '')
      + (task.privacy_review_required && !task.synthetic ? ' · Privacy review required' : ''))));
  if (task.basis) {
    pane.append(el('div', 'block', el('div', 'eyebrow', 'Earlier notice'), highlight(task.basis.text, task.basis.spans),
      el('small', '', 'Audience, channel or conditions missing from the latest notice come from here.')));
  }
  const actions = el('div','actions block',button('Edit task', () => editTask(task)));
  if (anchor(task)) {
    actions.append(button('Export .ics', () => run(() => downloadCalendar(task)), 'primary'));
  }
  pane.append(actions, el('div', 'block', el('h3', '', 'Timeline of changes'),
    el('ol', 'versions', ...changesFor(task).reverse().map(entry))));
}

function render() {
  for (const id of ['#profile', '#import', '#session']) $(id).disabled = false;
  const {events, profile, pending_feeds: pending} = board;
  if (viewed && viewed.id !== selected) viewed = null;
  const open = events.filter(t => t.status === 'open');
  const filters = {All:events, 'For me':open.filter(t => t.decision.label === 'APPLIES'),
    'To review':open.filter(t => t.decision.label === 'UNCLEAR' || t.suggestion),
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
      if (task.attention.length) run(() => request('events/' + task.id + '/seen', 'POST', {version: task.version}));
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
  dialog('Edit task', form(data => {
    const patch = {version:task.version, status:data.get('status')};
    for (const input of inputs) if (input.value && input.value !== task[input.name]) patch[input.name] = input.value;
    run(() => request('events/' + task.id,'PATCH',patch), 'Task saved');
  }, ...inputs.map(input => el('label', '', dateNames[input.name], input)),
    el('label','','Status',status), el('button','primary','Save task')));
}

function showKey(key, path) {
  const {webcal} = feedLinks(path);
  const field = Object.assign(el('input', ''), {readOnly: true, value: key, ariaLabel: 'Workspace key'});
  const open = Object.assign(el('a', 'button primary', 'Open in calendar app'), {href: webcal});
  dialog('Keep your workspace key', el('p', 'muted', loggedIn()
    ? 'Copy this key now. You need it to reopen this timeline after signing in again. It is shown only once.'
    : 'Copy the key to reopen this timeline or run tools/watch.py --workspace. It is shown only once.'), field,
    el('div', 'actions', open, button('Copy key', () => run(() => navigator.clipboard.writeText(key), 'Key copied'))));
}

function calendarSection() {
  if (!board.calendar) {
    const create = () => {
      let link;
      run(async () => {
        link = await request('calendar', 'POST');
        rememberKey(link.key);
        return {...board, calendar:link.path};
      }, 'Calendar link created').then(done => done && showKey(link.key, link.path));
    };
    return el('div', 'block', el('h3', '', 'Calendar link'),
      el('p', 'muted', 'Save this timeline on the server to get a link that calendar apps subscribe to. ' +
        'Date changes then reach your calendar without another import. The server keeps your notices, ' +
        'history and admission year until you stop saving, or for 90 days without use.'),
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

function select(name, options, value) {
  const field = el('select', '', ...Object.entries(options).map(([key, label]) => new Option(label, key)));
  field.name = name;
  field.value = value || '';
  return field;
}

$('#profile').onclick = () => {
  const profile = board.profile;
  const code = name => Object.assign(el('input', ''), {name, maxLength:60, value:profile[name] || ''});
  const degree = select('degree_level', {'':'Unspecified', undergraduate:'Undergraduate',
    master:'Master’s', doctoral:'Doctoral'}, profile.degree_level);
  const status = select('status', {'':'Unspecified', active:'Active', on_leave:'On leave',
    suspended:'Suspended', defended:'Defended', graduated:'Graduated'}, profile.status);
  dialog('Student profile',
    el('p','muted','These optional fields apply to the whole workspace. Demo rules use only the admission year.'),
    form(data => {
      const fields = Object.fromEntries(data);
      for (const key in fields) fields[key] = fields[key].trim() || null;
      if (fields.cohort) fields.cohort = Number(fields.cohort);
      run(() => request('profile', 'PUT', fields), 'Profile saved');
    }, el('label','','Admission year',year(profile.cohort)),
      el('label','','Degree level',degree), el('label','','Major',code('major')),
      el('label','','Program',code('program')), el('label','','Student status',status),
      el('button','primary','Save profile')));
};

$('#import').onclick = () => {
  const kind = select('kind', {web:'Web text', email:'Email (.eml)'}, 'web');
  const stream = Object.assign(el('input',''), {name:'stream',value:'course',required:true,pattern:'[a-z0-9_\\-]{1,64}'});
  const text = Object.assign(el('textarea',''),{name:'text',required:true,maxLength:16000,
    value:'Đăng ký hội thảo | K24 | Hạn 26/12/2026 | Moodle'});
  const date = Object.assign(el('input',''), {type:'date', name:'reference_date'});
  const file = Object.assign(el('input',''), {type:'file', name:'eml', accept:'.eml', required:true});
  const consent = Object.assign(el('input',''), {name:'consent_ref', required:true, maxLength:60, autocomplete:'off'});
  const web = el('fieldset', '', el('label','','Notice text',text),
    el('label','','Verified posting date (optional)',date),
    el('small','muted','Leave blank if unknown. Use a full year in the text when the posting date is missing.'));
  const mail = el('fieldset', '', el('label','','Email file (.eml)',file),
    el('small','muted','Only upload mail covered by consent. The server receives the entire file, including headers and attachments. Maximum 525,000 bytes.'),
    el('label','','Consent reference',consent),
    el('small','muted','Use a non-identifying reference. The email header supplies the date.'));
  kind.onchange = () => {
    web.disabled = web.hidden = kind.value !== 'web';
    mail.disabled = mail.hidden = kind.value !== 'email';
  };
  kind.onchange();
  dialog('Add notice',
    el('p','muted','The demo reads one task per line in the text or email body. Use Action | Audience | Hạn DD/MM/YYYY | Channel.'),
    form(data => run(async () => {
      if (!data.get('reference_date')) data.delete('reference_date');
      const {board: next, eventId} = await importNotice(Object.fromEntries(data), board);
      if (eventId) {
        filter = 'All';
        selected = eventId;
      } else notify('No new task or revision found.');
      return next;
    }), el('label','','Source',kind), el('label','','Stream ID',stream),
      el('small','muted','Keep the stream and action identical for revisions. Use lowercase letters, numbers, underscores or hyphens.'),
      web, mail, el('button','primary','Import notice')));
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
  const facts = [schoolStates[source.state]];
  if (source.code) facts.push(source.code.replaceAll('_', ' '));
  if (source.last_success) facts.push('Last success ' + new Date(source.last_success).toLocaleString('en-GB'));
  for (const [reason, count] of Object.entries(source.skipped)) {
    facts.push('Skipped ' + count + ' (' + reason.replaceAll('_', ' ') + ')');
  }
  const site = Object.assign(el('a', '', new URL(source.listing_url).hostname),
    {href: source.listing_url, target: '_blank', rel: 'noopener noreferrer'});
  return el('div', 'block', el('h3', '', source.institution + ' · ', site),
    el('p', 'muted', facts.join(' · ')),
    notices.length ? el('ul', 'schools', ...notices.map(schoolNotice)) : el('p', 'muted', 'No notice to show yet.'));
}

const showSchools = () => run(async () => {
  const list = await request('sources');
  const notices = await Promise.all(list.map(source => request('sources/' + source.id + '/notices')));
  dialog('School notices', el('p', 'muted', list.length
    ? 'Collected automatically from public pages. Open the original before acting: dates are not verified, ' +
      'and these notices do not change your timeline.'
    : 'This server does not follow any school page.'),
    el('div', 'school-list', ...list.map((source, i) => schoolSection(source, notices[i]))));
});

function reset(demo, key) {
  return run(async () => {
    const next = await startSession(demo, key);
    if (key) rememberKey(key);
    filter = 'All';
    selected = viewed = null;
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
  if (loggedIn()) content.append(el('div', 'block',
    el('p', 'muted', 'Signing out closes this session. Unsaved work will be lost. Keep your key for saved workspaces.'),
    button('Sign out', signOut)));
  dialog('Session tools',content);
};
$('.close').onclick = () => modal.close();
// The close event fires late, so a dialog reopened in the meantime keeps its content.
modal.onclose = () => {
  if (!modal.open) $('#dialog-body').replaceChildren();
};

function signOut() {
  run(async () => {
    await logout();
    showStart({code: 'login_required', message: 'Signed out.'});
  });
}

function sessionEnded(error) {
  if (error.code !== 'login_required' && error.code !== 'session_required') return false;
  clearSession(error.code === 'login_required');
  showStart(error);
  return true;
}

function showStart(error) {
  modal.close();
  board = selected = viewed = null;
  filter = 'All';
  for (const id of ['#profile', '#import', '#session']) $(id).disabled = true;
  for (const id of ['#tabs', '#detail', '#counts', '#feeds', '#feed-label', '#storage']) $(id).replaceChildren();
  $('#profile').textContent = 'Profile';
  $('#mode').textContent = 'Student workspace';
  const panel = el('div', 'start', el('p', 'muted', error.message));
  $('#timeline').replaceChildren(panel);
  if (error.code === 'login_required' || error.code === 'invalid_credentials') {
    const username = Object.assign(el('input',''), {name:'username', required:true, autocomplete:'username', maxLength:64});
    const password = Object.assign(el('input',''), {name:'password', type:'password', required:true,
      autocomplete:'current-password', maxLength:128});
    panel.prepend(el('h2', '', 'Sign in'));
    panel.append(form(data => boot(Object.fromEntries(data)),
      el('label', '', 'Username', username), el('label', '', 'Password', password),
      el('button', 'primary', 'Sign in')));
    username.focus();
  } else {
    panel.append(button('Try again', () => boot(), 'primary'));
    if (loggedIn()) panel.append(button('Sign out', signOut));
  }
}

// A change request renews the server session. Stop polling when the tab goes idle.
let activeAt = Date.now(), checking = false;
function canRefresh() {
  const answer = $('#detail input');
  return board && !busy && !document.hidden && !modal.open && !answer?.matches(':focus')
    && !answer?.value && Date.now() - activeAt < 60000;
}

async function checkChanges() {
  if (checking || !canRefresh()) return;
  checking = true;
  const current = board;
  try {
    const changes = await request('changes?after=' + (current.changes.at(-1)?.seq || 0));
    if (!changes.length || board !== current || !canRefresh()) return;
    const next = await request('timeline');
    if (board === current && canRefresh()) {
      board = next;
      render();
      notify('Timeline updated');
    }
  } catch (error) {
    if (board === current && !busy && !sessionEnded(error)) notify('Could not check for updates. Use Refresh to retry.');
  } finally {
    checking = false;
  }
}

for (const event of ['pointerdown', 'keydown', 'scroll', 'focus']) {
  window.addEventListener(event, () => { activeAt = Date.now(); });
}
window.addEventListener('focus', checkChanges);
setInterval(checkChanges, 15000);

async function boot(credentials) {
  if (busy) return;
  busy = true;
  try {
    if (credentials) await login(credentials);
    const key = savedKey();
    try {
      board = await startSession(!key, key);
    } catch (error) {
      if (!key || error.status !== 404) throw error;
      rememberKey(null);
      board = await startSession(true);
      notify('The saved workspace expired or was deleted. A new demo opened.');
    }
    render();
  } catch (error) {
    clearSession(error.code === 'login_required');
    showStart(error);
  } finally {
    busy = false;
  }
}
boot();
