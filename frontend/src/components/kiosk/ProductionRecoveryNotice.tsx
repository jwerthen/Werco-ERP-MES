import React from 'react';
import type { PendingProductionReport } from './useProductionReportRequest';

export default function ProductionRecoveryNotice({
  report,
  busy,
  onRetry,
  retryDisabled = false,
  terminalStatus,
  onClear,
}: {
  report: PendingProductionReport | null;
  busy: boolean;
  onRetry: () => void;
  retryDisabled?: boolean;
  terminalStatus?: string | null;
  onClear?: () => void;
}) {
  if (!report) return null;
  return (
    <div role="alert" className="rounded border border-fd-amber bg-fd-amber/10 p-4 text-fd-body">
      <p className="font-semibold">Production report needs confirmation</p>
      <p className="mt-1 text-sm">
        {report.body.quantity_complete_delta || 0} good · {report.body.quantity_scrapped_delta || 0} scrap · operation{' '}
        {report.operationId}. Check this original report before entering another. The same request cannot add quantities
        twice.
      </p>
      {terminalStatus && (
        <p className="mt-2 text-sm">
          Operation {report.operationId} is {terminalStatus}. This original report was not saved. Clearing it does not
          add quantities.
        </p>
      )}
      <div className="mt-3 flex flex-wrap gap-2">
        <button type="button" className="btn-secondary" disabled={busy || retryDisabled} onClick={onRetry}>
          Check original report
        </button>
        {terminalStatus && onClear && (
          <button type="button" className="btn-secondary" disabled={busy} onClick={onClear}>
            Clear unconfirmed report
          </button>
        )}
      </div>
    </div>
  );
}
