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
  const required = profileFields();
  for (const key of ['cohort', 'degree_level', 'major', 'program', 'status']) {
    assert.match(required, new RegExp(`name="${key}"[^>]*required`));
  }
  const existing = profileFields({ major: 'A & B', status: 'active' }, false);
  assert.doesNotMatch(existing, /required/);
  assert.match(existing, /value="A &amp; B"/);
  assert.match(existing, /value="active" selected/);
});

test('a protected dashboard can distinguish a login challenge from a closed session', async t => {
  t.mock.method(globalThis, 'fetch', async () => Response.json(
    {code: 'login_required', detail: 'Log in first'}, {status: 401}
  ));
  await assert.rejects(api.startSession(true), {status: 401, code: 'login_required'});
});

test('login and session credentials stay separate across a restart and logout', async t => {
  const calls = [];
  const replies = [{token: 'login'}, {token: 'first'}, {}, {token: 'second'}, {}, null];
  t.mock.method(globalThis, 'fetch', async (url, options) => {
    calls.push([url, options.headers.Authorization, JSON.parse(options.body || '{}').replaces]);
    const reply = replies.shift();
    return reply ? Response.json(reply) : new Response(null, {status: 204});
  });
  await api.login({username: 'synthetic', password: 'example-only'});
  await api.startSession(true);
  await api.startSession(false);
  await api.logout();
  assert.deepEqual(calls, [
    ['/v1/auth/login', undefined, undefined],
    ['/v1/sessions', 'Bearer login', undefined],
    ['/v1/timeline', 'Bearer first', undefined],
    ['/v1/sessions', 'Bearer login', 'first'],
    ['/v1/timeline', 'Bearer second', undefined],
    ['/v1/auth/logout', 'Bearer login', undefined],
  ]);
  assert.equal(api.loggedIn(), false);
});

test('background updates use the session token and preserve the timeout signal', async t => {
  const signal = AbortSignal.timeout(10000);
  const send = t.mock.method(globalThis, 'fetch', async (url) =>
    Response.json(url === '/v1/sessions' ? {token: 'demo'} : {changes: []})
  );
  await api.startSession(true);
  await api.request('changes?after=0', 'GET', undefined, signal);
  const [, options] = send.mock.calls.at(-1).arguments;
  assert.equal(options.headers.Authorization, 'Bearer demo');
  assert.equal(options.signal, signal);
  api.clearCredentials(true);
});
