import React, { useLayoutEffect, useRef, useState } from 'react';
import type { KioskJobInstructions } from '../../types';

/**
 * The written guidance for one job, labeled in shop language, on every kiosk
 * surface that shows a single operation (crew-station job detail, the
 * single-operator CLOCK IN? card, and the running-job hero).
 *
 * Why one component: the note an operator needs is typed into any of five
 * different fields — two on the work order, three on the operation — and
 * before this existed NONE of them reached the floor. WO-20260807-006 carried
 * its "Unit #" in the work-order Notes field and the welder at the crew station
 * could not see it. Rendering the same block from one place is what keeps the
 * three surfaces from drifting into showing different subsets.
 *
 * Two properties are correctness, not styling:
 *
 *  1. **TEXT, never HTML.** These are operator/office-authored free text and
 *     this system deliberately has no ingest sanitizer (CLAUDE.md: "Store
 *     request bytes verbatim; escape at the sink"), so reaching for React's
 *     raw-HTML escape hatch here would turn this into a stored-XSS sink. React's
 *     own escaping is the sink. Line breaks survive via `whitespace-pre-wrap`
 *     — a CSS property, not a parse.
 *  2. **Never an empty container.** An absent field renders nothing at all — no
 *     heading, no separator, no blank row — and if all five are absent the
 *     component renders `null`. A job with no written guidance must look exactly
 *     as it did before this shipped.
 *
 * On the full job detail (`lg`), each field is a one- or two-line strip. It
 * grows only when the operator taps More, and only if the text actually
 * overflows those two lines. The running-job hero (`sm`) keeps a short internal
 * scroll so it can share a column with the action bar.
 */

/** Field order: work-order-level first, then operation-level. Labels are shop language. */
const NOTE_FIELDS: ReadonlyArray<{ key: keyof KioskJobInstructions; label: string }> = [
  { key: 'work_order_notes', label: 'Job Notes' },
  { key: 'work_order_special_instructions', label: 'Special Instructions' },
  { key: 'operation_description', label: 'Operation Detail' },
  { key: 'operation_setup_instructions', label: 'Setup' },
  { key: 'operation_run_instructions', label: 'Run' },
];

export interface KioskJobNoteEntry {
  key: keyof KioskJobInstructions;
  label: string;
  value: string;
}

/**
 * The present, non-blank fields in display order — exported so a caller can ask
 * "is there anything to show?" without rendering.
 *
 * The server normalizes whitespace-only to null, but the trim here is
 * deliberate belt-and-braces: a pre-feature backend, a cached ETag response, or
 * a hand-written fixture can still hand us `'   '`, and rendering that would
 * paint exactly the empty labeled row this component promises never to.
 */
export function kioskJobNoteEntries(job: KioskJobInstructions | null | undefined): KioskJobNoteEntry[] {
  if (!job) return [];
  const entries: KioskJobNoteEntry[] = [];
  for (const field of NOTE_FIELDS) {
    const raw = job[field.key];
    if (typeof raw !== 'string') continue;
    // Trim is the BLANK TEST ONLY -- the rendered value stays the original string.
    // The server deliberately returns the stored text unstripped (_guidance_text has
    // a byte-identity test) because leading indentation is layout in a numbered work
    // instruction; trimming here would strip the FIRST line's indent and leave every
    // other line's intact, so "1." lands flush-left and "2." stays indented.
    if (!raw.trim()) continue;
    entries.push({ key: field.key, label: field.label, value: raw });
  }
  return entries;
}

interface KioskJobNotesProps {
  /** Any payload carrying the five instruction keys: a queue row or an ActiveJob. */
  job: KioskJobInstructions | null | undefined;
  /**
   * `lg` (default) — the full-screen job detail / clock-in card, read at arm's
   * length. `sm` — the running-job hero column, which shares its height with the
   * telemetry tiles and the action bar.
   */
  size?: 'lg' | 'sm';
  className?: string;
}

function NoteStrip({ entry }: { entry: KioskJobNoteEntry }) {
  const textRef = useRef<HTMLElement>(null);
  const [open, setOpen] = useState(false);
  const [overflows, setOverflows] = useState(false);

  useLayoutEffect(() => {
    const el = textRef.current;
    if (!el) return;
    const measure = () => {
      if (open) return;
      setOverflows(el.scrollHeight > el.clientHeight + 1);
    };
    measure();
    if (typeof ResizeObserver === 'undefined') return;
    const observer = new ResizeObserver(measure);
    observer.observe(el);
    return () => observer.disconnect();
  }, [entry.value, open]);

  return (
    <div data-testid={`kiosk-job-note-${entry.key}`} className="flex items-start gap-2 border-t border-fd-line px-3 py-1.5 first:border-t-0">
      <div className="min-w-0 flex-1">
        <dt className="font-mono text-[11px] font-bold uppercase tracking-[0.14em] text-fd-mute">{entry.label}</dt>
        {/* whitespace-pre-wrap preserves the author's line breaks; break-words
            keeps an unbroken part/serial string from widening the panel.
            line-clamp-2 is the resting height — More reveals the rest. */}
        <dd
          ref={textRef}
          className={`mt-0.5 break-words text-base leading-snug text-fd-ink whitespace-pre-wrap ${
            open ? '' : 'line-clamp-2'
          }`}
        >
          {entry.value}
        </dd>
      </div>
      {overflows && (
        <button
          type="button"
          className="min-h-11 shrink-0 rounded px-2 font-mono text-sm font-bold uppercase tracking-wide text-fd-blue"
          aria-expanded={open}
          onClick={() => setOpen((value) => !value)}
        >
          {open ? 'Less' : 'More'}
        </button>
      )}
    </div>
  );
}

export default function KioskJobNotes({ job, size = 'lg', className = '' }: KioskJobNotesProps) {
  const entries = kioskJobNoteEntries(job);
  // No guidance on this job ⇒ no block. Never an empty panel.
  if (entries.length === 0) return null;

  const lg = size === 'lg';

  return (
    <section
      aria-label="Job instructions"
      data-testid="kiosk-job-notes"
      className={`rounded-[4px] border border-fd-line bg-fd-sunken ${className}`.trim()}
    >
      <p
        className={`border-b border-fd-line px-3 py-1.5 font-mono font-bold uppercase tracking-[0.16em] text-fd-mute ${
          lg ? 'text-[11px]' : 'text-[10px]'
        }`}
      >
        Job instructions
      </p>
      {/* `lg` is one strip per field (two lines, then More). `sm` stays a short
          internal scroll so the running-job hero does not grow the column.
          `overscroll-contain` keeps a scroll that runs out of note from dragging
          the screen underneath it. */}
      <dl
        data-testid="kiosk-job-notes-body"
        className={lg ? '' : 'max-h-[8.5rem] space-y-2.5 overflow-y-auto overscroll-contain px-4 py-3'}
      >
        {entries.map((entry) =>
          lg ? (
            <NoteStrip key={entry.key} entry={entry} />
          ) : (
            <div key={entry.key} data-testid={`kiosk-job-note-${entry.key}`}>
              <dt className="font-mono text-[10px] font-bold uppercase tracking-[0.14em] text-fd-mute">{entry.label}</dt>
              <dd className="mt-1 whitespace-pre-wrap break-words text-sm leading-snug text-fd-ink min-[1100px]:text-base">
                {entry.value}
              </dd>
            </div>
          )
        )}
      </dl>
    </section>
  );
}
