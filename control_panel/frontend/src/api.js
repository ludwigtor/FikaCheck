// Shared API helper: adds the panel password (when set) to every request
// and turns HTTP errors into thrown exceptions with a .status field.

const API_BASE = '/api';
const PASSWORD_KEY = 'panelPassword';

export function getPanelPassword() {
  return localStorage.getItem(PASSWORD_KEY) || '';
}

export function setPanelPassword(pw) {
  if (pw) {
    localStorage.setItem(PASSWORD_KEY, pw);
  } else {
    localStorage.removeItem(PASSWORD_KEY);
  }
}

export async function apiFetch(path, options = {}) {
  const headers = { ...(options.headers || {}) };
  const pw = getPanelPassword();
  if (pw) headers['Authorization'] = `Bearer ${pw}`;

  const res = await fetch(`${API_BASE}${path}`, { ...options, headers });
  if (!res.ok) {
    const body = await res.json().catch(() => ({}));
    const err = new Error(body.detail || `HTTP ${res.status}`);
    err.status = res.status;
    throw err;
  }
  return res;
}
