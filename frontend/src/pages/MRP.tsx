import React, { useEffect, useState, useRef } from 'react';
import api from '../services/api';
import { Link, useSearchParams } from 'react-router-dom';
import { usePermissions } from '../hooks/usePermissions';
import MRPSupplyReview, { SupplyDraft } from './MRPSupplyReview';
import MRPPurchaseBatchReview from './MRPPurchaseBatchReview';
import { formatCentralDate, formatCentralDateTime } from '../utils/centralTime';
import { MiniStat, MiniStatStrip, CockpitPanel } from '../components/cockpit';
import { EmptyState, ErrorState, useToast } from '../components/ui';
import { PageHeader } from '../components/ui/PageHeader';
import { SkeletonTable } from '../components/ui/Skeleton';
import {
  MRPRunSkipFields,
  MRPSkippedLine,
  getSkippedLines,
  getTotalSkippedLines,
  isWorkOrderPartSkip,
  skipReasonLabel,
} from '../utils/mrpSkippedLines';
import {
  PlayIcon,
  ExclamationTriangleIcon,
  CheckCircleIcon,
  ClockIcon,
  TruckIcon,
  WrenchScrewdriverIcon,
  CubeIcon,
  ClipboardDocumentListIcon,
  BoltIcon,
  ArchiveBoxXMarkIcon,
} from '@heroicons/react/24/outline';

interface MRPRun extends MRPRunSkipFields {
  id: number;
  run_number: string;
  planning_horizon_days: number;
  status: 'pending' | 'running' | 'complete' | 'error';
  started_at?: string;
  completed_at?: string;
  total_parts_analyzed: number;
  total_requirements: number;
  total_actions: number;
  created_at: string;
}

interface MRPAction {
  id: number;
  part_id: number;
  part?: {
    id: number;
    part_number: string;
    name: string;
    part_type: string;
  };
  action_type: 'order' | 'manufacture' | 'reschedule_in' | 'reschedule_out' | 'cancel' | 'expedite';
  priority: number;
  quantity: number;
  required_date: string;
  suggested_order_date: string;
  is_processed: boolean;
  notes?: string;
  supply_draft?: SupplyDraft | null;
}

interface ShortagesSummary {
  mrp_run_id: number;
  mrp_run_number: string;
  run_date?: string;
  total_shortages: number;
  expedite_count: number;
  shortages: Array<{
    action_id: number;
    part_id: number;
    part_number: string;
    part_name: string;
    part_type?: string;
    action_type: string;
    quantity: number;
    required_date: string;
    order_by_date: string;
    priority: number;
    is_expedite: boolean;
    supply_draft?: SupplyDraft | null;
  }>;
}

const actionTypeConfig: Record<string, { label: string; color: string; icon: any }> = {
  order: { label: 'Purchase', color: 'bg-green-500/20 text-emerald-300', icon: TruckIcon },
  manufacture: { label: 'Manufacture', color: 'bg-blue-500/20 text-blue-300', icon: WrenchScrewdriverIcon },
  expedite: { label: 'EXPEDITE', color: 'bg-red-500/20 text-red-300', icon: ExclamationTriangleIcon },
  reschedule_in: { label: 'Reschedule In', color: 'bg-yellow-500/20 text-yellow-300', icon: ClockIcon },
  reschedule_out: { label: 'Reschedule Out', color: 'bg-slate-800/50 text-slate-100', icon: ClockIcon },
  cancel: { label: 'Cancel', color: 'bg-slate-800/50 text-slate-400', icon: ClockIcon },
};

/**
 * The run's skip report: BOM lines MRP planned no demand for because the
 * component part is deleted, inactive, or not in this company, plus open work
 * orders whose own part is deleted (their whole BOM went unplanned). Collapsed
 * by default; the list is capped server-side, so a shortfall is disclosed.
 */
