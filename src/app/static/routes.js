import { iso, localDate } from './model.js';

const pages = ['calendar', 'inbox', 'sources', 'account'];
const views = ['month', 'week', 'day', 'list'];
const eventId = /^[a-f0-9]{20}$/;

function date(value) {
  if (!/^[1-9]\d{3}-\d\d-\d\d$/.test(value)) return null;
  const day = localDate(value);
  return iso(day) === value ? day : null;
}

export function parseRoute(hash, today) {
  const [path, query] = hash.split('?');
  const demo = path.startsWith('#demo/');
  const page = pages.indexOf(path.slice(demo ? 6 : 1));
  if (page < 0) return null;
  const params = new URLSearchParams(query);
  const id = params.get('event');
  const route = {page, demo, event: eventId.test(id) ? id : null};
  if (page === 0) {
    route.view = Math.max(0, views.indexOf(params.get('view')));
    route.cursor = date(params.get('date')) || today;
    route.browsedMonth = [0, 3].includes(route.view) ? date(params.get('month') + '-01') : null;
    route.reviewOpen = params.get('review') === '1';
  }
  return route;
}

export function viewHash({page, demo, view, cursor, browsedMonth, reviewOpen, event}) {
  const params = new URLSearchParams();
  if (page === 0) {
    params.set('date', iso(cursor));
    if (view) params.set('view', views[view]);
    if (browsedMonth) params.set('month', iso(browsedMonth).slice(0, 7));
    if (reviewOpen) params.set('review', '1');
  }
  if (eventId.test(event)) params.set('event', event);
  return '#' + (demo ? 'demo/' : '') + pages[page] + (params.size ? '?' + params : '');
}

export function updateHistory(hash, replace = false, browser = window) {
  const {history, location} = browser;
  if (location.hash === hash) return;
  if (replace) history.replaceState(null, '', hash);
  else history.pushState({previous: location.hash}, '', hash);
}
