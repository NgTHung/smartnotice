import assert from 'node:assert/strict';
import test from 'node:test';

globalThis.window = new EventTarget();
const api = await import('../src/app/static/api.js');

test('sources keeps school updates without structured imports or local watcher controls', async t => {
  globalThis.document = { querySelector: () => null };
  globalThis.location = { hostname: '127.0.0.1', protocol: 'http:', port: '8000' };
  t.after(() => {
    delete globalThis.document;
    delete globalThis.location;
  });
  const { feeds } = await import('../src/app/static/pages.js');
  const html = feeds({ events: [], changes: [], pending_feeds: ['web', 'email'] }, true, '');
  assert.doesNotMatch(html, /Nhập thông báo có cấu trúc|Theo dõi nguồn trên máy này|tools\/watch\.py/);
  assert.match(html, /Tự cập nhật lịch/);
  assert.match(html, /Thông báo từ trường/);
  assert.match(html, /Đồng bộ lịch/);
  assert.match(html, /data-act="receive:web"/);
  assert.match(html, /data-act="receive:email"/);
});

test('registration requires every academic field while existing profiles can be partial', async t => {
  globalThis.document = { querySelector: () => null };
  t.after(() => { delete globalThis.document; });
  const { profileFields } = await import('../src/app/static/ui.js');
  const options = {
    degree_level: [], major: [{value:'CNTT', label:'Công nghệ thông tin'}], program: [],
    status: [{value:'active', label:'Đang học'}],
  };
  const required = profileFields(options);
  assert.match(required, /Công nghệ thông tin/);
  for (const key of ['cohort', 'degree_level', 'major', 'program', 'status']) {
    assert.match(required, new RegExp(`name="${key}"[^>]*required`));
  }
  const existing = profileFields(options, { major: 'A & B', status: 'active' }, false);
  assert.doesNotMatch(existing, /required/);
  assert.match(existing, /value="A &amp; B"/);
  assert.match(existing, /value="active" selected/);
});

test('a demo uses its own token, preserves the timeout and is closed after login', async t => {
  const signal = AbortSignal.timeout(10000);
  const calls = [];
  t.mock.method(globalThis, 'fetch', async (url, options) => {
    calls.push([url, options.method, options.headers.Authorization, options.signal]);
    if (url === '/v1/demo' && options.method === 'POST') {
      assert.deepEqual(JSON.parse(options.body), {empty: false});
      return Response.json({token: 'sample'});
    }
    if (url === '/v1/auth/login') return Response.json({token: 'account'});
    if (options.method === 'DELETE' || url === '/v1/auth/logout') return new Response(null, {status: 204});
    return Response.json({});
  });
  await api.openDemo(false);
  await api.request('changes?after=0', 'GET', undefined, signal);
  await api.enter('login', 'synthetic', 'example-only');
  await api.request('me');
  await api.logout();
  assert.deepEqual(calls, [
    ['/v1/demo', 'POST', undefined, undefined],
    ['/v1/timeline', 'GET', 'Bearer sample', undefined],
    ['/v1/changes?after=0', 'GET', 'Bearer sample', signal],
    ['/v1/auth/login', 'POST', undefined, undefined],
    ['/v1/demo', 'DELETE', 'Bearer sample', undefined],
    ['/v1/me', 'GET', 'Bearer account', undefined],
    ['/v1/auth/logout', 'POST', 'Bearer account', undefined],
  ]);
  assert.equal(api.loggedIn(), false);
});

test('registration separates credentials, consent and profile, and handles expired logins', async t => {
  const calls = [];
  t.mock.method(globalThis, 'fetch', async (url, options) => {
    calls.push([url, options.headers.Authorization, JSON.parse(options.body || '{}')]);
    if (url.endsWith('register')) return Response.json({token: 'first'});
    if (url.endsWith('/me')) return Response.json({code: 'invalid_credentials'}, {status: 401});
    if (url.endsWith('timeline')) return Response.json({code: 'login_required'}, {status: 401});
    return Response.json({events: []});
  });
  await api.enter('register', 'student', 'example-only');
  await api.request('workspace', 'PUT', {terms_version: 2});
  await api.request('profile', 'PUT', {cohort: 2025});
  assert.deepEqual(calls, [
    ['/v1/auth/register', undefined, {username:'student', password:'example-only'}],
    ['/v1/workspace', 'Bearer first', {terms_version:2}],
    ['/v1/profile', 'Bearer first', {cohort:2025}],
  ]);
  await assert.rejects(api.request('me', 'DELETE', {password:'wrong'}), {code:'invalid_credentials'});
  assert.equal(api.loggedIn(), true);
  await assert.rejects(api.request('timeline'), {code:'login_required'});
  assert.equal(api.loggedIn(), false);
});

test('a board combines per-task evidence and sorted history without mixing versions', async t => {
  const board = {events:[{id:'a', version:2}, {id:'b', version:1}], last_change:3};
  const details = {
    a: {task:{id:'a', version:2, doc_id:'one'}, changes:[{seq:1},{seq:3}], checklist_available:true},
    b: {task:{id:'b', version:1, doc_id:'two'}, changes:[{seq:2}]},
  };
  t.mock.method(globalThis, 'fetch', async url => Response.json(details[url.split('/').pop()]));
  const result = await api.expandBoard(board);
  assert.deepEqual(result.events.map(t => t.doc_id), ['one','two']);
  assert.equal(result.events[0].checklist_available, true);
  assert.deepEqual(result.changes.map(c => c.seq), [1,2,3]);
  details.a.task.version++;
  await assert.rejects(api.expandBoard(board), {code:'conflict'});
});
