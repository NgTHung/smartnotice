import test from 'node:test';
import assert from 'node:assert/strict';
import { monitorChanges } from '../src/app/static/sync.js';
import {
  accountInputError,
  canMerge,
  sourceSummary,
  timestamp,
  iso,
  localDate,
  plus,
  todayInVietnam,
  schoolEvent,
  evidence,
  reviewQueue,
} from '../src/app/static/model.js';

test('account creation checks names and reset checks only the new password', () => {
  const accounts = [{ username: 'demo.01' }];
  const value = 'a'.repeat(11) + '🔑';
  for (const name of ['', 'ab', 'a b', '<demo>', 'a'.repeat(33), 'demo.01'])
    assert.equal(accountInputError(accounts, name, value, value)[0], 'username');
  assert.equal(accountInputError(accounts, 'sv_01-a', value, value), null);
  assert.equal(accountInputError(accounts, undefined, value, value), null);
  for (const password of ['🔑'.repeat(11), 'a'.repeat(129)])
    assert.equal(accountInputError(accounts, undefined, password, password)[0], 'password');
  assert.equal(accountInputError(accounts, undefined, value, value + ' ')[0], 'confirmation');
});

const task = {
  id: 'a',
  doc_id: 'mail1',
  action: 'Nộp bài',
  source: 'email',
  due: null,
  status: 'open',
  audience: ['K25'],
  conditions: [],
  channel: ['Moodle'],
  decision: { label: 'UNCLEAR' },
};

test('manual merge allows unrelated names but excludes personal events and shared streams', () => {
  const source = { ...task, stream: 'mail', merged_streams: ['web'] };
  const target = { ...task, id: 'b', action: 'Hồ sơ học bổng', stream: 'faculty', merged_streams: [] };
  assert.equal(canMerge(source, target), true);
  assert.equal(canMerge(source, undefined), false);
  assert.equal(canMerge(undefined, target), false);
  assert.equal(canMerge(source, { ...target, id: source.id }), false);
  for (const stream of ['mail', 'web']) {
    assert.equal(canMerge(source, { ...target, stream }), false);
    assert.equal(canMerge(source, { ...target, merged_streams: [stream] }), false);
  }
});

test('a manual merge redirects pending suggestions and never suggests merging into itself', () => {
  const source = {
    ...task,
    stream: 'mail',
    merged_streams: [],
    merged: [],
    suggestion: { event_id: 'b', action: 'Tên cũ' },
  };
  const target = { ...task, id: 'c', stream: 'faculty', merged_streams: ['web'], merged: ['b'] };
  const event = schoolEvent(source, null, [source, target]);
  assert.deepEqual(event.task.suggestion, { event_id: 'c', action: target.action });
  const reversed = { ...source, merged: ['b'], merged_streams: ['web'] };
  assert.equal(schoolEvent(reversed, null, [reversed]).task.suggestion, null);
});

test('Vietnamese calendar crosses midnight independently of browser time zone', () => {
  assert.equal(iso(todayInVietnam(new Date('2026-12-31T16:59:59Z'))), '2026-12-31');
  assert.equal(iso(todayInVietnam(new Date('2026-12-31T17:00:00Z'))), '2027-01-01');
  assert.equal(iso(plus(localDate('2024-02-22'), 7)), '2024-02-29');
});

test('prepared text uses Unicode point offsets and escapes markup even on invalid evidence', () => {
  const text = '📚 <b> Nộp bài';
  const span = { start: 6, end: 13, text: 'Nộp bài', label: 'ACTION' };
  assert.equal(
    evidence({ text, spans: [span] }),
    '📚 &lt;b&gt; <mark class="factMark">Nộp bài</mark>'
  );
  const fallback = evidence({ text, spans: [{ ...span, start: 7 }] });
  assert.doesNotMatch(fallback, /<mark|<b>/);
  assert.match(fallback, /&lt;b&gt; Nộp bài/);
});

