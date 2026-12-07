/**
 * KioskChoiceDialog — a two-answer question on a kiosk surface (the logout confirm and the
 * single-job clock-in pre-check), sized for a gloved tap.
 *
 * Built on KioskModal rather than the app's shared <ConfirmDialog> for the reason OperatorKiosk
 * already gives: ConfirmDialog portals to document.body OUTSIDE `.fd-scope-kiosk`, so its fd-*
 * tokens would resolve to the office palette over a shop tablet. Escape / backdrop is `onClose`,
 * which callers treat as "do neither" — never as one of the two answers.
 */
import React from 'react';
import KioskModal from './KioskModal';

export interface KioskChoice {
  label: string;
  onSelect: () => void;
  testId?: string;
}

export interface KioskChoiceDialogProps {
  id: string;
  title: string;
  message: string;
  /** The left answer (calmer styling). */
  first: KioskChoice;
  /** The right answer (amber accent). */
  second: KioskChoice;
  onClose: () => void;
  disabled?: boolean;
}

export default function KioskChoiceDialog({
  id,
  title,
  message,
  first,
  second,
  onClose,
  disabled = false,
}: KioskChoiceDialogProps) {
  const titleId = `${id}-title`;
  return (
    <KioskModal onClose={onClose} widthClassName="max-w-[620px]" ariaLabelledBy={titleId}>
      <div className="p-6" data-testid={id}>
        <h2 id={titleId} className="font-mono text-xl font-bold uppercase tracking-[0.1em] text-fd-amber">
          {title}
        </h2>
        <p className="mt-3 whitespace-pre-line text-lg text-fd-body">{message}</p>
        <div className="mt-6 grid grid-cols-2 gap-3">
          <button
            type="button"
            data-testid={first.testId}
            disabled={disabled}
            onClick={first.onSelect}
            className="min-h-16 rounded-[4px] border border-fd-line bg-fd-sunken px-3 font-mono text-lg font-bold uppercase tracking-[0.08em] text-fd-body transition-transform duration-150 ease-out active:scale-[0.98] disabled:cursor-not-allowed disabled:opacity-40"
          >
            {first.label}
          </button>
          <button
            type="button"
            data-testid={second.testId}
            disabled={disabled}
            onClick={second.onSelect}
            className="min-h-16 rounded-[4px] border border-fd-amber bg-fd-amber/15 px-3 font-mono text-lg font-bold uppercase tracking-[0.08em] text-fd-amber transition-transform duration-150 ease-out active:scale-[0.98] disabled:cursor-not-allowed disabled:opacity-40"
          >
            {second.label}
          </button>
        </div>
      </div>
    </KioskModal>
  );
}
