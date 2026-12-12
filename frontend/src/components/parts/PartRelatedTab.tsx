/**
 * Part Detail → Related: everything that points AT this part, in three independent sections
 * (owner decision 2026-12-10: one tab, not three).
 *
 *   - Where Used — `GET /parts/{id}/where-used`, single level. Each parent links to its own
 *     Related tab, so the user walks upward one level at a time.
 *   - Work Orders — `GET /work-orders/?part_id=&all_statuses=true`, 50 per page, finished and
 *     cancelled jobs included (the default list hides them; a part's history needs them).
 *   - ECOs — `GET /eco/eco/?part_id=`, summaries only (never an ECO's affected documents).
 *
 *   - Same as (Unit Change Log PR 10a) — `GET /parts/{id}/same-as`: the parts a person linked as
 *     the identical physical item on another unit, with Link / Unlink for Admin / Manager or the
 *     Engineering grant (`sameAs/SameAsSection.tsx`).
 *
 * Each section loads, fails and empties on its own, so one refused read never blanks the
 * others. A link whose destination route the viewer cannot open renders as plain text
 * (`canAccessPath`, the PrivateRoute predicate), never as a dead link. The ECO page has no
 * per-ECO deep link, so an ECO's number is plain text beside one link to the ECO list.
 */

import React, { useCallback, useEffect, useMemo, useRef, useState } from 'react';
import { Link, useNavigate } from 'react-router-dom';
import { ArrowsRightLeftIcon, ClipboardDocumentListIcon, DocumentDuplicateIcon } from '@heroicons/react/24/outline';
import api from '../../services/api';
import { Part, User, WorkOrderSummary } from '../../types';
import { BOM_SOURCING_LABELS, PartEcoSummary, PartWhereUsedRow } from '../../types/engineering';
import { DataTable, DataTableColumn, StatusBadge } from '../ui';
import { usePermissions } from '../../hooks/usePermissions';
import { canAccessPath } from '../../utils/routeAccess';
import { formatCentralDate } from '../../utils/centralTime';
import { SameAsSection } from './sameAs/SameAsSection';

export const PART_WORK_ORDERS_PAGE_SIZE = 50;

function SectionHeader({ id, title, children }: { id: string; title: string; children?: React.ReactNode }) {
  return (
    <div className="flex flex-wrap items-center justify-between gap-2 border-b border-fd-line pb-1.5">
      <h2 id={id} className="text-xs font-semibold uppercase tracking-wide text-slate-400">
        {title}
      </h2>
      {children}
    </div>
  );
}

const formatQuantity = (value: number) =>
  Number.isFinite(Number(value)) ? Number(value).toLocaleString('en-US', { maximumFractionDigits: 4 }) : String(value);

// ── Where Used ─────────────────────────────────────────────────────────────

