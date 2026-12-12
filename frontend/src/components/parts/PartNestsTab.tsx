/**
 * Part Detail → Nests: the laser nests that cut this part (`GET /parts/{id}/nests`, PR 6b).
 *
 * Read from each nest's parts table (`laser_nest_parts` — THE nest <-> part link) plus the
 * append-only record of confirmed links whose nest has since gone (re-imported, replaced without
 * the part, or its work order deleted). A pure read: this tab writes nothing. Confirming or
 * fixing a link happens on the job's import review or the Unmatched nest parts worklist.
 *
 * Two quantities are easy to misread, so the columns say what they are: "This nest" is the pieces
 * the program makes across ALL its runs (not per sheet), and "Job total" is the whole job's count
 * printed on every nest of the job — it is never added up across nests.
 *
 * Readable by anyone who can open the part; a nest PDF the caller may not open comes back as no
 * PDF (the server decides), so the Open PDF button simply does not appear.
 *
 * PR 10a: when the part is in a same-as group, "Include same-as parts" (`?same_as=1`) adds every
 * member's nests, each member's history judged against that member's own live rows (server-side),
 * and every sibling row is chipped "from <part>". Display only.
 */

import React, { useCallback, useEffect, useRef, useState } from 'react';
import { Link } from 'react-router-dom';
import { DocumentMagnifyingGlassIcon, ScissorsIcon } from '@heroicons/react/24/outline';
import api from '../../services/api';
import { DataTable, Modal, StatusBadge } from '../ui';
import type { DataTableColumn } from '../ui';
import LaserNestPdfPreview from '../laser/LaserNestPdfPreview';
import { formatCentralDateTime } from '../../utils/centralTime';
import { apiErrorDetail } from '../../utils/apiError';
import type { PartNestEntry, PartNestList } from '../../types/nestParts';
import { SameAsToggle, SiblingChip, useSameAsFlag } from './sameAs/SameAsControls';
import { siblingLabel } from '../../utils/partSameAs';

const PAGE_SIZE = 50;

/** The "from <part>" chip on a same-as sibling's row; nothing on the part on screen's own rows. */
function EntrySiblingChip({ entry, partId }: { entry: PartNestEntry; partId: number }) {
  const label = siblingLabel(entry, partId);
  return label ? (
    <span className="block">
      <SiblingChip partNumber={label} />
    </span>
  ) : null;
}

const EVENT_TEXT: Record<string, string> = {
  confirmed: 'Confirmed (nest gone)',
  replaced: 'Nest replaced without this part',
  superseded_by_import: 'Replaced by a package re-import',
  work_order_deleted: 'Work order deleted',
};

/** What a record row's event means, in words; unknown server codes fall back to the code. */
export function partNestEventText(event: string | null | undefined): string {
  if (!event) return 'History';
  return EVENT_TEXT[event] ?? event.replace(/_/g, ' ');
}

function entryKey(entry: PartNestEntry): string {
  // The member keeps two siblings' rows on one nest apart on a same-as read.
  return `${entry.source}-${entry.member_part_id ?? 'x'}-${entry.laser_nest_id ?? 'x'}-${entry.row_index ?? 'x'}-${
    entry.recorded_at ?? ''
  }`;
}

function runsText(entry: PartNestEntry): string {
  if (entry.planned_runs == null) return '—';
  const done = entry.completed_runs ?? 0;
  return `${Number.isInteger(done) ? done : done.toFixed(1)} / ${entry.planned_runs}`;
}

interface PartNestsTabProps {
  partId: number;
  /** A nest to highlight (a change-log link lands here with `?nest=<id>`). */
  highlightNestId?: number | null;
  /** PR 10a: how many other parts share this part's same-as group (0 hides the toggle). */
  sameAsSiblingCount?: number;
}

