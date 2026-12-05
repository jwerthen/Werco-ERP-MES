/**
 * ClockPromptBanner — "you may have forgotten to clock out" strips on every floor screen
 * (OperatorKiosk and CrewStationKiosk as `kiosk`, Time Clock and Check In as `desktop`).
 * The DispatchNoticeBanner pattern: one strip per server-computed prompt, stacked BELOW the
 * offline / idle / unsaved-pieces strips and ABOVE the dispatch notice.
 *
 * Every word comes from `describeClockPrompt`, which follows the spec's copy table:
 *
 *   past_shift_end (not stale)   [Clock out]* [Still working]
 *   past_shift_end (stale)       [Report pieces]** [I already stopped] [Still working]
 *   longer_than_usual            [Clock out]* [Still working]
 *   superseded_same_machine      [I already stopped] [Still working on both]
 *   open_on_closed_work          [I already stopped]
 *   not_clocked_in (desk only)   no buttons
 *
 * Once the operator has answered "I already stopped" (the prompt carries
 * `operator_stopped_confirmed_at`, newer than any still-working answer — the server keeps
 * sending the prompt on purpose), the strip stops asking: [I already stopped] and
 * [Clock out] go away and the note acknowledges the answer instead ("You told us you
 * stopped. A supervisor or Labor AI will set the time."). [Still working] stays where it was
 * offered, so a mistaken answer can be corrected.
 *
 *   *  [Clock out] opens the SCREEN'S OWN clock-out flow (it stamps now) and appears only
 *      when the entry is not stale and the screen can clock that entry out; otherwise the
 *      strip says "Clock out at {work center} or ask a supervisor".
 *   ** [Report pieces] opens the screen's own production-report flow; hidden where none exists.
 *
 * What it must never do: clock anyone out by itself. A stale entry (open well past its shift,
 * or superseded) never offers [Clock out] — a clock-out now would stamp the wrong time — so
 * the operator's only answers are evidence ("I already stopped") that lets Labor AI close it
 * at its own estimate; the operator never picks the time.
 *
 * Warnings are `role="alert"`, information `role="status"`. Buttons are real `<button>`s.
 */
import React from 'react';
import { ClockIcon, ExclamationTriangleIcon } from '@heroicons/react/24/outline';
import { Button, LoadingButton } from '../ui';
import { formatCentralTime } from '../../utils/centralTime';
import { formatOperationLabel, hasOperationNumber } from '../../utils/operationLabel';
import type { ClockPrompt, ClockPromptAnswerValue } from '../../types/laborAi';

export type ClockPromptBannerVariant = 'kiosk' | 'desktop';

export type ClockPromptAction = 'clock_out' | 'report_pieces' | 'stopped' | 'still_working';

export interface ClockPromptButton {
  action: ClockPromptAction;
  label: string;
}

export interface ClockPromptDescription {
  text: string;
  /** The operator already answered "I already stopped"; the note acknowledges it. */
  stoppedAcknowledged: boolean;
  /** "Labor AI will close it at 6:30 PM" / "Clock out at Laser 2 or ask a supervisor". */
  note: string | null;
  buttons: ClockPromptButton[];
}

export interface ClockPromptCapabilities {
  /** The screen can clock this entry out through its own flow (and the entry is its own job). */
  canClockOut?: (prompt: ClockPrompt) => boolean;
  /** The screen has a production-report flow for this entry. */
  canReportPieces?: (prompt: ClockPrompt) => boolean;
}

/** Shown in place of the usual note once the operator has said they already stopped. */
export const STOPPED_ACKNOWLEDGEMENT = 'You told us you stopped. A supervisor or Labor AI will set the time.';

const instant = (value: string | null | undefined): number => {
  if (!value) return Number.NaN;
  return Date.parse(value);
};

/**
 * The server's own rule (`clock_prompt_service._stopped_answer`): a stopped answer is in
 * force when it exists and is newer than any still-working answer.
 */
