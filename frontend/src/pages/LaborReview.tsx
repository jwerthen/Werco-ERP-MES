/**
 * Labor Review — see time entries by production day, approve them, and close a forgotten clock.
 *
 * Reads `GET /shop-floor/time-entries` (Admin / Manager / Supervisor / Quality; server-paged,
 * pure read). Filters live in URL params so a filtered view survives a reload and can be linked.
 * Row actions call the existing approve / unapprove verbs and the set-clock-out verb; all three
 * are server-gated (own entry, still clocked in, approved entry, stale version), so they are
 * NON-optimistic — a button shows its in-flight state and the list is re-read after the server
 * answers. Which buttons a row offers comes from the server's `can_*` fields, never a client
 * re-derivation.
 *
 * Labor AI (migration 137) adds, all additive to a pre-137 server:
 *  - a Review / Learned times tab switch (URL `tab`);
 *  - a view switch (URL `view`): Needs you (the default while Labor AI is on) / Ready to
 *    approve / All, counted by the server's `ai_counts` (effective verdicts, every page);
 *  - a "Labor AI" column with its verdict and templated explanation;
 *  - "Accept suggestion" for one-click suggestions (non-optimistic: it is the same
 *    set-clock-out verb, labelled `accepted_labor_ai_suggestion`), and the Close clock /
 *    Correct dialog pre-filled with the suggestion otherwise;
 *  - bulk approve over selected rows (Ready and All views), confirmed, one server
 *    transaction per item, refusals reported;
 *  - header strips: shadow mode, what it did lately, and a stale background sweep.
 *
 * Owner ruling B (2026-12-07): a row the server marks `backfill_detected` (recorded after the
 * work) carries a neutral "Backfill" badge in the Flags column. It is informational — such a
 * row is never in Needs you on that account — so it, like the routine Overlap / Back-entered
 * flags, does not tint the row.
 */
import React, { useCallback, useEffect, useMemo, useRef, useState } from 'react';
import { Link, useSearchParams } from 'react-router-dom';
import {
  ArrowDownTrayIcon,
  ClockIcon,
  CpuChipIcon,
  ExclamationTriangleIcon,
  FunnelIcon,
  XMarkIcon,
} from '@heroicons/react/24/outline';
import api from '../services/api';
import {
  Button,
  ConfirmDialog,
  DataTable,
  DataTableColumn,
  LoadingButton,
  StatusBadge,
  Tabs,
  buildCsv,
  useToast,
} from '../components/ui';
import {
  SET_CLOCK_OUT_REASON_MAX,
  SetClockOutDialog,
  describeHoursResult,
} from '../components/laborReview/SetClockOutDialog';
import type { SetClockOutTarget } from '../components/laborReview/SetClockOutDialog';
import { LaborAiVerdictCell, verdictSummary } from '../components/laborReview/LaborAiVerdictCell';
import { LearnedTimesPanel } from '../components/laborReview/LearnedTimesPanel';
import { BackfillBadge, backfillCsvText } from '../components/laborReview/BackfillBadge';
import { useAuth } from '../context/AuthContext';
import { usePermissions } from '../hooks/usePermissions';
import { canAccessPath } from '../utils/routeAccess';
import { apiErrorDetail } from '../utils/apiError';
import { formatCentralDate, formatCentralDateTime, formatCentralTime, getCentralDateStamp } from '../utils/centralTime';
import { formatOperationLabel, hasOperationNumber } from '../utils/operationLabel';
import type { WorkCenter } from '../types';
import {
  LABOR_REVIEW_FLAGS,
  type LaborReviewEntry,
  type LaborReviewFlag,
  type LaborReviewListParams,
  type LaborReviewListResponse,
  type SetClockOutResponse,
} from '../types/laborReview';
import {
  LABOR_AI_VERDICTS,
  type BulkApproveResponse,
  type LaborAiActivityFilter,
  type LaborAiPreview,
  type LaborAiSummary,
  type LaborAiVerdict,
  type LaborReviewView,
} from '../types/laborAi';

export const LABOR_REVIEW_PAGE_SIZE = 50;
/** Page size for the CSV export's walk over every page of the filtered result. */
const EXPORT_PAGE_SIZE = 200;
/** Stop the export after this many pages (10,000 rows) rather than walk forever. */
const EXPORT_MAX_PAGES = 50;

export const FLAG_LABELS: Record<LaborReviewFlag, string> = {
  open_past_shift_end: 'Open past shift end',
  long_entry: 'Long entry',
  overlap: 'Overlap',
  open_on_closed_work: 'Open on closed work',
  long_zero_pieces: 'Long, zero pieces',
  backfill: 'Back-entered',
};

function flagDescription(flag: LaborReviewFlag, data: LaborReviewListResponse | null): string {
  const longHours = data?.long_entry_hours ?? 12;
  const zeroHours = data?.long_zero_pieces_hours ?? 4;
  switch (flag) {
    case 'open_past_shift_end':
      return 'Still clocked in after the shift it started in ended.';
    case 'long_entry':
      return `Longer than ${longHours} hours.`;
    case 'overlap':
      return 'The same person has another labor entry open at the same time. Routine, not a problem on its own.';
    case 'open_on_closed_work':
      return 'Still clocked in on a completed operation or a finished work order.';
    case 'long_zero_pieces':
      return `A run or rework entry of ${zeroHours} hours or more with no pieces and no scrap.`;
    case 'backfill':
      return 'A paper back-entry or an import. Shown for context, not counted by "Flagged only".';
    default:
      return '';
  }
}

const FLAG_CHIP_CLASS: Record<LaborReviewFlag, string> = {
  open_past_shift_end: 'border-fd-red/50 bg-fd-red/10 text-red-200',
  open_on_closed_work: 'border-fd-red/50 bg-fd-red/10 text-red-200',
  long_entry: 'border-fd-amber/50 bg-fd-amber/10 text-amber-200',
  // Routine (owner ruling 2026-12-07): neutral, like back-entered, and not counted by "Flagged only".
  overlap: 'border-fd-line bg-slate-800/60 text-slate-300',
  long_zero_pieces: 'border-fd-amber/50 bg-fd-amber/10 text-amber-200',
  backfill: 'border-fd-line bg-slate-800/60 text-slate-300',
};

/**
 * Flags shown for context but never a problem on their own — the server's
 * `INFORMATIONAL_FLAGS` (`labor_review_service.py`): "Flagged only" ignores them, and so
 * does the row tint.
 */
export const INFORMATIONAL_FLAGS: ReadonlySet<LaborReviewFlag> = new Set<LaborReviewFlag>(['overlap', 'backfill']);

export const hasProblemFlag = (flags: readonly LaborReviewFlag[]): boolean =>
  flags.some(flag => !INFORMATIONAL_FLAGS.has(flag));

const ENTRY_TYPE_LABELS: Record<string, string> = {
  setup: 'Setup',
  run: 'Run',
  rework: 'Rework',
  inspection: 'Inspection',
  downtime: 'Downtime',
  break: 'Break',
};

