import React from 'react';
import { ExclamationTriangleIcon } from '@heroicons/react/24/outline';
import type { FloorChangeFlag } from '../../types/partChange';
import { isOldRevisionFlag, oldRevisionFlagNote, oldRevisionJobTag } from '../../utils/partChangeLabels';

/**
 * "Changed — verify" (Unit Change Log PR 5b, D19): an engineering change was recorded on this part,
 * component or nest and nobody has yet confirmed it on a real unit.
 *
 * The flags are SERVER-COMPOSED (`part_change_floor_view`) and carry the label and title only — the
 * description never reaches a floor screen (owner decision Q4). The chip only DISPLAYS: it gates
 * nothing, and the job stays startable. Verifying clears it for every later unit (Q8).
 *
 * Shared by the kiosk queue card, the held card, the crew job card and the running-job panel so
 * the floor reads one badge one way.
 *
 * PR 13: a flag with `status: 'needs_reconfirmation'` is a change a revision bump carried, shown
 * only on a job of the OLD revision. It reads "changed — verify (rev A job)": verify this job was
 * built per the change while engineering re-confirms it for the new revision. A flag with no
 * `status` (an older API) reads exactly as before.
 */

/** Present, non-empty flags — `null`/absent/`[]` all read as "nothing flagged". */
export function changeFlags(flags: FloorChangeFlag[] | null | undefined): FloorChangeFlag[] {
  return Array.isArray(flags) ? flags.filter(flag => flag && flag.entry_id != null) : [];
}

/**
 * "CL-0001 · Hole moved" — the one line a floor screen shows for a flag; an old-revision flag adds
 * "(rev A job)".
 */
export function changeFlagLine(flag: FloorChangeFlag): string {
  const title = (flag.title || '').trim();
  const line = title ? `${flag.label} · ${title}` : flag.label;
  return isOldRevisionFlag(flag) ? `${line} (${oldRevisionJobTag(flag.revision)})` : line;
}

/**
 * The chip's suffix: " (rev A job)" when EVERY flag is an old-revision flag of one revision, else
 * "" (a mixed set keeps today's chip; each line in the title / list still says which is which).
 */
export function changeChipSuffix(flags: FloorChangeFlag[]): string {
  if (flags.length === 0 || !flags.every(isOldRevisionFlag)) return '';
  const revisions = new Set(flags.map(flag => (flag.revision ?? '').trim()));
  return revisions.size === 1 ? ` (${oldRevisionJobTag(flags[0].revision)})` : ' (old-revision job)';
}

/** A job card's aria-label tail: "" when nothing is flagged, ", changed, verify (rev A job)" style otherwise. */
export function changedAriaSuffix(changes: FloorChangeFlag[] | null | undefined): string {
  const flags = changeFlags(changes);
  return flags.length > 0 ? `, changed, verify${changeChipSuffix(flags)}` : '';
}

export function KioskChangedChip({
  changes,
  size = 'kiosk',
}: {
  changes: FloorChangeFlag[] | null | undefined;
  size?: 'kiosk' | 'crew' | 'sm';
}) {
  const flags = changeFlags(changes);
  if (flags.length === 0) return null;
  const lines = flags.map(changeFlagLine);
  const sizing =
    size === 'crew'
      ? 'px-2 py-1 text-xs tracking-widest'
      : size === 'sm'
        ? 'px-1.5 py-0.5 text-[10px] tracking-[0.06em]'
        : 'px-1.5 py-0.5 text-[10px] tracking-[0.08em]';
  return (
    <span
      data-testid="kiosk-changed-chip"
      title={lines.join('\n')}
      aria-label={`Changed, verify on this unit: ${lines.join('; ')}`}
      className={`inline-flex items-center gap-1 rounded-[3px] border border-fd-cyan/60 bg-fd-cyan/10 font-mono font-bold uppercase text-fd-cyan ${sizing}`}
    >
      <ExclamationTriangleIcon aria-hidden="true" className={size === 'crew' ? 'h-4 w-4' : 'h-3 w-3'} />
      Changed{flags.length > 1 ? ` ×${flags.length}` : ''} — verify{changeChipSuffix(flags)}
    </span>
  );
}

interface KioskChangeListProps {
  changes: FloorChangeFlag[] | null | undefined;
  /**
   * Offer "Verify on this unit" per change. Pass it ONLY on the single-operator `/kiosk` for a
   * Supervisor / Quality / Admin / Manager (owner decision Q2) — never on the crew station.
   */
  onVerify?: (flag: FloorChangeFlag) => void;
  /** Crew station: say where verification happens instead. */
  hint?: string;
  className?: string;
}

/**
 * The flagged changes spelled out (label + title, find # and component when known) for a job
 * screen. Renders nothing when there are none.
 */
export function KioskChangeList({
  changes,
  onVerify,
  hint = 'A Supervisor or Quality checks the first unit built after the change and marks it verified.',
  className = '',
}: KioskChangeListProps) {
  const flags = changeFlags(changes);
  if (flags.length === 0) return null;
  return (
    <section
      data-testid="kiosk-change-list"
      aria-label="Changed, verify on this unit"
      className={`rounded-[4px] border border-fd-cyan/50 bg-fd-cyan/5 px-3.5 py-3 ${className}`}
    >
      <p className="flex items-center gap-1.5 font-mono text-[11px] font-bold uppercase tracking-[0.1em] text-fd-cyan">
        <ExclamationTriangleIcon aria-hidden="true" className="h-4 w-4" />
        Changed — verify on this unit
      </p>
      <ul className="mt-2 flex flex-col gap-2">
        {flags.map(flag => {
          const detail = [
            flag.find_number ? `Item ${flag.find_number}` : null,
            flag.component_part_number ? `Component ${flag.component_part_number}` : null,
          ]
            .filter(Boolean)
            .join(' · ');
          return (
            <li key={flag.entry_id} className="flex flex-wrap items-center gap-x-3 gap-y-1.5">
              <div className="min-w-0 flex-1">
                <div className="text-sm text-fd-ink">
                  <span className="font-mono font-semibold tabular-nums">{flag.label}</span>
                  {flag.title ? <span className="text-fd-body"> · {flag.title}</span> : null}
                  {isOldRevisionFlag(flag) ? (
                    <span className="font-mono text-xs text-fd-amber"> ({oldRevisionJobTag(flag.revision)})</span>
                  ) : null}
                </div>
                {detail ? <div className="font-mono text-xs text-fd-mute">{detail}</div> : null}
                {isOldRevisionFlag(flag) ? (
                  <div data-testid="kiosk-change-old-revision" className="text-xs text-fd-amber">
                    {oldRevisionFlagNote(flag.revision)}
                  </div>
                ) : null}
              </div>
              {onVerify && (
                <button
                  type="button"
                  onClick={() => onVerify(flag)}
                  aria-label={`Verify ${flag.label} on this unit`}
                  className="inline-flex h-11 shrink-0 items-center rounded-[3px] border border-fd-cyan/50 bg-fd-cyan/10 px-3 font-mono text-xs font-semibold uppercase tracking-[0.08em] text-fd-cyan transition-transform duration-150 ease-out active:scale-[0.98]"
                >
                  Verify on this unit
                </button>
              )}
            </li>
          );
        })}
      </ul>
      {!onVerify && hint ? <p className="mt-2 text-xs text-fd-mute">{hint}</p> : null}
    </section>
  );
}

export default KioskChangedChip;
