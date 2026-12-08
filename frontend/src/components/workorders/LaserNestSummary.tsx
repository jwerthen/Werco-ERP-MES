import React from 'react';
import { DocumentTextIcon, PaperClipIcon } from '@heroicons/react/24/outline';
import type { LaserNestInfo } from '../../types';

/**
 * "A36 · 0.25 · 120 x 60" -- the nest's sheet descriptors, missing ones skipped.
 * Values are shown verbatim: the server canonicalizes them on write
 * (`laser_nest_text.py`), and re-spelling them here would make the operation row
 * disagree with the Laser Nest Package card and the kiosk.
 */
export function laserNestSpecLine(nest: Pick<LaserNestInfo, 'material' | 'thickness' | 'sheet_size'>): string {
  return laserNestSpecParts(nest).join(' · ');
}

/** The present descriptors, in display order -- the values `laserNestSpecLine` joins. */
export function laserNestSpecParts(nest: Pick<LaserNestInfo, 'material' | 'thickness' | 'sheet_size'>): string[] {
  return [nest.material, nest.thickness, nest.sheet_size].filter((value): value is string => Boolean(value));
}

const CHIP_CLASS =
  'inline-flex h-6 min-w-0 max-w-full items-center gap-1 rounded-sm border border-fd-line bg-slate-900/50 px-1.5 text-[11px] font-medium text-fd-red';

export interface LaserNestSummaryProps {
  nest: Pick<
    LaserNestInfo,
    'id' | 'cnc_number' | 'nest_name' | 'has_document' | 'material' | 'thickness' | 'sheet_size'
  >;
  /** True when the Laser Nest Package card is on the page: the chip links to it. */
  linkToPanel: boolean;
  className?: string;
}

/**
 * A laser nest operation's compact identity: the sheet spec line and a small
 * CNC# chip (falling back to the nest name), with a paperclip when a reference PDF
 * is attached.
 *
 * The ONE rendering used by both work order operation layouts -- the desktop
 * Operations table's Operation cell and the below-`lg` OperationCard -- so the two
 * cannot drift. It deliberately carries no CNC file name and no run count: the
 * row's Qty / progress already shows "x/y runs", and the full nest detail (file
 * included) lives once, in the Laser Nest Package card the chip links to. The
 * server-built operation description repeats all of that, so callers render this
 * in its place for a nest operation.
 */
export function LaserNestSummary({ nest, linkToPanel, className = '' }: LaserNestSummaryProps) {
  const specParts = laserNestSpecParts(nest);
  const chipBody = (
    <>
      <DocumentTextIcon className="h-3.5 w-3.5 shrink-0" aria-hidden="true" />
      {nest.cnc_number ? (
        <span className="truncate font-mono">CNC# {nest.cnc_number}</span>
      ) : (
        <span className="truncate">{nest.nest_name}</span>
      )}
      {nest.has_document && <PaperClipIcon className="h-3 w-3 shrink-0 text-fd-blue" title="Reference PDF attached" />}
    </>
  );
  return (
    <div className={`flex min-w-0 flex-wrap items-center gap-x-2 gap-y-1 ${className}`.trim()}>
      {specParts.length > 0 && (
        // Each descriptor is its own no-wrap run, so a narrow column breaks the line
        // only between descriptors -- never inside a dimension like "120 x 60".
        // The text content is exactly laserNestSpecLine(nest).
        <span data-testid="laser-nest-spec" className="min-w-0 text-xs text-slate-300">
          {specParts.map((part, index) => (
            <React.Fragment key={index}>
              {index > 0 && ' · '}
              <span className="whitespace-nowrap">{part}</span>
            </React.Fragment>
          ))}
        </span>
      )}
      {linkToPanel ? (
        // The nest's full detail lives once, in the Laser Nest Package card, by
        // stable nest id.
        <a
          href={`#nest-${nest.id}`}
          className={`${CHIP_CLASS} hover:border-fd-line-bright`}
          title="View nest detail in Laser Nest Package"
        >
          {chipBody}
        </a>
      ) : (
        <span className={CHIP_CLASS}>{chipBody}</span>
      )}
    </div>
  );
}

export default LaserNestSummary;
