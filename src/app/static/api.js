// The session secret stays in this tab's memory. No profile or source goes into a URL.
let token;
export let sessions = 0;  // Counts replaced sessions, so a late answer to an earlier one is ignored.
const KEY = 'smartnotice.workspace';

// Uvicorn and proxies can answer without JSON, for example at their connection limit.
async function failure(response) {
  const {detail} = await response.json().catch(() => ({}));
  const fallback = response.status === 503 ? 'The service is busy. Retry shortly.' : 'Request failed';
  return Object.assign(new Error(detail || fallback), {status: response.status});
}

export async function request(path, method = 'GET', body) {
  const headers = {}, sent = token;
  if (token) headers.Authorization = 'Bearer ' + token;
  if (body) headers['Content-Type'] = 'application/json';
  const response = await fetch('/v1/' + path, {method, headers, body: JSON.stringify(body)});
  if (response.status === 204) return;
  if (!response.ok) {
    // A late answer to an earlier session must not close the current one.
    if (response.status === 401 && token === sent) token = null;
    throw await failure(response);
  }
  return response.json();
}

export async function download(path) {
  const response = await fetch('/v1/' + path, {headers: {Authorization: 'Bearer ' + token}});
  if (!response.ok) throw await failure(response);
  return response.blob();
}

export async function startSession(demo, key) {
  // The server closes the current session only when the new one works: a mistyped key must not lose it.
  const options = key ? {key} : {demo};
  if (token) options.replaces = token;
  token = (await request('sessions', 'POST', options)).token;
  sessions += 1;  // The timeline below can fail, but the earlier session is already closed.
  return request('timeline');
}

export function connectWatcher() {
  return navigator.clipboard.writeText(token);
}

// A saved workspace key lets this browser reopen the timeline. Storage can be blocked.
export function savedKey() {
  try {
    return localStorage.getItem(KEY);
  } catch {
    return null;
  }
}

export function rememberKey(key) {
  try {
    if (key) localStorage.setItem(KEY, key);
    else localStorage.removeItem(KEY);
  } catch {
    // The user can still paste the key into Session tools.
  }
}

window.addEventListener('pagehide', () => {
  if (!token) return;
  fetch('/v1/session', {
    method: 'DELETE', headers: {Authorization: 'Bearer ' + token}, keepalive: true
  }).catch(() => {}); // The server expires abandoned sessions independently.
});
window.addEventListener('pageshow', event => {
  if (event.persisted) location.reload();
});
