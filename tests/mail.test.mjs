// Check how the dashboard sends one mail and how it manages the computers that upload mail.
import assert from 'node:assert/strict';
import test from 'node:test';

const flush = () => new Promise(resolve => setImmediate(resolve));

// Each selector returns one lasting element, which is enough to read handlers and contents back.
// The modules keep the dialog of their first import, so all tests share this page.
const nodes = new Map();
const node = () => ({
  dataset: {}, classList: {toggle() {}}, setAttribute() {}, querySelector: selector => find(selector),
  querySelectorAll: () => [], focus() {}, showModal() { this.open = true; },
  elements: {namedItem: name => find('field ' + name)},
});
function find(selector) {
  if (!nodes.has(selector)) nodes.set(selector, node());
  return nodes.get(selector);
}
const html = () => find('dialog').innerHTML || '';
const click = act => find('act ' + act).onclick({stopPropagation() {}});
globalThis.document = {
  querySelector: find,
  querySelectorAll: selector => [...html().matchAll(/data-act="([^"]+)"/g)]
    .filter(([, act]) => selector === `dialog [data-act^="${act.split(':')[0]}"]`)
    .map(([, act]) => Object.assign(find('act ' + act), {dataset: {act}})),
};
globalThis.window = new EventTarget();
globalThis.location = {origin: 'https://tracker.example.invalid'};
globalThis.confirm = () => true;

const board = {bamibert_available: true, bamibert_hosts: ['worker', 'space'], bamibert_text_limit: 16000};

test('the mail tab and both notice forms name the configured recipients and the limit', async () => {
  const {bamibertOption} = await import('../src/app/static/ui.js');
  assert.match(bamibertOption(board), /nhóm SmartNotice\..*Hugging Face\..*16\.000 ký tự/);
  const space = bamibertOption({...board, bamibert_hosts: ['space'], bamibert_text_limit: 12000});
  assert.match(space, /đến Hugging Face\..*12\.000/);
  assert.doesNotMatch(space, /nhóm SmartNotice/);
  const none = bamibertOption({bamibert_available: false, bamibert_hosts: [], bamibert_text_limit: null}, true);
  assert.match(none, /disabled/);
  assert.doesNotMatch(none, /checked|Hugging Face/);
});

test('a pasted mail and an .eml file are sent as MIME bytes for BamiBERT', async () => {
  const pickers = find('#create');
  pickers.allDay = {checked: false};
  for (const name of ['from', 'to', 'repeat', 'until', 'date']) pickers[name] = {value: ''};
  const form = Object.assign(find('#email'), {mail: {value: 'Nộp hồ sơ trước ngày 25/12/2026.'}, file: {files: []}});
  const {createEvent} = await import('../src/app/static/personal.js');
  const sent = [];
  createEvent(new Date(2026, 11, 1), board, data => sent.push(data), assert.fail);
  assert.match(html(), /name="consent" required/);
  form.onsubmit({preventDefault() {}});
  await flush();
  const raw = new TextEncoder().encode('From: a@example.invalid\n\nThư');
  form.file.files = [{size: raw.length, arrayBuffer: async () => raw.buffer}];
  form.onsubmit({preventDefault() {}});
  await flush();
  const decode = data => Buffer.from(data.eml, 'base64').toString();
  assert.match(decode(sent[0]), /^Content-Type: text\/plain; charset=utf-8\n[^]*\n\nNộp hồ sơ trước ngày 25\/12\/2026\.$/);
  assert.equal(decode(sent[1]), 'From: a@example.invalid\n\nThư');
  for (const {kind, use_bamibert, consent_ref} of sent)
    assert.deepEqual([kind, use_bamibert, consent_ref], ['email', true, 'dashboard']);
  form.file.files = [{size: 525001}];
  form.onsubmit({preventDefault() {}});
  await flush();
  assert.equal(sent.length, 2);
});

test('mail pairing asks for new terms, shows a code and revokes a computer', async t => {
  const requests = [];
  let computers = [], terms = 1;
  t.mock.method(globalThis, 'fetch', async (url, {method, body}) => {
    requests.push(method + ' ' + url);
    if (method === 'PUT') terms = JSON.parse(body).terms_version;
    if (method === 'DELETE') return new Response(null, {status: 204});
    if (url === '/v1/agents/pairing-codes') return terms < 2
      ? Response.json({code: 'terms_outdated'}, {status: 409}) : Response.json({code: 'DEMO-CODE'});
    return Response.json(url === '/v1/agents' ? computers : {});
  });
  const {mailAgents} = await import('../src/app/static/agents.js');
  const run = async (action, success) => { await action(); success?.(); };
  await mailAgents(run, {terms_version: 2});
  assert.match(html(), /Chưa có máy tính nào/);
  click('newCode');
  for (let i = 0; i < 4; i++) await flush();
  assert.match(html(), /Hugging Face sẽ đọc/);
  assert.doesNotMatch(html(), /DEMO-CODE/);
  click('acceptTerms');
  for (let i = 0; i < 6; i++) await flush();
  assert.match(html(), /DEMO-CODE[^]*agent pair https:\/\/tracker\.example\.invalid/);
  computers = [{id: 'paired-1', name: 'Máy <b>', last_upload: null}];
  click('reloadAgents');
  for (let i = 0; i < 4; i++) await flush();
  assert.match(html(), /Máy &lt;b&gt;[^]*Chưa gửi thư/);
  assert.doesNotMatch(html(), /DEMO-CODE/);
  click('revoke:paired-1');
  for (let i = 0; i < 4; i++) await flush();
  assert.match(html(), /Chưa có máy tính nào/);
  assert.equal(requests.at(-1), 'DELETE /v1/agents/paired-1');
});