const entryTypeLabel = (value: string | null) => (value ? (ENTRY_TYPE_LABELS[value] ?? value) : '—');

const isFlag = (value: string | null): value is LaborReviewFlag =>
  !!value && (LABOR_REVIEW_FLAGS as readonly string[]).includes(value);

const positiveInt = (value: string | null): number | undefined => {
  if (!value) return undefined;
  const parsed = Number(value);
  return Number.isInteger(parsed) && parsed > 0 ? parsed : undefined;
};

const ISO_DATE = /^\d{4}-\d{2}-\d{2}$/;
const isoDateOrUndefined = (value: string | null) => (value && ISO_DATE.test(value) ? value : undefined);

const isView = (value: string | null): value is LaborReviewView =>
  value === 'all' || value === 'needs_you' || value === 'ready';

const isVerdict = (value: string | null): value is LaborAiVerdict =>
  !!value && (LABOR_AI_VERDICTS as readonly string[]).includes(value);

const isActivityFilter = (value: string | null): value is LaborAiActivityFilter =>
  value === 'closed' || value === 'approved';

/** The view named in the URL, or null when the URL leaves it to the page's default. */
export function viewFromSearch(search: URLSearchParams): LaborReviewView | null {
  const view = search.get('view');
  return isView(view) ? view : null;
}

/** "Labor AI suggestion: {explanation}", within the set-clock-out reason limit. */
export function acceptReason(explanation: string | null | undefined): string {
  return `Labor AI suggestion: ${(explanation ?? '').trim()}`.slice(0, SET_CLOCK_OUT_REASON_MAX).trim();
}

/** Read the list query from the URL. Unknown or malformed values are ignored, never sent. */
export function paramsFromSearch(search: URLSearchParams): LaborReviewListParams {
  const params: LaborReviewListParams = { page_size: LABOR_REVIEW_PAGE_SIZE };
  const start = isoDateOrUndefined(search.get('start_date'));
  const end = isoDateOrUndefined(search.get('end_date'));
  if (start) params.start_date = start;
  if (end) params.end_date = end;
  const status = search.get('status');
  if (status === 'open' || status === 'closed') params.status = status;
  const approved = search.get('approved');
  if (approved === 'true') params.approved = true;
  if (approved === 'false') params.approved = false;
  const flag = search.get('flag');
  if (isFlag(flag)) params.flag = flag;
  if (search.get('flagged_only') === 'true') params.flagged_only = true;
  const userId = positiveInt(search.get('user_id'));
  if (userId) params.user_id = userId;
  const workCenterId = positiveInt(search.get('work_center_id'));
  if (workCenterId) params.work_center_id = workCenterId;
  const workOrderId = positiveInt(search.get('work_order_id'));
  if (workOrderId) params.work_order_id = workOrderId;
  // `all` is the server's default, so it is never sent (a pre-137 server never sees `view`).
  const view = viewFromSearch(search);
  if (view && view !== 'all') params.view = view;
  const aiVerdict = search.get('ai_verdict');
  if (isVerdict(aiVerdict)) params.ai_verdict = aiVerdict;
  const laborAi = search.get('labor_ai');
  if (isActivityFilter(laborAi)) params.labor_ai = laborAi;
  params.page = positiveInt(search.get('page')) ?? 1;
  return params;
}

const VIEW_LABELS: Record<LaborReviewView, string> = {
  needs_you: 'Needs you',
  ready: 'Ready to approve',
  all: 'All',
};

/** The roles GET /labor-ai/preview admits (the shadow strip's "right now" numbers). */
const PREVIEW_ROLES = new Set(['admin', 'manager', 'platform_admin']);

/** The bulk-approve result as one toast: success, warning (any refused) or info. */
export function describeBulkResult(response: BulkApproveResponse): {
  kind: 'success' | 'warning' | 'info';
  text: string;
} {
  const refused = response.results.filter(result => result.outcome === 'refused');
  const approvedText = `Approved ${response.approved} ${response.approved === 1 ? 'entry' : 'entries'}.`;
  if (refused.length === 0) {
    return response.approved > 0
      ? { kind: 'success', text: approvedText }
      : { kind: 'info', text: 'Those entries were already approved. Nothing changed.' };
  }
  const details = refused
    .slice(0, 3)
    .map(result => `#${result.id}: ${result.detail || `refused (${result.status_code})`}`)
    .join(' ');
  const more = refused.length > 3 ? ` …and ${refused.length - 3} more.` : '';
  return {
    kind: 'warning',
    text: `${approvedText} ${refused.length} refused — ${details}${more}`,
  };
}

const hoursText = (entry: LaborReviewEntry) => {
  const hours = entry.duration_hours ?? entry.elapsed_hours;
  return Number.isFinite(hours) ? hours.toFixed(2) : '—';
};

const jobLabel = (entry: LaborReviewEntry) =>
  [
    entry.work_order_number,
    hasOperationNumber(entry.operation_number) ? formatOperationLabel(entry.operation_number) : null,
    entry.operation_name,
  ]
    .filter(Boolean)
    .join(' · ');

/**
 * Review-table cell padding: tighter than DataTable's dense `px-3` so every column fits the
 * screen beside the sidebar. `!` because both classes land on the same cell.
 */
const TIGHT = '!px-2';

/** Work center gets its own column only on a wide screen; narrower, it folds into the Job cell. */
const WIDE_ONLY = 'hidden min-[1400px]:table-cell';

/**
 * Row action buttons: 24px tall (the WCAG 2.2 minimum target), not the 44px touch target
 * `.btn` sets, stacked in a narrow column so a row stays two text lines tall. Desktop review
 * screen; the floor's touch surfaces keep the full-size buttons.
 */
const ROW_BUTTON = '!min-h-6 !px-2 !py-0.5 !text-[10px] w-full whitespace-nowrap';

const employeeLabel = (entry: LaborReviewEntry) => entry.employee_name || `User #${entry.user_id}`;

/**
 * A clock time for the compact Clock column: the bare time when it falls on the entry's
 * production day (shown on the line below), otherwise "Nov 26, 6:00 AM" so a shift that
 * crosses midnight never reads as the same day.
 */
export function clockTimeText(value: string, productionDay: string | null | undefined): string {
  if (productionDay && getCentralDateStamp(value) === productionDay) return formatCentralTime(value);
  return formatCentralDateTime(value, { year: undefined });
}

/**
 * The two-line cell the Review table uses: a primary line over a secondary one, each cut off
 * with an ellipsis rather than wrapped, so rows stay short and no column pushes the table past
 * the screen. Paired with `DataTable fixedLayout`.
 */
function StackedCell({
  primary,
  secondary,
  title,
}: {
  primary: React.ReactNode;
  secondary?: React.ReactNode;
  title?: string;
}) {
  return (
    <div className="min-w-0" title={title}>
      <div className="truncate whitespace-nowrap leading-5">{primary}</div>
      {secondary !== undefined && secondary !== null && secondary !== '' && (
        <div className="truncate whitespace-nowrap text-xs leading-4 text-slate-400">{secondary}</div>
      )}
    </div>
  );
}

