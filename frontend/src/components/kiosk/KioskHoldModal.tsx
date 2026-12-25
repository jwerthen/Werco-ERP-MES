import React, { useState } from 'react';
import KioskModal, { KioskModalClose } from './KioskModal';
import { HOLD_NEED_HELP_REASONS, defaultPageLeadAndJon, formatOperationLabel } from './kioskConstants';

const HOLD_TILE_COPY: Record<string, { title: string; subtitle: string }> = {
  material_missing: { title: 'Material Missing', subtitle: 'Short / wrong lot' },
  machine_down: { title: 'Machine Down', subtitle: 'Alarm / downtime' },
  tooling_missing: { title: 'Tooling Missing', subtitle: 'Change / damage' },
  quality_hold: { title: 'Quality Hold', subtitle: 'Awaiting disposition' },
  labor_unavailable: { title: 'Labor Unavailable', subtitle: 'No operator free' },
  engineering_question: { title: 'Engineering Question', subtitle: 'Needs an answer first' },
  previous_operation: { title: 'Previous Operation', subtitle: 'Upstream not complete' },
  other: { title: 'Other', subtitle: 'Add a note' },
  need_supervisor: { title: 'Need Supervisor / Lead', subtitle: 'Need a lead now' },
};

export interface HoldNeedHelpConfirm {
  reason: string;
  note: string;
  pageLeadAndJon: boolean;
}

interface KioskHoldModalProps {
  workOrderNumber: string;
  operationNumber: string | number | null;
  busy: boolean;
  online: boolean;
  offlineHintId?: string;
  onCancel: () => void;
  onConfirm: (payload: HoldNeedHelpConfirm) => void;
}

/**
 * Unified HOLD / NEED HELP overlay for Operator Kiosk and Crew Station.
 * One reason grid, then a high-contrast Page vs Hold-only choice. The host
 * files either an ordinary hold or an Andon call from `pageLeadAndJon`.
 */
