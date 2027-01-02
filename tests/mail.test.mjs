// Check how the dashboard sends one mail and how it manages the computers that upload mail.
import assert from 'node:assert/strict';
import test from 'node:test';

const flush = () => new Promise(resolve => setImmediate(resolve));

// Each selector returns one lasting element, which is enough to read handlers and contents back.
// The modules keep the dialog of their first import, so all tests share this page.
const nodes = new Map();
const node = () => ({isConnected: true,
  set textContent(value) { this.innerHTML = value; },
  get textContent() { return this.innerHTML; },
  dataset: {}, classList: {toggle() {}}, setAttribute() {}, querySelector: selector => find(selector),
  querySelectorAll: () => [], focus() {}, showModal() { this.open = true; },
  elements: {namedItem: name => find('field ' + name)},
});
function find(selector) {
  if (!nodes.has(selector)) nodes.set(selector, selector === 'dialog' ? Object.assign(new EventTarget(), node()) : node());
  return nodes.get(selector);
}
const html = () => (find('dialog').innerHTML || '').replace(/<div id="(agentList|pairStatus)"><\/div>/g, (_, id) => find('#' + id).innerHTML || '');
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
      ? Response.json({code: 'terms_outdated'}, {status: 409}) : Response.json({code: 'DEMO-CODE', expires_in: 600});
    return Response.json(url === '/v1/agents' ? computers : {});
  });
  const {mailAgents} = await import('../src/app/static/agents.js');
  let busy = false;
  const run = async (action, success) => {
    if (busy) return;
    busy = true;
    try { await action(); success?.(); } finally { busy = false; }
  };
  t.after(closeDialog);
  await mailAgents(run, {terms_version: 2});
  assert.match(html(), /Chưa có máy tính nào/);
  click('newCode');
  for (let i = 0; i < 4; i++) await flush();
  assert.match(html(), /Hugging Face sẽ đọc/);
  assert.doesNotMatch(html(), /DEMO-CODE/);
  click('acceptTerms');
  for (let i = 0; i < 6; i++) await flush();
  assert.match(html(), /DEMO-CODE[^]*agent pair https:\/\/tracker\.example\.invalid/);
  computers = [{id: 'paired-1', name: 'Máy <b>', paired: '2027-01-02T08:00:00Z', last_upload: null}];
  click('reloadAgents');
  for (let i = 0; i < 4; i++) await flush();
  assert.match(html(), /Máy &lt;b&gt;[^]*Ghép nối lúc[^]*2027[^]*Chưa gửi thư/);
  assert.doesNotMatch(html(), /DEMO-CODE/);
  click('revoke:paired-1');
  for (let i = 0; i < 4; i++) await flush();
  assert.match(html(), /Chưa có máy tính nào/);
  assert.equal(requests.at(-1), 'DELETE /v1/agents/paired-1');
});

function closeDialog() {
  const dialog = find('dialog');
  dialog.open = false;
  dialog.dispatchEvent(new Event('close'));
}

test('pairing expires, detects a new computer and stops checking after close', async t => {
  t.mock.timers.enable({apis: ['Date', 'setInterval'], now: 10000});
  t.after(closeDialog);
  let computers = [], reads = 0, finishRefresh;
  t.mock.method(globalThis, 'fetch', async url => {
    if (url.endsWith('/pairing-codes')) return Response.json({code: 'SHORT', expires_in: 7});
    reads++;
    if (reads === 4) return new Promise(resolve => { finishRefresh = resolve; });
    return Response.json(computers);
  });
  const {mailAgents} = await import('../src/app/static/agents.js');
  await mailAgents(async (action, done) => { await action(); done?.(); }, {});
  click('newCode');
  await flush();
  assert.match(html(), /agent connect gmail --label SmartNotice[^]*agent preview/);
  assert.equal(find('#pairTime').textContent, '00:07');
  t.mock.timers.tick(5000);
  await flush();
  assert.equal(find('#pairTime').textContent, '00:02');
  assert.equal(reads, 2);
  t.mock.timers.tick(2000);
  assert.match(html(), /hết hạn/);
  assert.doesNotMatch(html(), /SHORT/);
  click('newCode');
  await flush();
  computers = [{id: 'new', name: 'Laptop', paired: '2027-01-02T08:00:00Z', last_upload: '2027-01-02T08:01:00Z'}];
  t.mock.timers.tick(5000);
  await flush();
  assert.match(html(), /Laptop[^]*Gửi thư gần nhất/);
  assert.doesNotMatch(html(), /SHORT/);
  t.mock.timers.tick(18000);
  assert.equal(reads, 4);
  closeDialog();
  finishRefresh(Response.json([]));
  await flush();
  assert.match(html(), /Laptop/);
  t.mock.timers.tick(60000);
  assert.equal(reads, 4);
});

test('school URL imports use the selected BamiBERT hosts only', async t => {
  const {schoolNotices} = await import('../src/app/static/pages.js');
  const url = 'https://school.example.invalid/';
  t.mock.method(globalThis, 'fetch', async path => Response.json(path.endsWith('/sources')
    ? [{id:'school', institution:'Trường', listing_url:url, state:'ok', skipped:{}}] : []));
  const sent = [];
  const form = find('#readPage');
  form.elements = {url:{value:url}, extraction:{value:'auto'}};
  await schoolNotices(data => sent.push(data), board);
  assert.match(html(), /value="worker"/);
  for (const mode of ['auto', 'worker', 'off']) {
    form.elements.extraction.value = mode;
    form.onchange();
    assert.equal(find('#recipient').textContent.includes('Hugging Face'), mode === 'auto');
    form.onsubmit({preventDefault() {}});
  }
  assert.deepEqual(sent, [
    {kind:'url', url, use_bamibert:true},
    {kind:'url', url, use_bamibert:true, worker_only:true},
    {kind:'url', url},
  ]);
  await schoolNotices(assert.fail, {...board, bamibert_hosts:['space']});
  assert.doesNotMatch(html(), /value="worker"/);
});
