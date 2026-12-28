import assert from 'node:assert/strict';
import test from 'node:test';

globalThis.window = new EventTarget();
const api = await import('../src/app/static/api.js');

test('replaying a notice does not select the last unrelated change', async t => {
  const board = {changes: [{seq: 1, event_id: 'other'}]};
  const notice = {kind: 'web', stream: 'course', text: 'Nộp bài | K24'};
  t.mock.method(globalThis, 'fetch', async () => Response.json(board));
  const replay = await api.importNotice(notice, board);
  assert.equal(replay.eventId, undefined);
  const first = await api.importNotice(notice, {changes: []});
  assert.equal(first.eventId, 'other');
});

test('the email form preserves MIME bytes and requires consent before sending', async t => {
  const raw = 'Content-Type: text/plain; charset=utf-8\r\n\r\nHọc bổng | K24';
  const notice = {kind: 'email', stream: 'course', eml: new File([raw], 'sample.eml'), consent_ref: ' '};
  const board = {changes: []};
  const send = t.mock.method(globalThis, 'fetch', async () => Response.json(board));
  await assert.rejects(api.importNotice(notice, board), /consent/);
  notice.consent_ref = ' synthetic ';
  const large = new File([new Uint8Array(525001)], 'large.eml');
  await assert.rejects(api.importNotice({...notice, eml: large}, board), /525,000/);
  assert.equal(send.mock.callCount(), 0);
  await api.importNotice(notice, board);
  const [url, options] = send.mock.calls[0].arguments;
  assert.equal(url, '/v1/notices');
  assert.deepEqual(JSON.parse(options.body), {
    kind: 'email', stream: 'course', eml: Buffer.from(raw).toString('base64'), consent_ref: 'synthetic',
  });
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
