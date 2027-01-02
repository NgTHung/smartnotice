// Exercise the BamiBERT choice of both import forms with a minimal DOM, without a browser.
const assert = require('node:assert/strict');
const fs = require('node:fs');
const test = require('node:test');
const vm = require('node:vm');

const app = fs.readFileSync('src/app/static/app.js', 'utf8');
const from = app.indexOf('const bamibertProgress');
const source = app.slice(from, app.indexOf('function schoolNotice(', from))
  + app.slice(app.indexOf('function pageForm('), app.indexOf('const showSchools'));

const text = child => typeof child === 'string' ? child : child.children.map(text).join(' ');
const find = (child, match) => typeof child === 'string' ? undefined :
  match(child) ? child : child.children.map(item => find(item, match)).find(Boolean);

function forms(board) {
  const node = (tag, ...children) => ({tag, children, setAttribute() {}});
  const importButton = {};
  let dialog;
  const context = {
    board,
    service: {},
    loggedIn: () => false,
    $: () => importButton,
    el: (tag, _className, ...children) => node(tag, ...children),
    form: (_submit, ...children) => node('form', ...children),
    dialog: (_title, ...children) => { dialog = node('dialog', ...children); },
  };
  vm.runInNewContext(source + '\nthis.pageForm = pageForm;', context);
  importButton.onclick();
  return {text: dialog, page: context.pageForm()};
}

const both = 'go to a computer of the SmartNotice team. If it gives no usable answer, they also go to Hugging Face.';
const cases = [
  ['both hosts', ['worker', 'space'], 16000, [both, '16,000'], []],
  ['the worker alone', ['worker'], 16000, ['go to a computer of the SmartNotice team.', '16,000'], ['Hugging Face']],
  ['the Space alone', ['space'], 12000, ['go to Hugging Face.', '12,000'], ['SmartNotice team']],
];

for (const [name, hosts, limit, stated, absent] of cases) {
  test('Both forms name the recipients with ' + name, () => {
    const shown = forms({bamibert_available: true, bamibert_hosts: hosts, bamibert_text_limit: limit});
    for (const node of Object.values(shown)) {
      const content = text(node);
      stated.forEach(part => assert.ok(content.includes(part), content));
      absent.forEach(part => assert.ok(!content.includes(part), content));
      assert.equal(find(node, item => item.type === 'checkbox').disabled, false);
    }
  });
}

test('The notice text follows the limit of the selected extractor', () => {
  const shown = forms({bamibert_available: true, bamibert_hosts: ['space'], bamibert_text_limit: 12000});
  const box = find(shown.text, item => item.type === 'checkbox');
  const area = find(shown.text, item => item.tag === 'textarea');
  assert.equal(area.maxLength, 16000);
  box.checked = true;
  box.onchange();
  assert.equal(area.maxLength, 12000);
  box.checked = false;
  box.onchange();
  assert.equal(area.maxLength, 16000);
});

test('Both forms disable the choice without a host', () => {
  const shown = forms({bamibert_available: false, bamibert_hosts: [], bamibert_text_limit: null});
  for (const node of Object.values(shown)) {
    assert.ok(text(node).includes('BamiBERT is not configured on this server.'));
    assert.equal(find(node, item => item.type === 'checkbox').disabled, true);
  }
});
