// Both credentials stay in this tab's memory.
let token, loginToken;
const KEY = 'smartnotice.workspace';

// Uvicorn and proxies can answer without JSON, for example at their connection limit.
async function failure(response) {
  const {detail, code} = await response.json().catch(() => ({}));
  const fallback = response.status === 503 ? 'The service is busy. Retry shortly.' : 'Request failed';
  return Object.assign(new Error(detail || fallback), {status: response.status, code});
}

export async function request(path, method = 'GET', body, signal) {
  const credential = path === 'sessions' || path === 'auth/logout' ? loginToken : token;
  const headers = {};
  if (credential && path !== 'auth/login') headers.Authorization = 'Bearer ' + credential;
  if (body) headers['Content-Type'] = 'application/json';
  const response = await fetch('/v1/' + path, {method, headers, signal, body: JSON.stringify(body)});
  if (response.status === 204) {
    if (path === 'session' && token === credential) token = null;
    return;
  }
  if (!response.ok) throw await failure(response);
  return response.json();
}

export function loggedIn() {
  return Boolean(loginToken);
}

export async function login(credentials) {
  loginToken = (await request('auth/login', 'POST', credentials)).token;
}

export function clearCredentials(endLogin) {
  token = null;
  if (endLogin) loginToken = null;
}

export async function logout() {
  try {
    await request('auth/logout', 'POST');
  } catch (error) {
    if (error.code !== 'login_required') throw error;
  }
  clearCredentials(true);
}

export async function importNotice(notice, previous) {
  if (notice.kind === 'email') {
    const file = notice.eml;
    if (!file?.size || !/\.eml$/i.test(file.name) || file.size > 525000) {
      throw Object.assign(new Error('Choose a nonempty .eml file up to 525,000 bytes.'), {code:'mail_size'});
    }
    if (!notice.consent_ref?.trim()) {
      throw Object.assign(new Error('Enter a consent reference.'), {code:'consent_required'});
    }
    const bytes = new Uint8Array(await file.arrayBuffer());
    let binary = '';
    for (const byte of bytes) binary += String.fromCharCode(byte);
    notice = {...notice, eml: btoa(binary), consent_ref: notice.consent_ref.trim()};
  }
  const board = await request('notices', 'POST', notice);
  const changes = board.changes.slice(previous.changes.length);
  return {board, eventId: changes.at(-1)?.event_id};
}

export async function serviceAvailable() {
  const response = await fetch('/health', { signal: AbortSignal.timeout(8000) });
  return response.ok && (await response.json()).status === 'ok';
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
  try {
    return await request('timeline');
  } catch (error) {
    // The server already closed the previous session.
    error.sessionReplaced = true;
    throw error;
  }
}

export function connectWatcher() {
  return navigator.clipboard.writeText(token);
}

// A saved workspace key lets this browser reopen the timeline. Storage can be blocked.
export function savedKey() {
  if (loggedIn()) return null;
  try {
    return localStorage.getItem(KEY);
  } catch {
    return null;
  }
}

export function rememberKey(key) {
  if (loggedIn()) return;
  try {
    if (key) localStorage.setItem(KEY, key);
    else localStorage.removeItem(KEY);
  } catch {
    // The user can still paste the key into Session tools.
  }
}

window.addEventListener('pagehide', () => {
  if (!loginToken && !token) return;
  fetch(loginToken ? '/v1/auth/logout' : '/v1/session', {
    method: loginToken ? 'POST' : 'DELETE',
    headers: {Authorization: 'Bearer ' + (loginToken || token)}, keepalive: true
  }).catch(() => {}); // The server expires abandoned sessions independently.
});
window.addEventListener('pageshow', event => {
  if (event.persisted) location.reload();
});