function SkippedLinesSection({
  total,
  lines,
  loading,
  error,
  onRetry,
}: {
  total: number;
  lines: MRPSkippedLine[] | null;
  loading: boolean;
  error: boolean;
  onRetry: () => void;
}) {
  return (
    <details className="border-b border-fd-line" data-testid="mrp-skipped-lines">
      <summary className="cursor-pointer select-none px-3 py-2 text-sm font-medium text-fd-amber">
        Skipped: retired components ({total})
      </summary>
      <div className="px-3 pb-3 space-y-2">
        <p className="text-xs text-slate-300">
          This run planned no demand for these entries. A BOM line is skipped when its component is deleted, inactive or
          not in this company; a work order is skipped whole when its own part is deleted, so none of its material was
          planned. Reactivate or restore the part (or fix the BOM) and the next run plans it again.
        </p>
        {loading ? (
          <p role="status" className="text-xs text-slate-400">
            Loading skipped lines…
          </p>
        ) : error ? (
          <ErrorState message="Could not load the skipped lines for this run." onRetry={onRetry} />
        ) : lines && lines.length > 0 ? (
          <>
            {lines.length < total && (
              <p className="text-xs text-slate-400">
                Showing the first {lines.length} of {total}.
              </p>
            )}
            <div className="overflow-x-auto">
              <table className="w-full text-xs tabular-nums">
                <thead>
                  <tr className="border-b border-fd-line text-left text-[10px] uppercase tracking-wide text-slate-400">
                    <th scope="col" className="px-2 py-1 font-medium">
                      Component / Part
                    </th>
                    <th scope="col" className="px-2 py-1 font-medium">
                      Reason
                    </th>
                    <th scope="col" className="px-2 py-1 font-medium">
                      Work Order
                    </th>
                    <th scope="col" className="px-2 py-1 font-medium">
                      BOM Rev
                    </th>
                    <th scope="col" className="px-2 py-1 font-medium">
                      Item
                    </th>
                    <th scope="col" className="px-2 py-1 font-medium">
                      Level
                    </th>
                    <th scope="col" className="px-2 py-1 text-right font-medium">
                      Qty Skipped
                    </th>
                  </tr>
                </thead>
                <tbody className="divide-y divide-fd-line">
                  {lines.map((line, index) => (
                    <tr
                      key={`${line.kind ?? 'bom_line'}-${line.bom_id ?? 'x'}-${line.item_number ?? 'x'}-${line.work_order_number ?? 'x'}-${index}`}
                      data-skip-kind={isWorkOrderPartSkip(line) ? 'work_order_part' : 'bom_line'}
                    >
                      <td className="px-2 py-1">
                        {isWorkOrderPartSkip(line) ? (
                          <>
                            <span className="text-fd-amber">Work order not planned</span>
                            <span className="block text-slate-400">
                              WO part <span className="font-mono">{line.component_part_number || '—'}</span>: BOM not
                              exploded
                            </span>
                          </>
                        ) : (
                          <span className="font-mono">{line.component_part_number || '—'}</span>
                        )}
                      </td>
                      <td className="px-2 py-1">{skipReasonLabel(line.reason)}</td>
                      <td className="px-2 py-1">{line.work_order_number || '—'}</td>
                      <td className="px-2 py-1">{line.bom_revision || '—'}</td>
                      <td className="px-2 py-1">{line.item_number ?? '—'}</td>
                      <td className="px-2 py-1">{line.bom_level ?? '—'}</td>
                      <td className="px-2 py-1 text-right">{line.quantity_skipped ?? '—'}</td>
                    </tr>
                  ))}
                </tbody>
              </table>
            </div>
          </>
        ) : (
          <p className="text-xs text-slate-400">The line-by-line list is not available for this run.</p>
        )}
      </div>
    </details>
  );
}

/** Normalized shape consumed by the shared ActionRow — both the shortages table
 *  and the run-detail list feed this, so the action data is rendered through one
 *  dense component and cross-linked by the stable action_id. */
interface ActionRowData {
  actionId: number;
  partId: number;
  partNumber: string;
  partName: string;
  actionType: string;
  quantity: number;
  /** "Needed by" date (required_date). */
  requiredDate?: string;
  /** "Order by" date (suggested_order_date / order_by_date). */
  orderByDate?: string;
  isProcessed: boolean;
  isExpedite?: boolean;
  supplyDraft?: SupplyDraft | null;
}

/**
 * Dense, single-row renderer for one MRP action. Reused by both the Shortages
 * panel and the Run Details panel so the action data lives in exactly one
 * component; rows are keyed/cross-linked by the stable actionId.
 */
