// Local development uses backend/dev_server.py as the API on port 8000.
//
//  - Main API: /api/v1/... (including authentication)
//  - Optional standalone login service (port 8001): login/refresh only
//
// In dev, vite.config.js proxies /api to :8000 and /login-api to :8001.
// In production, set VITE_API_URL and (when needed) VITE_AUTH_URL at frontend build time.

const API_URL = import.meta.env.VITE_API_URL ?? '';
const AUTH_URL = import.meta.env.VITE_AUTH_URL ?? '/login-api';
// 'main'          -> sign in through the main backend (/auth/token)
// 'login-service' -> sign in through the standalone login service (port 8001)
const AUTH_MODE = import.meta.env.VITE_AUTH_MODE || 'main';

let memoryAccessToken = null;
let memoryRefreshToken = null;
let cookieSessionActive = false;

export const getToken = () => memoryAccessToken;
export const isLoggedIn = () => cookieSessionActive || !!memoryAccessToken;

function csrfToken() {
  try {
    const pair = document.cookie.split(';').map((part) => part.trim()).find((part) => part.startsWith('dt_csrf='));
    return pair ? decodeURIComponent(pair.slice('dt_csrf='.length)) : '';
  } catch { return ''; }
}

function csrfHeaders() {
  const token = csrfToken();
  return token ? { 'X-CSRF-Token': token } : {};
}

export function clearSession() {
  memoryAccessToken = null;
  memoryRefreshToken = null;
  cookieSessionActive = false;
}

function saveTokens(data) {
  memoryAccessToken = data.access_token || null;
  memoryRefreshToken = data.refresh_token || null;
  cookieSessionActive = !data.access_token;
}

export class ApiError extends Error {
  constructor(message, status) {
    super(message);
    this.status = status;
  }
}

// FastAPI errors: {detail: "text"} or {detail: [{msg, loc, ...}]} for validation errors
async function errorFrom(res) {
  let msg = `Request failed (${res.status})`;
  try {
    const body = await res.json();
    if (typeof body.detail === 'string') msg = body.detail;
    else if (Array.isArray(body.detail)) msg = body.detail.map((d) => d.msg).join('; ');
  } catch { /* non-JSON body */ }
  return new ApiError(msg, res.status);
}

// ---- auth ----------------------------------------------------------------

export async function login(username, password) {
  let res;
  if (AUTH_MODE === 'login-service') {
    res = await fetch(`${AUTH_URL}/api/v1/auth/login`, {
      method: 'POST',
      credentials: 'include',
      headers: { 'Content-Type': 'application/json', ...csrfHeaders() },
      body: JSON.stringify({ username, password }),
    });
  } else {
    // OAuth2PasswordRequestForm expects form-encoded data, not JSON
    res = await fetch(`${API_URL}/api/v1/auth/token`, {
      method: 'POST',
      credentials: 'include',
      headers: { 'Content-Type': 'application/x-www-form-urlencoded', ...csrfHeaders() },
      body: new URLSearchParams({ username, password }),
    });
  }
  if (!res.ok) throw await errorFrom(res);
  saveTokens(await res.json());
}

export function logout() {
  if (AUTH_MODE === 'main' && cookieSessionActive) {
    void fetch(`${API_URL}/api/v1/auth/logout`, {
      method: 'POST', credentials: 'include', headers: csrfHeaders(),
    }).catch(() => {});
  }
  clearSession();
  window.dispatchEvent(new Event('dt-auth-changed'));
}

async function tryRefresh() {
  if (AUTH_MODE === 'login-service' && !memoryRefreshToken) return false;
  try {
    const url = AUTH_MODE === 'login-service' ? `${AUTH_URL}/api/v1/auth/refresh` : `${API_URL}/api/v1/auth/refresh`;
    const headers = { 'Content-Type': 'application/json', ...csrfHeaders() };
    const res = await fetch(url, {
      method: 'POST',
      credentials: 'include',
      headers,
      ...(AUTH_MODE === 'login-service' ? { body: JSON.stringify({ refresh_token: memoryRefreshToken }) } : {}),
    });
    if (!res.ok) return false;
    saveTokens(await res.json());
    return true;
  } catch {
    return false;
  }
}

// ---- authenticated requests ------------------------------------------------

