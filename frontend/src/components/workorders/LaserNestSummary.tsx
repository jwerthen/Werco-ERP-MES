import React from 'react';
import { DocumentTextIcon } from '@heroicons/react/24/outline';
import type { LaserNestInfo } from '../../types';
import NestRevisionChip from '../laser/NestRevisionChip';
import NestUnitChip from '../laser/NestUnitChip';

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

// The PDF button keeps the chip's 24px look, but an invisible pseudo-element
// stretches its hit target to 40px tall (and a little wider) so it stays easy to
// tap on a phone card. It is part of the shared markup, so the table and the card
// stay identical.
const PDF_BUTTON_CLASS = `${CHIP_CLASS} relative cursor-pointer hover:border-fd-line-bright focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-fd-blue after:absolute after:-inset-x-1 after:-inset-y-2 after:content-['']`;

export interface LaserNestSummaryProps {
  nest: Pick<
    LaserNestInfo,
    | 'id'
    | 'cnc_number'
    | 'nest_name'
    | 'has_document'
    | 'material'
    | 'thickness'
    | 'sheet_size'
    | 'revision'
    | 'nest_units'
  >;
  /** True when the Laser Nest Package card is on the page: a chip without a PDF links to it. */
  linkToPanel: boolean;
  /**
   * Opens the page's nest PDF viewer for this nest. The chip becomes the button that
   * calls it whenever the nest has a reference PDF attached.
   */
  onViewPdf: (nestId: number) => void;
  /**
   * Opens the nest's change history. A replaced nest (revision past "A") shows a
   * "Rev B" chip beside its CNC# chip; with this handler the chip is the button that
   * opens the history. An unrevised nest renders no revision chip at all.
   */
  onViewHistory?: (nestId: number) => void;
  className?: string;
}

/**
 * A laser nest operation's compact identity: the sheet spec line and a small
 * CNC# chip (falling back to the nest name).
 *
 * When the nest has a reference PDF the chip IS the way to view it: a button that
 * opens the page's in-app nest PDF viewer (the same one the Laser Nest Package's
 * View PDF opens). Without a PDF it stays a quiet cross-link to the nest's entry
 * in the Laser Nest Package card (where Attach PDF lives), or plain text when that
 * card is not on the page; it then carries no file icon, so only the PDF chip
 * reads as a document.
 *
 * The ONE rendering used by both work order operation layouts -- the desktop
 * Operations table's Operation cell and the below-`lg` OperationCard -- so the two
 * cannot drift. It deliberately carries no CNC file name (shown nowhere on the
 * page, by owner decision) and no run count: the row's Qty / progress already
 * shows "x/y runs". The server-built operation description repeats both, so
 * callers render this in its place for a nest operation.
 */
export function LaserNestSummary({
  nest,
  linkToPanel,
  onViewPdf,
  onViewHistory,
  className = '',
}: LaserNestSummaryProps) {
  const specParts = laserNestSpecParts(nest);
  const identity = nest.cnc_number ? `CNC# ${nest.cnc_number}` : nest.nest_name;
  const identityText = nest.cnc_number ? (
    <span className="truncate font-mono">{identity}</span>
  ) : (
    <span className="truncate">{identity}</span>
  );
  let chip: React.ReactNode;
  if (nest.has_document) {
    chip = (
      <button
        type="button"
        aria-haspopup="dialog"
        aria-label={`View PDF for ${identity}`}
        title="View nest PDF"
        onClick={() => onViewPdf(nest.id)}
        className={PDF_BUTTON_CLASS}
      >
        <DocumentTextIcon className="h-3.5 w-3.5 shrink-0" aria-hidden="true" />
        {identityText}
      </button>
    );
  } else if (linkToPanel) {
    // No PDF yet: the nest's entry in the Laser Nest Package card (by stable nest
    // id) is where one gets attached.
    chip = (
      <a
        href={`#nest-${nest.id}`}
        className={`${CHIP_CLASS} hover:border-fd-line-bright`}
        title="View nest detail in Laser Nest Package"
      >
        {identityText}
      </a>
    );
  } else {
    chip = <span className={CHIP_CLASS}>{identityText}</span>;
  }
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
      {chip}
      <NestUnitChip units={nest.nest_units} />
      <NestRevisionChip
        revision={nest.revision}
        nestLabel={identity}
        onClick={onViewHistory ? () => onViewHistory(nest.id) : undefined}
      />
    </div>
  );
}

export default LaserNestSummary;
