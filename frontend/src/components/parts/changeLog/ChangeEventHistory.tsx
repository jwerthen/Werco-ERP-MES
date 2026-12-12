import React from 'react';
import type { PartChangeEvent } from '../../../types/partChange';
import { formatCentralDateTime } from '../../../utils/centralTime';
import {
  PART_CHANGE_EVENT_LABELS,
  PART_CHANGE_STATUS_LABELS,
  eventActorLabel,
  formatChangeDate,
  oldRevisionVerifyLabel,
} from '../../../utils/partChangeLabels';

interface ChangeEventHistoryProps {
  /** Oldest first, as the server returns them. The list is append-only; nothing here edits it. */
  events: PartChangeEvent[];
}

/** The immutable event trail of one change-log entry. Times are Central. */
export function ChangeEventHistory({ events }: ChangeEventHistoryProps) {
  if (events.length === 0) {
    return <p className="mt-2 text-sm text-slate-500">No events recorded.</p>;
  }
  return (
    <ol className="mt-3 space-y-3" aria-label="Change history">
      {events.map(event => {
        // PR 13: a verification on an old-revision job leaves the status where it was; say what it
        // was rather than "Needs re-confirmation → Needs re-confirmation".
        const oldJobLabel = oldRevisionVerifyLabel(event);
        const statusLabel = oldJobLabel
          ? oldJobLabel
          : event.from_status && event.to_status
            ? `${PART_CHANGE_STATUS_LABELS[event.from_status] ?? event.from_status} → ${
                PART_CHANGE_STATUS_LABELS[event.to_status] ?? event.to_status
              }`
            : event.to_status
              ? (PART_CHANGE_STATUS_LABELS[event.to_status] ?? event.to_status)
              : null;
        return (
          <li key={event.id} className="border-l-2 border-fd-line pl-3">
            <div className="flex flex-wrap items-center justify-between gap-1">
              <p className="text-sm font-medium text-slate-200">
                {PART_CHANGE_EVENT_LABELS[event.kind] ?? event.kind}
                {statusLabel && <span className="ml-2 text-xs font-normal text-slate-400">{statusLabel}</span>}
              </p>
              <span className="text-xs tabular-nums text-slate-500">
                {formatCentralDateTime(event.created_at, { timeZoneName: 'short' })}
              </span>
            </div>
            <p className="mt-0.5 text-xs text-slate-400">
              {eventActorLabel(event)}
              {event.occurred_on && <> · dated {formatChangeDate(event.occurred_on)}</>}
              {(event.work_order_number || event.unit_number) && (
                <>
                  {' '}
                  · {event.work_order_number ?? ''}
                  {event.unit_number ? ` unit ${event.unit_number}` : ''}
                </>
              )}
            </p>
            {event.body && (
              <p className="mt-1 whitespace-pre-wrap text-sm text-slate-300 [overflow-wrap:anywhere]">{event.body}</p>
            )}
          </li>
        );
      })}
    </ol>
  );
}

export default ChangeEventHistory;
