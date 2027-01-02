import assert from 'node:assert/strict';
import test from 'node:test';

const event = 'abcde1234567890abcde';

const root = {setAttribute() {}, removeAttribute() {}, querySelector: () => login};
const login = {id: 'login', elements: {password: {}}, querySelector: () => ({})};
const message = {};
const dialog = Object.assign(new EventTarget(), {
  dataset: {}, close() { this.open = false; }, showModal() { this.open = true; },
  replaceChildren() {}, setAttribute() {}, removeAttribute() {},
  querySelectorAll: () => [], querySelector: () => ({focus() {}}),
});
const generate = {dataset:{act:'makeChecklist'}};
const confirmYes = {dataset:{act:'confirm:yes'}};
const task = {id:event, version:1, source:'web', action:'Nộp bài', decision:{label:'UNCLEAR'},
  status:'open', audience:[], channel:[], conditions:[], attention:[], merged:[], edited:[],
  text:'Nộp bài', spans:[], source_dates:{}, documents:[], merged_streams:[], basis:[]};
const timeline = {events: [], last_change: 0, pending_feeds: [], profile: {}};
const tick = () => new Promise(resolve => setImmediate(resolve));

async function dashboard(t, hash, respond, workspace = true) {
  const handlers = {};
  const location = {hash};
  const navigate = (_, title, hash) => { location.hash = hash; };
  const history = {pushState: navigate, replaceState: navigate};
  globalThis.window = Object.assign(new EventTarget(), {location, history, scrollTo() {}});
  globalThis.location = location;
  globalThis.history = history;
  globalThis.document = {
    addEventListener(name, fn) { handlers[name] = fn; },
    querySelector: s => ({
      '#app':root, '#message':message, dialog, 'dialog [data-act=makeChecklist]':generate,
      '#readPage':{}, '#checklistStatus':{}, '#calendarName':{}, '#move':{elements:{key:{focus() {}}}}, 'dialog form':{},
    })[s] || null,
    querySelectorAll: s => s.includes('makeChecklist') ? [generate, confirmYes] : [],
  };
  t.mock.method(globalThis, 'setInterval', () => {});
  t.mock.method(globalThis, 'setTimeout', () => {});
  t.mock.method(globalThis, 'fetch', async (url, {method}) => {
    if (url === '/v1/auth') return Response.json({accounts:true});
    if (url === '/v1/profile-options')
      return Response.json({degree_level:[], major:[], program:[], status:[]});
    if (url === '/v1/demo') return Response.json({token:'demo'});
    if (url === '/v1/auth/login') return Response.json({token:'student'});
    if (url === '/v1/me') return Response.json({username:'student', workspace});
    return respond(method + ' ' + url);
  });
  const api = await import('../src/app/static/api.js');
  api.forgetLogin();
  await api.closeDemo();
  if (!hash.startsWith('#demo/')) await api.enter('login', 'student', 'example-only');
  await import('../src/app/static/app.js?' + encodeURIComponent(t.name));
  await tick();
  return async act => {
    handlers.click({target:{closest: () => ({dataset:{act}})}});
    await tick();
  };
}

test('the SmartNotice logo returns to the calendar in the same demo', async t => {
  const click = await dashboard(t, '#demo/sources', () => Response.json(timeline));
  const brand = root.innerHTML.match(/<button [^>]*class="brand"[^>]*data-act="([^"]+)"[^>]*>.*SmartNotice<\/button>/);
  assert.ok(brand);
  await click(brand[1]);
  assert.match(location.hash, /^#demo\/calendar\?/);
});

test('the account page offers the watcher token only on explicit copy', async t => {
  const copied = [];
  const previous = Object.getOwnPropertyDescriptor(navigator, 'clipboard');
  Object.defineProperty(navigator, 'clipboard', {
    configurable:true, value:{writeText:async text => copied.push(text)},
  });
  t.after(() => {
    if (previous) Object.defineProperty(navigator, 'clipboard', previous);
    else delete navigator.clipboard;
  });
  const click = await dashboard(t, '#account', () => Response.json(timeline));
  assert.match(root.innerHTML, /Công cụ dòng lệnh/);
  assert.match(root.innerHTML, /Sao chép mã truy cập/);
  assert.deepEqual(copied, []);
  await click('copyToken');
  assert.deepEqual(copied, ['student']);
});