function ActionRow({
  data,
  onProcess,
  onDraft,
  highlight,
  pending = false,
  selected = false,
  onSelect,
}: {
  data: ActionRowData;
  onProcess?: (actionId: number) => void;
  onDraft?: (actionId: number) => void;
  /** Marks this action as also surfaced in the other panel (same actionId). */
  highlight?: boolean;
  pending?: boolean;
  selected?: boolean;
  onSelect?: (actionId: number) => void;
}) {
  const config = actionTypeConfig[data.actionType] || actionTypeConfig.order;
  const Icon = config.icon;
  return (
    <div
      data-action-id={data.actionId}
      className={`flex flex-wrap items-center gap-2 px-2.5 py-2 min-w-0 ${
        data.isProcessed ? 'opacity-60' : data.isExpedite ? 'bg-fd-red/10' : highlight ? 'bg-fd-blue/5' : ''
      }`}
    >
      {onSelect && !data.supplyDraft && (
        <input
          type="checkbox"
          checked={selected}
          onChange={() => onSelect(data.actionId)}
          aria-label={`Select ${data.partNumber} for purchase batch`}
        />
      )}
      <Icon className="h-4 w-4 flex-shrink-0 text-slate-400" />
      <div className="min-w-0 flex-1">
        <div className="font-medium truncate text-sm">{data.partNumber}</div>
        <div className="text-[11px] text-slate-400 truncate">{data.partName}</div>
      </div>
      <span className={`inline-flex flex-shrink-0 px-1.5 py-0.5 rounded-sm text-[10px] font-medium ${config.color}`}>
        {config.label}
      </span>
      <div className="flex-shrink-0 text-right tabular-nums">
        <div className="text-sm font-medium">{data.quantity}</div>
        <div className="text-[10px] text-slate-400 leading-tight">
          {data.requiredDate && <span>need {formatCentralDate(data.requiredDate, { year: undefined })}</span>}
          {data.requiredDate && data.orderByDate && <span className="mx-1 text-slate-600">·</span>}
          {data.orderByDate && <span>order {formatCentralDate(data.orderByDate, { year: undefined })}</span>}
        </div>
      </div>
      <div className="flex-shrink-0 flex flex-col items-end gap-2">
        {data.supplyDraft ? (
          <Link className="text-blue-300 text-xs font-medium" to={data.supplyDraft.url}>
            Open {data.supplyDraft.number} · {data.supplyDraft.status}
          </Link>
        ) : (
          onDraft &&
          ['order', 'manufacture', 'expedite'].includes(data.actionType) && (
            <button className="btn-primary btn-sm text-xs" onClick={() => onDraft(data.actionId)}>
              Review supply draft
            </button>
          )
        )}
        {!data.isProcessed && onProcess ? (
          <button
            onClick={() => onProcess(data.actionId)}
            disabled={pending}
            className="text-werco-primary hover:text-blue-400 text-xs font-medium"
          >
            {pending ? 'Saving…' : 'Mark reviewed'}
          </button>
        ) : data.isProcessed ? (
          <span className="inline-flex items-center justify-end text-fd-green text-xs">
            <CheckCircleIcon className="h-3.5 w-3.5 mr-1" />
            Reviewed
          </span>
        ) : null}
      </div>
    </div>
  );
}