export function operatorStoppedConfirmed(
  prompt: Pick<ClockPrompt, 'operator_stopped_confirmed_at' | 'still_working_confirmed_at'>
): boolean {
  const stopped = instant(prompt.operator_stopped_confirmed_at);
  if (!Number.isFinite(stopped)) return false;
  const stillWorking = instant(prompt.still_working_confirmed_at);
  return !Number.isFinite(stillWorking) || stopped > stillWorking;
}

const time = (value: string | null | undefined): string => {
  if (!value) return '';
  const text = formatCentralTime(value).trim();
  return text === '-' ? '' : text;
};

/** 45 → "45 min", 200 → "3h 20m", 120 → "2h". */
export function formatPromptMinutes(minutes: number | null | undefined): string {
  if (minutes == null || !Number.isFinite(minutes)) return '';
  const total = Math.max(0, Math.round(minutes));
  if (total < 60) return `${total} min`;
  const h = Math.floor(total / 60);
  const m = total % 60;
  return m ? `${h}h ${m}m` : `${h}h`;
}

/** "Op 20 Bend" — number and/or name, else "this job". */
export function promptOperationLabel(prompt: Pick<ClockPrompt, 'operation_number' | 'operation_name'>): string {
  const name = (prompt.operation_name || '').trim();
  if (hasOperationNumber(prompt.operation_number)) {
    return `${formatOperationLabel(prompt.operation_number)}${name ? ` ${name}` : ''}`;
  }
  return name || 'this job';
}

/** "WO-1234 · Unit 7 · Op 20 Bend". */
export function promptJobLabel(
  prompt: Pick<ClockPrompt, 'work_order_number' | 'unit_number' | 'operation_number' | 'operation_name'>
): string {
  const parts: string[] = [];
  if (prompt.work_order_number) parts.push(prompt.work_order_number);
  const unit = (prompt.unit_number || '').trim();
  if (unit) parts.push(`Unit ${unit}`);
  parts.push(promptOperationLabel(prompt));
  return parts.join(' · ');
}

/** The strip's text, note and buttons for one prompt. Pure. */
export function describeClockPrompt(
  prompt: ClockPrompt,
  capabilities: ClockPromptCapabilities = {}
): ClockPromptDescription {
  const base = describeUnanswered(prompt, capabilities);
  if (prompt.kind === 'not_clocked_in' || !operatorStoppedConfirmed(prompt)) {
    return { ...base, stoppedAcknowledged: false };
  }
  // They already told us they stopped: don't ask again, and never offer a clock-out now
  // (it would stamp the wrong time). [Still working] stays so a mistaken answer can be undone.
  return {
    text: base.text,
    note: STOPPED_ACKNOWLEDGEMENT,
    buttons: base.buttons.filter(button => button.action !== 'stopped' && button.action !== 'clock_out'),
    stoppedAcknowledged: true,
  };
}