test('login after an expired demo opens the account calendar', async t => {
  let expired = false;
  const click = await dashboard(t, '#demo/sources', () => expired
    ? Response.json({code:'session_required'}, {status:401}) : Response.json(timeline));
  assert.match(root.innerHTML, /Nguồn tin/);
  expired = true;
  await click('refresh');
  assert.match(root.innerHTML, /Phiên đã hết hạn/);
  assert.equal(location.hash, '#login');
  expired = false;
  t.mock.method(globalThis, 'FormData', function () { return [['username','student'], ['password','example-only']]; });
  login.onsubmit({preventDefault() {}});
  await tick();
  assert.match(location.hash, /^#calendar\?/);
  assert.match(root.innerHTML, /Lịch trường đã lưu/);
});

test('retry after a saved change and failed detail read only reloads the timeline', async t => {
  const calls = [];
  let saved = false, offline = true;
  const click = await dashboard(t, '#sources', path => {
    calls.push(path);
    if (path === 'POST /v1/watchers/web/poll') saved = true;
    if (path === 'GET /v1/events/' + event)
      return offline ? new Response(null, {status:503}) : Response.json({task, changes:[]});
    return Response.json(saved ? {...timeline, events:[task], changed:[event], last_change:1} : timeline);
  });
  await click('receive:web');
  assert.match(root.innerHTML, /Đã lưu thay đổi/);
  offline = false;
  await click('retry');
  assert.deepEqual(calls, ['GET /v1/timeline', 'POST /v1/watchers/web/poll', 'GET /v1/events/' + event,
    'GET /v1/timeline', 'GET /v1/events/' + event]);
  assert.match(root.innerHTML, /Lịch trường đã lưu/);
});

const dateCases = [
  [{start:'2026-12-10', due:'2026-12-11'}, ['Bắt đầu', '10/12/2026', 'Hạn chót', '11/12/2026']],
  [{event_date:'2026-12-11'}, ['Diễn ra', '11/12/2026']],
  [{start:'2026-12-10', event_date:'2026-12-11', due:'2026-12-12'},
    ['Bắt đầu', '10/12/2026', 'Diễn ra', '11/12/2026', 'Hạn chót', '12/12/2026']],
  [{}, ['Thời gian', 'Chưa rõ ngày']],
  [{due:'2026-12-11'}, ['Hạn chót', '11/12/2026']],
  [{start:'2026-12-10'}, ['Bắt đầu', '10/12/2026']],
];

test('school detail shows each date role above location without duplicating status', async t => {
  await dashboard(t, '#inbox', () => Response.json(timeline));
  const { detail } = await import('../src/app/static/details.js');
  const { schoolEvent } = await import('../src/app/static/model.js');
  for (const [dates, expected] of dateCases) {
    detail(schoolEvent({...task, ...dates, source_status:'unknown'}), []);
    const facts = dialog.innerHTML.split('Hoạt động chính')[1].split('Vị trí')[0];
    assert.match(facts, new RegExp(expected.join('.*'), 's'));
    assert.doesNotMatch(facts, /Trường chưa xác nhận trạng thái/);
    assert.doesNotMatch(dialog.innerHTML, /Bắt đầu · 10\/12\/2026/);
    dialog.close();
  }
});

test('pending alert and AI requests allow an immediate answer and close', async t => {
  const pending = Promise.withResolvers();
  const calls = [];
  let listed = {...task, attention:['earlier']};
  const click = await dashboard(t, '#inbox', path => {
    calls.push(path);
    if (path.endsWith('/seen')) return pending.promise.then(() => Response.json({code:'conflict'}, {status:409}));
    if (path.endsWith('/checklist')) return pending.promise.then(() => Response.json({task, changes:[]}));
    if (path.endsWith('/answer')) listed = {...task, version:2};
    if (path === 'GET /v1/events/' + event) return Response.json({task:listed, changes:[], checklist_available:true});
    return Response.json({...timeline, events:[listed]});
  });
  await click('event:' + event);
  assert.equal(dialog.open, true);
  generate.onclick({stopPropagation() {}});
  confirmYes.onclick({stopPropagation() {}});
  await tick();
  await click('close');
  assert.equal(dialog.open, false);
  assert.deepEqual(calls.filter(c => c.startsWith('POST')).map(c => c.split('/').pop()), ['seen','checklist','answer']);
  pending.resolve();
  await tick();
  assert.equal(dialog.open, false);
  assert.equal(message.textContent, '');
  assert.equal(calls.filter(c => c === 'GET /v1/events/' + event).length, 2);
});

test('a task links to the school page of its current and merged notices', async t => {
  const shown = {...task, notice_stream:'feed-a', merged_streams:['feed-b'], status_review:true};
  const page_urls = {'feed-b':'https://school.example/b', 'feed-a':'https://school.example/a?x=1&y=2'};
  const click = await dashboard(t, '#inbox', path => path === 'GET /v1/events/' + event
    ? Response.json({task:shown, changes:[], page_urls}) : Response.json({...timeline, events:[shown]}));
  await click('event:' + event);
  const current = /<a href="https:\/\/school\.example\/a\?x=1&amp;y=2" target="_blank" rel="noopener noreferrer">.*?Mở trang gốc<\/a>/g;
  assert.equal(dialog.innerHTML.match(current).length, 2); // Under the title and in the status review.
  assert.match(dialog.innerHTML, /school\.example\/b"[^>]*>.*?Mở trang của thông báo đã gộp/);
  assert.match(dialog.innerHTML, /Xem nội dung thông báo/);
  assert.ok(dialog.innerHTML.indexOf('Mở trang gốc') < dialog.innerHTML.indexOf('class="facts"'));
  await click('close');
});

test('a mail task names its redacted content and offers no page', async t => {
  const shown = {...task, source:'email', notice_stream:'mail'};
  const click = await dashboard(t, '#inbox', path => path === 'GET /v1/events/' + event
    ? Response.json({task:shown, changes:[], page_urls:{}}) : Response.json({...timeline, events:[shown]}));
  await click('event:' + event);
  assert.match(dialog.innerHTML, /Xem nội dung email/);
  assert.match(dialog.innerHTML, /Đã tự động lọc thông tin cá nhân/);
  assert.doesNotMatch(dialog.innerHTML, /Mở trang/);
  await click('close');
});

test('clearing the calendar and deleting all data are separate actions', async t => {
  const calls = [];
  const form = {elements:{}, reset() {}};
  let events = [task];
  const click = await dashboard(t, '#account', path => {
    calls.push(path);
    if (path === 'GET /v1/events/' + event) return Response.json({task, changes:[]});
    if (path === 'DELETE /v1/events') events = [];
    if (path === 'DELETE /v1/workspace') return new Response(null, {status:204});
    return Response.json({...timeline, events});
  });
  const {querySelector} = document;
  document.querySelector = s => s === 'dialog form' ? form : querySelector(s);
  assert.match(root.innerHTML, /data-act="clearCalendar"[^>]*>Xóa lịch</);
  assert.match(root.innerHTML, /data-act="deleteData"[^>]*>Xóa toàn bộ dữ liệu</);

  await click('clearCalendar');
  assert.match(dialog.innerHTML, /Hồ sơ, liên kết lịch và các máy tính đã kết nối được giữ lại/);
  form.onsubmit({preventDefault() {}});
  await tick();
  assert.equal(calls.at(-1), 'DELETE /v1/events');
  assert.equal(dialog.open, false);
  assert.match(root.innerHTML, /Hồ sơ sinh viên/);

  await click('deleteData');
  assert.match(dialog.innerHTML, /hồ sơ, liên kết lịch và kết nối với các máy tính/);
  form.onsubmit({preventDefault() {}});
  await tick();
  assert.equal(calls.at(-1), 'DELETE /v1/workspace');
  assert.match(root.innerHTML, /Đồng ý và tiếp tục/);
});

test('an unreadable timeline offers a confirmed data reset without deleting the account', async t => {
  const calls = [];
  const click = await dashboard(t, '#calendar', path => {
    calls.push(path);
    return Response.json({code:'storage_unavailable'}, {status:503});
  });
  assert.match(root.innerHTML, /Không đọc được lịch/);
  for (const action of ['retry','signOut','deleteData']) assert.ok(root.innerHTML.includes('data-act="' + action + '"'));
  await click('deleteData');
  assert.match(dialog.innerHTML, /Tài khoản vẫn được giữ lại/);
  assert.deepEqual(calls, ['GET /v1/timeline']);
  await click('close');
});

test('accepting storage offers a remembered key without submitting it', async t => {
  const calls = [];
  const click = await dashboard(t, '#calendar', path => {
    calls.push(path);
    return Response.json(timeline);
  }, false);
  window.localStorage = {getItem: () => 'synthetic-example'};
  await click('accept');
  assert.equal(dialog.open, true);
  assert.match(dialog.innerHTML, /Khóa lịch cũ/);
  assert.deepEqual(calls, ['PUT /v1/workspace']);
  await click('close');
});

test('sources distinguish an extraction timeout from a site paused before the first poll', async t => {
  const click = await dashboard(t, '#sources', path => {
    if (path.endsWith('/sources')) return Response.json([{
      state:'starting', id:'one', institution:'Example', listing_url:'https://example.org/',
      paused_until:'2027-01-01T00:00:00Z', skipped:{},
    }]);
    if (path.endsWith('/notices')) return Response.json([]);
    if (path.endsWith('/poll')) return Response.json({code:'extraction_timeout'}, {status:503});
    return Response.json(timeline);
  });
  await click('receive:web');
  assert.match(message.textContent, /quá thời gian/);
  await click('schools');
  assert.match(dialog.innerHTML, /Tạm dừng đến/);
  assert.doesNotMatch(dialog.innerHTML, /Đang kiểm tra lần đầu/);
  await click('close');
});
