import { useEffect } from 'react';
import { create } from 'zustand';
import { persist } from 'zustand/middleware';

/* ── Dark theme ── */
const DARK = {
  BG: '#000', SURFACE: '#0a0c10', PANEL: '#12151c',
  BORDER: '#2a2e38', BORDER2: '#363b48', MUTED: '#0e1016',
  WHITE: '#e8ecf4', GRAY: '#9aa3b8', DIM: '#5c6478',
  ACCENT: '#00e5ff', ACCENT_DIM: '#0a2e38', ACCENT_BG: 'rgba(0,229,255,0.12)',
  GREEN: '#00d492', GREEN_DIM: '#0a3324', GREEN_BG: 'rgba(0,212,146,0.12)',
  RED: '#ff5068', RED_DIM: '#3a1018', RED_BG: 'rgba(255,80,104,0.12)',
  HIGHLIGHT: '#4dd8f0', CYAN: '#00e5ff', PURPLE: '#9d99ff', BLUE: '#00c8e0',
  ORANGE: '#f5a623', YELLOW: '#f0c000', AMBER: '#e08a00',
  MONO: "'JetBrains Mono', 'SFMono-Regular', 'Menlo', monospace",
  SANS: "'Outfit', system-ui, sans-serif",
};

/* ── Light theme ── */
const LIGHT = {
  BG: '#fff', SURFACE: '#fff', PANEL: '#fff',
  BORDER: '#d0cdc5', BORDER2: '#c0bdb5', MUTED: '#fafafa',
  WHITE: '#111', GRAY: '#555', DIM: '#888',
  ACCENT: '#00a0b8', ACCENT_DIM: '#e0f5fa', ACCENT_BG: 'rgba(0,160,184,0.08)',
  GREEN: '#00956a', GREEN_DIM: '#d5f2e8', GREEN_BG: 'rgba(0,149,106,0.08)',
  RED: '#c8304a', RED_DIM: '#fce0e5', RED_BG: 'rgba(200,48,74,0.08)',
  HIGHLIGHT: '#008da8', CYAN: '#00a0b8', PURPLE: '#6e6ac8', BLUE: '#008da8',
  ORANGE: '#c08000', YELLOW: '#a88800', AMBER: '#986800',
  MONO: "'JetBrains Mono', 'SFMono-Regular', 'Menlo', monospace",
  SANS: "'Outfit', system-ui, sans-serif",
};

export type ThemeTokens = typeof DARK;
export type ThemeMode = 'light' | 'dark';

/* ── Zustand store with persist ── */
interface ThemeStore {
  mode: ThemeMode;
  toggle: () => void;
}

export const useThemeStore = create<ThemeStore>()(
  persist(
    (set) => ({
      mode: 'light',
      toggle: () => set((s) => ({ mode: s.mode === 'light' ? 'dark' : 'light' })),
    }),
    { name: 'app-theme' },
  ),
);

/* ── Hook used by all components ── */
// Pre-built return objects so useTheme returns a stable reference per mode.
const THEME_LIGHT = { t: LIGHT, mode: 'light' as ThemeMode, toggle: null! as () => void };
const THEME_DARK = { t: DARK, mode: 'dark' as ThemeMode, toggle: null! as () => void };

export function useTheme() {
  const mode = useThemeStore(s => s.mode);
  const toggle = useThemeStore(s => s.toggle);
  const result = mode === 'light' ? THEME_LIGHT : THEME_DARK;
  result.toggle = toggle;
  return result;
}

/* ── Side-effect component: syncs CSS variables with theme ── */
export function ThemeSync() {
  const { t, mode } = useTheme();

  useEffect(() => {
    const r = document.documentElement.style;
    r.setProperty('--color-scheme', mode);
    r.setProperty('--bg-primary', t.BG);
    r.setProperty('--text-primary', t.WHITE);
    r.setProperty('--bg-secondary', t.SURFACE);
    r.setProperty('--bg-elevated', t.PANEL);
    r.setProperty('--border', t.BORDER);
    r.setProperty('--accent', t.ACCENT);
    r.setProperty('--bid', t.GREEN);
    r.setProperty('--ask', t.RED);
    document.body.style.background = t.BG;
    document.body.style.color = t.WHITE;
  }, [mode, t]);

  return null;
}
