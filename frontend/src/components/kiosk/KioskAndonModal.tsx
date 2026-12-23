import React from 'react';
import KioskModal, { KioskModalClose } from './KioskModal';
import { formatOperationLabel } from './kioskConstants';

export type AndonButton = 'material' | 'tooling_machine' | 'quality_drawing' | 'supervisor';

export const ANDON_BUTTONS: { value: AndonButton; title: string; subtitle: string }[] = [
  { value: 'material', title: 'Material', subtitle: 'Short / wrong lot' },
  { value: 'tooling_machine', title: 'Tooling / Machine', subtitle: 'Down / alarm' },
  { value: 'quality_drawing', title: 'Quality / Drawing', subtitle: 'Hold / print' },
  { value: 'supervisor', title: 'Supervisor', subtitle: 'Need a lead now' },
];

interface KioskAndonModalProps {
  workOrderNumber: string;
  operationNumber: string | number | null;
  busy: boolean;
  online: boolean;
  offlineHintId?: string;
  onCancel: () => void;
  onCall: (button: AndonButton) => void;
}

/** High-contrast one-tap Andon: four category buttons, no note, no confirm step. */
export default function KioskAndonModal({
  workOrderNumber,
  operationNumber,
  busy,
  online,
  offlineHintId,
  onCancel,
  onCall,
}: KioskAndonModalProps) {
  return (
    <KioskModal
      onClose={onCancel}
      widthClassName="max-w-[660px]"
      topEdgeClassName="border-t-2 border-t-red-500"
      ariaLabelledBy="kiosk-andon-title"
    >
      <div className="flex items-center gap-3 border-b border-fd-line px-5 py-4">
        <h2 id="kiosk-andon-title" className="font-mono text-[13px] font-bold uppercase tracking-[0.1em] text-red-400">
          Andon — call for help
        </h2>
        <span className="font-mono text-[11px] uppercase text-fd-mute">
          {workOrderNumber} · {formatOperationLabel(operationNumber)}
        </span>
        <div className="flex-1" />
        <KioskModalClose onClose={onCancel} disabled={busy} />
      </div>
      <div className="flex flex-col gap-3.5 p-5">
        <p className="font-mono text-[10px] uppercase tracking-[0.16em] text-fd-mute">
          Tap a category — one tap raises the call
        </p>
        <div className="grid grid-cols-2 gap-2.5" role="group" aria-label="Andon category">
          {ANDON_BUTTONS.map((button) => (
            <button
              key={button.value}
              type="button"
              disabled={busy || !online}
              aria-describedby={!online ? offlineHintId : undefined}
              onClick={() => onCall(button.value)}
              className="flex h-[88px] flex-col items-center justify-center gap-1 rounded-[4px] border border-red-500/70 bg-red-600/20 px-2 transition-transform duration-150 ease-out active:scale-[0.98] disabled:opacity-40"
            >
              <span className="font-mono text-sm font-bold uppercase tracking-[0.08em] text-red-200">
                {button.title}
              </span>
              <span className="font-mono text-[10px] uppercase tracking-[0.04em] text-red-300/80">
                {button.subtitle}
              </span>
            </button>
          ))}
        </div>
      </div>
    </KioskModal>
  );
}