function describeUnanswered(
  prompt: ClockPrompt,
  capabilities: ClockPromptCapabilities
): Omit<ClockPromptDescription, 'stoppedAcknowledged'> {
  const job = promptJobLabel(prompt);
  const op = promptOperationLabel(prompt);
  const since = time(prompt.clock_in);
  const shiftEnd = time(prompt.shift_end);
  const answerable = prompt.can_answer && prompt.time_entry_id != null;
  const clockOutOffered = !prompt.stale && prompt.time_entry_id != null;
  const canClockOut = clockOutOffered && (capabilities.canClockOut?.(prompt) ?? false);
  const elsewhereNote = clockOutOffered && !canClockOut ? clockOutElsewhereNote(prompt) : null;

  const clockOutButtons = (): ClockPromptButton[] => {
    const buttons: ClockPromptButton[] = [];
    if (canClockOut) buttons.push({ action: 'clock_out', label: 'Clock out' });
    if (answerable) buttons.push({ action: 'still_working', label: 'Still working' });
    return buttons;
  };

  switch (prompt.kind) {
    case 'past_shift_end': {
      const head = `Still clocked in to ${job}${since ? ` since ${since}` : ''}`;
      if (!prompt.stale) {
        return {
          text: `${head}${shiftEnd ? ` — your shift ends ${shiftEnd}` : ''}.`,
          note: elsewhereNote,
          buttons: clockOutButtons(),
        };
      }
      const buttons: ClockPromptButton[] = [];
      if (prompt.time_entry_id != null && capabilities.canReportPieces?.(prompt)) {
        buttons.push({ action: 'report_pieces', label: 'Report pieces' });
      }
      if (prompt.time_entry_id != null) buttons.push({ action: 'stopped', label: 'I already stopped' });
      if (answerable) buttons.push({ action: 'still_working', label: 'Still working' });
      const closeAt = time(prompt.auto_close_at);
      return {
        text: `${head}${shiftEnd ? ` — your shift ended ${shiftEnd}` : ''}.`,
        note: prompt.auto_close_at ? `Labor AI will close it${closeAt ? ` at ${closeAt}` : ''}.` : null,
        buttons,
      };
    }
    case 'longer_than_usual': {
      const elapsed = formatPromptMinutes(prompt.elapsed_minutes);
      const expected = formatPromptMinutes(prompt.expected_minutes);
      const text = `${op} has been open${elapsed ? ` ${elapsed}` : ''}${
        expected ? ` — it usually takes about ${expected}` : ''
      }.`;
      return { text, note: elsewhereNote, buttons: clockOutButtons() };
    }
    case 'superseded_same_machine': {
      const other = (prompt.superseded_by?.operation_name || '').trim() || 'another job';
      const at = time(prompt.superseded_by?.clock_in);
      const buttons: ClockPromptButton[] = [];
      if (prompt.time_entry_id != null) buttons.push({ action: 'stopped', label: 'I already stopped' });
      if (answerable) buttons.push({ action: 'still_working', label: 'Still working on both' });
      return {
        text: `You clocked in to ${other}${at ? ` at ${at}` : ''} but are still clocked in to ${op} on the same machine.`,
        note: null,
        buttons,
      };
    }
    case 'open_on_closed_work':
      return {
        text: `${op} is finished, but you are still clocked in to it.`,
        note: null,
        buttons: prompt.time_entry_id != null ? [{ action: 'stopped', label: 'I already stopped' }] : [],
      };
    case 'not_clocked_in':
    default:
      return {
        text: "You're not clocked in to anything. Pick a job to start your clock.",
        note: null,
        buttons: [],
      };
  }
}

function clockOutElsewhereNote(prompt: ClockPrompt): string {
  const where = (prompt.work_center_name || '').trim();
  return where ? `Clock out at ${where} or ask a supervisor.` : 'Clock out at its station or ask a supervisor.';
}

const promptKey = (prompt: ClockPrompt) => `${prompt.kind}:${prompt.time_entry_id ?? 'none'}`;

export interface ClockPromptBannerProps extends ClockPromptCapabilities {
  prompts: ReadonlyArray<ClockPrompt>;
  variant?: ClockPromptBannerVariant;
  /** [I already stopped] / [Still working]. */
  onAnswer: (timeEntryId: number, answer: ClockPromptAnswerValue) => void;
  onClockOut?: (prompt: ClockPrompt) => void;
  onReportPieces?: (prompt: ClockPrompt) => void;
  /** The entry whose answer is in flight (the hook's per-entry pending state). */
  isPending?: (timeEntryId: number) => boolean;
}

