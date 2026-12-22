import test from 'node:test';
import assert from 'node:assert/strict';
import {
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
