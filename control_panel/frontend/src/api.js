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

// Validation errors come as a list with one entry per field
function errorText(detail, status) {
  if (Array.isArray(detail)) {
    return detail
      .map((d) => `${(d.loc || []).at(-1) ?? 'input'}: ${d.msg.replace(/^Value error, /, '')}`)
      .join('\n');
  }
  return detail || `HTTP ${status}`;
}

export async function apiFetch(path, { json, ...options } = {}) {
  const headers = { ...(options.headers || {}) };
  const pw = getPanelPassword();
  if (pw) headers.Authorization = `Bearer ${pw}`;
  if (json !== undefined) {
    headers['Content-Type'] = 'application/json';
    options.body = JSON.stringify(json);
  }

  const res = await fetch(`${API_BASE}${path}`, { ...options, headers });
  const body = await res.json().catch(() => ({}));
  if (!res.ok) {
    const err = new Error(errorText(body.detail, res.status));
    err.status = res.status;
    throw err;
  }
  return body;
}
