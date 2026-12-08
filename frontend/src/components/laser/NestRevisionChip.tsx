import React from 'react';
import { isRevisedNest, nestRevisionLabel } from '../../utils/nestRevision';

export interface NestRevisionChipProps {
  /** The nest's revision label. Absent / "A" renders NOTHING (the nest was never replaced). */
  revision: string | null | undefined;
  /**
   * Opens the nest's change history. When given the chip is a button; otherwise it is
   * plain text (the floor screens, which carry no history viewer).
   */
  onClick?: () => void;
  /** A name for the nest in the button's accessible name, e.g. "CNC# 4471". */
  nestLabel?: string;
  /** `kiosk` is the larger floor-screen size. */
  size?: 'sm' | 'kiosk';
  className?: string;
}

const BASE =
  'inline-flex shrink-0 items-center rounded-sm border border-fd-amber/50 bg-fd-amber/10 font-mono font-semibold uppercase tracking-wide text-fd-amber';

const SIZE: Record<NonNullable<NestRevisionChipProps['size']>, string> = {
  sm: 'h-5 px-1.5 text-[11px]',
  kiosk: 'h-7 px-2 text-sm',
};

/**
 * "Rev B" — shown next to a nest's CNC / program number once the nest has been
 * replaced (migration 138). Renders nothing for an unrevised nest, so every screen it
 * is dropped into looks exactly as before for the nests nobody has changed.
 */
export function NestRevisionChip({ revision, onClick, nestLabel, size = 'sm', className = '' }: NestRevisionChipProps) {
  if (!isRevisedNest(revision)) return null;
  const label = nestRevisionLabel(revision);
  const classes = `${BASE} ${SIZE[size]} ${className}`.trim();
  if (onClick) {
    return (
      <button
        type="button"
        onClick={onClick}
        aria-haspopup="dialog"
        aria-label={`Rev ${label}${nestLabel ? ` of ${nestLabel}` : ''}: view change history`}
        title="View this nest's change history"
        className={`${classes} cursor-pointer hover:bg-fd-amber/20 focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-fd-blue`}
      >
        Rev {label}
      </button>
    );
  }
  return (
    <span data-testid="nest-revision-chip" className={classes} title={`Nest revision ${label}`}>
      Rev {label}
    </span>
  );
}

export default NestRevisionChip;
