/**
 * One dashboard tile: an uppercase label, a large tabular value and a one-line detail.
 *
 * `tone` is reserved for the exceptions row — the only colored tiles on the page: red or
 * amber while there is something to act on, green when it is clear. Health tiles stay
 * neutral. The whole tile is ONE link to the screen where you act on it when the viewer
 * may open that screen (`canOpen`, the PrivateRoute predicate); otherwise it renders the
 * same content as plain text, so the page never offers a dead link.
 *
 * A tile whose source failed with nothing to fall back to renders the shared ErrorState
 * (with Retry) in place of its value, and is not a link while it does — a Retry button
 * cannot sit inside a link.
 */
import React from 'react';
import { Link } from 'react-router-dom';
import { ErrorState, Skeleton } from '../ui';
import { useDashboardWidgetEnv } from './DashboardWidgetContext';
import { FORBIDDEN_TEXT, STALE_TEXT, isStale } from './shared';
import type { SourceState } from './widgetTypes';

export type TileTone = 'red' | 'amber' | 'green' | 'neutral';

const TONE_CLASSES: Record<TileTone, { frame: string; value: string }> = {
  red: { frame: 'border-fd-red/60 bg-fd-red/10', value: 'text-red-300' },
  amber: { frame: 'border-fd-amber/60 bg-fd-amber/10', value: 'text-fd-amber' },
  green: { frame: 'border-fd-green/50 bg-fd-green/5', value: 'text-fd-green' },
  neutral: { frame: 'border-fd-line bg-fd-panel', value: 'text-white' },
};

/** Red/amber when the count is above zero, green when it is zero, neutral while unknown. */
export function exceptionTone(count: number | null | undefined, alarm: 'red' | 'amber'): TileTone {
  if (count == null) return 'neutral';
  return count > 0 ? alarm : 'green';
}

export interface DashboardTileProps {
  label: string;
  value: React.ReactNode;
  detail?: React.ReactNode;
  tone?: TileTone;
  /** Where acting on this tile happens. Rendered as plain text when the viewer cannot open it. */
  href: string;
  /** The source behind the value; drives loading / forbidden / error / stale rendering. */
  state?: Pick<SourceState<unknown>, 'data' | 'error' | 'loading' | 'forbidden'>;
  /** The viewer is not offered this source at all (eligibility). Reads like a 403. */
  notAvailable?: boolean;
  /** Retry label context, e.g. "overdue work orders". */
  errorTitle?: string;
}

export function DashboardTile({
  label,
  value,
  detail,
  tone = 'neutral',
  href,
  state,
  notAvailable = false,
  errorTitle,
}: DashboardTileProps) {
  const { canOpen, refresh } = useDashboardWidgetEnv();
  const forbidden = notAvailable || Boolean(state?.forbidden);
  const failed = !forbidden && state != null && state.data == null && Boolean(state.error);
  const loading = !forbidden && !failed && state != null && state.data == null && state.loading;
  const shownTone: TileTone = forbidden || failed || loading ? 'neutral' : tone;
  const classes = TONE_CLASSES[shownTone];
  const frame = `flex h-full min-w-0 flex-col gap-1 rounded-sm border p-3 ${classes.frame}`;

  if (failed) {
    return (
      <div className={frame} data-tile={label}>
        <p className="text-[10px] font-semibold uppercase tracking-wide text-slate-400">{label}</p>
        <ErrorState
          title={errorTitle ? `Couldn't load ${errorTitle}` : "Couldn't load this"}
          className="!px-2 !py-2"
          onRetry={() => refresh(true)}
        />
      </div>
    );
  }

  const shownDetail = forbidden
    ? FORBIDDEN_TEXT
    : state && isStale(state as SourceState<unknown>)
      ? STALE_TEXT
      : detail;
  const body = (
    <>
      <p className="text-[10px] font-semibold uppercase tracking-wide text-slate-400">{label}</p>
      <div className={`text-2xl font-bold leading-tight tabular-nums ${forbidden ? 'text-slate-500' : classes.value}`}>
        {loading ? (
          <>
            <span className="sr-only">Loading</span>
            <Skeleton className="mt-1 h-7 w-12" />
          </>
        ) : forbidden ? (
          '—'
        ) : (
          value
        )}
      </div>
      {shownDetail != null && shownDetail !== '' && (
        <p className="text-xs leading-snug text-slate-400 [overflow-wrap:anywhere]">{shownDetail}</p>
      )}
    </>
  );

  if (!canOpen(href)) {
    return (
      <div className={frame} data-tile={label}>
        {body}
      </div>
    );
  }
  return (
    <Link
      to={href}
      data-tile={label}
      className={`${frame} transition-colors hover:border-fd-line-bright focus:outline-none focus-visible:ring-2 focus-visible:ring-fd-blue`}
    >
      {body}
    </Link>
  );
}