export function toClockOutTarget(entry: LaborReviewEntry): SetClockOutTarget {
  return {
    id: entry.id,
    version: entry.version,
    employeeName: employeeLabel(entry),
    clockIn: entry.clock_in,
    clockOut: entry.clock_out,
    shiftEnd: entry.shift_end,
    jobLabel: jobLabel(entry) || null,
  };
}

function FlagChips({ entry, data }: { entry: LaborReviewEntry; data: LaborReviewListResponse | null }) {
  const { flags } = entry;
  if (flags.length === 0 && entry.backfill_detected !== true) return <span className="text-slate-500">—</span>;
  return (
    <div className="flex min-w-0 flex-wrap gap-1">
      <BackfillBadge entry={entry} />
      {flags.map(flag => (
        <span
          key={flag}
          title={flagDescription(flag, data)}
          className={`inline-block max-w-full truncate whitespace-nowrap rounded-sm border px-1.5 py-0.5 text-[11px] font-medium ${FLAG_CHIP_CLASS[flag]}`}
        >
          {FLAG_LABELS[flag]}
        </span>
      ))}
    </div>
  );
}

export default function LaborReview() {
  const [searchParams, setSearchParams] = useSearchParams();
  const { user } = useAuth();
  const { can } = usePermissions();
  const { showToast } = useToast();

  const activeTab = searchParams.get('tab') === 'learned' ? 'learned' : 'review';
  const explicitView = viewFromSearch(searchParams);
  /**
   * Whether Labor AI is on, as the server last said — decides the DEFAULT view when the
   * URL names none. Unknown (null) until the first response: the first read goes out as
   * `all` (what a pre-137 server serves anyway); when that response says Labor AI is on,
   * the page switches to Needs you before showing anything.
   */
  const [laborAiOn, setLaborAiOn] = useState<boolean | null>(null);
  const laborAiOnRef = useRef<boolean | null>(null);
  laborAiOnRef.current = laborAiOn;
  const effectiveView: LaborReviewView = explicitView ?? (laborAiOn ? 'needs_you' : 'all');

  const query = useMemo(() => {
    const params = paramsFromSearch(searchParams);
    if (!explicitView && effectiveView !== 'all') params.view = effectiveView;
    return params;
  }, [searchParams, explicitView, effectiveView]);
  const queryKey = JSON.stringify(query);

  const [data, setData] = useState<LaborReviewListResponse | null>(null);
  const [loading, setLoading] = useState(true);
  const [loadError, setLoadError] = useState<string | null>(null);
  const [workCenters, setWorkCenters] = useState<WorkCenter[]>([]);
  const [pendingAction, setPendingAction] = useState<{
    id: number;
    kind: 'approve' | 'unapprove' | 'accept';
  } | null>(null);
  const [clockTarget, setClockTarget] = useState<{
    target: SetClockOutTarget;
    suggestedClockOut: string | null;
    suggestedReason: string | null;
  } | null>(null);
  const [exporting, setExporting] = useState(false);
  /** Bulk-approve selection: entry id → the version it was selected at. */
  const [selected, setSelected] = useState<Map<number, number>>(() => new Map());
  const [bulkConfirmOpen, setBulkConfirmOpen] = useState(false);
  const [bulkPending, setBulkPending] = useState(false);
  const [summary, setSummary] = useState<LaborAiSummary | null>(null);
  const [preview, setPreview] = useState<LaborAiPreview | null>(null);
  const [stripsSeq, setStripsSeq] = useState(0);
  const requestSeq = useRef(0);

  const load = useCallback(async (params: LaborReviewListParams, resolveDefaultView: boolean) => {
    const seq = ++requestSeq.current;
    let switchingView = false;
    setLoading(true);
    setLoadError(null);
    try {
      const response = await api.listLaborReviewEntries(params);
      if (seq !== requestSeq.current) return;
      const enabled = response.labor_ai_enabled === true;
      if (resolveDefaultView && laborAiOnRef.current !== enabled) {
        // The default view depends on this answer: switch first, show the right list next.
        setLaborAiOn(enabled);
        if (enabled !== (params.view === 'needs_you')) {
          switchingView = true;
          return;
        }
      }
      setData(response);
    } catch (err) {
      if (seq !== requestSeq.current) return;
      setLoadError(apiErrorDetail(err, 'Could not load time entries.'));
    } finally {
      if (seq === requestSeq.current && !switchingView) setLoading(false);
    }
  }, []);

  useEffect(() => {
    if (activeTab !== 'review') return;
    void load(JSON.parse(queryKey) as LaborReviewListParams, explicitView === null);
  }, [load, queryKey, explicitView, activeTab]);

  // The selection never survives a page, filter or view change: it would approve rows the
  // person can no longer see.
  useEffect(() => {
    setSelected(new Map());
  }, [queryKey]);

  // After a re-read, keep only rows that are still on the page and still approvable.
  useEffect(() => {
    if (!data) return;
    setSelected(prev => {
      if (prev.size === 0) return prev;
      const next = new Map<number, number>();
      data.items.forEach(entry => {
        if (entry.can_approve && prev.has(entry.id)) next.set(entry.id, prev.get(entry.id) as number);
      });
      return next.size === prev.size ? prev : next;
    });
  }, [data]);

  const laborAiEnabled = data?.labor_ai_enabled === true;
  const laborAiAware = !!data && data.labor_ai_enabled !== undefined;
  const autoApprove = data?.labor_ai_auto_approve === true;
  const autoClose = data?.labor_ai_auto_close === true;
  const canPreview = !!user && (user.is_superuser === true || PREVIEW_ROLES.has(String(user.role)));

  // Header-strip numbers: the summary (every labor-review role) and, for the roles the
  // preview admits, what Labor AI would do right now. Both are pure reads; a failure only
  // drops the numbers from the strip.
  useEffect(() => {
    if (!laborAiEnabled) {
      setSummary(null);
      setPreview(null);
      return undefined;
    }
    let cancelled = false;
    api
      .getLaborAiSummary()
      .then(result => {
        if (!cancelled) setSummary(result);
      })
      .catch(() => {
        if (!cancelled) setSummary(null);
      });
    if (canPreview && (!autoClose || !autoApprove)) {
      api
        .getLaborAiPreview()
        .then(result => {
          if (!cancelled) setPreview(result);
        })
        .catch(() => {
          if (!cancelled) setPreview(null);
        });
    } else {
      setPreview(null);
    }
    return () => {
      cancelled = true;
    };
  }, [laborAiEnabled, autoClose, autoApprove, canPreview, stripsSeq]);

  useEffect(() => {
    let cancelled = false;
    api
      .getWorkCenters(false)
      .then(list => {
        if (!cancelled) setWorkCenters(list);
      })
      .catch(() => {
        // The work-center filter is a convenience; the list still works without it.
      });
    return () => {
      cancelled = true;
    };
  }, []);

  const reload = useCallback(() => {
    setStripsSeq(value => value + 1);
    return load(query, false);
  }, [load, query]);

  /** Change URL params; any filter change returns to page 1 unless the page itself is the change. */
  const updateParams = useCallback(
    (changes: Record<string, string | null>) => {
      setSearchParams(
        prev => {
          const next = new URLSearchParams(prev);
          Object.entries(changes).forEach(([key, value]) => {
            if (value === null || value === '') next.delete(key);
            else next.set(key, value);
          });
          if (!('page' in changes) && !('tab' in changes)) next.delete('page');
          return next;
        },
        { replace: true }
      );
    },
    [setSearchParams]
  );

  const runApproval = useCallback(
    async (entry: LaborReviewEntry, kind: 'approve' | 'unapprove') => {
      setPendingAction({ id: entry.id, kind });
      try {
        // The row's version: the server refuses 409 if the entry (its hours) changed since
        // this list was read, so an approval never lands on hours the approver did not see.
        if (kind === 'approve') await api.approveTimeEntry(entry.id, entry.version);
        else await api.unapproveTimeEntry(entry.id, entry.version);
        showToast(
          'success',
          kind === 'approve'
            ? `Approved ${employeeLabel(entry)}'s time entry.`
            : `Cleared the approval on ${employeeLabel(entry)}'s time entry.`
        );
        await reload();
      } catch (err) {
        showToast(
          'error',
          apiErrorDetail(err, kind === 'approve' ? 'Could not approve.' : 'Could not clear the approval.')
        );
        // A 409 (stale version, still clocked in) means the row on screen is out of date.
        await reload();
      } finally {
        setPendingAction(null);
      }
    },
    [reload, showToast]
  );

  const handleClockSaved = useCallback(
    (response: SetClockOutResponse) => {
      setClockTarget(null);
      if (!response.changed) {
        showToast('info', 'That is already the clock-out on this entry. Nothing was changed.');
      } else {
        const hoursNote = describeHoursResult(response.hours);
        const base = `Clock-out set for ${employeeLabel(response.entry)}.`;
        if (hoursNote?.warn) showToast('warning', `${base} ${hoursNote.text}`);
        else showToast('success', hoursNote ? `${base} ${hoursNote.text}` : base);
      }
      void reload();
    },
    [reload, showToast]
  );

  /**
   * "Accept suggestion": the ordinary set-clock-out verb at Labor AI's suggested time, as
   * the signed-in person, labelled for the ledger. Server-gated (approved, stale, own
   * entry), so NON-optimistic: the row shows its in-flight state and the list is re-read.
   */
  const acceptSuggestion = useCallback(
    async (entry: LaborReviewEntry) => {
      const assessment = entry.labor_ai;
      if (!assessment?.suggested_clock_out) return;
      setPendingAction({ id: entry.id, kind: 'accept' });
      try {
        const response = await api.setTimeEntryClockOut(entry.id, {
          clock_out: assessment.suggested_clock_out,
          reason: acceptReason(assessment.explanation),
          version: entry.version,
          accepted_labor_ai_suggestion: true,
        });
        handleClockSaved(response);
      } catch (err) {
        // 409 (approved meanwhile — possibly by Labor AI — or stale) / 422: verbatim.
        showToast('error', apiErrorDetail(err, 'Could not apply the suggestion.'));
        await reload();
      } finally {
        setPendingAction(null);
      }
    },
    [handleClockSaved, reload, showToast]
  );

  const openClockDialog = useCallback((entry: LaborReviewEntry) => {
    const suggestion = entry.labor_ai?.suggested_clock_out ?? null;
    setClockTarget({
      target: toClockOutTarget(entry),
      suggestedClockOut: suggestion,
      suggestedReason: suggestion ? acceptReason(entry.labor_ai?.explanation) : null,
    });
  }, []);

  const runBulkApprove = useCallback(async () => {
    const items = Array.from(selected.entries()).map(([id, version]) => ({ id, version }));
    if (items.length === 0) return;
    setBulkPending(true);
    try {
      const response = await api.bulkApproveTimeEntries(items);
      const { kind, text } = describeBulkResult(response);
      showToast(kind, text);
    } catch (err) {
      showToast('error', apiErrorDetail(err, 'Could not approve the selected entries.'));
    } finally {
      setBulkPending(false);
      setBulkConfirmOpen(false);
      setSelected(new Map());
      await reload();
    }
  }, [reload, selected, showToast]);

  const selectionKeys = useMemo(() => new Set<number>(selected.keys()), [selected]);
  const handleSelectionChange = useCallback(
    (keys: Set<string | number>) => {
      const versions = new Map((data?.items ?? []).map(entry => [entry.id, entry.version] as const));
      const next = new Map<number, number>();
      keys.forEach(key => {
        const id = Number(key);
        const version = selected.get(id) ?? versions.get(id);
        if (version !== undefined) next.set(id, version);
      });
      setSelected(next);
    },
    [data?.items, selected]
  );
  const selectable = laborAiAware && (effectiveView === 'ready' || effectiveView === 'all');

  const canOpenWorkOrder = useCallback((id: number) => canAccessPath(`/work-orders/${id}`, can), [can]);

  const columns = useMemo<Array<DataTableColumn<LaborReviewEntry>>>(
    () => [
      {
        key: 'employee',
        header: 'Employee',
        headerClassName: `w-[7rem] ${TIGHT}`,
        className: TIGHT,
        sortable: false,
        accessor: entry => employeeLabel(entry),
        csv: entry => (entry.employee_id ? `${employeeLabel(entry)} (${entry.employee_id})` : employeeLabel(entry)),
        render: entry => (
          <div className="min-w-0">
            <div className="flex min-w-0 items-center gap-1 leading-5">
              <span className="truncate font-medium text-slate-200" title={employeeLabel(entry)}>
                {employeeLabel(entry)}
              </span>
              {query.user_id !== entry.user_id && (
                <button
                  type="button"
                  onClick={() => updateParams({ user_id: String(entry.user_id) })}
                  className="shrink-0 rounded-sm p-0.5 text-slate-500 hover:bg-slate-800 hover:text-slate-200"
                  aria-label={`Show only ${employeeLabel(entry)}'s entries`}
                  title="Show only this person's entries"
                >
                  <FunnelIcon className="h-3.5 w-3.5" />
                </button>
              )}
            </div>
            {entry.employee_id && (
              <div className="truncate font-mono text-xs leading-4 text-slate-400">{entry.employee_id}</div>
            )}
          </div>
        ),
      },
      {
        key: 'job',
        header: 'Job',
        headerClassName: `w-[9.5rem] min-[1400px]:w-[10rem] ${TIGHT}`,
        className: TIGHT,
        sortable: false,
        accessor: entry => jobLabel(entry),
        csv: entry => jobLabel(entry),
        render: entry => {
          const operationText = [
            hasOperationNumber(entry.operation_number) ? formatOperationLabel(entry.operation_number) : null,
            entry.operation_name,
          ]
            .filter(Boolean)
            .join(' · ');
          return (
            <StackedCell
              // The hover text carries the folded work center and type too: below 1400px they
              // ride the truncated second line and can be cut off.
              title={
                [jobLabel(entry), entry.work_center_name, entry.entry_type ? entryTypeLabel(entry.entry_type) : null]
                  .filter(Boolean)
                  .join(' · ') || undefined
              }
              primary={
                entry.work_order_id && entry.work_order_number ? (
                  canOpenWorkOrder(entry.work_order_id) ? (
                    <Link
                      to={`/work-orders/${entry.work_order_id}`}
                      className="font-semibold text-fd-link hover:text-sky-200"
                    >
                      {entry.work_order_number}
                    </Link>
                  ) : (
                    <span className="font-semibold text-slate-300">{entry.work_order_number}</span>
                  )
                ) : (
                  <span className="text-slate-500">No work order</span>
                )
              }
              secondary={
                <>
                  {operationText}
                  {/* Below 1400px the Work center column folds in here. */}
                  {(entry.work_center_name || entry.entry_type) && (
                    <span className="min-[1400px]:hidden">
                      {operationText ? ' · ' : ''}
                      {[entry.work_center_name, entryTypeLabel(entry.entry_type)].filter(Boolean).join(' · ')}
                    </span>
                  )}
                </>
              }
            />
          );
        },
      },
      {
        // Work center over entry type; the CSV keeps one field per column.
        key: 'work_center',
        header: 'Work center',
        headerClassName: `w-[6.5rem] ${TIGHT} ${WIDE_ONLY}`,
        className: `${TIGHT} ${WIDE_ONLY}`,
        sortable: false,
        accessor: entry => entry.work_center_name ?? '',
        csvColumns: [
          { header: 'Work center', value: entry => entry.work_center_name ?? '' },
          { header: 'Type', value: entry => entryTypeLabel(entry.entry_type) },
        ],
        render: entry => (
          <StackedCell
            title={[entry.work_center_name, entryTypeLabel(entry.entry_type)].filter(Boolean).join(' · ')}
            primary={entry.work_center_name || <span className="text-slate-500">—</span>}
            secondary={entryTypeLabel(entry.entry_type)}
          />
        ),
      },
      {
        // Clock in – clock out over the production day and shift; the CSV keeps both stamps.
        key: 'clock_in',
        header: 'Clock in – out',
        headerClassName: `w-[10rem] ${TIGHT}`,
        className: TIGHT,
        sortable: false,
        accessor: entry => entry.clock_in,
        csvColumns: [
          { header: 'Clock in', value: entry => formatCentralDateTime(entry.clock_in) },
          {
            header: 'Clock out',
            value: entry => (entry.clock_out ? formatCentralDateTime(entry.clock_out) : 'Clocked in'),
          },
        ],
        render: entry => (
          <StackedCell
            title={`${formatCentralDateTime(entry.clock_in)} – ${
              entry.clock_out ? formatCentralDateTime(entry.clock_out) : 'still clocked in'
            }`}
            primary={
              <span className="text-[13px] tabular-nums">
                {clockTimeText(entry.clock_in, entry.production_day)}
                <span className="text-slate-500"> – </span>
                {entry.clock_out ? (
                  clockTimeText(entry.clock_out, entry.production_day)
                ) : (
                  <span className="font-medium text-amber-200">Clocked in</span>
                )}
              </span>
            }
            secondary={`${formatCentralDate(entry.production_day, { year: undefined })}${entry.shift_name ? ` · ${entry.shift_name}` : ''}`}
          />
        ),
      },
      {
        // Hours over good / scrap; the CSV keeps both columns.
        key: 'hours',
        header: 'Hours',
        headerClassName: `w-[4.5rem] ${TIGHT}`,
        className: TIGHT,
        align: 'right',
        sortable: false,
        accessor: entry => entry.duration_hours ?? entry.elapsed_hours,
        csvColumns: [
          { header: 'Hours', value: entry => hoursText(entry) },
          { header: 'Good / scrap', value: entry => `${entry.quantity_produced} / ${entry.quantity_scrapped}` },
        ],
        render: entry => (
          <div className="min-w-0 tabular-nums">
            <div
              className="truncate whitespace-nowrap leading-5"
              title={entry.is_open ? 'Elapsed so far; the entry is still open' : undefined}
            >
              <span className={entry.is_open ? 'text-amber-200' : undefined}>{hoursText(entry)}</span>
              {entry.is_open && <span className="sr-only"> so far</span>}
            </div>
            <div
              className="truncate whitespace-nowrap text-xs leading-4 text-slate-400"
              title={`${entry.quantity_produced} good / ${entry.quantity_scrapped} scrap`}
            >
              <span className="sr-only">Good </span>
              {entry.quantity_produced}
              <span className="text-slate-500"> / </span>
              <span className="sr-only">scrap </span>
              <span className={entry.quantity_scrapped > 0 ? 'text-red-300' : undefined}>
                {entry.quantity_scrapped}
              </span>
            </div>
          </div>
        ),
      },
      {
        key: 'flags',
        header: 'Flags',
        headerClassName: `w-[7rem] ${TIGHT}`,
        className: TIGHT,
        sortable: false,
        accessor: entry => entry.flags.map(flag => FLAG_LABELS[flag] ?? flag).join('; '),
        // Two CSV columns: the review flags verbatim, and the derived Backfill badge beside them.
        csvColumns: [
          { header: 'Flags', value: entry => entry.flags.map(flag => FLAG_LABELS[flag] ?? flag).join('; ') },
          { header: 'Backfill', value: entry => backfillCsvText(entry) },
        ],
        render: entry => <FlagChips entry={entry} data={data} />,
      },
      ...(laborAiAware
        ? [
            {
              key: 'labor_ai',
              header: 'Labor AI',
              headerClassName: TIGHT,
              className: TIGHT,
              sortable: false,
              accessor: (entry: LaborReviewEntry) => verdictSummary(entry.labor_ai),
              csv: (entry: LaborReviewEntry) => {
                const parts = [verdictSummary(entry.labor_ai)];
                if (entry.clock_out_source === 'labor_ai') parts.push('Closed by Labor AI (estimated)');
                if (entry.approval_source === 'labor_ai') parts.push('Approved by Labor AI');
                return parts.filter(Boolean).join('; ');
              },
              render: (entry: LaborReviewEntry) => <LaborAiVerdictCell entry={entry} />,
            } satisfies DataTableColumn<LaborReviewEntry>,
          ]
        : []),
      {
        // Approval status and the row's actions share one column so the table fits the screen.
        // An Approve button already says "unapproved", so that badge is then for screen readers
        // only. The CSV keeps the approval text; no action is exported.
        key: 'approval',
        header: 'Approval',
        headerClassName: `w-[7.5rem] ${TIGHT}`,
        className: TIGHT,
        sortable: false,
        accessor: entry => (entry.approved ? 'Approved' : 'Unapproved'),
        csv: entry =>
          entry.approved
            ? `Approved ${formatCentralDateTime(entry.approved)}${entry.approved_by_name ? ` by ${entry.approved_by_name}` : ''}`
            : 'Unapproved',
        render: entry => {
          const busy = pendingAction?.id === entry.id;
          const own = user?.id === entry.user_id;
          const assessment = entry.labor_ai;
          const canAccept = !!assessment?.one_click && !!assessment.suggested_clock_out && entry.can_set_clock_out;
          const approvedTitle = entry.approved
            ? `Approved ${formatCentralDateTime(entry.approved)}${entry.approved_by_name ? ` by ${entry.approved_by_name}` : ''}`
            : undefined;
          return (
            <div className="flex min-w-0 flex-col items-stretch gap-1">
              {entry.approved ? (
                <div className="min-w-0" title={approvedTitle}>
                  <StatusBadge status="approved" />
                  <div className="mt-0.5 truncate whitespace-nowrap text-[11px] text-slate-400">
                    {entry.approved_by_name ? `${entry.approved_by_name} · ` : ''}
                    {formatCentralDateTime(entry.approved, { year: undefined })}
                  </div>
                </div>
              ) : entry.can_approve ? (
                <span className="sr-only">
                  <StatusBadge status="unapproved" />
                </span>
              ) : (
                <div>
                  <StatusBadge status="unapproved" />
                </div>
              )}
              {canAccept && assessment?.suggested_clock_out && (
                <LoadingButton
                  size="sm"
                  variant="primary"
                  loading={busy && pendingAction?.kind === 'accept'}
                  className={ROW_BUTTON}
                  disabled={busy}
                  onClick={() => void acceptSuggestion(entry)}
                  aria-label={`Accept Labor AI suggestion for ${employeeLabel(entry)}: clock out at ${formatCentralDateTime(
                    assessment.suggested_clock_out
                  )}`}
                  title={`Set the clock-out to ${formatCentralDateTime(assessment.suggested_clock_out)}`}
                >
                  Accept
                </LoadingButton>
              )}
              {entry.can_approve && (
                <LoadingButton
                  size="sm"
                  variant="primary"
                  loading={busy && pendingAction?.kind === 'approve'}
                  className={ROW_BUTTON}
                  disabled={busy}
                  onClick={() => void runApproval(entry, 'approve')}
                  aria-label={`Approve ${employeeLabel(entry)}'s entry`}
                >
                  Approve
                </LoadingButton>
              )}
              {entry.can_unapprove && (
                <LoadingButton
                  size="sm"
                  variant="secondary"
                  loading={busy && pendingAction?.kind === 'unapprove'}
                  className={ROW_BUTTON}
                  disabled={busy}
                  onClick={() => void runApproval(entry, 'unapprove')}
                  aria-label={`Clear approval on ${employeeLabel(entry)}'s entry`}
                >
                  Unapprove
                </LoadingButton>
              )}
              {entry.can_set_clock_out && (
                <LoadingButton
                  size="sm"
                  variant={entry.is_open ? 'danger' : 'ghost'}
                  className={ROW_BUTTON}
                  disabled={busy}
                  onClick={() => openClockDialog(entry)}
                  aria-label={`${entry.is_open ? 'Close clock for' : 'Correct clock-out for'} ${employeeLabel(entry)}`}
                >
                  {entry.is_open ? 'Close clock' : 'Correct'}
                </LoadingButton>
              )}
              {own && <span className="text-[11px] text-slate-500">Your entry</span>}
              {!own && entry.is_open && !entry.can_approve && !entry.approved && !entry.can_set_clock_out && (
                <span className="text-[11px] text-slate-500">Still clocked in</span>
              )}
            </div>
          );
        },
      },
    ],
    [
      acceptSuggestion,
      canOpenWorkOrder,
      data,
      laborAiAware,
      openClockDialog,
      pendingAction,
      query.user_id,
      runApproval,
      updateParams,
      user?.id,
    ]
  );

  const handleExport = useCallback(async () => {
    setExporting(true);
    try {
      const rows: LaborReviewEntry[] = [];
      let page = 1;
      let truncated = false;
      for (;;) {
        const response = await api.listLaborReviewEntries({ ...query, page, page_size: EXPORT_PAGE_SIZE });
        rows.push(...response.items);
        if (!response.has_next) break;
        if (page >= EXPORT_MAX_PAGES) {
          truncated = true;
          break;
        }
        page += 1;
      }
      const csv = buildCsv(
        [
          ...columns.filter(column => column.key !== 'actions'),
          {
            key: 'production_day',
            header: 'Production day',
            accessor: (entry: LaborReviewEntry) => entry.production_day,
          },
          { key: 'shift', header: 'Shift', accessor: (entry: LaborReviewEntry) => entry.shift_name ?? '' },
          { key: 'source', header: 'Source', accessor: (entry: LaborReviewEntry) => entry.source ?? '' },
          { key: 'entry_id', header: 'Time entry ID', accessor: (entry: LaborReviewEntry) => entry.id },
        ],
        rows
      );
      const blob = new Blob([csv], { type: 'text/csv;charset=utf-8;' });
      const url = URL.createObjectURL(blob);
      const link = document.createElement('a');
      link.href = url;
      link.download = `labor-review-${data?.start_date ?? 'all'}-${data?.end_date ?? 'open'}.csv`;
      document.body.appendChild(link);
      link.click();
      link.remove();
      URL.revokeObjectURL(url);
      if (truncated) {
        showToast('warning', `Exported the first ${rows.length} entries. Narrow the filters to export the rest.`);
      }
    } catch (err) {
      showToast('error', apiErrorDetail(err, 'Could not export time entries.'));
    } finally {
      setExporting(false);
    }
  }, [columns, data?.end_date, data?.start_date, query, showToast]);

  const workCenterName = (id: number | undefined) => workCenters.find(wc => wc.id === id)?.name;
  const filteredUserName =
    query.user_id != null ? data?.items.find(entry => entry.user_id === query.user_id)?.employee_name : undefined;
  const filteredWorkOrder =
    query.work_order_id != null
      ? data?.items.find(entry => entry.work_order_id === query.work_order_id)?.work_order_number
      : undefined;

  const rangeText = data
    ? data.start_date || data.end_date
      ? `${data.start_date ? formatCentralDate(data.start_date) : 'Any time'} – ${
          data.end_date ? formatCentralDate(data.end_date) : 'today'
        }`
      : 'Every open entry'
    : '';

  const canOpenAdminSettings = canAccessPath('/admin/settings', can);
  const automationOff = !autoClose && !autoApprove;
  const shadowNumbers = preview
    ? ` It would close ${preview.would_close_now} and approve ${preview.would_approve_now} right now.`
    : summary
      ? ` In the last 7 days it would have closed ${summary.last_7_days.shadow_would_close} and approved ${summary.last_7_days.shadow_would_approve}.`
      : '';
  const lastSweepText = summary?.state.last_sweep_at ? formatCentralDateTime(summary.state.last_sweep_at) : 'never';
  const selectedCount = selected.size;

  const reviewTabs = [
    { id: 'review', label: 'Review', panelId: 'labor-review-panel-review' },
    { id: 'learned', label: 'Learned times', panelId: 'labor-review-panel-learned' },
  ];

  return (
    <div className="space-y-4">
      <div className="flex flex-wrap items-end justify-between gap-3">
        <div>
          <h1 className="text-2xl font-bold text-white">Labor Review</h1>
          <p className="text-sm text-slate-400">
            Time entries by production day. Approve closed entries, and close a clock someone forgot.
            {activeTab === 'review' && rangeText && <span className="ml-1 text-slate-300">Showing {rangeText}.</span>}
          </p>
        </div>
      </div>

      <Tabs
        tabs={reviewTabs}
        activeTab={activeTab}
        onChange={tab => updateParams({ tab: tab === 'learned' ? 'learned' : null })}
      />

      {activeTab === 'learned' ? (
        <div role="tabpanel" id="labor-review-panel-learned" aria-labelledby="labor-review-panel-learned-tab">
          <LearnedTimesPanel workCenters={workCenters} />
        </div>
      ) : (
        <div
          role="tabpanel"
          id="labor-review-panel-review"
          aria-labelledby="labor-review-panel-review-tab"
          className="space-y-4"
        >
          {/* Labor AI strips — what the autopilot is doing, and whether it is running at all. */}
          {laborAiEnabled && data?.labor_ai_sweep_stale && (
            <div
              role="status"
              data-testid="labor-ai-sweep-stale"
              className="flex items-start gap-2 rounded-sm border border-fd-amber/60 bg-fd-amber/10 px-3 py-2 text-sm text-amber-200"
            >
              <ExclamationTriangleIcon className="mt-0.5 h-4 w-4 shrink-0" aria-hidden="true" />
              <span>
                Labor AI&apos;s background sweep is not running (last run {lastSweepText}). Ask an Admin to enable the
                Labor AI worker jobs.
              </span>
            </div>
          )}
          {laborAiEnabled && automationOff && (
            <div
              role="status"
              data-testid="labor-ai-shadow-strip"
              className="flex flex-wrap items-center gap-2 rounded-sm border border-fd-line bg-fd-panel px-3 py-2 text-sm text-slate-300"
            >
              <CpuChipIcon className="h-4 w-4 shrink-0 text-fd-blue" aria-hidden="true" />
              <span>Labor AI is reviewing in shadow mode.{shadowNumbers}</span>
              {canOpenAdminSettings && (
                <Link to="/admin/settings?tab=laborai" className="font-medium text-fd-link hover:text-sky-200">
                  Turn on in Admin → Labor AI
                </Link>
              )}
            </div>
          )}
          {laborAiEnabled && !automationOff && (
            <div
              role="status"
              data-testid="labor-ai-active-strip"
              className="flex flex-wrap items-center gap-2 rounded-sm border border-fd-line bg-fd-panel px-3 py-2 text-sm text-slate-300"
            >
              <CpuChipIcon className="h-4 w-4 shrink-0 text-fd-blue" aria-hidden="true" />
              <span>
                {summary
                  ? `Labor AI approved ${summary.last_7_days.auto_approved}, closed ${summary.last_7_days.auto_closed} in the last 7 days.`
                  : 'Labor AI is acting on its own.'}
                {!autoApprove && ' Automatic approval is off (shadow only).'}
                {!autoClose && ' Automatic close is off (shadow only).'}
              </span>
            </div>
          )}

          {/* View switch and flag chips share one row, so the table starts higher on the screen. */}
          <div className="flex flex-wrap items-center gap-x-4 gap-y-2">
            {/* View switch — counts are effective verdicts across every page of the filtered result. */}
            {laborAiEnabled && (
              <div className="flex flex-wrap items-center gap-2" role="group" aria-label="Labor AI view">
                {(['needs_you', 'ready', 'all'] as LaborReviewView[]).map(view => {
                  const active = effectiveView === view;
                  const count =
                    view === 'needs_you'
                      ? data?.ai_counts?.needs_review
                      : view === 'ready'
                        ? data?.ai_counts?.auto_approvable
                        : undefined;
                  return (
                    <button
                      key={view}
                      type="button"
                      aria-pressed={active}
                      onClick={() => updateParams({ view })}
                      className={`inline-flex items-center gap-2 rounded-sm border px-2.5 py-1 text-xs font-medium ${
                        active
                          ? 'border-fd-blue bg-fd-blue/20 text-white'
                          : 'border-fd-line bg-slate-800/60 text-slate-300 hover:text-white'
                      }`}
                    >
                      {VIEW_LABELS[view]}
                      {count !== undefined && <span className="tabular-nums text-slate-200">{count}</span>}
                    </button>
                  );
                })}
              </div>
            )}

            {/* Flag summary — counts across every page of the filtered result; a chip filters to it. */}
            <div className="flex flex-wrap gap-2" role="group" aria-label="Filter by review flag">
              {LABOR_REVIEW_FLAGS.map(flag => {
                const count = data?.flag_counts[flag] ?? 0;
                const active = query.flag === flag;
                return (
                  <button
                    key={flag}
                    type="button"
                    aria-pressed={active}
                    title={flagDescription(flag, data)}
                    onClick={() => updateParams({ flag: active ? null : flag })}
                    className={`inline-flex items-center gap-2 rounded-sm border px-2 py-1 text-xs font-medium ${
                      active
                        ? 'border-fd-blue bg-fd-blue/20 text-white'
                        : `${FLAG_CHIP_CLASS[flag]} hover:brightness-125`
                    }`}
                  >
                    {FLAG_LABELS[flag]}
                    <span className="tabular-nums text-slate-200">{count}</span>
                  </button>
                );
              })}
            </div>
          </div>

          {/* Filters */}
          <div className="rounded-sm border border-fd-line bg-fd-panel p-3">
            <div className="flex flex-wrap items-end gap-3">
              <div>
                <label htmlFor="labor-start" className="label">
                  From (production day)
                </label>
                <input
                  id="labor-start"
                  type="date"
                  className="input !w-[8.75rem] !px-2.5 !text-sm"
                  value={query.start_date ?? ''}
                  onChange={event => updateParams({ start_date: event.target.value || null })}
                />
              </div>
              <div>
                <label htmlFor="labor-end" className="label">
                  To
                </label>
                <input
                  id="labor-end"
                  type="date"
                  className="input !w-[8.75rem] !px-2.5 !text-sm"
                  value={query.end_date ?? ''}
                  onChange={event => updateParams({ end_date: event.target.value || null })}
                />
              </div>
              <div>
                <label htmlFor="labor-status" className="label">
                  Clock
                </label>
                <select
                  id="labor-status"
                  className="input !w-[9rem] !px-2.5 !text-sm"
                  value={query.status ?? ''}
                  onChange={event => updateParams({ status: event.target.value || null })}
                >
                  <option value="">Open and closed</option>
                  <option value="open">Still clocked in</option>
                  <option value="closed">Closed</option>
                </select>
              </div>
              <div>
                <label htmlFor="labor-approved" className="label">
                  Approval
                </label>
                <select
                  id="labor-approved"
                  className="input !w-[7rem] !px-2.5 !text-sm"
                  value={query.approved === undefined ? '' : String(query.approved)}
                  onChange={event => updateParams({ approved: event.target.value || null })}
                >
                  <option value="">Any</option>
                  <option value="false">Unapproved</option>
                  <option value="true">Approved</option>
                </select>
              </div>
              <div>
                <label htmlFor="labor-work-center" className="label">
                  Work center
                </label>
                <select
                  id="labor-work-center"
                  className="input !w-[10.5rem] !px-2.5 !text-sm"
                  value={query.work_center_id ?? ''}
                  onChange={event => updateParams({ work_center_id: event.target.value || null })}
                >
                  <option value="">All work centers</option>
                  {workCenters.map(wc => (
                    <option key={wc.id} value={wc.id}>
                      {wc.name}
                    </option>
                  ))}
                </select>
              </div>
              {laborAiAware && (
                <div>
                  <label htmlFor="labor-ai-filter" className="label">
                    Labor AI
                  </label>
                  <select
                    id="labor-ai-filter"
                    className="input !w-[9.5rem] !px-2.5 !text-sm"
                    value={query.labor_ai ?? ''}
                    onChange={event => updateParams({ labor_ai: event.target.value || null })}
                  >
                    <option value="">Any</option>
                    <option value="closed">Closed by Labor AI</option>
                    <option value="approved">Approved by Labor AI</option>
                  </select>
                </div>
              )}
              <label htmlFor="labor-flagged-only" className="flex items-center gap-2 pb-2 text-sm text-slate-300">
                <input
                  id="labor-flagged-only"
                  type="checkbox"
                  checked={query.flagged_only === true}
                  onChange={event => updateParams({ flagged_only: event.target.checked ? 'true' : null })}
                />
                Flagged only
              </label>
            </div>
            {(query.user_id != null || query.work_order_id != null || query.work_center_id != null || query.flag) && (
              <div className="mt-3 flex flex-wrap items-center gap-2 text-xs">
                <span className="text-slate-400">Filtered to:</span>
                {query.user_id != null && (
                  <button
                    type="button"
                    onClick={() => updateParams({ user_id: null })}
                    className="inline-flex items-center gap-1 rounded-sm border border-fd-line bg-slate-800/60 px-2 py-0.5 text-slate-200 hover:bg-slate-700"
                    aria-label={`Remove the employee filter${filteredUserName ? ` (${filteredUserName})` : ''}`}
                  >
                    {filteredUserName ?? `Employee #${query.user_id}`}
                    <XMarkIcon className="h-3 w-3" aria-hidden="true" />
                  </button>
                )}
                {query.work_order_id != null && (
                  <button
                    type="button"
                    onClick={() => updateParams({ work_order_id: null })}
                    className="inline-flex items-center gap-1 rounded-sm border border-fd-line bg-slate-800/60 px-2 py-0.5 text-slate-200 hover:bg-slate-700"
                    aria-label="Remove the work order filter"
                  >
                    {filteredWorkOrder ?? `Work order #${query.work_order_id}`}
                    <XMarkIcon className="h-3 w-3" aria-hidden="true" />
                  </button>
                )}
                {query.work_center_id != null && (
                  <button
                    type="button"
                    onClick={() => updateParams({ work_center_id: null })}
                    className="inline-flex items-center gap-1 rounded-sm border border-fd-line bg-slate-800/60 px-2 py-0.5 text-slate-200 hover:bg-slate-700"
                    aria-label="Remove the work center filter"
                  >
                    {workCenterName(query.work_center_id) ?? `Work center #${query.work_center_id}`}
                    <XMarkIcon className="h-3 w-3" aria-hidden="true" />
                  </button>
                )}
                {query.flag && (
                  <button
                    type="button"
                    onClick={() => updateParams({ flag: null })}
                    className="inline-flex items-center gap-1 rounded-sm border border-fd-line bg-slate-800/60 px-2 py-0.5 text-slate-200 hover:bg-slate-700"
                    aria-label="Remove the flag filter"
                  >
                    {FLAG_LABELS[query.flag]}
                    <XMarkIcon className="h-3 w-3" aria-hidden="true" />
                  </button>
                )}
              </div>
            )}
          </div>

          <DataTable<LaborReviewEntry>
            columns={columns}
            data={data?.items ?? []}
            rowKey={entry => entry.id}
            loading={loading && !data}
            error={loadError ?? false}
            onRetry={() => void reload()}
            dense
            fixedLayout
            selection={
              selectable
                ? { selectedKeys: selectionKeys, onChange: keys => handleSelectionChange(keys as Set<string | number>) }
                : undefined
            }
            isRowSelectable={entry => entry.can_approve}
            rowSelectionLabel={entry => `Select ${employeeLabel(entry)}'s entry`}
            selectAllLabel="Select every approvable entry on this page"
            bulkActions={
              selectable ? (
                <Button
                  size="sm"
                  variant="primary"
                  disabled={selectedCount === 0}
                  onClick={() => setBulkConfirmOpen(true)}
                >
                  Approve selected ({selectedCount})
                </Button>
              ) : undefined
            }
            serverPagination={{
              loading,
              page: query.page ?? 1,
              pageSize: LABOR_REVIEW_PAGE_SIZE,
              hasNext: data?.has_next ?? false,
              onPageChange: page => updateParams({ page: page > 1 ? String(page) : null }),
            }}
            toolbarStart={
              <div className="flex items-center gap-3">
                <span className="text-xs text-slate-400 tabular-nums">
                  {data ? `${data.total} ${data.total === 1 ? 'entry' : 'entries'}` : ''}
                </span>
                <LoadingButton
                  size="sm"
                  variant="secondary"
                  loading={exporting}
                  loadingText="Exporting"
                  disabled={!data || data.total === 0}
                  onClick={() => void handleExport()}
                >
                  <ArrowDownTrayIcon className="mr-1 h-4 w-4" aria-hidden="true" />
                  Export CSV
                </LoadingButton>
              </div>
            }
            rowClassName={entry => (hasProblemFlag(entry.flags) ? 'bg-fd-amber/[0.03]' : '')}
            empty={{
              icon: ClockIcon,
              title: 'No time entries match',
              description: 'Try a wider date range or clear a filter.',
            }}
          />
        </div>
      )}

      {clockTarget && (
        <SetClockOutDialog
          key={`${clockTarget.target.id}:${clockTarget.target.version}`}
          open
          target={clockTarget.target}
          suggestedClockOut={clockTarget.suggestedClockOut}
          suggestedReason={clockTarget.suggestedReason}
          onClose={() => setClockTarget(null)}
          onSaved={handleClockSaved}
          onRefused={() => void reload()}
        />
      )}

      <ConfirmDialog
        open={bulkConfirmOpen}
        title={`Approve ${selectedCount} ${selectedCount === 1 ? 'entry' : 'entries'}?`}
        message={`Approve ${selectedCount} ${selectedCount === 1 ? 'entry' : 'entries'}? Your own entries are refused. Each entry is checked against the version you see; a changed one is refused and left for you.`}
        confirmLabel="Approve"
        variant="info"
        pending={bulkPending}
        onConfirm={() => void runBulkApprove()}
        onCancel={() => setBulkConfirmOpen(false)}
      />
    </div>
  );
}
