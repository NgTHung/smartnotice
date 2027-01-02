// A login lasts until this tab closes. A demo token stays in memory, and no secret goes into a URL.
const LOGIN = 'smartnotice.login';
const SEEN = 'smartnotice.seen';
const OLD_KEY = 'smartnotice.workspace';
let demo = null;
let login = read('sessionStorage', LOGIN);

// Storage can be blocked. The login then ends when the page reloads.
function read(area, name) {
  try {
    return window[area].getItem(name);
  } catch {
    return null;
  }
}

function write(area, name, value) {
  try {
    if (value) window[area].setItem(name, value);
    else window[area].removeItem(name);
  } catch {
    // The variables above still hold the current value.
  }
}

function setLogin(value) {
  write('sessionStorage', SEEN, null);
  login = value;
  write('sessionStorage', LOGIN, value);
}

// Compare it to ignore a late answer to an earlier demo or login.
export const bearer = () => demo || login;
export const loggedIn = () => !demo && Boolean(login);
export const lastSeen = () => loggedIn() ? Number(read('sessionStorage', SEEN)) || 0 : 0;
export const rememberSeen = seq => {
  if (loggedIn()) write('sessionStorage', SEEN, seq);
};

// Uvicorn and proxies can answer without JSON, for example at their connection limit.
async function failure(response) {
  const {detail, code} = await response.json().catch(() => ({}));
  const fallback = response.status === 503 ? 'The service is busy. Retry shortly.' : 'Request failed';
  return Object.assign(new Error(detail || fallback), {status: response.status, code});
}

async function send(path, method = 'GET', body, signal) {
  const headers = {}, sent = bearer();
  if (sent && !['auth', 'auth/login', 'auth/register'].includes(path)) headers.Authorization = 'Bearer ' + sent;
  if (body) headers['Content-Type'] = 'application/json';
  const response = await fetch('/v1/' + path, {method, headers, signal, body: JSON.stringify(body)});
  if (response.ok) return response;
  const error = await failure(response);
  // A late answer to an earlier login must not end the current one.
  if (bearer() !== sent) throw Object.assign(error, {stale:true});
  // A wrong password also returns 401, but it does not end the login.
  if (error.code === 'session_required') demo = null;
  if (error.code === 'login_required') setLogin(null);
  throw error;
}

export async function request(path, method, body, signal) {
  const response = await send(path, method, body, signal);
  return response.status === 204 ? undefined : response.json();
}

export async function serviceAvailable() {
  const response = await fetch('/health', {signal: AbortSignal.timeout(8000)});
  return response.ok && (await response.json()).status === 'ok';
}

// The inbox groups by document and the calendar uses evidence from the same task versions.
export async function expandBoard(board, previous, updates = []) {
  // Profile changes can replace a question without increasing the task version.
  const reuse = previous && board.last_change >= previous.last_change &&
    JSON.stringify(board.profile) === JSON.stringify(previous.profile);
  const cached = new Map(reuse ? previous.events.map(task => [task.id, task]) : []);
  const changed = new Set([...(board.changed || []), ...updates.map(change => change.event_id)]);
  const retained = new Set(), missing = [];
  const events = board.events.map((item, index) => {
    const task = cached.get(item.id);
    if (!task || task.version !== item.version || changed.has(item.id)) {
      missing.push(index);
      return null;
    }
    retained.add(item.id);
    for (const id of task.merged || []) retained.add(id);
    return {...task, ...item};
  });
  const changes = reuse ? previous.changes.filter(c => retained.has(c.event_id)) : [];
  const token = bearer();
  for (let i = 0; i < missing.length; i += 4) {
    const batch = missing.slice(i, i + 4);
    const details = await Promise.all(batch.map(index =>
      request('events/' + board.events[index].id, 'GET', undefined, AbortSignal.timeout(10000))));
    if (token !== bearer()) throw new Error('Session changed');
    for (const [j, {task, changes: history, checklist_available, profile_answers, page_urls}] of details.entries()) {
      const item = board.events[batch[j]];
      if (task.id !== item.id || task.version !== item.version ||
          history.some(change => change.seq > board.last_change))
        throw Object.assign(new Error('Timeline changed'), {status:409, code:'conflict'});
      events[batch[j]] = {...task, checklist_available, profile_answers, page_urls};
      changes.push(...history);
    }
  }
  return {...board, events, changes: changes.sort((a, b) => a.seq - b.seq)};
}

export async function download(path) {
  return (await send(path)).blob();
}

// Open a demo. The server closes the previous one only when the new one works.
export async function openDemo(empty) {
  const options = {empty};
  if (demo) options.replaces = demo;
  demo = (await request('demo', 'POST', options)).token;
  return request('timeline');
}

export async function closeDemo() {
  if (demo) await request('demo', 'DELETE').catch(() => {}); // The server expires it independently.
  demo = null;
}

// Log in or register, depending on the route.
export async function enter(route, username, password) {
  const {token} = await request('auth/' + route, 'POST', {username, password});
  await closeDemo();
  setLogin(token);
}

export async function logout() {
  await request('auth/logout', 'POST');
  setLogin(null);
}

export const forgetLogin = () => setLogin(null);
export const copyToken = () => navigator.clipboard.writeText(bearer());

// Earlier versions saved a timeline under a key that this browser remembers.
export const oldKey = () => read('localStorage', OLD_KEY);
export const forgetOldKey = () => write('localStorage', OLD_KEY, null);

window.addEventListener('pagehide', () => {
  if (!demo) return;
  fetch('/v1/demo', {
    method: 'DELETE', headers: {Authorization: 'Bearer ' + demo}, keepalive: true
  }).catch(() => {}); // The server expires abandoned demos independently.
});
window.addEventListener('pageshow', event => {
  if (event.persisted) location.reload();
});
