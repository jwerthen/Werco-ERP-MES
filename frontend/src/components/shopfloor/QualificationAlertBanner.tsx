import React from 'react';

export interface QualificationExceptionRow {
  code?: string | null;
  message?: string | null;
  severity?: string | null;
}

export interface QualificationAlert {
  operation_id: number;
  work_order_number?: string | null;
  operation_number?: string | null;
  operation_name?: string | null;
  qualification_exceptions?: QualificationExceptionRow[] | null;
}

/** Unobtrusive chip on a job that recorded an unqualified clock-in. */
export function QualificationJobChip({
  show,
  tone = 'desk',
}: {
  show?: boolean;
  tone?: 'desk' | 'kiosk';
}) {
  if (!show) return null;
  return (
    <span
      data-testid="qualification-job-chip"
      className={
        tone === 'kiosk'
          ? 'rounded-[3px] border border-fd-amber/50 px-1.5 py-0.5 font-mono text-[10px] font-semibold uppercase tracking-[0.08em] text-fd-amber'
          : 'rounded bg-amber-500/20 px-2 py-0.5 text-xs font-semibold text-amber-300'
      }
    >
      Qual. gap
    </span>
  );
}

/** Supervisor / manager banner listing unqualified clock-ins on this view. */
export default function QualificationAlertBanner({
  alerts,
  testId = 'qualification-alert-banner',
}: {
  alerts?: QualificationAlert[] | null;
  testId?: string;
}) {
  if (!alerts || alerts.length === 0) return null;
  return (
    <div
      data-testid={testId}
      role="status"
      className="mb-4 rounded-lg border border-amber-500/40 bg-amber-500/10 p-3"
    >
      <p className="text-sm font-semibold text-amber-200">Unqualified operator clock-in</p>
      <ul className="mt-2 space-y-1">
        {alerts.map((alert) => (
          <li key={alert.operation_id} className="text-sm text-amber-100">
            {alert.work_order_number || 'Work order'}
            {alert.operation_number ? ` · Op ${alert.operation_number}` : ''}
            {alert.operation_name ? ` ${alert.operation_name}` : ''}
            {': '}
            {(alert.qualification_exceptions || [])
              .map((item) => item.message)
              .filter(Boolean)
              .join(' ')}
          </li>
        ))}
      </ul>
    </div>
  );
}