export async function apiFetch(path, options = {}, retried = false) {
  const headers = { ...(options.headers || {}), ...csrfHeaders() };
  if (getToken()) headers.Authorization = `Bearer ${getToken()}`;
  let res;
  try {
    res = await fetch(`${API_URL}${path}`, {
      ...options,
      credentials: 'include',
      headers,
      signal: options.signal || AbortSignal.timeout(30000),
    });
  } catch (err) {
    if (err?.name === 'TimeoutError' || err?.name === 'AbortError') {
      throw new ApiError('The backend request timed out. Check the backend connection and try again.');
    }
    throw err;
  }

  if (res.status === 401) {
    if (!retried && (await tryRefresh())) return apiFetch(path, options, true);
    logout(); // token missing/expired -> send the user back to the login screen
    throw new ApiError('Session expired — please sign in again', 401);
  }
  if (!res.ok) throw await errorFrom(res);
  return res.json();
}

export const getAlerts = () => apiFetch('/api/v1/alerts');
export const updateAlertStatus = (alertId, status) =>
  apiFetch(`/api/v1/alerts/${encodeURIComponent(alertId)}`, {
    method: 'PATCH',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({ status }),
  });
export const getSummary = () => apiFetch('/api/v1/dashboard/summary');
export const getMe = () => apiFetch('/api/v1/auth/me');

// Sources + crawl jobs (Module 1 registry). Writes need role sysadmin/supervisor (sources)
// or sysadmin/supervisor/investigator/analyst (crawl jobs); the backend answers 403 otherwise.
export const getSources = () => apiFetch('/api/v1/sources?status_filter=active');
export const getAuthorizations = () => apiFetch('/api/v1/authorizations?status_filter=approved');
export const getCrawlJobs = (state) => apiFetch(`/api/v1/crawl-jobs${state ? `?state=${encodeURIComponent(state)}` : ''}`);
export const getCrawlerRecords = () => apiFetch('/api/v1/crawler/records');
export const reviewCrawlerRecord = (recordId, status, note = '') =>
  apiFetch(`/api/v1/crawler/records/${encodeURIComponent(recordId)}/review`, {
    method: 'PATCH',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({ status, note }),
  });
export const getCrawlerRuntimeStatus = () => apiFetch('/api/v1/crawler/status');
export const setCrawlerControl = (action) => apiFetch('/api/v1/crawler/control', {
  method: 'POST',
  headers: { 'Content-Type': 'application/json' },
  body: JSON.stringify({ action }),
});
export const createSource = (source) =>
  apiFetch('/api/v1/sources', {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify(source),
  });
export const createCrawlJob = ({ intent_id, source_id, kind = 'manual' }) =>
  apiFetch('/api/v1/crawl-jobs', {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({ intent_id, source_id, kind }),
  });
export const retryCrawlJob = (jobId) =>
  apiFetch(`/api/v1/crawl-jobs/${encodeURIComponent(jobId)}/retry`, { method: 'POST' });

// ---- mapping backend alerts -> Threat Intelligence cards --------------------

const cap = (s) => (s ? String(s).charAt(0).toUpperCase() + String(s).slice(1).toLowerCase() : s);

function timeAgo(iso) {
  const mins = Math.max(0, Math.round((Date.now() - new Date(iso).getTime()) / 60000));
  if (Number.isNaN(mins)) return '—';
  if (mins < 1) return 'just now';
  if (mins < 60) return `${mins} min ago`;
  if (mins < 1440) return `${Math.round(mins / 60)} hrs ago`;
  return `${Math.round(mins / 1440)} days ago`;
}

// AlertOut guarantees id / severity / title / created_at; the other fields are
// read defensively in case your schema has them under a different name.
export function alertToThreat(a) {
  // created_at is a naive UTC timestamp from the backend -> mark it as UTC
  const created = a.created_at && !/[zZ]|[+-]\d\d:?\d\d$/.test(a.created_at) ? `${a.created_at}Z` : a.created_at;
  return {
    id: a.id,
    name: a.title ?? 'Untitled alert',
    severity: cap(a.severity) || 'Low',
    ioc: a.ioc ?? a.indicator ?? a.ioc_value ?? '—',
    type: a.type ?? a.alert_type ?? a.category ?? 'Alert',
    source: a.source ?? 'Alerting',
    detected: timeAgo(created),
    detectedAt: created,
    status: cap(a.status) || 'Active',
    description: a.description ?? a.message ?? a.details ?? a.title ?? '',
  };
}