export default function ClockPromptBanner({
  prompts,
  variant = 'desktop',
  onAnswer,
  onClockOut,
  onReportPieces,
  canClockOut,
  canReportPieces,
  isPending,
}: ClockPromptBannerProps) {
  if (prompts.length === 0) return null;
  const kiosk = variant === 'kiosk';
  const capabilities: ClockPromptCapabilities = {
    canClockOut: onClockOut ? canClockOut : undefined,
    canReportPieces: onReportPieces ? canReportPieces : undefined,
  };

  return (
    <div data-testid="clock-prompt-banner" className={kiosk ? undefined : 'space-y-2'}>
      {prompts.map(prompt => {
        const { text, note, buttons, stoppedAcknowledged } = describeClockPrompt(prompt, capabilities);
        const warning = prompt.severity === 'warning';
        const Icon = warning ? ExclamationTriangleIcon : ClockIcon;
        const tone = warning
          ? 'border-fd-amber bg-fd-amber/15 text-fd-amber'
          : kiosk
            ? 'border-fd-line-bright bg-fd-panel text-fd-body'
            : 'border-fd-line bg-fd-panel text-fd-body';
        const frame = kiosk ? `border-b px-5 py-4 min-[1100px]:px-6 ${tone}` : `rounded-sm border px-3 py-2.5 ${tone}`;
        const entryId = prompt.time_entry_id;
        const pending = entryId != null && (isPending?.(entryId) ?? false);
        const buttonClass = kiosk ? 'min-h-16 min-w-36 shrink-0 px-6 text-lg' : 'min-h-11 shrink-0 px-4';

        return (
          <div
            key={promptKey(prompt)}
            data-testid="clock-prompt"
            data-kind={prompt.kind}
            data-stale={prompt.stale ? 'true' : 'false'}
            data-stopped={stoppedAcknowledged ? 'true' : 'false'}
            className={`flex flex-wrap items-center gap-x-4 gap-y-2 ${frame}`}
          >
            <Icon aria-hidden="true" className={`shrink-0 ${kiosk ? 'h-7 w-7' : 'h-5 w-5'}`} />
            <div role={warning ? 'alert' : 'status'} className="min-w-0 flex-1">
              <p className={kiosk ? 'text-xl font-semibold leading-snug' : 'text-sm font-medium'}>{text}</p>
              {note && (
                <p
                  data-testid="clock-prompt-note"
                  className={`mt-0.5 ${kiosk ? 'text-base' : 'text-xs'} ${warning ? 'text-fd-amber/90' : 'text-fd-mute'}`}
                >
                  {note}
                </p>
              )}
            </div>
            {buttons.length > 0 && (
              <div className="flex flex-wrap gap-2">
                {buttons.map(button => {
                  const describedLabel = `${button.label} — ${promptJobLabel(prompt)}`;
                  if (button.action === 'clock_out') {
                    return (
                      <Button
                        key={button.action}
                        variant="primary"
                        size={kiosk ? 'md' : 'sm'}
                        aria-label={describedLabel}
                        disabled={pending}
                        onClick={() => onClockOut?.(prompt)}
                        className={buttonClass}
                      >
                        {button.label}
                      </Button>
                    );
                  }
                  if (button.action === 'report_pieces') {
                    return (
                      <Button
                        key={button.action}
                        variant="secondary"
                        size={kiosk ? 'md' : 'sm'}
                        aria-label={describedLabel}
                        disabled={pending}
                        onClick={() => onReportPieces?.(prompt)}
                        className={buttonClass}
                      >
                        {button.label}
                      </Button>
                    );
                  }
                  const answer: ClockPromptAnswerValue = button.action === 'stopped' ? 'stopped' : 'still_working';
                  return (
                    <LoadingButton
                      key={button.action}
                      variant="secondary"
                      size={kiosk ? 'md' : 'sm'}
                      aria-label={describedLabel}
                      loading={pending}
                      onClick={() => {
                        if (entryId != null) onAnswer(entryId, answer);
                      }}
                      className={buttonClass}
                    >
                      {button.label}
                    </LoadingButton>
                  );
                })}
              </div>
            )}
          </div>
        );
      })}
    </div>
  );
}
