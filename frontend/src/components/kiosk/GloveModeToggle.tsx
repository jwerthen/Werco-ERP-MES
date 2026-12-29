import React, { useCallback, useState } from 'react';
import { HandRaisedIcon } from '@heroicons/react/24/outline';

export const GLOVE_MODE_STORAGE_KEY = 'werco:kiosk:glove_mode';

function readStoredGloveMode(): boolean {
  try {
    return window.localStorage.getItem(GLOVE_MODE_STORAGE_KEY) === '1';
  } catch {
    return false;
  }
}

export function useKioskGloveMode(): [boolean, () => void] {
  const [enabled, setEnabled] = useState<boolean>(() => readStoredGloveMode());

  const toggle = useCallback(() => {
    setEnabled(prev => {
      const next = !prev;
      try {
        window.localStorage.setItem(GLOVE_MODE_STORAGE_KEY, next ? '1' : '0');
      } catch {
        // Private browsing or quota-full storage: keep in-memory state.
      }
      return next;
    });
  }, []);

  return [enabled, toggle];
}

interface GloveModeToggleProps {
  enabled: boolean;
  onToggle: () => void;
  compact?: boolean;
}

export default function GloveModeToggle({ enabled, onToggle, compact = false }: GloveModeToggleProps) {
  return (
    <button
      type="button"
      data-testid="kiosk-glove-mode-toggle"
      data-glove-exempt="true"
      aria-pressed={enabled}
      onClick={onToggle}
      title={
        enabled
          ? 'Glove Mode active (20 mm / 76px minimum touch targets). Click to return to standard density.'
          : 'Enable Glove Mode for enlarged 20 mm touch targets on shop-floor tablets.'
      }
      className={`inline-flex items-center gap-1.5 rounded-[3px] border font-mono text-xs font-semibold uppercase tracking-[0.06em] transition-colors ${
        compact ? 'min-h-11 px-2.5 py-1.5' : 'min-h-12 px-3 py-2'
      } ${
        enabled
          ? 'border-fd-blue bg-fd-blue/20 text-fd-ink'
          : 'border-fd-line bg-fd-sunken text-fd-body hover:border-fd-line-bright'
      }`}
    >
      <HandRaisedIcon className="h-4 w-4 shrink-0" aria-hidden="true" />
      <span>{enabled ? 'Glove: ON' : 'Glove'}</span>
    </button>
  );
}