function WhereUsedSection({ part, canOpenParts }: { part: Part; canOpenParts: boolean }) {
  const [rows, setRows] = useState<PartWhereUsedRow[]>([]);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState(false);

  // Newest request wins: a page change can overlap an earlier read, and an older answer
  // arriving last must not overwrite the newer rows.
  const requestSeq = useRef(0);
  const load = useCallback(async () => {
    const seq = ++requestSeq.current;
    setLoading(true);
    setError(false);
    try {
      const data = await api.getPartWhereUsed(part.id);
      if (seq === requestSeq.current) setRows(Array.isArray(data?.used_in) ? data.used_in : []);
    } catch {
      if (seq === requestSeq.current) setError(true);
    } finally {
      if (seq === requestSeq.current) setLoading(false);
    }
  }, [part.id]);

  useEffect(() => {
    void load();
  }, [load]);

  const columns = useMemo<Array<DataTableColumn<PartWhereUsedRow>>>(
    () => [
      {
        key: 'parent',
        header: 'Used in',
        render: row => (
          <div className="min-w-0">
            {canOpenParts ? (
              <Link
                to={`/parts/${row.parent_part_id}?tab=related`}
                className="font-mono text-sm font-semibold text-blue-300 hover:underline"
              >
                {row.parent_part_number}
              </Link>
            ) : (
              <span className="font-mono text-sm font-semibold text-white">{row.parent_part_number}</span>
            )}
            {row.parent_part_name && (
              <div className="truncate text-xs text-slate-400" title={row.parent_part_name}>
                {row.parent_part_name}
              </div>
            )}
          </div>
        ),
        csv: row => row.parent_part_number,
      },
      {
        key: 'parent_rev',
        header: 'Parent rev',
        render: row => <span className="tabular-nums">{row.parent_part_revision || '—'}</span>,
      },
      {
        key: 'find',
        header: 'Find #',
        render: row => <span className="font-mono tabular-nums">{row.find_number || row.item_number}</span>,
      },
      {
        key: 'splice',
        header: 'Splice group',
        render: row => <span className="font-mono tabular-nums">{row.splice_group || '—'}</span>,
      },
      {
        key: 'sourcing',
        header: 'Sourcing',
        render: row => <span>{BOM_SOURCING_LABELS[row.sourcing] ?? row.sourcing}</span>,
      },
      {
        key: 'qty',
        header: 'Qty',
        align: 'right',
        render: row => (
          <span className="tabular-nums">
            {formatQuantity(row.quantity)}
            {row.unit_of_measure ? ` ${row.unit_of_measure}` : ''}
          </span>
        ),
      },
      {
        key: 'bom',
        header: 'BOM',
        render: row => (
          <span className="inline-flex items-center gap-2">
            <span className="tabular-nums text-slate-300">{row.bom_revision ? `Rev ${row.bom_revision}` : '—'}</span>
            {row.bom_status && <StatusBadge status={row.bom_status} />}
          </span>
        ),
      },
    ],
    [canOpenParts]
  );

  return (
    <section aria-labelledby="part-related-where-used" className="space-y-2">
      <SectionHeader id="part-related-where-used" title="Where used" />
      <DataTable
        columns={columns}
        data={rows}
        rowKey={row => row.bom_item_id}
        loading={loading}
        error={error}
        onRetry={() => void load()}
        dense
        empty={{
          icon: ArrowsRightLeftIcon,
          title: 'Not used on any BOM',
          description: `${part.part_number} is not a component of any active bill of materials.`,
        }}
      />
    </section>
  );
}

// ── Work Orders ────────────────────────────────────────────────────────────

function WorkOrdersSection({ part, canOpenWorkOrders }: { part: Part; canOpenWorkOrders: boolean }) {
  const navigate = useNavigate();
  const [rows, setRows] = useState<WorkOrderSummary[]>([]);
  const [page, setPage] = useState(1);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState(false);

  const requestSeq = useRef(0);
  const load = useCallback(async () => {
    const seq = ++requestSeq.current;
    setLoading(true);
    setError(false);
    try {
      const data = await api.getWorkOrders({
        part_id: part.id,
        all_statuses: true,
        limit: PART_WORK_ORDERS_PAGE_SIZE,
        skip: (page - 1) * PART_WORK_ORDERS_PAGE_SIZE,
      });
      if (seq === requestSeq.current) setRows(Array.isArray(data) ? data : []);
    } catch {
      if (seq === requestSeq.current) setError(true);
    } finally {
      if (seq === requestSeq.current) setLoading(false);
    }
  }, [part.id, page]);

  useEffect(() => {
    void load();
  }, [load]);

  const columns = useMemo<Array<DataTableColumn<WorkOrderSummary>>>(
    () => [
      {
        key: 'number',
        header: 'Work order',
        render: wo =>
          canOpenWorkOrders ? (
            <Link
              to={`/work-orders/${wo.id}`}
              onClick={event => event.stopPropagation()}
              className="font-mono text-sm font-semibold text-blue-300 hover:underline"
            >
              {wo.work_order_number}
            </Link>
          ) : (
            <span className="font-mono text-sm font-semibold text-white">{wo.work_order_number}</span>
          ),
        csv: wo => wo.work_order_number,
      },
      {
        key: 'status',
        header: 'Status',
        render: wo => <StatusBadge status={wo.status} />,
      },
      {
        key: 'qty',
        header: 'Qty',
        align: 'right',
        render: wo => (
          <span className="tabular-nums">
            {formatQuantity(Number(wo.quantity_complete))} / {formatQuantity(Number(wo.quantity_ordered))}
          </span>
        ),
      },
      {
        key: 'customer',
        header: 'Customer',
        render: wo => <span className="text-sm">{wo.customer_name || '—'}</span>,
      },
      {
        key: 'due',
        header: 'Due',
        render: wo => (
          <span className="text-sm tabular-nums">{wo.due_date ? formatCentralDate(wo.due_date) : '—'}</span>
        ),
      },
    ],
    [canOpenWorkOrders]
  );

  return (
    <section aria-labelledby="part-related-work-orders" className="space-y-2">
      <SectionHeader id="part-related-work-orders" title="Work orders" />
      <DataTable
        columns={columns}
        data={rows}
        rowKey={wo => wo.id}
        onRowClick={canOpenWorkOrders ? wo => navigate(`/work-orders/${wo.id}`) : undefined}
        loading={loading}
        error={error}
        onRetry={() => void load()}
        dense
        serverPagination={{
          loading,
          page,
          pageSize: PART_WORK_ORDERS_PAGE_SIZE,
          hasNext: rows.length === PART_WORK_ORDERS_PAGE_SIZE,
          onPageChange: setPage,
        }}
        empty={{
          icon: ClipboardDocumentListIcon,
          title: 'No work orders',
          description: `No work orders have been created for ${part.part_number}.`,
        }}
      />
    </section>
  );
}

