import React, { useCallback, useEffect, useState, FormEvent, ReactNode } from 'react';
import { useTheme } from '../ThemeContext';

const TOKEN_KEY = 'invite_token';

function apiBase(): string {
  const raw = (import.meta.env.VITE_API_URL ?? '').trim().replace(/\/+$/, '');
  return raw.endsWith('/api') ? raw.slice(0, -4) : raw;
}

async function postInvite(code: string): Promise<Response> {
  return fetch(`${apiBase()}/api/auth/invite`, {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({ code }),
  });
}

async function verifyInvite(token: string): Promise<Response> {
  return fetch(`${apiBase()}/api/auth/invite/verify`, {
    headers: { Authorization: `Bearer ${token}` },
  });
}

function readToken(): string | null {
  try { return localStorage.getItem(TOKEN_KEY); } catch { return null; }
}

function writeToken(token: string) {
  try { localStorage.setItem(TOKEN_KEY, token); } catch { /* noop */ }
}

function clearToken() {
  try { localStorage.removeItem(TOKEN_KEY); } catch { /* noop */ }
}

type State = 'checking' | 'locked' | 'unlocked';

export default function InviteGate({ children }: { children: ReactNode }) {
  const { t } = useTheme();
  const [state, setState] = useState<State>('checking');
  const [code, setCode] = useState('');
  const [error, setError] = useState('');
  const [submitting, setSubmitting] = useState(false);

  useEffect(() => {
    let cancelled = false;
    (async () => {
      const token = readToken();
      if (!token) { if (!cancelled) setState('locked'); return; }
      try {
        const res = await verifyInvite(token);
        if (cancelled) return;
        if (res.ok) {
          setState('unlocked');
        } else {
          clearToken();
          setState('locked');
        }
      } catch {
        if (!cancelled) setState('locked');
      }
    })();
    return () => { cancelled = true; };
  }, []);

  const onSubmit = useCallback(async (e: FormEvent) => {
    e.preventDefault();
    const trimmed = code.trim();
    if (!trimmed || submitting) return;
    setSubmitting(true);
    setError('');
    try {
      const res = await postInvite(trimmed);
      if (res.status === 200) {
        const json = await res.json();
        writeToken(json.token);
        setState('unlocked');
      } else if (res.status === 401) {
        setError('Invalid invite code.');
      } else if (res.status === 429) {
        setError('Too many attempts. Try again in a minute.');
      } else {
        setError('Something went wrong. Retry.');
      }
    } catch {
      setError('Something went wrong. Retry.');
    } finally {
      setSubmitting(false);
    }
  }, [code, submitting]);

  if (state === 'unlocked') return <>{children}</>;

  const disabled = submitting || !code.trim();

  return (
    <div
      style={{
        minHeight: '100vh',
        background: t.BG,
        color: t.WHITE,
        display: 'flex',
        alignItems: 'center',
        justifyContent: 'center',
        padding: 20,
        fontFamily: t.SANS,
      }}
    >
      <div
        style={{
          width: '100%',
          maxWidth: 380,
          padding: 28,
          background: t.SURFACE,
          border: `1px solid ${t.BORDER}`,
          borderRadius: 10,
        }}
      >
        <h1 style={{ fontSize: 18, fontWeight: 600, margin: 0, marginBottom: 6, letterSpacing: '-0.01em' }}>
          Invite code required
        </h1>
        <p style={{ fontSize: 13, color: t.GRAY, margin: 0, marginBottom: 18 }}>
          Enter your invite code to access the trading UI.
        </p>
        {state === 'checking' ? (
          <div style={{ color: t.DIM, fontFamily: t.MONO, fontSize: 13 }}>Checking…</div>
        ) : (
          <form onSubmit={onSubmit}>
            <input
              autoFocus
              type="text"
              value={code}
              onChange={(e) => setCode(e.target.value)}
              placeholder="code"
              spellCheck={false}
              autoComplete="off"
              style={{
                width: '100%',
                padding: '10px 12px',
                background: t.MUTED,
                color: t.WHITE,
                border: `1px solid ${t.BORDER}`,
                borderRadius: 6,
                fontFamily: t.MONO,
                fontSize: 14,
                outline: 'none',
                marginBottom: 10,
                boxSizing: 'border-box',
              }}
            />
            {error && (
              <div
                style={{
                  fontSize: 12,
                  color: t.RED,
                  fontFamily: t.MONO,
                  marginBottom: 10,
                }}
              >
                {error}
              </div>
            )}
            <button
              type="submit"
              disabled={disabled}
              style={{
                width: '100%',
                padding: '10px 12px',
                background: t.ACCENT_BG,
                color: t.ACCENT,
                border: `1px solid ${t.ACCENT}`,
                borderRadius: 6,
                fontFamily: t.SANS,
                fontSize: 14,
                fontWeight: 600,
                cursor: disabled ? 'not-allowed' : 'pointer',
                opacity: disabled ? 0.6 : 1,
              }}
            >
              {submitting ? 'Checking…' : 'Enter'}
            </button>
          </form>
        )}
      </div>
    </div>
  );
}
