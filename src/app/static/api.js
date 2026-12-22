// The session secret stays in this tab's memory. No profile or source goes into a URL.
let token;
const KEY = 'smartnotice.workspace';

export async function request(path, method = 'GET', body) {
  const headers = {};
  if (token) headers.Authorization = 'Bearer ' + token;
  if (body) headers['Content-Type'] = 'application/json';
  const response = await fetch('/v1/' + path, {method, headers, body: JSON.stringify(body)});
  if (response.status === 204) return;
  const result = await response.json();
  if (!response.ok) {
    if (response.status === 401) token = null;
    throw Object.assign(new Error(result.detail || 'Request failed'), {status: response.status});
  }
  return result;
}

export async function download(path) {
  const response = await fetch('/v1/' + path, {headers: {Authorization: 'Bearer ' + token}});
  if (!response.ok) throw new Error((await response.json()).detail || 'Request failed');
  return response.blob();
}

export async function startSession(demo, key) {
  // Keep the current session until the new one works: a mistyped key must not lose it.
  const old = token;
  token = (await request('sessions', 'POST', key ? {key} : {demo})).token;
  if (old) fetch('/v1/session', {method: 'DELETE', headers: {Authorization: 'Bearer ' + old}}).catch(() => {});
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