// ── ECOs ───────────────────────────────────────────────────────────────────

function EcosSection({ part, canOpenEcos }: { part: Part; canOpenEcos: boolean }) {
  const [rows, setRows] = useState<PartEcoSummary[]>([]);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState(false);

  const requestSeq = useRef(0);
  const load = useCallback(async () => {
    const seq = ++requestSeq.current;
    setLoading(true);
    setError(false);
    try {
      const data = await api.getECOs({ part_id: part.id });
      if (seq === requestSeq.current) setRows(Array.isArray(data) ? data : []);
    } catch {
      if (seq === requestSeq.current) setError(true);
    } finally {
      if (seq === requestSeq.current) setLoading(false);
    }
  }, [part.id]);

  useEffect(() => {
    void load();
  }, [load]);

  const columns = useMemo<Array<DataTableColumn<PartEcoSummary>>>(
    () => [
      {
        key: 'number',
        header: 'ECO',
        render: eco => <span className="font-mono text-sm font-semibold text-white">{eco.eco_number}</span>,
        csv: eco => eco.eco_number,
      },
      {
        key: 'title',
        header: 'Title',
        render: eco => (
          <span className="block max-w-md truncate text-sm" title={eco.title}>
            {eco.title}
          </span>
        ),
      },
      {
        key: 'type',
        header: 'Type',
        render: eco => <span className="text-sm capitalize">{(eco.eco_type || '—').replace(/_/g, ' ')}</span>,
      },
      {
        key: 'status',
        header: 'Status',
        render: eco => <StatusBadge status={eco.status} />,
      },
      {
        key: 'created',
        header: 'Created',
        render: eco => <span className="text-sm">{eco.created_at ? formatCentralDate(eco.created_at) : '—'}</span>,
      },
    ],
    []
  );

  return (
    <section aria-labelledby="part-related-ecos" className="space-y-2">
      <SectionHeader id="part-related-ecos" title="Engineering changes">
        {canOpenEcos && (
          <Link to="/engineering-changes" className="text-xs text-blue-300 hover:underline">
            Open Engineering Changes
          </Link>
        )}
      </SectionHeader>
      <DataTable
        columns={columns}
        data={rows}
        rowKey={eco => eco.id}
        loading={loading}
        error={error}
        onRetry={() => void load()}
        dense
        empty={{
          icon: DocumentDuplicateIcon,
          title: 'No engineering changes',
          description: `No ECO lists ${part.part_number} as an affected part.`,
        }}
      />
    </section>
  );
}

// ── Tab ────────────────────────────────────────────────────────────────────

export function PartRelatedTab({
  part,
  user,
  onSameAsChanged,
}: {
  part: Part;
  /** The signed-in user: decides whether Link / Unlink are offered (the server still gates). */
  user?: User | null;
  /** After a same-as link or unlink, so the page can re-read the group it shares with the tabs. */
  onSameAsChanged?: () => void;
}) {
  const { can } = usePermissions();
  const canOpenParts = canAccessPath('/parts', can);
  return (
    <div className="space-y-6">
      <WhereUsedSection part={part} canOpenParts={canOpenParts} />
      <SameAsSection part={part} user={user} canOpenParts={canOpenParts} onChanged={onSameAsChanged} />
      <WorkOrdersSection part={part} canOpenWorkOrders={canAccessPath('/work-orders', can)} />
      <EcosSection part={part} canOpenEcos={canAccessPath('/engineering-changes', can)} />
    </div>
  );
}

export default PartRelatedTab;