test('a review is scoped to the task and its source document', () => {
  const other = schoolEvent({ ...task, id: 'b' });
  const edit = { doc: task.doc_id, fields: { corrected: true, day: localDate('2026-12-17') } };
  const reviewed = schoolEvent(task, edit);
  assert.equal(task.due, null);
  assert.equal(iso(reviewed.day), '2026-12-17');
  assert.deepEqual(reviewQueue([reviewed, other]), [[other]]);
  const revised = schoolEvent({ ...task, doc_id: 'mail2', due: '2026-12-22' }, edit);
  assert.equal(iso(revised.day), '2026-12-22');
  assert.deepEqual(reviewQueue([revised, other, schoolEvent(task)]), [
    [other, schoolEvent(task)],
    [revised],
  ]);
  assert.deepEqual(
    reviewQueue([
      schoolEvent({ ...task, source: 'web' }),
      schoolEvent({ ...task, decision: { label: 'APPLIES' } }),
    ]),
    []
  );
});

test('sources distinguish samples and use receipt times, not user edits or ignored notices', () => {
  const board = {
    events: [
      { source: 'web', synthetic: true },
      { source: 'web', synthetic: false },
      { source: 'email' },
    ],
    pending_feeds: ['web', 'email', 'email'],
    changes: ['created', 'revised', 'edited', 'ignored'].map((kind, i) => ({
      kind,
      after: { source: 'web' },
      at: i,
    })),
  };
  assert.deepEqual(sourceSummary(board, 'web'), { sample: 1, imported: 1, last: 1, pending: 1 });
  assert.equal(sourceSummary(board, 'email').last, undefined);
  assert.match(timestamp('2026-12-31T17:04:00Z'), /00:04.*01\/01\/2027/);
});

test('check the cursor first and only replace the board when changes arrive', async () => {
  let board = { changes: [] };
  const paths = [];
  const next = { changes: [{ seq: 1 }, { seq: 2 }], events: [task] };
  const check = monitorChanges({
    current: () => board,
    read: async (path) => {
      paths.push(path);
      if (path === 'timeline') return next;
      return path.endsWith('0') ? next.changes : [];
    },
    update: (data) => {
      if (data) board = data;
    },
    failed: assert.fail,
  });
  await check();
  await check();
  assert.equal(board, next);
  assert.deepEqual(paths, ['changes?after=0', 'timeline', 'changes?after=2']);
});

test('ignore overlapping reads and stale results after user edits or session switches', async () => {
  let board = { changes: [{ seq: 4 }] };
  const paths = [];
  const deferred = Promise.withResolvers();
  const check = monitorChanges({
    current: () => board,
    read: (path) => {
      paths.push(path);
      return deferred.promise;
    },
    update: assert.fail,
    failed: assert.fail,
  });
  const first = check();
  await check();
  board = { changes: [] };
  deferred.resolve([{ seq: 5 }]);
  await first;
  board = null;
  await check();
  assert.deepEqual(paths, ['changes?after=4']);
});

test('retry a failed timeline read from the same cursor and protect an open editor', async () => {
  let board = { changes: [{ seq: 2 }] };
  const paths = [];
  const errors = [];
  const check = monitorChanges({
    current: () => board,
    read: async (path) => {
      paths.push(path);
      if (path !== 'timeline') return [{ seq: 3 }];
      if (!errors.length) throw new Error('offline');
      board = null;
      return { changes: [{ seq: 3 }] };
    },
    update: assert.fail,
    failed: (error) => errors.push(error.message),
  });
  await check();
  await check();
  assert.deepEqual(errors, ['offline']);
  assert.deepEqual(paths, ['changes?after=2', 'timeline', 'changes?after=2', 'timeline']);
});

test('school dates follow the tracker priority and discard stale local dates', () => {
  const source = {
    ...task,
    start: '2027-01-04',
    event_date: '2027-01-08',
    source_status: 'scheduled',
  };
  assert.equal(iso(schoolEvent(source).day), '2027-01-08');
  assert.equal(schoolEvent({ ...source, event_date: null }).kind, 'start');
  assert.equal(iso(schoolEvent({ ...source, due: '2027-01-05' }).day), '2027-01-05');
  const edit = {
    doc: source.doc_id,
    fields: { kind: 'event', day: localDate('2027-01-07'), corrected: true },
  };
  assert.equal(iso(schoolEvent(source, edit).day), '2027-01-08');
  assert.equal(
    schoolEvent({ ...source, start: null, event_date: null, source_status: 'postponed' }, edit).day,
    null
  );
});