export default function KioskHoldModal({
  workOrderNumber,
  operationNumber,
  busy,
  online,
  offlineHintId,
  onCancel,
  onConfirm,
}: KioskHoldModalProps) {
  const [reason, setReason] = useState<string | null>(null);
  const [note, setNote] = useState('');
  const [pageLeadAndJon, setPageLeadAndJon] = useState(false);

  const selectedTitle = reason ? (HOLD_TILE_COPY[reason]?.title ?? reason) : null;
  const confirmDisabled = busy || !reason;

  const selectReason = (value: string) => {
    setReason(value);
    setPageLeadAndJon(defaultPageLeadAndJon(value));
  };

  const footerText = !reason
    ? 'Timer pauses · downtime clock starts · pick a reason'
    : pageLeadAndJon
      ? 'Timer pauses · downtime clock starts · lead and Jon will be paged immediately'
      : 'Timer pauses · downtime clock starts · lead and Jon will not be paged immediately';

  return (
    <KioskModal
      onClose={onCancel}
      widthClassName="max-w-[720px]"
      topEdgeClassName="border-t-2 border-t-fd-amber"
      ariaLabelledBy="kiosk-hold-title"
    >
      <div className="flex items-center gap-3 border-b border-fd-line px-5 py-4">
        <h2 id="kiosk-hold-title" className="font-mono text-[13px] font-bold uppercase tracking-[0.1em] text-fd-amber">
          Hold / Need Help
        </h2>
        <span className="font-mono text-[11px] uppercase text-fd-mute">
          {workOrderNumber} · {formatOperationLabel(operationNumber)} · Timer will pause
        </span>
        <div className="flex-1" />
        <KioskModalClose onClose={onCancel} disabled={busy} />
      </div>

      <div className="flex flex-col gap-3.5 p-5">
        <p className="font-mono text-[10px] uppercase tracking-[0.16em] text-fd-mute">
          Why is this job stopping? — required
        </p>
        <div className="grid grid-cols-2 gap-2.5 sm:grid-cols-3" role="group" aria-label="Hold reason">
          {HOLD_NEED_HELP_REASONS.map(item => {
            const copy = HOLD_TILE_COPY[item.value] ?? { title: item.label, subtitle: '' };
            const selected = reason === item.value;
            return (
              <button
                key={item.value}
                type="button"
                aria-pressed={selected}
                aria-label={item.label}
                disabled={busy}
                onClick={() => selectReason(item.value)}
                className={`flex h-[72px] flex-col items-center justify-center gap-1 rounded-[4px] border px-2 transition-transform duration-150 ease-out active:scale-[0.98] disabled:opacity-40 ${
                  selected
                    ? 'border-fd-amber bg-fd-amber/10 shadow-[0_0_16px_rgba(210,153,34,0.15)]'
                    : 'border-fd-line bg-fd-raised'
                }`}
              >
                <span
                  className={`font-mono text-xs uppercase tracking-[0.06em] ${
                    selected ? 'font-bold text-fd-amber' : 'font-semibold text-fd-body'
                  }`}
                >
                  {copy.title}
                </span>
                {copy.subtitle && (
                  <span
                    className={`font-mono text-[10px] uppercase tracking-[0.04em] ${
                      selected ? 'text-fd-amber/70' : 'text-fd-mute'
                    }`}
                  >
                    {copy.subtitle}
                  </span>
                )}
              </button>
            );
          })}
        </div>

        <div className="grid grid-cols-1 gap-2.5 sm:grid-cols-2" role="group" aria-label="Page or hold only">
          <button
            type="button"
            data-testid="kiosk-hold-page"
            aria-pressed={pageLeadAndJon}
            disabled={busy || !reason}
            onClick={() => setPageLeadAndJon(true)}
            className={`flex min-h-[64px] flex-col items-center justify-center rounded-[4px] border px-3 py-2 transition-transform duration-150 ease-out active:scale-[0.98] disabled:opacity-40 ${
              pageLeadAndJon
                ? 'border-red-400 bg-red-600 text-white shadow-[0_0_18px_rgba(220,38,38,0.45)]'
                : 'border-red-500/70 bg-red-600/20 text-red-100'
            }`}
          >
            <span className="font-mono text-sm font-bold uppercase tracking-[0.08em]">Page lead & Jon now</span>
            <span className="mt-1 font-mono text-[10px] uppercase tracking-[0.04em] opacity-80">
              Immediate ping · SLA escalation
            </span>
          </button>
          <button
            type="button"
            data-testid="kiosk-hold-only"
            aria-pressed={!pageLeadAndJon && Boolean(reason)}
            disabled={busy || !reason}
            onClick={() => setPageLeadAndJon(false)}
            className={`flex min-h-[64px] flex-col items-center justify-center rounded-[4px] border px-3 py-2 transition-transform duration-150 ease-out active:scale-[0.98] disabled:opacity-40 ${
              reason && !pageLeadAndJon
                ? 'border-fd-amber bg-fd-amber font-bold text-[#171003] shadow-[0_0_16px_rgba(210,153,34,0.35)]'
                : 'border-fd-line bg-fd-raised text-fd-body'
            }`}
          >
            <span className="font-mono text-sm font-bold uppercase tracking-[0.08em]">Hold only</span>
            <span className="mt-1 font-mono text-[10px] uppercase tracking-[0.04em] opacity-80">
              Pause timer · no urgent page
            </span>
          </button>
        </div>

        <label htmlFor="kiosk-hold-note" className="sr-only">
          Note — optional
        </label>
        <textarea
          id="kiosk-hold-note"
          data-testid="kiosk-hold-note"
          rows={2}
          maxLength={500}
          disabled={busy}
          value={note}
          onChange={e => setNote(e.target.value)}
          placeholder={'Add note (optional) — e.g. "Z-axis alarm 4012"…'}
          className="h-16 w-full resize-none rounded-[4px] border border-fd-line bg-fd-sunken px-3.5 py-3 font-mono text-[13px] text-fd-ink placeholder:text-fd-mute focus:border-fd-amber focus:outline-none disabled:opacity-40"
        />

        <div
          data-testid="kiosk-hold-footer"
          className={`flex items-center gap-2.5 rounded-[4px] border px-3.5 py-2.5 ${
            pageLeadAndJon && reason ? 'border-red-500/50 bg-red-600/15' : 'border-fd-amber/30 bg-fd-amber/5'
          }`}
        >
          <span
            aria-hidden="true"
            className={`h-2 w-2 animate-pulse rounded-full ${
              pageLeadAndJon && reason
                ? 'bg-red-400 shadow-[0_0_8px_rgba(248,113,113,0.7)]'
                : 'bg-fd-amber shadow-[0_0_8px_rgba(210,153,34,0.6)]'
            }`}
          />
          <span
            className={`font-mono text-[11px] uppercase tracking-[0.06em] ${
              pageLeadAndJon && reason ? 'text-red-200' : 'text-fd-amber'
            }`}
          >
            {footerText}
          </span>
        </div>
      </div>

      <div className="flex gap-2.5 px-5 pb-5">
        <button
          type="button"
          onClick={onCancel}
          disabled={busy}
          className="h-[60px] w-[140px] rounded-[4px] border border-fd-line font-mono text-[13px] font-semibold uppercase tracking-[0.1em] text-fd-body transition-transform duration-150 ease-out active:scale-[0.98] disabled:opacity-40 sm:w-[170px]"
        >
          Cancel
        </button>
        <button
          type="button"
          data-testid="kiosk-hold-confirm"
          disabled={confirmDisabled}
          aria-describedby={!online ? offlineHintId : undefined}
          onClick={() => reason && onConfirm({ reason, note: note.trim(), pageLeadAndJon })}
          className={`h-[60px] flex-1 rounded-[4px] font-mono text-[15px] font-bold uppercase tracking-[0.1em] transition-transform duration-150 ease-out active:scale-[0.98] disabled:cursor-not-allowed disabled:opacity-40 ${
            pageLeadAndJon && reason ? 'bg-red-600 text-white' : 'bg-fd-amber text-[#171003]'
          }`}
        >
          {!online
            ? 'Offline'
            : busy
              ? pageLeadAndJon
                ? 'Paging…'
                : 'Holding…'
              : selectedTitle
                ? pageLeadAndJon
                  ? `Hold & page — ${selectedTitle}`
                  : `Hold only — ${selectedTitle}`
                : 'Hold / Need Help'}
        </button>
      </div>
    </KioskModal>
  );
}
