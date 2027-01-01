import assert from 'node:assert/strict';
import test from 'node:test';
import { localDate } from '../src/app/static/model.js';
import { parseRoute, viewHash, updateHistory } from '../src/app/static/routes.js';

const now = localDate('2027-01-05');
const event = 'abcde1234567890abcde';

test('calendar links preserve the selected day even when browsing a different month', () => {
  const calendar = {
    page: 0, cursor: localDate('2028-02-29'), browsedMonth: localDate('2028-04-01'),
    view: 3, reviewOpen: true, demo: true, event,
  };
  const hash = viewHash(calendar);
  assert.match(hash, /^#demo\/calendar\?/);
  assert.deepEqual(parseRoute(hash, now), calendar);
  for (const view of [0, 1, 2, 3]) {
    const route = {...calendar, view, browsedMonth: null};
    assert.deepEqual(parseRoute(viewHash(route), now), route);
  }
});

test('shareable routes only carry known screens and school event IDs', () => {
  for (const [page, hash] of [[1, '#inbox'], [2, '#sources'], [3, '#account']]) {
    assert.equal(viewHash({page, event:'local-1', token:'secret', username:'student'}), hash);
    assert.equal(parseRoute(hash, now).page, page);
  }
  assert.equal(parseRoute('#inbox?event=' + event, now).event, event);
  assert.equal(parseRoute('#register', now), null);
  assert.equal(parseRoute('#unknown', now), null);
  assert.equal(parseRoute('#demo/inbox', now).demo, true);
});

test('malformed dates, views and arbitrary parameters cannot enter the restored UI', () => {
  const route = parseRoute('#calendar?date=2027-02-29&view=oops&month=2027-13&event=bad&key=secret', now);
  assert.equal(viewHash(route), '#calendar?date=2027-01-05');
  assert.equal(parseRoute('#calendar?view=day&month=2028-01', now).browsedMonth, null);
});

test('initial rendering replaces the URL and normal navigation pushes only distinct destinations', () => {
  const calls = [];
  const browser = {
    location: {hash:''},
    history: {
      replaceState(state, title, hash) { calls.push(['replace', hash]); browser.location.hash = hash; },
      pushState(state, title, hash) { calls.push(['push', hash]); browser.location.hash = hash; },
    },
  };
  updateHistory('#login', true, browser);
  updateHistory('#register', false, browser);
  updateHistory('#register', false, browser);
  updateHistory('#calendar', true, browser);
  updateHistory('#inbox', false, browser);
  assert.deepEqual(calls, [
    ['replace','#login'], ['push','#register'], ['replace','#calendar'], ['push','#inbox'],
  ]);
});