export default function MRPPage() {
  const { showToast } = useToast();
  const { role } = usePermissions();
  const canPlan = ['admin', 'manager', 'supervisor'].includes(role || '');
  const [searchParams, setSearchParams] = useSearchParams();
  const [draftActionId, setDraftActionId] = useState<number | null>(null);
  const [batchIds, setBatchIds] = useState<number[]>([]);
  const [openBatchIds, setOpenBatchIds] = useState<number[] | null>(null);
  const [drafts, setDrafts] = useState<Record<number, SupplyDraft>>({});
  const [runs, setRuns] = useState<MRPRun[]>([]);
  const [shortages, setShortages] = useState<ShortagesSummary | null>(null);
  const [loading, setLoading] = useState(true);
  const [loadError, setLoadError] = useState(false);
  const [actionsError, setActionsError] = useState(false);
  const [runningMRP, setRunningMRP] = useState(false);
  const [selectedRun, setSelectedRun] = useState<MRPRun | null>(null);
  const [runActions, setRunActions] = useState<MRPAction[]>([]);
  const [actionsLoading, setActionsLoading] = useState(false);
  const [reviewingIds, setReviewingIds] = useState<Set<number>>(new Set());
  const reviewingRef = useRef(new Set<number>());
  const actionsRequestRef = useRef(0);
  const skippedRequestRef = useRef(0);
  const [skippedLines, setSkippedLines] = useState<MRPSkippedLine[] | null>(null);
  const [skippedLoading, setSkippedLoading] = useState(false);
  const [skippedError, setSkippedError] = useState(false);
  const [reviewNotice, setReviewNotice] = useState('');

  // Run parameters
  const runPendingRef = useRef(false);
  const dataRequestRef = useRef(0);
  const [reviewedIds, setReviewedIds] = useState<Set<number>>(new Set());
  const [horizonDays, setHorizonDays] = useState(90);
  const [includeSafetyStock, setIncludeSafetyStock] = useState(true);

  useEffect(() => {
    loadData();
  }, []);

  const toggleBatch = (id: number) => {
    setBatchIds(previous =>
      previous.includes(id)
        ? previous.filter(value => value !== id)
        : previous.length < 25
          ? [...previous, id]
          : previous
    );
  };

  const loadData = async () => {
    const requestId = ++dataRequestRef.current;
    setLoadError(false);
    try {
      const [runsRes, shortagesRes] = await Promise.all([api.getMRPRuns(), api.getMRPShortages()]);
      if (requestId !== dataRequestRef.current) return;
      setRuns(runsRes);
      setShortages(shortagesRes);
      setBatchIds(previous =>
        previous.filter(id =>
          shortagesRes.shortages?.some(
            (row: { action_id: number; supply_draft?: SupplyDraft | null }) => row.action_id === id && !row.supply_draft
          )
        )
      );
    } catch (err) {
      console.error('Failed to load MRP data:', err);
      if (requestId === dataRequestRef.current) setLoadError(true);
    } finally {
      if (requestId === dataRequestRef.current) setLoading(false);
    }
  };

  const runMRP = async () => {
    if (runPendingRef.current || !Number.isFinite(horizonDays) || horizonDays < 7 || horizonDays > 365) return;
    runPendingRef.current = true;
    setRunningMRP(true);
    try {
      const result = await api.runMRP({
        planning_horizon_days: horizonDays,
        include_safety_stock: includeSafetyStock,
        include_allocated: true,
      });
      setRuns(previous => [result, ...previous]);
      await loadData(); // Refresh shortages
    } catch (err: any) {
      showToast('error', err.response?.data?.detail || 'Failed to run MRP');
    } finally {
      runPendingRef.current = false;
      setRunningMRP(false);
    }
  };

  // The skipped-line list rides only on GET /mrp/runs/{id}; fetch it when the
  // selected run reports skips and the object in hand does not carry the list.
  const loadSkippedLines = async (run: MRPRun) => {
    const requestId = ++skippedRequestRef.current;
    setSkippedError(false);
    const inHand = getSkippedLines(run);
    if (getTotalSkippedLines(run) === 0 || inHand) {
      setSkippedLines(inHand);
      setSkippedLoading(false);
      return;
    }
    setSkippedLines(null);
    setSkippedLoading(true);
    try {
      const detail: MRPRun = await api.getMRPRun(run.id);
      if (requestId === skippedRequestRef.current) setSkippedLines(getSkippedLines(detail));
    } catch {
      if (requestId === skippedRequestRef.current) setSkippedError(true);
    } finally {
      if (requestId === skippedRequestRef.current) setSkippedLoading(false);
    }
  };

  const loadRunActions = async (run: MRPRun) => {
    const requestId = ++actionsRequestRef.current;
    setSelectedRun(run);
    void loadSkippedLines(run);
    setActionsError(false);
    setActionsLoading(true);
    setRunActions([]);
    try {
      const actions = await api.getMRPActions(run.id);
      if (requestId === actionsRequestRef.current) setRunActions(actions);
    } catch {
      if (requestId === actionsRequestRef.current) setActionsError(true);
    } finally {
      if (requestId === actionsRequestRef.current) setActionsLoading(false);
    }
  };

  const requestedRun = Number(searchParams.get('run'));
  useEffect(() => {
    if (!requestedRun || loading) return;
    const sourceRun = runs.find(row => row.id === requestedRun);
    if (sourceRun) void loadRunActions(sourceRun);
    else {
      let active = true;
      api
        .getMRPRun(requestedRun)
        .then(run => {
          if (active) void loadRunActions(run);
        })
        .catch(() => {
          if (active) setReviewNotice('The linked MRP run could not be loaded.');
        });
      return () => {
        active = false;
      };
    }
    // The run ID in the URL owns selection, including Back/Forward and source links.
  }, [requestedRun, runs, loading]);

  const processAction = async (actionId: number) => {
    if (reviewingRef.current.has(actionId)) return;
    reviewingRef.current.add(actionId);
    setReviewingIds(new Set(reviewingRef.current));
    try {
      const result = await api.processMRPAction(actionId);
      setReviewedIds(previous => new Set(previous).add(actionId));
      setReviewNotice(
        result?.message ||
          'Marked reviewed. Create the required supply order or complete the recommended action separately.'
      );
      setRunActions(rows => rows.map(row => (row.id === actionId ? { ...row, is_processed: true } : row)));
      await loadData();
    } catch (err: any) {
      showToast('error', err.response?.data?.detail || 'Could not mark action reviewed');
    } finally {
      reviewingRef.current.delete(actionId);
      setReviewingIds(new Set(reviewingRef.current));
    }
  };

  if (loading) {
    return (
      <div className="space-y-4">
        <PageHeader title="Material Requirements Planning" />
        <SkeletonTable />
        <span className="sr-only">Loading material requirements</span>
      </div>
    );
  }

  const latestRun = runs[0];
  const skipRun = selectedRun ?? latestRun;
  const skipRunTotal = getTotalSkippedLines(skipRun);
  const selectedRunSkipTotal = getTotalSkippedLines(selectedRun);
  const firstRun = !loadError && runs.length === 0 && !shortages?.mrp_run_id;
  const shortageRunLabel = shortages?.mrp_run_number || (shortages?.mrp_run_id ? `#${shortages.mrp_run_id}` : 'not yet available');
  const totalShortages = shortages?.total_shortages ?? 0;
  const expediteCount = shortages?.expedite_count ?? 0;
  // Stable cross-link: action_ids surfaced in the Shortages panel, so a selected
  // run's actions can be flagged where they overlap (by id, never by name).
  const shortageActionIds = new Set((shortages?.shortages ?? []).map(s => s.action_id));

  return (
    <div className="space-y-4">
      {/* Header + Run MRP toolbar */}
      <PageHeader title="Material Requirements Planning" />
      <div className="flex flex-wrap items-end justify-between gap-3">
        <div className={firstRun ? 'card w-full space-y-4 p-5' : ''}>
        {firstRun && <div><h2 className="text-lg font-semibold">No shortage analysis yet</h2><p className="mt-1 text-sm text-slate-300">Choose a planning horizon and whether to include safety stock, then run MRP to calculate material shortages. Review the resulting recommendations before creating purchase or work order drafts.</p></div>}
        <div className="flex flex-wrap items-end gap-3">
          <div className="flex items-center gap-2">
            <label htmlFor="mrp-horizon-days" className="text-sm text-slate-300 whitespace-nowrap">
              Horizon (days)
            </label>
            <input
              id="mrp-horizon-days"
              type="number"
              aria-label="Horizon (days)"
              placeholder="7–365"
              value={horizonDays}
              onChange={e => setHorizonDays(parseInt(e.target.value))}
              className="input w-24 tabular-nums"
              min={7}
              max={365}
            />
          </div>
          <label className="flex items-center h-9">
            <input
              type="checkbox"
              aria-label="Safety Stock"
              checked={includeSafetyStock}
              onChange={e => setIncludeSafetyStock(e.target.checked)}
              className="mr-2"
            />
            <span className="text-sm">Safety Stock</span>
          </label>
          <button
            onClick={runMRP}
            disabled={!canPlan || runningMRP || !Number.isFinite(horizonDays) || horizonDays < 7 || horizonDays > 365}
            className="btn-primary btn-sm flex items-center"
          >
            {runningMRP ? (
              <>
                <div className="animate-spin h-4 w-4 border-2 border-white border-t-transparent rounded-full mr-2" />
                Running...
              </>
            ) : (
              <>
                <PlayIcon className="h-4 w-4 mr-1.5" />
                Run MRP
              </>
            )}
          </button>
        </div>
        </div>
      </div>

      {!canPlan && (
        <p className="text-sm text-slate-400">
          A planner, supervisor, or administrator can run MRP and create supply drafts.
        </p>
      )}
      {/* KPI strip */}
      {!firstRun && !loadError && <MiniStatStrip className={`grid grid-cols-2 ${skipRunTotal > 0 ? 'lg:grid-cols-6' : 'lg:grid-cols-5'} gap-2`}>
        <MiniStat
          icon={ExclamationTriangleIcon}
          iconBg={shortages == null ? 'bg-fd-raised' : totalShortages > 0 ? 'bg-fd-amber/15' : 'bg-fd-green/15'}
          iconColor={shortages == null ? 'text-fd-mute' : totalShortages > 0 ? 'text-fd-amber' : 'text-fd-green'}
          label="Total Shortages"
          value={shortages?.total_shortages ?? '—'}
          valueColor={shortages == null ? undefined : totalShortages > 0 ? 'text-fd-amber' : 'text-fd-green'}
          subtitle={shortages?.mrp_run_id ? `Run ${shortageRunLabel}` : 'No run yet'}
        />
        <MiniStat
          icon={BoltIcon}
          iconBg={shortages == null ? 'bg-fd-raised' : expediteCount > 0 ? 'bg-fd-red/15' : 'bg-fd-green/15'}
          iconColor={shortages == null ? 'text-fd-mute' : expediteCount > 0 ? 'text-fd-red' : 'text-fd-green'}
          label="Need Expedite"
          value={shortages?.expedite_count ?? '—'}
          valueColor={shortages == null ? undefined : expediteCount > 0 ? 'text-fd-red' : 'text-fd-green'}
        />
        <MiniStat
          icon={CubeIcon}
          iconBg="bg-fd-raised"
          iconColor="text-fd-mute"
          label="Parts Analyzed"
          value={latestRun?.total_parts_analyzed ?? '—'}
          subtitle={latestRun ? `Run ${latestRun.run_number || `#${latestRun.id}`}` : 'No runs yet'}
        />
        <MiniStat
          icon={ClipboardDocumentListIcon}
          iconBg="bg-fd-raised"
          iconColor="text-fd-mute"
          label="Requirements"
          value={latestRun?.total_requirements ?? '—'}
        />
        <MiniStat
          icon={WrenchScrewdriverIcon}
          iconBg="bg-fd-raised"
          iconColor="text-fd-mute"
          label="Actions"
          value={latestRun?.total_actions ?? '—'}
        />
        {skipRunTotal > 0 && skipRun && (
          <MiniStat
            icon={ArchiveBoxXMarkIcon}
            iconBg="bg-fd-amber/15"
            iconColor="text-fd-amber"
            label="Skipped: retired components"
            value={skipRunTotal}
            valueColor="text-fd-amber"
            subtitle={`Run ${skipRun.run_number || `#${skipRun.id}`}`}
          />
        )}
      </MiniStatStrip>}

      {!firstRun && <div className="card p-3 text-sm text-slate-300">
        Use Review supply draft to check the current shortage and create a linked PO or WO draft. Mark reviewed only
        records your review; it does not create supply. Counts and row quantities are snapshots from the selected MRP
        run.
        {reviewNotice && (
          <p role="status" className="mt-2 text-amber-300">
            {reviewNotice}
          </p>
        )}
      </div>}
      {/* Page-level load failure: surface an error + retry instead of a blank cockpit. */}
      {loadError && <ErrorState message="Could not load MRP runs and shortages." onRetry={loadData} />}

      {/* Cockpit grid: Shortages (wide) + Recent Runs (narrow), Run Details (wide) */}
      {!firstRun && <div className="grid grid-cols-1 lg:grid-cols-2 xl:grid-cols-12 gap-4 items-start">
        {/* Shortages */}
        {shortages && shortages.total_shortages > 0 && (
          <CockpitPanel
            title="Material Shortages"
            subtitle={`From run ${shortageRunLabel}`}
            className="xl:col-span-7"
            footer={`${shortages.shortages.length} shortages`}
            headerExtra={
              <span
                className={`inline-flex items-center gap-1 text-xs font-medium ${
                  shortages.expedite_count > 0 ? 'text-fd-red' : 'text-fd-amber'
                }`}
              >
                <ExclamationTriangleIcon className="h-4 w-4" />
                {shortages.expedite_count > 0 ? `${shortages.expedite_count} expedite` : 'review'}
              </span>
            }
          >
            {canPlan && (
              <div className="flex flex-wrap items-center gap-3 border-b border-fd-line p-3 text-sm">
                <span>Select up to 25 purchase recommendations to combine by supplier.</span>
                <button
                  className="btn-primary btn-sm"
                  disabled={!batchIds.length}
                  onClick={() => setOpenBatchIds([...batchIds])}
                >
                  Review {batchIds.length || ''} selected purchases
                </button>
                {batchIds.length > 0 && (
                  <button className="btn-secondary btn-sm" onClick={() => setBatchIds([])}>
                    Clear selection
                  </button>
                )}
              </div>
            )}
            <div className="divide-y divide-fd-line">
              {shortages.shortages.map(shortage => (
                <ActionRow
                  key={shortage.action_id}
                  data={{
                    actionId: shortage.action_id,
                    partId: shortage.part_id,
                    partNumber: shortage.part_number,
                    partName: shortage.part_name,
                    actionType: shortage.action_type,
                    quantity: shortage.quantity,
                    requiredDate: shortage.required_date,
                    orderByDate: shortage.order_by_date,
                    isProcessed: reviewedIds.has(shortage.action_id),
                    isExpedite: shortage.is_expedite,
                    supplyDraft: drafts[shortage.action_id] || shortage.supply_draft,
                  }}
                  onProcess={canPlan ? processAction : undefined}
                  onDraft={canPlan ? setDraftActionId : undefined}
                  pending={reviewingIds.has(shortage.action_id)}
                  selected={batchIds.includes(shortage.action_id)}
                  onSelect={
                    canPlan &&
                    (shortage.action_type === 'order' ||
                      ['purchased', 'raw_material', 'hardware', 'consumable'].includes(shortage.part_type || ''))
                      ? toggleBatch
                      : undefined
                  }
                />
              ))}
            </div>
          </CockpitPanel>
        )}

        {!loadError && !!shortages?.mrp_run_id && shortages.total_shortages === 0 && (
          <div className="card p-4 xl:col-span-7">
            <h2 className="font-semibold">No shortages in this run</h2>
            <p className="text-sm text-slate-400">
              Run {shortageRunLabel} has no material shortage recommendations. Review its planning horizon
              before placing new orders.
            </p>
          </div>
        )}
        {!loadError && !shortages?.mrp_run_id && (
          <div className="card p-4 xl:col-span-7">
            <h2 className="font-semibold">No shortage analysis yet</h2>
            <p className="text-sm text-slate-400">Run MRP to check material requirements for the selected horizon.</p>
          </div>
        )}
        {/* Recent Runs */}
        {runs.length > 0 && <CockpitPanel
          title="Recent MRP Runs"
          className="xl:col-span-5"
          footer={runs.length ? `${runs.length} runs` : undefined}
        >
          <div className="space-y-1.5">
            {runs.map(run => (
              <button
                key={run.id}
                aria-label={`View MRP run ${run.run_number}`}
                onClick={() => {
                  const next = new URLSearchParams(searchParams);
                  next.set('run', String(run.id));
                  next.delete('action');
                  setSearchParams(next);
                }}
                className={`w-full text-left p-2.5 rounded-sm border cursor-pointer transition-colors min-w-0 ${
                  selectedRun?.id === run.id
                    ? 'border-werco-primary bg-blue-500/10'
                    : 'border-fd-line hover:border-fd-line-bright'
                }`}
              >
                <div className="flex justify-between items-start gap-2">
                  <div className="min-w-0">
                    <div className="font-medium truncate">{run.run_number}</div>
                    <div className="text-xs text-slate-400 truncate">
                      {run.completed_at ? formatCentralDateTime(run.completed_at) : 'In progress...'}
                    </div>
                  </div>
                  <span
                    className={`flex-shrink-0 text-[10px] px-1.5 py-0.5 rounded-sm ${
                      run.status === 'complete'
                        ? 'bg-green-500/20 text-emerald-300'
                        : run.status === 'running'
                          ? 'bg-blue-500/20 text-blue-300'
                          : run.status === 'error'
                            ? 'bg-red-500/20 text-red-300'
                            : 'bg-slate-800/50 text-slate-100'
                    }`}
                  >
                    {run.status}
                  </span>
                </div>
                <div className="flex gap-3 mt-1.5 text-[11px] text-slate-400 tabular-nums">
                  <span>{run.total_parts_analyzed} parts</span>
                  <span>{run.total_requirements} reqs</span>
                  <span>{run.total_actions} actions</span>
                </div>
              </button>
            ))}
            {runs.length === 0 && (
              <EmptyState
                icon={BoltIcon}
                title="No MRP runs yet"
                description="Run MRP to analyze requirements and surface shortages."
                action={canPlan ? { label: 'Run MRP', onClick: runMRP } : undefined}
              />
            )}
          </div>
        </CockpitPanel>}

        {/* Run Details */}
        {runs.length > 0 && <CockpitPanel
          title={selectedRun ? `Actions — ${selectedRun.run_number}` : 'Run Details'}
          subtitle={selectedRun ? undefined : 'Select a run to view its actions'}
          className="xl:col-span-12"
          footer={selectedRun ? `${runActions.length} actions` : undefined}
        >
          {!selectedRun ? (
            <EmptyState
              icon={ClipboardDocumentListIcon}
              title="No run selected"
              description="Select a run from Recent MRP Runs to view its actions."
            />
          ) : actionsLoading ? (
            <p role="status" className="p-4">
              Loading actions for {selectedRun.run_number}…
            </p>
          ) : actionsError ? (
            <ErrorState message="Could not load actions for this run." onRetry={() => loadRunActions(selectedRun)} />
          ) : (
            <div className="divide-y divide-fd-line">
              {selectedRunSkipTotal > 0 && (
                <SkippedLinesSection
                  total={selectedRunSkipTotal}
                  lines={skippedLines}
                  loading={skippedLoading}
                  error={skippedError}
                  onRetry={() => loadSkippedLines(selectedRun)}
                />
              )}
              {runActions.map(action => (
                <ActionRow
                  key={action.id}
                  data={{
                    actionId: action.id,
                    partId: action.part_id,
                    partNumber: action.part?.part_number ?? '',
                    partName: action.part?.name ?? '',
                    actionType: action.action_type,
                    quantity: action.quantity,
                    requiredDate: action.required_date,
                    orderByDate: action.suggested_order_date,
                    isProcessed: action.is_processed || reviewedIds.has(action.id),
                    supplyDraft: drafts[action.id] || action.supply_draft,
                  }}
                  onProcess={canPlan ? processAction : undefined}
                  onDraft={canPlan ? setDraftActionId : undefined}
                  pending={reviewingIds.has(action.id)}
                  highlight={shortageActionIds.has(action.id) || Number(searchParams.get('action')) === action.id}
                />
              ))}
              {runActions.length === 0 && (
                <EmptyState
                  icon={CheckCircleIcon}
                  title="No actions in this run"
                  description="This MRP run produced no planning actions."
                />
              )}
            </div>
          )}
        </CockpitPanel>}
      </div>}
      {openBatchIds && (
        <MRPPurchaseBatchReview
          actionIds={openBatchIds}
          onClose={() => setOpenBatchIds(null)}
          onCreated={result => {
            setDrafts(previous => ({
              ...previous,
              ...Object.fromEntries(result.drafts.map(draft => [draft.action_id, draft])),
            }));
            setBatchIds([]);
            void loadData();
          }}
        />
      )}
      {draftActionId !== null && (
        <MRPSupplyReview
          key={draftActionId}
          actionId={draftActionId}
          onClose={() => setDraftActionId(null)}
          onCreated={draft => {
            setDrafts(previous => ({ ...previous, [draft.action_id]: draft }));
            void loadData();
          }}
        />
      )}
    </div>
  );
}
