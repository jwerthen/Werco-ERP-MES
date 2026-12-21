import React from 'react';
import type { FloorRefusalCopy } from '../../utils/floorRefusal';

/**
 * Visible inline refusal: the server's reason, then the next step.
 * Never a tooltip-only explanation — kiosk and phone operators cannot hover.
 */
export default function FloorRefusalReason({
  copy,
  testId,
  tone = 'desk',
}: {
  copy: FloorRefusalCopy | null;
  testId?: string;
  tone?: 'desk' | 'kiosk';
}) {
  if (!copy) return null;
  const kiosk = tone === 'kiosk';
  return (
    <div
      data-testid={testId}
      role="status"
      className={
        kiosk
          ? 'mt-2 rounded-[3px] border border-fd-amber/50 bg-fd-amber/10 px-2.5 py-2'
          : 'mb-3 rounded-lg border border-amber-500/30 bg-amber-500/10 p-3'
      }
    >
      <p className={kiosk ? 'text-[13px] text-fd-amber' : 'text-sm text-amber-300'}>{copy.reason}</p>
      <p className={kiosk ? 'mt-1 text-[12px] text-fd-body' : 'mt-1 text-xs text-amber-200/90'}>{copy.nextStep}</p>
    </div>
  );
}
