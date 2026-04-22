let authTokenGetter: (() => Promise<string | null>) | null = null;

const API_BASE = (() => {
  const raw = (import.meta.env.VITE_API_URL ?? '').trim();
  if (!raw) return '';
  const trimmed = raw.replace(/\/+$/, '');
  return trimmed.endsWith('/api') ? trimmed.slice(0, -4) : trimmed;
})();

function resolveApiUrl(url: string): string {
  if (!API_BASE) return url;
  if (/^https?:\/\//i.test(url)) return url;
  if (url.startsWith('/')) return `${API_BASE}${url}`;
  return `${API_BASE}/${url}`;
}

export function resolveAbsoluteUrl(url: string): string {
  const resolved = resolveApiUrl(url);
  if (/^https?:\/\//i.test(resolved)) return resolved;
  if (typeof window === 'undefined') return resolved;
  if (resolved.startsWith('/')) return `${window.location.origin}${resolved}`;
  return `${window.location.origin}/${resolved}`;
}

export function setAuthTokenGetter(getter: (() => Promise<string | null>) | null) {
  authTokenGetter = getter;
}

export async function getAuthToken(): Promise<string | null> {
  if (!authTokenGetter) return null;
  try {
    return await authTokenGetter();
  } catch {
    return null;
  }
}

export async function fetchJSON<T>(url: string, opts?: RequestInit): Promise<T> {
  const headers = new Headers(opts?.headers);
  if (!headers.has('Content-Type') && opts?.body != null) {
    headers.set('Content-Type', 'application/json');
  }

  const token = await getAuthToken();
  if (token && !headers.has('Authorization')) {
    headers.set('Authorization', `Bearer ${token}`);
  }

  const res = await fetch(resolveApiUrl(url), { ...opts, headers });
  if (!res.ok) {
    const err = await res.json().catch(() => ({ detail: res.statusText }));
    const detail = err.detail;
    const baseMessage = typeof detail === 'string'
      ? detail
      : detail?.message || err.message || err?.detail || res.statusText;
    const code = typeof err?.code === 'string' ? err.code : null;
    const statusPrefix = `[${res.status}]`;
    const codePrefix = code ? ` ${code}:` : '';
    throw new Error(`${statusPrefix}${codePrefix} ${baseMessage}`.trim());
  }
  return res.json();
}
