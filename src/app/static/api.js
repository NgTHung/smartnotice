// A login lasts until this tab closes. A demo token stays in memory, and no secret goes into a URL.
const LOGIN = 'smartnotice.login';
const OLD_KEY = 'smartnotice.workspace';
let demo = null;
let login = read(sessionStorage, LOGIN);

// Storage can be blocked. The login then ends when the page reloads.
function read(area, name) {
  try {
    return area.getItem(name);
  } catch {
    return null;
  }
}

function write(area, name, value) {
  try {
    if (value) area.setItem(name, value);
    else area.removeItem(name);
  } catch {
    // The variables above still hold the current value.
  }
}

function setLogin(value) {
  login = value;
  write(sessionStorage, LOGIN, value);
}

// Compare it to ignore a late answer to an earlier demo or login.
export const bearer = () => demo || login;
export const loggedIn = () => !demo && Boolean(login);

// Uvicorn and proxies can answer without JSON, for example at their connection limit.
async function failure(response) {
  const {detail, code} = await response.json().catch(() => ({}));
  const fallback = response.status === 503 ? 'The service is busy. Retry shortly.' : 'Request failed';
  return Object.assign(new Error(detail || fallback), {status: response.status, code});
}

async function send(path, method = 'GET', body) {
  const headers = {}, sent = bearer();
  if (sent) headers.Authorization = 'Bearer ' + sent;
  if (body) headers['Content-Type'] = 'application/json';
  const response = await fetch('/v1/' + path, {method, headers, body: JSON.stringify(body)});
  if (response.ok) return response;
  const error = await failure(response);
  // A late answer to an earlier login must not end the current one.
  if (bearer() !== sent) throw error;
  // A wrong password also returns 401, but it does not end the login.
  if (error.code === 'session_required') demo = null;
  if (error.code === 'login_required') setLogin(null);
  throw error;
}

export async function request(path, method, body) {
  const response = await send(path, method, body);
  return response.status === 204 ? undefined : response.json();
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
export const oldKey = () => read(localStorage, OLD_KEY);
export const forgetOldKey = () => write(localStorage, OLD_KEY, null);

window.addEventListener('pagehide', () => {
  if (!demo) return;
  fetch('/v1/demo', {
    method: 'DELETE', headers: {Authorization: 'Bearer ' + demo}, keepalive: true
  }).catch(() => {}); // The server expires abandoned demos independently.
});
window.addEventListener('pageshow', event => {
  if (event.persisted) location.reload();
});
