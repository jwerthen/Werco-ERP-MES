import React from 'react';
import { ActiveJob } from '../../types';
import { UnitBadge } from '../ui';
import { formatOperationLabel } from '../../utils/operationLabel';
import LaserNestOperatorPanel from '../laser/LaserNestOperatorPanel';
import { formatShortQuantity, goodCeiling, operationReceived, operationUnaccounted } from '../../utils/shortCount';

interface Props {
  jobs: ActiveJob[];
  selected: ActiveJob | null;
  onSelect: (job: ActiveJob) => void;
  onQueue: () => void;
  onReport: () => void;
  onAddOne: () => void;
  /** When set, replaces the immediate +1 Complete button with the grace-period lane. */
  oneTapLane?: React.ReactNode;
  onDrawing: () => void;
  onNest: () => void;
  onInstructions: () => void;
  onHold: () => void;
  onAndon: () => void;
  onSteps?: () => void;
  stepsTotal?: number;
  stepsRecorded?: number;
  onCheckOut: () => void;
  onComplete: () => void;
  disabled: boolean;
  operationAvailable: boolean;
  elapsed: string;
  /** The operation's status from the list row, when loaded — a COMPLETE one offers no Complete. */
  operationStatus?: string | null;
}

/** The operator's own work is separate from the manager's ordered queue. */
export default function MobileCurrentWork({ jobs, selected, onSelect, onQueue, onReport, onAddOne, oneTapLane, onDrawing,
  onNest, onInstructions, onHold, onAndon, onSteps, stepsTotal, stepsRecorded, onCheckOut, onComplete, disabled, operationAvailable, elapsed, operationStatus }: Props) {
  if (!selected) {
    return (
      <section className="card space-y-4 text-center" aria-label="My current work" data-tour="sf-operations">
        <h2 className="text-lg font-bold text-white">No active jobs</h2>
        <p className="text-sm text-slate-300">Choose a ready operation to start working.</p>
        <button type="button" onClick={onQueue} className="btn-primary min-h-12 w-full">Find ready work</button>
      </section>
    );
  }

  // Owner ruling 1: work from what REACHED the operation (target less any upstream
  // short) and count recorded scrap as accounted for. `operation_quantity_scrapped` is
  // the OPERATION total — `quantity_scrapped` on this payload is only this session's.
  const complete = Number(selected.quantity_complete || 0);
  const target = Number(selected.quantity_ordered || 0);
  const counts = {
    target,
    upstreamShort: selected.upstream_quantity_short,
    complete,
    scrapped: selected.operation_quantity_scrapped,
  };
  const received = operationReceived(counts);
  const remaining = operationUnaccounted(counts);
  // `/production` refuses good past the server's ceiling, so +1 stops there. The room for
  // GOOD is that ceiling — NOT "remaining": scrap never counts for an implicit completion, so
  // an operator re-running replacements for scrapped pieces keeps +1 until the ceiling.
  const ceiling = goodCeiling(target, selected.quantity_good_ceiling);
  const atCeiling = complete + 1 > ceiling;
  const goodRoom = ceiling - complete > 1e-9;
  const operationComplete = String(operationStatus ?? '').toLowerCase() === 'complete';
  return (
    <section aria-label="My current work" className="space-y-3" data-tour="sf-operations">
      {jobs.length > 1 && (
        <div>
          <label htmlFor="mobile-active-job" className="mb-1 block text-sm font-semibold text-slate-300">Switch active job ({jobs.length})</label>
          <select id="mobile-active-job" className="input min-h-12 w-full" value={selected.time_entry_id}
            onChange={event => { const job = jobs.find(item => item.time_entry_id === Number(event.target.value)); if (job) onSelect(job); }}>
            {jobs.map(job => <option key={job.time_entry_id} value={job.time_entry_id}>
              {job.work_order_number} · {formatOperationLabel(job.operation_number)} — {job.operation_name}
            </option>)}
          </select>
        </div>
      )}
      <div className="rounded-sm border border-emerald-500/40 bg-emerald-500/10 p-4 space-y-4">
        <div>
          <p className="text-xs font-semibold uppercase tracking-wide text-emerald-300">Checked in · {elapsed}</p>
          <h2 className="mt-2 break-words text-xl font-bold text-white">{selected.work_order_number || 'Current job'}</h2>
          <UnitBadge unitNumber={selected.unit_number} className="mt-1" />
          <p className="mt-1 text-lg font-semibold text-white">{formatOperationLabel(selected.operation_number)} — {selected.operation_name || 'Operation'}</p>
          <p className="mt-1 text-sm text-slate-300">{selected.work_center_name}</p>
          <p className="mt-2 break-words text-sm text-slate-300">{selected.part_number} {selected.part_name && `· ${selected.part_name}`}</p>
        </div>
        <div className="flex items-end justify-between gap-3">
          <div><p className="text-sm text-slate-300">Completed</p><p className="text-3xl font-bold text-white">{complete}<span className="text-lg text-slate-400"> / {formatShortQuantity(received)}</span></p></div>
          <p className="pb-1 text-sm text-emerald-200">{formatShortQuantity(remaining)} remaining</p>
        </div>
        {!operationComplete && (remaining > 0 || goodRoom) && (
          oneTapLane ?? (
            <button type="button" onClick={onAddOne} disabled={disabled || !operationAvailable || atCeiling}
              className="btn-success min-h-14 w-full text-lg disabled:opacity-50">+1 Complete</button>
          )
        )}
        {!operationComplete && remaining <= 0 && (
          <button type="button" onClick={onComplete} disabled={disabled || !operationAvailable || target <= 0}
            className={`${goodRoom ? 'btn-secondary' : 'btn-success'} min-h-14 w-full disabled:opacity-50`}>Complete operation</button>
        )}
        {!operationAvailable && <p role="status" className="text-sm text-amber-300">Refresh to load this operation before recording work.</p>}
      </div>
      {selected.laser_nest && <LaserNestOperatorPanel nest={selected.laser_nest} allowPreview={false} />}
      <div className="grid grid-cols-2 gap-2">
        <button type="button" onClick={onInstructions} disabled={!operationAvailable} className="btn-secondary min-h-12 disabled:opacity-50">Instructions</button>
        {Number(stepsTotal || 0) > 0 && onSteps && (
          <button type="button" data-tour="sf-steps" onClick={onSteps} disabled={!operationAvailable} className="btn-secondary min-h-12 disabled:opacity-50">
            Process steps · {Number(stepsRecorded || 0)}/{Number(stepsTotal || 0)}
          </button>
        )}
        {selected.laser_nest ? <button type="button" onClick={onNest} disabled={!operationAvailable} className="btn-secondary min-h-12 disabled:opacity-50">Nest PDF</button>
          : <button type="button" onClick={onQueue} className="btn-secondary min-h-12">Find next job</button>}
      </div>
      <div className="fixed inset-x-0 bottom-0 z-40 border-t border-fd-line bg-fd-panel p-3 pb-[max(0.75rem,env(safe-area-inset-bottom))] shadow-md" aria-label="Current job actions">
        <p className="mb-2 truncate text-xs text-slate-300">{selected.work_order_number} · {formatOperationLabel(selected.operation_number)} — {selected.operation_name}</p>
        <div className="grid grid-cols-5 gap-2">
          <button type="button" onClick={onReport} disabled={!operationAvailable} className="btn-primary min-h-12 px-1 text-xs disabled:opacity-50">Report quantity</button>
          <button type="button" onClick={onDrawing} disabled={!operationAvailable} className="btn-secondary min-h-12 px-1 text-xs disabled:opacity-50">Drawing</button>
          <button type="button" data-tour="sf-hold" onClick={onHold} disabled={disabled || !operationAvailable} className="btn-secondary min-h-12 px-1 text-xs disabled:opacity-50">Hold</button>
          <button type="button" data-testid="shop-floor-andon" onClick={onAndon} disabled={disabled || !operationAvailable} className="min-h-12 rounded border border-red-500 bg-red-600/25 px-1 text-xs font-bold uppercase text-red-200 disabled:opacity-50">Andon</button>
          <button type="button" onClick={onCheckOut} disabled={disabled} className="btn-secondary min-h-12 px-1 text-xs disabled:opacity-50">Check Out</button>
        </div>
      </div>
    </section>
  );
}
