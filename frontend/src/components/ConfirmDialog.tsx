import React, { useState, useCallback } from 'react';
import { X } from 'lucide-react';
import { useTheme } from '../ThemeContext';

export interface ConfirmDialogRow {
  label: string;
  value: string;
  color?: string;
}

interface ConfirmDialogProps {
  open: boolean;
  title: string;
  rows: ConfirmDialogRow[];
  confirmLabel?: string;
  onConfirm: () => void;
  onCancel: () => void;
  /** localStorage key used to persist the "Don't show again" preference. */
  storageKey: string;
}

/** Check whether the user previously chose "Don't show again" for this key. */
export function shouldSkipConfirm(storageKey: string): boolean {
  try {
    return localStorage.getItem(storageKey) === '1';
  } catch {
    return false;
  }
}

export default function ConfirmDialog({
  open,
  title,
  rows,
  confirmLabel = 'Confirm',
  onConfirm,
  onCancel,
  storageKey,
}: ConfirmDialogProps) {
  const { t: { BG, SURFACE, BORDER, WHITE, GRAY, DIM, ACCENT, MONO } } = useTheme();
  const [dontShow, setDontShow] = useState(false);

  const handleConfirm = useCallback(() => {
    if (dontShow) {
      try { localStorage.setItem(storageKey, '1'); } catch { /* noop */ }
    }
    onConfirm();
  }, [dontShow, onConfirm, storageKey]);

  if (!open) return null;

  return (
    <div
      onClick={onCancel}
      style={{
        position: 'fixed', inset: 0, zIndex: 9999,
        background: 'rgba(0,0,0,0.6)', backdropFilter: 'blur(4px)',
        display: 'flex', alignItems: 'center', justifyContent: 'center',
      }}
    >
      <div
        onClick={e => e.stopPropagation()}
        style={{
          background: SURFACE, border: `1px solid ${BORDER}`,
          borderRadius: 10, padding: '24px 28px', minWidth: 340, maxWidth: 420,
          position: 'relative', fontFamily: MONO,
        }}
      >
        {/* Close X */}
        <button
          onClick={onCancel}
          style={{
            position: 'absolute', top: 12, right: 12,
            background: 'transparent', border: 'none', cursor: 'pointer',
            color: GRAY, padding: 4, display: 'flex',
          }}
        >
          <X size={16} />
        </button>

        {/* Title */}
        <div style={{ fontSize: 17, fontWeight: 700, color: WHITE, marginBottom: 20 }}>
          {title}
        </div>

        {/* Detail rows */}
        <div style={{ display: 'flex', flexDirection: 'column', gap: 14, marginBottom: 24 }}>
          {rows.map((row, i) => (
            <div key={i} style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'center' }}>
              <span style={{ fontSize: 14, color: GRAY }}>{row.label}</span>
              <span style={{ fontSize: 14, fontWeight: 600, color: row.color ?? WHITE }}>{row.value}</span>
            </div>
          ))}
        </div>

        {/* Don't show again */}
        <label
          style={{
            display: 'flex', alignItems: 'center', gap: 8, cursor: 'pointer',
            fontSize: 13, color: DIM, marginBottom: 24, userSelect: 'none',
          }}
        >
          <input
            type="checkbox"
            checked={dontShow}
            onChange={e => setDontShow(e.target.checked)}
            style={{
              width: 16, height: 16, accentColor: ACCENT,
              cursor: 'pointer', margin: 0,
            }}
          />
          Don&apos;t show this again
        </label>

        {/* Buttons */}
        <div style={{ display: 'flex', gap: 12, justifyContent: 'flex-end' }}>
          <button
            onClick={onCancel}
            style={{
              fontFamily: MONO, fontSize: 13, fontWeight: 600,
              padding: '8px 22px', borderRadius: 6, cursor: 'pointer',
              background: BG, border: `1px solid ${BORDER}`, color: WHITE,
            }}
          >
            Cancel
          </button>
          <button
            onClick={handleConfirm}
            style={{
              fontFamily: MONO, fontSize: 13, fontWeight: 600,
              padding: '8px 22px', borderRadius: 6, cursor: 'pointer',
              background: ACCENT, border: 'none', color: '#000',
            }}
          >
            {confirmLabel}
          </button>
        </div>
      </div>
    </div>
  );
}
