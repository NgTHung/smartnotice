import test from 'node:test';
import assert from 'node:assert/strict';
import { monitorChanges } from '../src/app/static/sync.js';
import {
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

test('calendar and inbox count the same events, including two from one notice', async (t) => {
  globalThis.document = { querySelector: () => null };
  globalThis.window = new EventTarget();
  t.after(() => {
    delete globalThis.document;
    delete globalThis.window;
  });
  const { calendar } = await import('../src/app/static/schedule.js');
  const { inbox } = await import('../src/app/static/pages.js');
  const now = localDate('2026-12-01');
  const dated = { ...task, due: '2027-02-12', decision: { label: 'APPLIES' } };
  const events = [
    schoolEvent({
      ...task, source_status: 'postponed', attention: ['postponed'], source: 'web', doc_id: 'web1',
    }),
    schoolEvent({ ...task, id: 'b', start: '2027-02-10' }),
    schoolEvent({ ...dated, id: 'c', suggestion: { event_id: 'b', action: task.action } }),
    schoolEvent({ ...dated, id: 'd' }),
  ];
  const mailbox = inbox(events, []).split('Tất cả thông báo')[0];
  assert.match(mailbox, /Cần chú ý <span class="counter">3 hoạt động</);
  assert.match(mailbox, /2 thông báo/);
  for (const view of [0, 1, 2, 3]) {
    const html = calendar(events, now, view, now, true);
    assert.match(html, /3 sự kiện cần kiểm tra/);
    assert.match(html, /reviewToggle pending/);
    assert.match(html, /Trường tạm hoãn/);
    assert.doesNotMatch(html, /Trường tạm hoãn · Tạm hoãn/);
    assert.match(html, /data-act="addDate:a"/);
    assert.equal(html.match(/data-act="addDate:/g).length, 1);
    for (const text of [html, mailbox]) {
      assert.match(text, /Thiếu ngày · Chưa xác định đối tượng/);
      assert.match(text, /Có thể trùng/);
      for (const id of ['a', 'b', 'c']) assert.ok(text.includes('data-act="event:' + id + '"'));
      assert.doesNotMatch(text, /data-act="event:d"/);
    }
  }
  const resolved = [schoolEvent(dated)];
  const after = calendar(resolved, now, 3, now, true);
  assert.match(after, /0 sự kiện cần kiểm tra/);
  assert.match(after, /reviewToggle clear/);
  assert.match(inbox(resolved, []), /Không có sự kiện cần kiểm tra/);
});

test('inbox groups each section independently and keeps individual event actions', async () => {
  const { inbox } = await import('../src/app/static/pages.js');
  const events = [
    schoolEvent({...task, action:'ĐKHP <K25>', due:'2027-01-05'}),
    schoolEvent({...task, id:'b', action:'Điều chỉnh', status:'done'}),
    schoolEvent({...task, id:'c', doc_id:'web1', notice_title:'Học bổng <K25>', source:'web', event_date:'2027-01-09'}),
  ];
  const state = new Map([['review:mail1', false], ['all:mail1', true]]);
  const [review, all] = inbox(events, [], state).split('Tất cả thông báo');
  for (const section of [review, all]) {
    assert.equal(section.match(/<details /g).length, 2);
    assert.equal(section.match(/data-act="event:a"/g).length, 1);
    assert.match(section, /<strong>Học bổng &lt;K25&gt;<\/strong>/);
    assert.match(section, /ĐKHP &lt;K25&gt;/);
    assert.doesNotMatch(section, /<K25>/);
  }
  assert.doesNotMatch(review, /data-act="event:b"|data-notice="review:mail1" open/);
  assert.match(review, /Hạn chót 05\/01\/2027/);
  assert.match(all, /data-notice="all:mail1" open/);
  assert.match(all, /data-act="event:b"/);
  assert.match(all, /data-act="search"/);
  const sameBody = ['one', 'two'].map(stream =>
    schoolEvent({...task, stream, id: stream, notice_title: stream})
  );
  const grouped = inbox(sameBody, []).split('Tất cả thông báo')[1];
  assert.equal(grouped.match(/<details /g).length, 2);
  assert.match(grouped, /<strong>two<\/strong>/);
});

test('browsing across years and short months keeps the selected calendar date', async (t) => {
  globalThis.document = { querySelector: () => null };
  t.after(() => { delete globalThis.document; });
  const { calendar } = await import('../src/app/static/schedule.js');
  const selected = localDate('2026-12-30');
  const render = (month) => calendar([], localDate(month), 0, selected, false, selected);
  const picked = /class="cell [^"]*\bpick\b[^"]*">\s*<button[^>]*aria-label="([^"]+)"/;
  const january = render('2027-01-01');
  assert.match(january, /Tháng 1, 2027/);
  assert.match(january.match(picked)?.[1] ?? '', /30\/12\/2026/);
  assert.doesNotMatch(render('2027-02-01'), picked);
  assert.match(render('2026-12-01').match(picked)?.[1] ?? '', /30\/12\/2026/);
});

test('agenda follows the selected date even when browsing another month', async (t) => {
  globalThis.document = { querySelector: () => null };
  t.after(() => { delete globalThis.document; });
  const { calendar } = await import('../src/app/static/schedule.js');
  const now = localDate('2026-12-30');
  const selected = localDate('2026-12-11');
  const events = [
    schoolEvent({ ...task, due: iso(now), attention: [] }),
    schoolEvent({ ...task, id: 'b', due: iso(selected), attention: [], status: 'done' }),
    { id: 'c', day: selected, src: 2, cat: 3, title: 'Học nhóm', from: '09:00', to: '10:00' },
  ];
  const agenda = (day) => calendar(events, localDate('2027-01-01'), 0, now, false, day)
    .split('<aside')[1];
  const panel = agenda(selected);
  assert.match(panel, /datetime="2026-12-11"/);
  assert.match(panel, /Học nhóm[\s\S]*Đã xong/);
  assert.doesNotMatch(panel, /event:a|Hôm nay/);
  assert.match(agenda(now), /Hôm nay[\s\S]*event:a/);
  assert.match(agenda(plus(selected, 1)), /Không có sự kiện/);
  assert.doesNotMatch(calendar(events, selected, 2, now), /<aside/);
});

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

test('a partial edit keeps the remaining reasons until the open task is resolved', () => {
  const applicable = { ...task, decision: { label: 'APPLIES' } };
  const missing = schoolEvent(applicable);
  const edit = { doc: task.doc_id, fields: { corrected: true, day: localDate('2026-12-17') } };
  const reviewed = schoolEvent(task, edit);
  assert.equal(task.due, null);
  assert.equal(iso(reviewed.day), '2026-12-17');
  assert.deepEqual(reviewQueue([reviewed]), [[reviewed]]);
  assert.deepEqual(reviewQueue([missing]), [[missing]]);
  const revised = schoolEvent({ ...applicable, doc_id: 'mail2', due: '2026-12-22' }, edit);
  assert.equal(iso(revised.day), '2026-12-22');
  assert.deepEqual(reviewQueue([
    revised,
    schoolEvent({ ...applicable, event_date: '2027-01-01' }),
    schoolEvent({ ...task, status: 'done' }),
    schoolEvent({ ...task, status: 'cancelled' }),
    { src: 2, done: false },
  ]), []);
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
  let board = { last_change: 0 };
  const paths = [];
  const next = { last_change: 2, changes: [{ seq: 1 }, { seq: 2 }], events: [task] };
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
  let board = { last_change: 4 };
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
  let board = { last_change: 2 };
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

test('discarded history reloads the board from the server cursor', async () => {
  const board = {last_change: 9, changes: []};
  const next = {last_change: 10, events: []};
  let updated;
  await monitorChanges({
    current: () => board,
    read: async path => {
      if (path === 'timeline') return next;
      assert.equal(path, 'changes?after=9');
      throw Object.assign(new Error(), {code:'history_removed', status:410});
    },
    update: data => { updated = data; },
    failed: assert.fail,
  })();
  assert.equal(updated, next);
});

test('dated tasks remain in review until school status and date conflicts are resolved', async (t) => {
  globalThis.document = { querySelector: () => null };
  globalThis.window = new EventTarget();
  t.after(() => { delete globalThis.document; delete globalThis.window; });
  const { history } = await import('../src/app/static/details.js');
  const { inbox } = await import('../src/app/static/pages.js');
  const after = {
    ...task, source: 'web', due: '2027-01-10', source_status: 'unknown',
    decision: { label: 'APPLIES' }, status_review: true, extraction_review: true,
  };
  const change = {
    seq: 1, kind: 'reextracted', version: 2, after, at: '2027-01-01T10:00:00Z',
    before: {...after, status_review: false}, alerts: ['date_added'],
  };
  const event = schoolEvent(after);
  assert.deepEqual(reviewQueue([event]), [[event]]);
  const html = inbox([event], [change]);
  assert.match(html, /Xác minh trạng thái/);
  assert.match(html, /Ngày mâu thuẫn/);
  assert.match(html, /Đã bổ sung ngày/);
  assert.doesNotMatch(html + history(change), /undefined|NaN/);
  assert.match(history(change), /Trích xuất lại/);
  assert.equal(sourceSummary({events:[after], changes:[change], pending_feeds:[]}, 'web').last, change.at);
  const resolved = {...after, extraction_review:false, status_review:false};
  for (const key of ['status_review', 'extraction_review'])
    assert.equal(reviewQueue([schoolEvent({...resolved, [key]:true})]).length, 1);
  assert.deepEqual(reviewQueue([schoolEvent(resolved)]), []);
});

test('an unclear task shows which way the model leans until the student answers', async (t) => {
  globalThis.document = { querySelector: () => null };
  globalThis.window = new EventTarget();
  t.after(() => { delete globalThis.document; delete globalThis.window; });
  const { questions } = await import('../src/app/static/details.js');
  const unclear = (lean) => ({ label: 'UNCLEAR', provider: 'lightgbm', confidence: 0.95, lean });
  assert.match(questions({ decision: unclear('APPLIES') }), /Gợi ý của mô hình: có thể áp dụng/);
  assert.match(questions({ decision: unclear('NOT_APPLIES') }), /có thể không áp dụng/);
  assert.doesNotMatch(questions({ decision: unclear(null) }), /Gợi ý của mô hình/);
  const mail = { label: 'APPLIES', provider: 'mail-recipient' };
  const hint = { decision: mail, prediction: unclear('NOT_APPLIES') };
  assert.match(questions(hint), /có thể không áp dụng/);
  assert.match(questions({ ...hint, confirmation: 'unsure' }), /Gợi ý của mô hình/);
  assert.doesNotMatch(questions({ ...hint, confirmation: 'yes' }), /Gợi ý của mô hình/);
});