export function PartNestsTab({ partId, highlightNestId = null, sameAsSiblingCount = 0 }: PartNestsTabProps) {
  const [page, setPage] = useState(1);
  const sameAs = useSameAsFlag(sameAsSiblingCount);
  const includeSameAs = sameAs.effective;
  const [list, setList] = useState<PartNestList | null>(null);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState<string | null>(null);
  const [preview, setPreview] = useState<PartNestEntry | null>(null);
  const requestRef = useRef(0);

  const load = useCallback(async () => {
    const request = ++requestRef.current;
    setLoading(true);
    setError(null);
    try {
      const value = await api.getPartNests(partId, {
        limit: PAGE_SIZE,
        offset: (page - 1) * PAGE_SIZE,
        ...(includeSameAs ? { include_same_as: true } : {}),
      });
      if (request !== requestRef.current) return;
      setList(value);
    } catch (err) {
      if (request !== requestRef.current) return;
      setError(apiErrorDetail(err, "Couldn't load the nests that cut this part."));
    } finally {
      if (request === requestRef.current) setLoading(false);
    }
  }, [partId, page, includeSameAs]);

  useEffect(() => {
    void load();
  }, [load]);

  const items = list?.items ?? [];
  const total = list?.total ?? 0;
  const hasNext = page * PAGE_SIZE < total;

  const columns: Array<DataTableColumn<PartNestEntry>> = [
    {
      key: 'program',
      header: 'Program',
      accessor: entry => entry.cnc_number || entry.nest_label,
      render: entry => (
        <span className="block min-w-0">
          <span className="font-mono text-sm text-fd-ink">
            {entry.cnc_number ? `CNC# ${entry.cnc_number}` : entry.nest_label}
          </span>
          {entry.revision && <span className="ml-1.5 font-mono text-xs text-fd-mute">Rev {entry.revision}</span>}
          {entry.nest_name && entry.nest_name !== entry.cnc_number && (
            <span className="block truncate text-xs text-fd-mute">{entry.nest_name}</span>
          )}
          <EntrySiblingChip entry={entry} partId={partId} />
          {highlightNestId != null && entry.laser_nest_id === highlightNestId && (
            <span
              data-testid="part-nest-highlight"
              className="mt-0.5 inline-block rounded-sm border border-fd-blue/50 bg-fd-blue/10 px-1 text-[10px] font-semibold uppercase text-fd-blue"
            >
              From the change log
            </span>
          )}
        </span>
      ),
    },
    {
      key: 'job',
      header: 'Job',
      accessor: entry => entry.work_order_number ?? '',
      render: entry =>
        entry.work_order_number ? (
          <span className="block min-w-0">
            {entry.work_order_id != null && entry.source === 'live' ? (
              <Link
                to={`/work-orders/${entry.work_order_id}`}
                className="font-mono text-sm text-fd-blue hover:underline"
              >
                {entry.work_order_number}
              </Link>
            ) : (
              <span className="font-mono text-sm text-fd-body">{entry.work_order_number}</span>
            )}
            {(entry.unit_number || entry.work_order_status) && (
              <span className="block text-xs text-fd-mute">
                {[entry.unit_number ? `Unit ${entry.unit_number}` : null, entry.work_order_status?.replace(/_/g, ' ')]
                  .filter(Boolean)
                  .join(' · ')}
              </span>
            )}
          </span>
        ) : (
          <span className="text-xs text-fd-mute">—</span>
        ),
    },
    {
      key: 'find',
      header: 'Find #',
      accessor: entry => entry.find_number ?? '',
      render: entry => (
        <span className="font-mono text-sm text-fd-body" title={entry.reference_raw ?? undefined}>
          {entry.find_number ?? '—'}
        </span>
      ),
    },
    {
      key: 'sheet',
      header: <span title="Pieces this program makes across all its runs">This nest</span>,
      align: 'right',
      accessor: entry => entry.sheet_qty ?? null,
      render: entry => (
        <span className="font-mono text-sm tabular-nums text-fd-body">
          {entry.sheet_qty ?? '—'}
          {entry.qty_per_run != null && (
            <span className="block text-[11px] text-fd-mute">{entry.qty_per_run}/sheet</span>
          )}
          {(entry.missing_qty ?? 0) > 0 && (
            <span className="block text-[11px] text-fd-amber">{entry.missing_qty} missing</span>
          )}
        </span>
      ),
    },
    {
      key: 'total',
      header: <span title="The whole job's pieces, printed on every nest of the job">Job total</span>,
      align: 'right',
      accessor: entry => entry.total_qty ?? null,
      render: entry => <span className="font-mono text-sm tabular-nums text-fd-body">{entry.total_qty ?? '—'}</span>,
    },
    {
      key: 'runs',
      header: 'Runs',
      align: 'right',
      accessor: entry => runsText(entry),
      render: entry => (
        <span className="font-mono text-sm tabular-nums text-fd-body" title="Completed of planned sheet runs">
          {runsText(entry)}
        </span>
      ),
    },
    {
      key: 'status',
      header: 'Link',
      accessor: entry => (entry.source === 'live' ? (entry.status ?? '') : partNestEventText(entry.event)),
      render: entry =>
        entry.source === 'live' ? (
          <span className="block">
            <StatusBadge status={entry.status ?? 'proposed'} />
            {entry.status === 'confirmed' && entry.confirmed_by_name && (
              <span className="mt-0.5 block text-[11px] text-fd-mute">by {entry.confirmed_by_name}</span>
            )}
          </span>
        ) : (
          <span className="block text-xs text-fd-mute" data-testid="part-nest-record">
            {partNestEventText(entry.event)}
          </span>
        ),
    },
    {
      key: 'when',
      header: 'When',
      accessor: entry => entry.recorded_at ?? entry.confirmed_at ?? '',
      render: entry => {
        const when = entry.source === 'record' ? entry.recorded_at : entry.confirmed_at;
        return <span className="text-xs text-fd-mute">{when ? formatCentralDateTime(when) : '—'}</span>;
      },
    },
    {
      key: 'pdf',
      header: <span className="sr-only">Nest PDF</span>,
      align: 'right',
      csv: () => '',
      render: entry =>
        entry.nest_exists && entry.has_document && entry.laser_nest_id != null ? (
          <button
            type="button"
            onClick={() => setPreview(entry)}
            className="inline-flex items-center gap-1 text-xs font-semibold text-fd-blue hover:underline"
            aria-label={`Open the nest PDF for ${entry.cnc_number ? `CNC ${entry.cnc_number}` : entry.nest_label}`}
          >
            <DocumentMagnifyingGlassIcon className="h-4 w-4" aria-hidden="true" />
            PDF
          </button>
        ) : null,
    },
  ];

  return (
    <div className="space-y-3" data-testid="part-nests-tab">
      <div className="flex flex-wrap items-baseline justify-between gap-2">
        <p className="max-w-3xl text-sm text-fd-mute">
          Laser nests whose parts table names this part. History rows are confirmed links whose nest was re-imported,
          replaced or deleted. &ldquo;This nest&rdquo; counts the pieces across all of a program&apos;s runs; &ldquo;Job
          total&rdquo; repeats on every nest of the job — never add it up.
        </p>
        <div className="flex items-center gap-3">
          <SameAsToggle
            siblingCount={sameAsSiblingCount}
            checked={sameAs.flag}
            onChange={value => {
              setPage(1);
              sameAs.setFlag(value);
            }}
          />
          {list && (
            <span className="text-xs text-fd-mute">
              {list.live_count} live · {list.record_count} history
            </span>
          )}
        </div>
      </div>
      <DataTable<PartNestEntry>
        columns={columns}
        data={items}
        rowKey={entryKey}
        loading={loading}
        error={error ?? false}
        onRetry={() => void load()}
        serverPagination={{ loading, page, pageSize: PAGE_SIZE, hasNext, onPageChange: setPage }}
        empty={{
          icon: ScissorsIcon,
          title: 'No laser nest names this part',
          description:
            'A nest appears here once its parts table is linked to this part on import or from the worklist.',
        }}
        csvExport={{ filename: `part-${partId}-nests` }}
        dense
      />
      <Modal open={preview !== null} onClose={() => setPreview(null)} size="4xl" ariaLabelledBy="part-nest-pdf-title">
        {preview && preview.laser_nest_id != null && (
          <div className="space-y-3">
            <h2 id="part-nest-pdf-title" className="text-lg font-semibold text-fd-ink">
              {preview.cnc_number ? `CNC# ${preview.cnc_number}` : preview.nest_label}
            </h2>
            <LaserNestPdfPreview laserNestId={preview.laser_nest_id} heightClassName="h-[70vh]" />
          </div>
        )}
      </Modal>
    </div>
  );
}

export default PartNestsTab;
