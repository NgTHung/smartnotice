// Exercise the pairing dialog with a minimal DOM and stubbed API, without a browser.
const assert = require('node:assert/strict');
const fs = require('node:fs');
const test = require('node:test');
const vm = require('node:vm');

test('Refresh updates paired computers and clears a code when the count grows', async () => {
  const app = fs.readFileSync('src/app/static/app.js', 'utf8');
  const source = app.slice(app.indexOf('function showMail('), app.indexOf('function watcherSection('));
  const node = (...children) => ({
    children, isConnected: true,
    setAttribute() {}, focus() {},
    append(...values) { this.children.push(...values); },
    replaceChildren(...values) { this.children = values; },
  });

  const requests = [];
  const work = [];
  let body, computers = [];
  vm.runInNewContext(source + '\nshowMail({currentTarget: {isConnected: true}});', {
    bearer: () => 'fake-login',
    modal: {open: true},
    $: () => node(),
    board: {},
    el: (_tag, _className, ...children) => node(...children),
    button: (label, onclick) => ({...node(label), label, onclick}),
    location: {origin: 'https://tracker.example.invalid'},
    dialog: (_title, content) => { body = content; },
    run: action => { work.push(action()); },
    request: async (path, method = 'GET') => {
      requests.push([path, method]);
      return path === 'agents' ? computers : {code: 'DEMO-CODE'};
    },
  });

  const text = child => typeof child === 'string' ? child : child.children.map(text).join(' ');
  const button = (child, label) => typeof child === 'string' ? undefined :
    child.label === label ? child : child.children.map(item => button(item, label)).find(Boolean);
  const click = async label => {
    const found = button(body, label);
    assert.ok(found, label + ' button is available');
    found.onclick();
    await work.shift();
  };

  await work.shift();
  await click('New code');
  assert.match(text(body), /DEMO-CODE/);
  await click('Refresh');
  assert.match(text(body), /DEMO-CODE/);
  computers = [{id: 'paired-1', name: 'School laptop', last_upload: null}];
  await click('Refresh');
  assert.match(text(body), /School laptop/);
  assert.doesNotMatch(text(body), /DEMO-CODE|No paired computers/);
  assert.deepEqual(requests, [
    ['agents', 'GET'],
    ['agents/pairing-codes', 'POST'],
    ['agents', 'GET'],
    ['agents', 'GET'],
  ]);
});
