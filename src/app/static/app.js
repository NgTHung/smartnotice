import {request, startSession, connectWatcher} from './api.js';
import {downloadCalendar} from './calendar.js';

const $ = selector => document.querySelector(selector);
const modal = $('#modal');
const labels = {APPLIES: 'Applies', UNCLEAR: 'Check eligibility', NOT_APPLIES: 'Doesn’t apply'};
const sources = {web: 'Web', email: 'Mail'};
const titles = {created: 'Added', revised: 'Source updated', edited: 'Edited', reassessed: 'Reassessed'};
let board, selected, filter = 'All', timer, busy = false;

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
  if (busy) return;
  busy = true;
  try {
    const next = await action();
    if (next) {
      board = next;
      modal.close();
      render();
    }
    if (message) notify(message);
  } catch (error) {
    if (modal.open) $('.error').textContent = error.message;
    else notify(error.message);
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

function history(change) {
  const {before, after} = change;
  const row = el('div', 'history', el('strong', '', titles[change.kind] + ' · v' + change.version));
  if (!before) return row;
  const fields = {due:'Deadline', audience:'Audience', channel:'Channel', conditions:'Conditions',
    documents:'Documents', status:'Status', decision:'Eligibility'};
  function show(record, key) {
    if (key === 'decision') return labels[record.decision.label];
    if (key === 'due') return dateLabel(record.due);
    return String(record[key]) || '—';
  }
  for (const [key, label] of Object.entries(fields)) {
    const from = show(before, key), to = show(after, key);
    if (from !== to) row.append(el('div', '', label + ' · ', el('del', '', from), ' → ', el('ins', '', to)));
  }
  return row;
}

function details(task) {
  const pane = $('#detail');
  pane.replaceChildren();
  if (!task) return;
  const badge = el('span', 'badge ' + task.decision.label, labels[task.decision.label]);
  const confidence = task.decision.confidence;
  pane.append(el('div','row', el('div','eyebrow','Task details'), badge),
    el('h2', '', task.action),
    el('p', 'muted', dateLabel(task.due) + (task.inferred ? ' · Inferred year' : '') +
      (task.due_edited ? ' · Edited' : '') + ' · ' + task.status));
  const path = 'events/' + task.id;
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
  const quote = el('div', 'quote');
  const points = Array.from(task.text);
  const bounds = [...task.spans].sort((a,b) => a.start - b.start);
  let offset = bounds[0].start;
  for (const span of bounds) {
    if (span.end <= offset) continue;
    quote.append(points.slice(offset, span.start).join(''),
      el('mark', span.label, points.slice(Math.max(offset, span.start), span.end).join('')));
    offset = span.end;
  }
  pane.append(el('div','block', el('div','eyebrow', sources[task.source] + ' evidence'), quote,
    el('small','',task.decision.provider + (confidence == null ? '' : ' · ' + (confidence*100).toFixed(1) + '%')
      + (task.synthetic ? ' · Synthetic notice' : ' · Privacy review required'))));
  const actions = el('div','actions block',button('Edit task', () => editTask(task)));
  if (task.due && task.status === 'open' && task.decision.label === 'APPLIES') {
    actions.append(button('Export .ics', () => downloadCalendar(task), 'primary'));
  }
  const changes = board.changes.filter(c => c.event_id === task.id).reverse();
  pane.append(actions, el('div','block',el('h3','','Change history'), ...changes.map(history)));
}

function render() {
  const {events, profile, pending_feeds: pending} = board;
  const open = events.filter(t => t.status === 'open');
  const filters = {All:events, 'For me':open.filter(t => t.decision.label === 'APPLIES'),
    'To review':open.filter(t => t.decision.label === 'UNCLEAR'),
    Closed:events.filter(t => t.status !== 'open')};
  $('#mode').textContent = events.some(t => t.synthetic) ? 'Student workspace · Demo' : 'Student workspace';
  $('#counts').textContent = open.length + ' open tasks · ' + filters['To review'].length + ' need review';
  $('#profile').textContent = profile.cohort ? 'K' + String(profile.cohort).slice(-2) : 'Profile';
  $('#feed-label').textContent = pending.length ? 'Demo feed updates' : 'Sources';
  $('#feeds').replaceChildren();
  for (const source of pending) {
    $('#feeds').append(button(sources[source] + ' +1', () => run(async () => {
      const next = await request('watchers/' + source + '/poll', 'POST');
      selected = next.changes.at(-1).event_id;
      filter = 'All';
      return next;
    }, 'Notice updated'), 'live'));
  }
  $('#feeds').append(button('↻ Refresh', () => run(() => request('timeline'), 'Timeline refreshed')));
  $('#tabs').replaceChildren();
  for (const key of Object.keys(filters)) {
    const tab = button(key + '  ' + filters[key].length, () => { filter = key; render(); });
    tab.setAttribute('aria-pressed', key === filter);
    $('#tabs').append(tab);
  }
  const list = $('#timeline');
  list.replaceChildren();
  const shown = filters[filter];
  if (!shown.some(t => t.id === selected)) selected = shown[0]?.id;
  if (!shown.length) list.append(el('p','muted',events.length ? 'No tasks in this view.' : 'Add a notice to start tracking.'));
  for (const task of shown) {
    const [day, month] = dateLabel(task.due).split(' ');
    const date = el('div','date',el('strong','',task.due ? day : '–'),el('span','',month || 'TBD'));
    const card = button('', () => {
      selected = task.id;
      render();
      $('#detail').focus({preventScroll:true});
      if (matchMedia('(max-width:850px)').matches) $('#detail').scrollIntoView();
    },'card');
    card.setAttribute('aria-current', selected === task.id);
    card.append(el('div','card-head',el('small','',sources[task.source] + ' · v' + task.version),
      el('span','badge ' + task.decision.label,task.status === 'open' ? labels[task.decision.label] : task.status)),
      el('h3','',task.action),el('div','muted',[...task.audience, ...task.channel].join(' · ')));
    list.append(el('div','entry',date,card));
  }
  details(shown.find(t => t.id === selected));
}

function editTask(task) {
  const due = Object.assign(el('input',''), {type:'date',name:'due',value:task.due || ''});
  const status = el('select','',...['open','done','cancelled'].map(s => new Option(s,s)));
  status.name = 'status';
  status.value = task.status;
  dialog('Edit task',form(data => {
    const patch = {version:task.version,status:data.get('status')};
    if (due.value && due.value !== task.due) patch.due = due.value;
    run(() => request('events/' + task.id,'PATCH',patch), 'Task saved');
  },el('label','','Deadline',due),el('label','','Status',status),el('button','primary','Save task')));
}

$('#profile').onclick = () => dialog('Student profile',
  el('p','muted','Your admission year applies to every notice in this session. Clear it to reset eligibility.'),
  form(data => run(() => request('profile','PUT',{...board.profile,cohort:Number(data.get('cohort')) || null})),
    el('label','','Admission year',year(board.profile.cohort)),el('button','primary','Save profile')));

$('#import').onclick = () => {
  const stream = Object.assign(el('input',''), {value:'course',required:true,pattern:'[a-z0-9_\\-]{1,64}'});
  const text = Object.assign(el('textarea',''),{required:true,maxLength:16000,
    value:'Đăng ký hội thảo | K24 | Hạn 26/12/2026 | Moodle'});
  const remote = Object.assign(el('input',''), {type:'checkbox'});
  const published = Object.assign(el('input',''), {type:'date'});
  const demoText = text.value;
  const example = 'Sinh viên nộp hồ sơ học bổng trước ngày 25/12/2026.';
  remote.onchange = () => {
    if (text.value === (remote.checked ? demoText : example)) text.value = remote.checked ? example : demoText;
    text.maxLength = remote.checked ? 12000 : 16000;
  };
  dialog('Add notice',el('p','muted','Use synthetic web text. Keep the stream and action identical to revise a task.'),
    form(() => run(async () => {
      const next = await request('notices','POST',{kind:'web',stream:stream.value,text:text.value,use_bamibert:remote.checked,reference_date:published.value || null});
      filter = 'All';
      selected = next.changes.at(-1)?.event_id;
      return next;
    }), el('label','','Stream ID',stream),el('label','',remote,' Use BamiBERT (send prepared text and date to Hugging Face)'), el('label','','Publication date (optional)',published), el('label','','Notice text (demo uses | between fields)',text),
      el('button','primary','Import notice')));
};

function reset(demo) {
  run(async () => {
    const next = await startSession(demo);
    filter = 'All';
    selected = null;
    return next;
  });
}

$('#session').onclick = () => {
  const content = el('div','',el('p','muted','Starting over deletes this session. Reloading opens a new demo.'),
    el('div','actions',button('Restart demo',() => reset(true)),button('Start empty',() => reset(false))));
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
modal.onclose = () => $('#dialog-body').replaceChildren();
reset(true);
