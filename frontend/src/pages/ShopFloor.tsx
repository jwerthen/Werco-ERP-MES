import { getPriorityClasses, getPriorityLabel } from '../utils/priority';
import React, { useEffect, useState, useMemo, useCallback, useRef } from 'react';
import { useNavigate, useLocation } from 'react-router-dom';
import api from '../services/api';
import { WorkCenter, QueueItem, HeldQueueItem, WorkCenterQueueResponse, ActiveJob, MyActiveJobResponse } from '../types';
import { useAuth } from '../context/AuthContext';
import DispatchNoticeBanner from '../components/kiosk/DispatchNoticeBanner';
import ClockPromptBanner from '../components/kiosk/ClockPromptBanner';
import { useClockPrompts } from '../hooks/useClockPrompts';
import type { ClockPrompt } from '../types/laborAi';
import { findSingleJobConflict, singleJobConflictDialog } from '../utils/singleJobConflict';
import { useDispatchNotice } from '../hooks/useDispatchNotice';
import type { DispatchNoticeSource } from '../hooks/useDispatchNotice';
import { usePermissions } from '../hooks/usePermissions';
import { useWebSocket } from '../hooks/useWebSocket';
import { buildWsUrl, getAccessToken } from '../services/realtime';
import {
  formatCentralDate,
  formatCentralTime,
  isDateBeforeTodayInCentral,
} from '../utils/centralTime';
import { KioskRunOrderChip } from '../components/kiosk/KioskQueueCard';
import { clearHoldToast } from '../components/kiosk/heldOperations';
import OperationHoldReason from '../components/shopfloor/OperationHoldReason';
import QualificationAlertBanner, { QualificationJobChip } from '../components/shopfloor/QualificationAlertBanner';
import { floorCheckInRefusal, viewerSeesQualificationAlerts } from '../utils/floorRefusal';
import type { QualificationAlert } from '../components/shopfloor/QualificationAlertBanner';
import { useToast } from '../components/ui/Toast';
import { Button, ConfirmDialog, EmptyState, ErrorState, FormField, InputDialog, SkeletonPage, StatusBadge, UnitBadge, statusColor, statusVariant } from '../components/ui';
import { PageHeader } from '../components/ui/PageHeader';
import {
  PlayIcon,
  StopIcon,
  ClockIcon,
  CheckCircleIcon,
  XMarkIcon,
  ArrowPathIcon,
  ChevronDownIcon,
  ChevronRightIcon,
  PauseCircleIcon,
} from '@heroicons/react/24/solid';
import { QueueListIcon, DocumentTextIcon, ArrowTopRightOnSquareIcon } from '@heroicons/react/24/outline';
import { getKioskDept, getKioskWorkCenterCode, getKioskWorkCenterId, isKioskMode } from '../utils/kiosk';
import { formatOperationLabel, operationNumberText } from '../utils/operationLabel';
import { startBlockedLabel } from '../utils/startBlock';
import { Modal } from '../components/ui/Modal';

interface WorkOrderDetails {
  id: number;
  work_order_number: string;
  customer_name?: string;
  customer_po?: string;
  quantity_ordered: number;
  quantity_complete: number;
  quantity_scrapped: number;
  due_date?: string;
  notes?: string;
  operations: {
    id: number;
    operation_number: number;
    name: string;
    work_center_name: string;
    status: string;
    estimated_hours: number;
    actual_hours: number;
  }[];
}

const WORK_CENTER_STORAGE_KEY = 'shop_floor_work_center_id';

// Solid dot color paired with the central status variant, so the queue pill's
// dot stays in lockstep with the canonical bg/text from statusColor().
const STATUS_DOT_CLASS: Record<ReturnType<typeof statusVariant>, string> = {
  green: 'bg-emerald-400',
  blue: 'bg-blue-400',
  amber: 'bg-amber-400',
  red: 'bg-red-400',
  slate: 'bg-slate-400',
};
const dotClass = (status: string) => STATUS_DOT_CLASS[statusVariant(status)];

// Default note pre-filled in the missing-material report dialog (formerly the
// window.prompt default).
const DEFAULT_MATERIAL_BLOCKER_NOTE = 'Operator reported material is not available at the work center.';

export default function ShopFloor() {
  const { can } = usePermissions();
  const { user } = useAuth();
  const { showToast } = useToast();
  const navigate = useNavigate();
  const location = useLocation();
  const [workCenters, setWorkCenters] = useState<WorkCenter[]>([]);
  const [selectedWorkCenter, _setSelectedWorkCenter] = useState<number | null>(null);

  const setSelectedWorkCenter = useCallback((id: number | null) => {
    _setSelectedWorkCenter(id);
    if (id) {
      localStorage.setItem(WORK_CENTER_STORAGE_KEY, String(id));
    }
  }, []);
  const [queue, setQueue] = useState<QueueItem[]>([]);
  const [qualificationAlerts, setQualificationAlerts] = useState<QualificationAlert[]>([]);
  // Held work lives on its OWN state, never merged into `queue` — the list
  // boundary is the safety property (heldOperations.ts, rule 1), so nothing that
  // iterates `queue` to render a Start button can reach a held operation.
  const [held, setHeld] = useState<HeldQueueItem[]>([]);
  const [heldTruncated, setHeldTruncated] = useState(false);
  const [activeJobs, setActiveJobs] = useState<ActiveJob[]>([]);
  // "The planner changed this machine's order" for every machine the user is
  // clocked in at — rides the 10s my-active-job poll. Acknowledged per (user,
  // work center). Absent on an older backend → no banner.
  const [activeJobNotices, setActiveJobNotices] = useState<DispatchNoticeSource>({});
  // Labor AI "you may have forgotten to clock out" prompts — ride the same poll.
  // Absent on an older backend → no banner.
  const [clockPrompts, setClockPrompts] = useState<ClockPrompt[]>([]);
  // Clock-in pre-check on a single-job machine: the job tapped and the open clock it would share the machine with.
  const [singleJobConflict, setSingleJobConflict] = useState<{ item: QueueItem; job: ActiveJob } | null>(null);
  const dispatchNotice = useDispatchNotice({
    sources: [activeJobNotices],
    scope: user?.id != null ? { kind: 'user', userId: user.id } : null,
  });
  const [loading, setLoading] = useState(true);
  const [refreshing, setRefreshing] = useState(false);
  const [initialError, setInitialError] = useState(false);
  const [queueError, setQueueError] = useState(false);
  const [detailErrors, setDetailErrors] = useState<Set<number>>(new Set());
  const [clockOutModal, setClockOutModal] = useState(false);
  const [clockOutJob, setClockOutJob] = useState<ActiveJob | null>(null);
  const [clockOutData, setClockOutData] = useState({ quantity_produced: 0, quantity_scrapped: 0, notes: '' });
  const [clockOutShowMore, setClockOutShowMore] = useState(false);
  const [expandedRows, setExpandedRows] = useState<Set<number>>(new Set());
  const [workOrderDetails, setWorkOrderDetails] = useState<Record<number, WorkOrderDetails>>({});
  const [updatingPriorityWorkOrderId, setUpdatingPriorityWorkOrderId] = useState<number | null>(null);
  const [reportingBlockerOperationId, setReportingBlockerOperationId] = useState<number | null>(null);
  const [materialBlockerDialog, setMaterialBlockerDialog] = useState<{ open: boolean; item: QueueItem | null }>({
    open: false,
    item: null,
  });
  const [clockingInOperationId, setClockingInOperationId] = useState<number | null>(null);
  const [clockingOut, setClockingOut] = useState(false);
  // Non-optimistic: Clear Hold is server-GATED (a cancelled-nest tombstone is
  // 409, a not-held operation 400), so the row is never moved locally — it is
  // re-read from the server and only what came back is reflected.
  const [clearingHoldOperationId, setClearingHoldOperationId] = useState<number | null>(null);
  // Back-entry (offline paper catch-up) mode. When on, clock-in/clock-out send
  // source='backfill' so the rows are excluded from live shop metrics + audited.
  // Ephemeral state on purpose (clears on reload) so it can't be silently left on.
  const [backEntry, setBackEntry] = useState(false);
  const [confirmBackEntry, setConfirmBackEntry] = useState(false);
  const [priorityReason, setPriorityReason] = useState('');
  // 'warning' = the call SUCCEEDED but did not do everything asked (a hold
  // cleared that left the job off the board, or left a blocker open). Not
  // 'success' (hides the shortfall) and not 'error' (claims a failure that did
  // not happen, sending someone to look for work that is no longer held).
  const [notice, setNotice] = useState<{ type: 'success' | 'error' | 'warning' | 'info'; message: string } | null>(null);
  const realtimeRefreshRef = useRef<NodeJS.Timeout | null>(null);
  const isKiosk = useMemo(() => isKioskMode(location.pathname, location.search), [location.pathname, location.search]);
  const kioskParams = useMemo(() => {
    return {
      dept: getKioskDept(location.search),
      workCenterId: getKioskWorkCenterId(location.search),
      workCenterCode: getKioskWorkCenterCode(location.search),
    };
  }, [location.search]);
  const highlightWO = useMemo(() => new URLSearchParams(location.search).get('wo'), [location.search]);
  const realtimeUrl = useMemo(() => {
    if (!selectedWorkCenter) return null;
    const token = getAccessToken();
    if (!token) return null;
    return buildWsUrl(`/ws/shop-floor/${selectedWorkCenter}`, { token });
  }, [selectedWorkCenter]);
  const canEditPriority = can('work_orders:edit');
  // Back-entry is a supervisor+ (back-entry owner) capability. work_orders:edit is
  // held by supervisor/manager/admin/platform_admin (and superuser short-circuits
  // can()) but NOT operators — so operators can't tag their own live work as
  // backfill to dodge the live-capture metrics.
  const canBackEntry = can('work_orders:edit');

  const notify = useCallback((type: 'success' | 'error' | 'warning' | 'info', message: string) => {
    setNotice({ type, message });
    showToast(type, message);
  }, [showToast]);

  const clockPromptState = useClockPrompts({
    prompts: clockPrompts,
    answer: (timeEntryId, answer) => api.answerClockPrompt(timeEntryId, answer),
    onError: (detail) => notify('error', detail),
    onAnswered: () => { void checkActiveJob(); },
  });

  useEffect(() => {
    if (!isKiosk) return;
    navigate(`/shop-floor/operations${location.search || '?kiosk=1'}`, { replace: true });
  }, [isKiosk, location.search, navigate]);

  const loadInitialData = useCallback(async () => {
    setInitialError(false);
    try {
      const [wcResponse, activeResponse]: [WorkCenter[], MyActiveJobResponse] = await Promise.all([
        api.getWorkCenters(),
        api.getMyActiveJob('desk')
      ]);
      setWorkCenters(wcResponse);
      setActiveJobs(activeResponse.active_jobs || (activeResponse.active_job ? [activeResponse.active_job] : []));
      setActiveJobNotices({ notices: activeResponse.dispatch_notices, serverTime: activeResponse.server_time ?? null });
      setClockPrompts(activeResponse.clock_prompts ?? []);
      if (wcResponse.length > 0) {
        const deptMatch = kioskParams.dept?.toLowerCase() || null;
        const matched = wcResponse.find((wc) => {
          if (kioskParams.workCenterId && wc.id === kioskParams.workCenterId) return true;
          if (kioskParams.workCenterCode && wc.code.toLowerCase() === kioskParams.workCenterCode.toLowerCase()) return true;
          if (deptMatch) {
            return (
              wc.work_center_type?.toString().toLowerCase().includes(deptMatch) ||
              wc.name.toLowerCase().includes(deptMatch) ||
              wc.code.toLowerCase().includes(deptMatch)
            );
          }
          return false;
        });
        // Use URL params > localStorage > first work center
        const storedId = Number(localStorage.getItem(WORK_CENTER_STORAGE_KEY));
        const storedMatch = storedId ? wcResponse.find((wc) => wc.id === storedId) : null;
        setSelectedWorkCenter(matched?.id ?? storedMatch?.id ?? wcResponse[0].id);
      }
    } catch (err) {
      console.error('Failed to load data:', err);
      setInitialError(true);
    } finally {
      setLoading(false);
    }
  }, [kioskParams.dept, kioskParams.workCenterCode, kioskParams.workCenterId, setSelectedWorkCenter]);

  const checkActiveJob = useCallback(async () => {
    try {
      const response: MyActiveJobResponse = await api.getMyActiveJob('desk');
      setActiveJobs(response.active_jobs || (response.active_job ? [response.active_job] : []));
      setActiveJobNotices({ notices: response.dispatch_notices, serverTime: response.server_time ?? null });
      setClockPrompts(response.clock_prompts ?? []);
    } catch (err) {
      console.error('Failed to check active job:', err);
    }
  }, []);

  const loadQueue = useCallback(async (workCenterId: number) => {
    setQueueError(false);
    try {
      // Explicit envelope type — the api client returns `any` here.
      const response: WorkCenterQueueResponse = await api.getWorkCenterQueue(workCenterId);
      setQueue(response.queue);
      // `held` rides beside `queue` and used to be dropped on the floor here, so
      // an operation this very page put ON_HOLD (the "No Material" button)
      // vanished from it. Kept on its own state, never merged.
      setHeld(response.held || []);
      setHeldTruncated(Boolean(response.held_truncated));
      setQualificationAlerts(response.qualification_alerts || []);
    } catch (err) {
      console.error('Failed to load queue:', err);
      setQueueError(true);
    }
  }, []);

  const scheduleRealtimeRefresh = useCallback(() => {
    if (realtimeRefreshRef.current) return;
    realtimeRefreshRef.current = setTimeout(async () => {
      realtimeRefreshRef.current = null;
      await Promise.all([
        checkActiveJob(),
        selectedWorkCenter ? loadQueue(selectedWorkCenter) : Promise.resolve()
      ]);
    }, 500);
  }, [checkActiveJob, loadQueue, selectedWorkCenter]);

  useWebSocket({
    url: realtimeUrl,
    enabled: Boolean(realtimeUrl),
    onMessage: (message) => {
      if (message.type === 'connected' || message.type === 'ping') return;
      if (!['shop_floor_update', 'work_order_update', 'dashboard_update'].includes(message.type)) return;

      const messageWorkCenterId = message.data?.work_center_id;
      if (messageWorkCenterId && selectedWorkCenter && messageWorkCenterId !== selectedWorkCenter) return;
      scheduleRealtimeRefresh();
    }
  });

  useEffect(() => {
    if (isKiosk) return;
    loadInitialData();
    const interval = setInterval(checkActiveJob, 10000);
    return () => clearInterval(interval);
  }, [checkActiveJob, isKiosk, loadInitialData]);

  useEffect(() => {
    return () => {
      if (realtimeRefreshRef.current) {
        clearTimeout(realtimeRefreshRef.current);
        realtimeRefreshRef.current = null;
      }
    };
  }, []);

  useEffect(() => {
    if (selectedWorkCenter) {
      loadQueue(selectedWorkCenter);
    }
  }, [selectedWorkCenter, loadQueue]);

  // Auto-expand work order from scanner ?wo= param
  useEffect(() => {
    if (highlightWO && queue.length > 0) {
      const match = queue.find((item) => item.work_order_number === highlightWO);
      if (match) {
        toggleRowExpansion(match.work_order_id);
      }
    }
    // Only run when queue first loads with highlight param

  }, [highlightWO, queue.length]);

  const handleRefresh = async () => {
    setRefreshing(true);
    await Promise.all([
      checkActiveJob(),
      selectedWorkCenter ? loadQueue(selectedWorkCenter) : Promise.resolve()
    ]);
    setRefreshing(false);
  };

  const toggleRowExpansion = async (workOrderId: number) => {
    const newExpanded = new Set(expandedRows);
    if (newExpanded.has(workOrderId)) {
      newExpanded.delete(workOrderId);
    } else {
      newExpanded.add(workOrderId);
      // Load work order details if not already loaded
      if (!workOrderDetails[workOrderId]) {
        await loadWorkOrderDetails(workOrderId);
      }
    }
    setExpandedRows(newExpanded);
  };

  const loadWorkOrderDetails = async (workOrderId: number) => {
    setDetailErrors((prev) => {
      if (!prev.has(workOrderId)) return prev;
      const next = new Set(prev);
      next.delete(workOrderId);
      return next;
    });
    try {
      const response = await api.getWorkOrder(workOrderId);
      setWorkOrderDetails(prev => ({
        ...prev,
        [workOrderId]: response
      }));
    } catch (err) {
      console.error('Failed to load work order details:', err);
      setDetailErrors((prev) => new Set(prev).add(workOrderId));
    }
  };

  const handleClockIn = async (item: QueueItem) => {
    if (!selectedWorkCenter || clockingInOperationId) return;
    // A single-job machine asks before a second clock runs on it; elsewhere nothing changes.
    const conflict = findSingleJobConflict(activeJobs, selectedWorkCenter, item.operation_id);
    if (conflict) {
      setSingleJobConflict({ item, job: conflict });
      return;
    }
    await performClockIn(item);
  };

  const performClockIn = async (item: QueueItem) => {
    if (!selectedWorkCenter || clockingInOperationId) return;

    setClockingInOperationId(item.operation_id);
    try {
      await api.clockIn({
        work_order_id: item.work_order_id,
        operation_id: item.operation_id,
        work_center_id: selectedWorkCenter,
        entry_type: 'run',
        // Only tag when back-entry mode is on; otherwise send no source (NULL default).
        ...(backEntry ? { source: 'backfill' } : {}),
      });
      await checkActiveJob();
      await loadQueue(selectedWorkCenter);
      notify('success', `Clocked in to ${item.work_order_number}`);
    } catch (err: any) {
      notify('error', err.response?.data?.detail || 'Failed to clock in');
      // A 409 means the queue row was stale (the job was held or put back to draft
      // since it loaded). The queue is not polled on this page, so re-read it now:
      // the server's start_blocked_reason disables Start instead of leaving an
      // enabled button that is refused again until someone refreshes by hand.
      if (err?.response?.status === 409) await loadQueue(selectedWorkCenter);
    } finally {
      setClockingInOperationId(null);
    }
  };

  /**
   * Lift a hold from the Time Clock page. ONE write — `resumeOperation` and
   * nothing else — then a re-read.
   *
   * The toast is composed from what the SERVER returned, not from the fact that
   * the call did not throw: resume RESTORES the operation and deliberately does
   * not resolve the blocker, and it lands PENDING (off the board) whenever the
   * parent is unreleased or a predecessor is incomplete. And it lifts only the
   * OPERATION's hold: a work order that is itself on hold still refuses every
   * start, which the held row's `start_blocked_reason` says. `clearHoldToast`
   * folds every shortfall into a single `warning`; only a clean lift is `success`.
   */
  const handleClearHold = async (item: HeldQueueItem) => {
    if (clearingHoldOperationId !== null) return;

    setClearingHoldOperationId(item.operation_id);
    try {
      const result = await api.resumeOperation(item.operation_id);
      // Re-read before speaking: non-optimistic, so the row moves only because
      // the server says it did.
      if (selectedWorkCenter) {
        await loadQueue(selectedWorkCenter);
      }
      // The held row's own start_blocked_reason: an operation hold can sit under
      // a held (or unreleased) WORK ORDER, which this resume does not lift.
      const { type, message } = clearHoldToast(result, item.work_order_number, item.start_blocked_reason);
      notify(type, message);
    } catch (err: any) {
      notify('error', err.response?.data?.detail || 'Failed to clear the hold');
    } finally {
      setClearingHoldOperationId(null);
    }
  };

  const openClockOut = (job: ActiveJob) => {
    setClockOutJob(job);
    // Starts at 0 — the operator enters what they made this session, as
    // KEEP OPEN on the kiosk and Check Out on the desk do. Pre-filling
    // "ordered − complete" keyed a guaranteed 400 whenever an upstream
    // close had lowered the good ceiling (owner ruling 1), and on every
    // other job made the default submit a full count that completes the
    // operation — phantom good from a walk-away.
    setClockOutData({ quantity_produced: 0, quantity_scrapped: 0, notes: '' });
    setClockOutModal(true);
  };

  const handleClockOut = async () => {
    if (!clockOutJob || clockingOut) return;

    setClockingOut(true);
    try {
      await api.clockOut(clockOutJob.time_entry_id, {
        quantity_produced: clockOutData.quantity_produced,
        quantity_scrapped: clockOutData.quantity_scrapped,
        notes: clockOutData.notes,
        // Only tag when back-entry mode is on; otherwise send no source (NULL default).
        ...(backEntry ? { source: 'backfill' } : {}),
      });
      await checkActiveJob();
      setClockOutJob(null);
      setClockOutModal(false);
      setClockOutData({ quantity_produced: 0, quantity_scrapped: 0, notes: '' });
      if (selectedWorkCenter) {
        await loadQueue(selectedWorkCenter);
      }
      notify('success', `Clocked out of ${clockOutJob.work_order_number}`);
    } catch (err: any) {
      notify('error', err.response?.data?.detail || 'Failed to clock out');
    } finally {
      setClockingOut(false);
    }
  };

  const getElapsedTime = (clockIn: string) => {
    const start = new Date(clockIn);
    const now = new Date();
    const diff = now.getTime() - start.getTime();
    const hours = Math.floor(diff / 3600000);
    const minutes = Math.floor((diff % 3600000) / 60000);
    return `${hours}h ${minutes}m`;
  };

  const formatClockInTime = (clockIn: string) => {
    return formatCentralTime(clockIn);
  };

  const closeClockOutModal = () => {
    setClockOutModal(false);
    setClockOutJob(null);
    setClockOutData({ quantity_produced: 0, quantity_scrapped: 0, notes: '' });
    setClockOutShowMore(false);
  };



  // The queue renders in SERVER order — no client re-sort. The work-center-queue
  // payload is the same canonical order the kiosks honor (manager-dictated
  // run_order first, then priority/due date/sequence), so re-sorting here would
  // break the Dispatch Board's promise that its run order is what operators see.
  const priorityFocusQueue = useMemo(() => {
    return queue.slice(0, 5);
  }, [queue]);

  const handlePriorityChange = async (workOrderId: number, priorityRaw: string) => {
    const priority = parseInt(priorityRaw, 10);
    if (Number.isNaN(priority)) return;

    const existing = queue.find((item) => item.work_order_id === workOrderId);
    if (!existing || existing.priority === priority) return;
    if (updatingPriorityWorkOrderId) return;

    setUpdatingPriorityWorkOrderId(workOrderId);
    try {
      const reason = priorityReason.trim() || undefined;
      await api.updateWorkOrderPriority(workOrderId, priority, reason);
      setQueue((prev) =>
        prev.map((item) =>
          item.work_order_id === workOrderId ? { ...item, priority } : item
        )
      );
      if (reason) {
        setPriorityReason('');
      }
      notify('success', `Updated ${existing.work_order_number} to priority ${priority}`);
    } catch (err: any) {
      notify('error', err.response?.data?.detail || 'Failed to update priority');
    } finally {
      setUpdatingPriorityWorkOrderId(null);
    }
  };

  // Replaced the native window.prompt() note capture with the shared
  // InputDialog. The button opens the dialog; submit runs the report with the
  // entered (trimmed, non-empty) note, non-optimistically — the dialog stays
  // open and pending until the server answers, and closes only on success.
  const openMaterialBlockerDialog = (item: QueueItem) => {
    setMaterialBlockerDialog({ open: true, item });
  };

  const handleReportMaterialBlocker = async (note: string) => {
    const item = materialBlockerDialog.item;
    if (!item || reportingBlockerOperationId !== null) return;

    setReportingBlockerOperationId(item.operation_id);
    try {
      await api.createWorkOrderBlocker(item.work_order_id, {
        operation_id: item.operation_id,
        category: 'material_missing',
        severity: 'high',
        note,
        put_operation_on_hold: true,
      });
      notify('success', `Reported missing material for ${item.work_order_number}`);
      setMaterialBlockerDialog({ open: false, item: null });
      if (selectedWorkCenter) {
        await loadQueue(selectedWorkCenter);
      }
    } catch (err: any) {
      notify('error', err.response?.data?.detail || 'Failed to report material blocker');
    } finally {
      setReportingBlockerOperationId(null);
    }
  };

  if (isKiosk) {
    return (
      <>
        <SkeletonPage />
        <p className="sr-only" role="status">
          Opening shop floor
        </p>
      </>
    );
  }

  if (loading) {
    return (
      <>
        <SkeletonPage />
        <p className="sr-only" role="status">
          Loading shop floor
        </p>
      </>
    );
  }

  return (
    <div className="space-y-3">
      {notice && (
        <div
          className={`rounded-sm border px-3 py-2.5 flex items-start justify-between gap-4 ${
            notice.type === 'success'
              ? 'bg-emerald-500/10 border-emerald-500/30 text-emerald-300'
              : notice.type === 'error'
              ? 'bg-red-500/10 border-red-500/30 text-red-300'
              : notice.type === 'warning'
              ? 'bg-amber-500/10 border-amber-500/30 text-amber-300'
              : 'bg-blue-500/10 border-blue-500/30 text-blue-300'
          }`}
          // A warning earns the screen-reader interruption for the same reason
          // an error does: it reports a shortfall the operator has to act on.
          role={notice.type === 'error' || notice.type === 'warning' ? 'alert' : 'status'}
        >
          <p className="text-sm font-medium">{notice.message}</p>
          <button
            type="button"
            onClick={() => setNotice(null)}
            className="rounded-sm p-1 text-current opacity-70 hover:opacity-100"
            aria-label="Dismiss notification"
          >
            <XMarkIcon className="h-4 w-4" />
          </button>
        </div>
      )}

      <PageHeader
        title="Shop Floor"
        description="Clock in/out and manage work center queues"
        actions={
          <Button variant="secondary" onClick={handleRefresh} disabled={refreshing}>
            <ArrowPathIcon className={`h-5 w-5 mr-2 ${refreshing ? 'animate-spin' : ''}`} />
            Refresh
          </Button>
        }
      />

      {/* Initial load failure */}
      {initialError && (
        <ErrorState
          message="Could not load shop floor data. Check your connection and try again."
          onRetry={loadInitialData}
        />
      )}

      {/* Labor AI clock prompts — above the dispatch notice. [Clock out] opens this
          page's own clock-out modal, only for a clock this page lists; a stale clock
          is never offered [Clock out] (the banner's rule). */}
      <ClockPromptBanner
        variant="desktop"
        prompts={clockPromptState.prompts}
        onAnswer={(timeEntryId, answer) => { void clockPromptState.answer(timeEntryId, answer); }}
        isPending={clockPromptState.isPending}
        canClockOut={(prompt) => activeJobs.some((job) => job.time_entry_id === prompt.time_entry_id)}
        onClockOut={(prompt) => {
          const job = activeJobs.find((j) => j.time_entry_id === prompt.time_entry_id);
          if (job) openClockOut(job);
        }}
      />

      {/* Dispatch notice — the machines this user is clocked in at. */}
      <DispatchNoticeBanner
        showWorkCenter
        notices={dispatchNotice.active}
        onAcknowledge={dispatchNotice.acknowledge}
      />

      {/* Active Job Banner */}
      {activeJobs.length > 0 && (
        <div className="space-y-2">
          {activeJobs.map((job) => (
            <div
              key={job.time_entry_id}
              className="flex flex-wrap items-center gap-x-4 gap-y-2 rounded-sm border border-emerald-500/30 bg-emerald-500/10 px-3 py-2.5"
            >
              <div className="flex items-center gap-2 min-w-0">
                <span className="h-2 w-2 rounded-full bg-emerald-400 animate-pulse shrink-0"></span>
                <span className="text-xs font-medium uppercase tracking-wide text-emerald-300 shrink-0">
                  Working On
                </span>
                <span className="font-semibold text-emerald-100 truncate">
                  {job.work_order_number} - {job.operation_name}
                </span>
                <span className="text-sm text-emerald-300/80 truncate hidden sm:inline">
                  {job.part_number} - {job.part_name}
                </span>
              </div>
              <div className="flex items-center gap-3 ml-auto">
                <span className="text-xs text-emerald-300/80 hidden sm:inline">
                  Started {formatClockInTime(job.clock_in)}
                </span>
                <span className="flex items-center gap-1.5 font-mono font-semibold text-emerald-100 tabular-nums">
                  <ClockIcon className="h-4 w-4" />
                  {getElapsedTime(job.clock_in)}
                </span>
                <Button
                  variant="secondary"
                  size="sm"
                  onClick={() => {
                    openClockOut(job);
                  }}
                >
                  <StopIcon className="h-4 w-4 mr-1.5" />
                  Clock Out
                </Button>
              </div>
            </div>
          ))}
        </div>
      )}

      {viewerSeesQualificationAlerts(user?.role, user?.is_superuser) && (
        <QualificationAlertBanner alerts={qualificationAlerts} />
      )}

      {/* Keep station selection compact so the queue remains the primary task. */}
      <div className="card p-3 flex flex-wrap items-center gap-3" data-tour="sf-clock">
        <label htmlFor="time-clock-station" className="text-sm font-medium">Work center</label>
        <select id="time-clock-station" className="input w-full sm:w-72" value={selectedWorkCenter || ''} onChange={e => setSelectedWorkCenter(Number(e.target.value))}>
          {workCenters.map(wc => <option key={wc.id} value={wc.id}>{wc.code} · {wc.name}</option>)}
        </select>
        <span className="text-xs text-slate-400">{workCenters.length} stations · {queue.length} queued operations</span>
      </div>

      {canBackEntry && (
        <section aria-label="Offline catch-up" className="flex justify-end">
            <label
              className={`flex items-center gap-2.5 rounded-sm border px-3 py-1.5 cursor-pointer transition-colors ${
                backEntry
                  ? 'border-amber-500/60 bg-amber-500/15 text-amber-200'
                  : 'border-amber-500/30 bg-amber-500/5 text-amber-200 hover:border-amber-400/60'
              }`}
              title="Marks this entry as offline paper catch-up — excluded from live shop metrics."
            >
              <input
                type="checkbox"
                checked={backEntry}
                onChange={(e) => e.target.checked ? setConfirmBackEntry(true) : setBackEntry(false)}
                className="checkbox"
                aria-label="Back-entry mode (offline paper catch-up — excluded from live shop metrics)"
              />
              <span className="flex flex-col leading-tight">
                <span className="text-sm font-semibold flex items-center gap-1.5">
                  Back-entry (offline catch-up)
                  {backEntry && (
                    <span className="rounded-sm bg-amber-500/30 px-1.5 py-0.5 text-[10px] font-bold uppercase tracking-wide text-amber-100">
                      On
                    </span>
                  )}
                </span>
                <span className="text-[11px] font-normal opacity-80">
                  Excluded from live shop metrics
                </span>
              </span>
            </label>
        </section>
      )}
      <ConfirmDialog
        open={singleJobConflict !== null}
        title={singleJobConflict ? singleJobConflictDialog(singleJobConflict.job).title : ''}
        message={singleJobConflict ? singleJobConflictDialog(singleJobConflict.job).message : ''}
        confirmLabel="Clock out first"
        cancelLabel="Keep both"
        variant="warning"
        onConfirm={() => {
          const conflict = singleJobConflict;
          setSingleJobConflict(null);
          if (conflict) openClockOut(conflict.job);
        }}
        onCancel={() => {
          const conflict = singleJobConflict;
          setSingleJobConflict(null);
          if (conflict) void performClockIn(conflict.item);
        }}
      />
      <ConfirmDialog
        open={confirmBackEntry}
        title="Enter offline catch-up mode?"
        message="Use this only to enter work recorded on paper while offline. Clock-ins and clock-outs will be marked as back-entry and excluded from live shop metrics until you turn this mode off."
        confirmLabel="Enable back-entry"
        variant="warning"
        onConfirm={() => { setBackEntry(true); setConfirmBackEntry(false); }}
        onCancel={() => setConfirmBackEntry(false)}
      />

      {/* Up Next — slim cross-linked strip into the table below. The first 5 of
          the server's queue order (the Dispatch Board's run order), NOT a score
          ranking. */}
      {priorityFocusQueue.length > 0 && (
        <div className="card" data-tour="sf-complete">
          <div className="flex items-center justify-between mb-2">
            <h2 className="text-sm font-semibold text-surface-900">Up Next</h2>
            <span className="text-xs text-surface-500">First {priorityFocusQueue.length} in queue order</span>
          </div>
          <div className="flex flex-wrap gap-2">
            {priorityFocusQueue.map((item, idx) => {
              const overdue = Boolean(item.due_date && isDateBeforeTodayInCentral(item.due_date));
              return (
                <button
                  key={`focus-${item.operation_id}`}
                  type="button"
                  className={`flex items-center gap-2 px-2.5 py-1.5 rounded-sm border min-w-0 transition-colors ${
                    overdue ? 'border-red-500/30 bg-red-500/10 hover:bg-red-500/20' : 'border-fd-line bg-fd-panel hover:bg-fd-sunken'
                  }`}
                  onClick={() => toggleRowExpansion(item.work_order_id)}
                  title={`${item.work_order_number} - ${item.operation_name}`}
                >
                  <span className="text-xs font-semibold text-surface-500 tabular-nums shrink-0">#{idx + 1}</span>
                  <span className={`px-1.5 py-0.5 rounded-sm text-xs font-semibold tabular-nums shrink-0 ${getPriorityClasses(item.priority)}`}>
                    {getPriorityLabel(item.priority)}
                  </span>
                  <span className="text-sm font-semibold text-fd-link truncate">{item.work_order_number}</span>
                  <UnitBadge unitNumber={item.unit_number} size="sm" className="shrink-0" />
                  <span className={`text-xs shrink-0 tabular-nums ${overdue ? 'text-red-600 font-medium' : 'text-surface-500'}`}>
                    {item.due_date ? formatCentralDate(item.due_date, { year: undefined }) : '—'}
                  </span>
                </button>
              );
            })}
          </div>
        </div>
      )}

      {/* Job Queue */}
      <div className="card card-flush" data-tour="sf-operations">
        <div className="px-3 py-3 border-b border-fd-line flex items-center justify-between">
          <div>
            <h2 className="text-sm font-semibold text-surface-900">
              Job Queue
            </h2>
            <p className="text-xs text-surface-500">
              {workCenters.find(wc => wc.id === selectedWorkCenter)?.name} &bull; <span className="tabular-nums">{queue.length}</span> job{queue.length !== 1 ? 's' : ''}
            </p>
          </div>
          {canEditPriority && queue.length > 0 && (
            <FormField
              label="Optional Priority Reason"
              className="w-80 hidden lg:block"
              labelClassName="text-xs font-medium text-surface-600 block mb-1"
            >
              {(field) => (
                <input
                  {...field}
                  type="text"
                  value={priorityReason}
                  onChange={(e) => setPriorityReason(e.target.value)}
                  className="input text-sm"
                  maxLength={500}
                  placeholder="Applied to your next priority change"
                />
              )}
            </FormField>
          )}
        </div>

        {queueError ? (
          <ErrorState
            className="py-12"
            message="Could not load the job queue for this work center."
            onRetry={() => {
              if (selectedWorkCenter) loadQueue(selectedWorkCenter);
            }}
          />
        ) : queue.length === 0 ? (
          <EmptyState
            className="py-12"
            icon={QueueListIcon}
            title="No jobs in queue"
            description="Select a different work center or check back later."
            action={workCenters.length > 1 ? (
              <div className="space-y-2 text-left">
                <label htmlFor="empty-queue-station" className="block text-sm font-semibold text-white">Switch work center</label>
                <select id="empty-queue-station" className="input w-full sm:w-80" value={selectedWorkCenter || ''}
                  onChange={event => setSelectedWorkCenter(Number(event.target.value))}>
                  {workCenters.map(center => <option key={center.id} value={center.id}>{center.code} · {center.name}</option>)}
                </select>
              </div>
            ) : undefined}
          />
        ) : (
          <div className="overflow-x-auto">
            <table className="table">
              <thead>
                <tr>
                  <th className="w-10" aria-label="Expand row"></th>
                  <th>Priority</th>
                  <th>Work Order</th>
                  <th>Part</th>
                  <th>Operation</th>
                  <th>Progress</th>
                  <th>Due Date</th>
                  <th>Status</th>
                  <th className="w-40">Action</th>
                </tr>
              </thead>
              <tbody>
                {/* Rows render in server order — the same canonical run-order
                    sort the kiosks show. Do not re-sort client-side. */}
                {queue.map((item) => {
                  const progress = (item.quantity_complete / item.quantity_ordered) * 100;
                  const isOverdue = Boolean(item.due_date && isDateBeforeTodayInCentral(item.due_date));
                  const isExpanded = expandedRows.has(item.work_order_id);
                  const details = workOrderDetails[item.work_order_id];

                  return (
                    <React.Fragment key={item.operation_id}>
                      <tr
                        className={`${isOverdue ? 'bg-red-500/10' : ''} ${isExpanded ? 'bg-werco-50/50' : ''} cursor-pointer hover:bg-surface-50`}
                        onClick={() => toggleRowExpansion(item.work_order_id)}
                      >
                        <td className="w-10">
                          <button className="p-1 rounded hover:bg-surface-200 transition-colors">
                            {isExpanded ? (
                              <ChevronDownIcon className="h-5 w-5 text-surface-500" />
                            ) : (
                              <ChevronRightIcon className="h-5 w-5 text-surface-400" />
                            )}
                          </button>
                        </td>
                        <td>
                          {canEditPriority ? (
                            <select
                              value={item.priority}
                              onClick={(e) => e.stopPropagation()}
                              onChange={(e) => handlePriorityChange(item.work_order_id, e.target.value)}
                              disabled={updatingPriorityWorkOrderId !== null}
                              className={`px-2 py-1 rounded-sm text-xs font-bold border border-transparent tabular-nums ${getPriorityClasses(item.priority)}`}
                              title={updatingPriorityWorkOrderId === item.work_order_id ? 'Updating priority...' : 'Update priority'}
                            >
                              {[1, 2, 3, 4, 5, 6, 7, 8, 9, 10].map((p) => (
                                <option key={p} value={p}>
                                  {getPriorityLabel(p)}
                                </option>
                              ))}
                            </select>
                          ) : (
                            <span className={`inline-flex items-center justify-center px-2 py-1 rounded-sm text-xs font-bold tabular-nums ${getPriorityClasses(item.priority)}`}>
                              {getPriorityLabel(item.priority)}
                            </span>
                          )}
                        </td>
                        <td>
                          <div className="flex items-center gap-2">
                            <KioskRunOrderChip item={item} size="sm" />
                            <span className="font-semibold text-fd-link">{item.work_order_number}</span>
                            <QualificationJobChip show={item.has_qualification_exception} />
                            <UnitBadge unitNumber={item.unit_number} size="sm" />
                          </div>
                        </td>
                        <td aria-label="Part">
                          <div>
                            <p className="font-medium text-surface-900">{item.part_number}</p>
                            <p className="text-sm text-surface-500 line-clamp-1">{item.part_name}</p>
                          </div>
                        </td>
                        <td aria-label="Operation">
                          <div>
                            <p className="font-medium text-surface-900">{formatOperationLabel(item.operation_number)}</p>
                            <p className="text-sm text-surface-500">{item.operation_name}</p>
                          </div>
                        </td>
                        <td aria-label="Progress">
                          <div className="w-32">
                            <div className="flex items-center justify-between text-sm mb-1">
                              <span className="font-medium text-surface-700 tabular-nums">
                                {item.quantity_complete}/{item.quantity_ordered}
                              </span>
                              <span className="text-surface-500 tabular-nums">{Math.round(progress)}%</span>
                            </div>
                            <div className="h-2 bg-surface-200 rounded-full overflow-hidden">
                              <div
                                className="h-full bg-werco-500 rounded-full transition-all"
                                style={{ width: `${Math.min(100, progress)}%` }}
                              />
                            </div>
                          </div>
                        </td>
                        <td>
                          <span className={`text-sm font-medium ${isOverdue ? 'text-red-600' : 'text-surface-700'}`}>
                            {item.due_date ? formatCentralDate(item.due_date, { year: undefined }) : '\u2014'}
                          </span>
                          {isOverdue && (
                            <span className="block text-xs text-red-500 font-medium">OVERDUE</span>
                          )}
                        </td>
                        <td>
                          <span className={`inline-flex items-center gap-1.5 px-2.5 py-1 rounded-sm text-xs font-semibold capitalize ${statusColor(item.status)}`}>
                            <span className={`w-1.5 h-1.5 rounded-full ${dotClass(item.status)}`}></span>
                            {item.status.replace('_', ' ')}
                          </span>
                        </td>
                        <td onClick={(e) => e.stopPropagation()}>
                          <div className="flex flex-col gap-2">
                            {item.status === 'in_progress' ? (
                              <span className="inline-flex items-center gap-1.5 text-emerald-600 font-medium">
                                <CheckCircleIcon className="h-5 w-5" />
                                Active
                              </span>
                            ) : floorCheckInRefusal(item) ? (
                              // The WORK ORDER refuses every start (not released /
                              // on hold). Disabled for back-entry too: the server
                              // refuses a source=backfill clock-in exactly like a
                              // live one, so a supervisor releases or resumes the job first.
                              // The reason is the server's text, verbatim.
                              <>
                                <button
                                  type="button"
                                  disabled
                                  className="btn-success btn-sm w-full"
                                  title={floorCheckInRefusal(item)?.reason || item.start_blocked_reason || undefined}
                                  aria-describedby={`time-clock-start-blocked-${item.operation_id}`}
                                >
                                  <PauseCircleIcon className="h-4 w-4 mr-1.5" />
                                  {item.start_blocked_reason ? startBlockedLabel(item.work_order_status) : 'Waiting'}
                                </button>
                                <span
                                  id={`time-clock-start-blocked-${item.operation_id}`}
                                  className="block max-w-[14rem] text-xs text-amber-700"
                                >
                                  {floorCheckInRefusal(item)?.reason}
                                </span>
                                <span className="block max-w-[14rem] text-xs text-slate-500">
                                  {floorCheckInRefusal(item)?.nextStep}
                                </span>
                              </>
                            ) : (
                              <button
                                onClick={() => handleClockIn(item)}
                                disabled={clockingInOperationId !== null || reportingBlockerOperationId !== null}
                                className="btn-success btn-sm w-full"
                              >
                                {clockingInOperationId === item.operation_id ? (
                                  <ArrowPathIcon className="h-4 w-4 mr-1.5 animate-spin" />
                                ) : (
                                  <PlayIcon className="h-4 w-4 mr-1.5" />
                                )}
                                {clockingInOperationId === item.operation_id ? 'Starting...' : 'Start'}
                              </button>
                            )}
                            <button
                              onClick={() => openMaterialBlockerDialog(item)}
                              disabled={reportingBlockerOperationId !== null || item.status === 'on_hold'}
                              className="btn-secondary btn-sm w-full text-amber-700"
                              title="Report missing material"
                            >
                              {reportingBlockerOperationId === item.operation_id ? (
                                <ArrowPathIcon className="h-4 w-4 mr-1.5 animate-spin" />
                              ) : (
                                <StopIcon className="h-4 w-4 mr-1.5" />
                              )}
                              {reportingBlockerOperationId === item.operation_id ? 'Reporting...' : 'No Material'}
                            </button>
                          </div>
                        </td>
                      </tr>

                      {/* Expanded Details Row */}
                      {isExpanded && (
                        <tr className="bg-fd-sunken">
                          <td colSpan={9} className="p-0">
                            <div className="p-3 border-t border-fd-line">
                              {details ? (
                                <div className="space-y-3">
                                  {/* Header with link */}
                                  <div className="flex items-center justify-between">
                                    <h3 className="text-sm font-semibold text-surface-900">
                                      Work Order Details
                                    </h3>
                                    <Button
                                      variant="secondary"
                                      size="sm"
                                      onClick={(e) => {
                                        e.stopPropagation();
                                        navigate(`/work-orders/${details.id}`);
                                      }}
                                    >
                                      <ArrowTopRightOnSquareIcon className="h-4 w-4 mr-1.5" />
                                      Open Full View
                                    </Button>
                                  </div>

                                  {/* Definition row */}
                                  <dl className="flex flex-wrap gap-x-8 gap-y-2 rounded-sm border border-fd-line bg-fd-panel p-3">
                                    <div className="min-w-0">
                                      <dt className="text-xs text-surface-500">Customer</dt>
                                      <dd className="font-semibold text-surface-900 truncate">{details.customer_name || '\u2014'}</dd>
                                    </div>
                                    <div className="min-w-0">
                                      <dt className="text-xs text-surface-500">Customer PO</dt>
                                      <dd className="font-semibold text-surface-900 truncate">{details.customer_po || '\u2014'}</dd>
                                    </div>
                                    <div className="min-w-0">
                                      <dt className="text-xs text-surface-500">Qty Complete / Ordered</dt>
                                      <dd className="font-semibold text-surface-900 tabular-nums">
                                        {details.quantity_complete} / {details.quantity_ordered}
                                      </dd>
                                    </div>
                                    <div className="min-w-0">
                                      <dt className="text-xs text-surface-500">Due Date</dt>
                                      <dd className="font-semibold text-surface-900 tabular-nums">
                                        {details.due_date ? formatCentralDate(details.due_date) : '\u2014'}
                                      </dd>
                                    </div>
                                  </dl>

                                  {/* Notes */}
                                  {details.notes && (
                                    <div className="bg-amber-500/10 border border-amber-500/30 rounded-sm p-3">
                                      <div className="flex items-start gap-2">
                                        <DocumentTextIcon className="h-5 w-5 text-amber-600 mt-0.5" />
                                        <div>
                                          <p className="font-medium text-amber-300">Notes</p>
                                          <p className="text-sm text-amber-400">{details.notes}</p>
                                        </div>
                                      </div>
                                    </div>
                                  )}

                                  {/* Operations Table */}
                                  <div>
                                    <h4 className="text-xs font-medium text-surface-700 mb-2">All Operations</h4>
                                    <div className="bg-fd-panel rounded-sm border border-fd-line overflow-hidden">
                                      <table className="w-full text-sm">
                                        <thead className="bg-fd-sunken">
                                          <tr>
                                            <th className="px-3 py-2 text-left font-medium text-surface-600">Op #</th>
                                            <th className="px-3 py-2 text-left font-medium text-surface-600">Operation</th>
                                            <th className="px-3 py-2 text-left font-medium text-surface-600">Work Center</th>
                                            <th className="px-3 py-2 text-left font-medium text-surface-600">Status</th>
                                            <th className="px-3 py-2 text-right font-medium text-surface-600">Est. Hrs</th>
                                            <th className="px-3 py-2 text-right font-medium text-surface-600">Actual Hrs</th>
                                          </tr>
                                        </thead>
                                        <tbody>
                                          {details.operations.map((op) => (
                                            <tr
                                              key={op.id}
                                              className={`border-t border-fd-line ${op.id === item.operation_id ? 'bg-werco-50' : ''}`}
                                            >
                                              <td className="px-3 py-2 font-medium tabular-nums">{operationNumberText(op.operation_number)}</td>
                                              <td className="px-3 py-2">{op.name}</td>
                                              <td className="px-3 py-2">{op.work_center_name}</td>
                                              <td className="px-3 py-2">
                                                <StatusBadge status={op.status} className="rounded-sm" />
                                              </td>
                                              <td className="px-3 py-2 text-right tabular-nums">{op.estimated_hours?.toFixed(1) || '\u2014'}</td>
                                              <td className="px-3 py-2 text-right tabular-nums">{op.actual_hours?.toFixed(1) || '\u2014'}</td>
                                            </tr>
                                          ))}
                                        </tbody>
                                      </table>
                                    </div>
                                  </div>
                                </div>
                              ) : detailErrors.has(item.work_order_id) ? (
                                <ErrorState
                                  className="py-8"
                                  message="Could not load work order details."
                                  onRetry={() => loadWorkOrderDetails(item.work_order_id)}
                                />
                              ) : (
                                <div className="flex items-center justify-center py-8">
                                  <div className="text-center">
                                    <ArrowPathIcon className="h-6 w-6 animate-spin text-surface-400 mx-auto mb-2" />
                                    <p className="text-sm text-surface-500">Loading details...</p>
                                  </div>
                                </div>
                              )}
                            </div>
                          </td>
                        </tr>
                      )}
                    </React.Fragment>
                  );
                })}
              </tbody>
            </table>
          </div>
        )}
      </div>

      {/* ON HOLD — the `held` list this page used to discard.
          Its OWN section, visually distinct from the queue above and carrying
          exactly one verb (Clear Hold), because held work is never startable.
          This page can put an operation on hold ("No Material") and until now
          could not show it again: the row simply left the queue, which is what
          made a hold look like the job had disappeared. */}
      {held.length > 0 && (
        <div className="card card-flush" data-testid="shop-floor-held-section">
          <div className="px-3 py-3 border-b border-amber-500/30 bg-amber-500/10 flex items-center justify-between gap-3">
            <div>
              <h2 className="text-sm font-semibold text-amber-200 flex items-center gap-2">
                <PauseCircleIcon className="h-4 w-4" aria-hidden="true" />
                On Hold
              </h2>
              <p className="text-xs text-amber-200/80">
                <span className="tabular-nums">{held.length}</span> job{held.length !== 1 ? 's' : ''} stopped at this
                work center &bull; clear the hold before starting
              </p>
            </div>
          </div>

          {/* The server caps the held list; say so rather than showing a silent
              subset of somebody's stopped work. */}
          {heldTruncated && (
            <p
              data-testid="shop-floor-held-truncated"
              className="border-b border-fd-line bg-fd-sunken px-3 py-2 text-xs text-surface-500"
            >
              Showing the most recent holds only — more are on hold at this work center.
            </p>
          )}

          <ul className="divide-y divide-fd-line">
            {held.map((item) => (
              <li key={item.operation_id} className="px-3 py-3" data-testid={`shop-floor-held-${item.operation_id}`}>
                <div className="flex flex-col gap-3 lg:flex-row lg:items-start lg:justify-between">
                  <div className="min-w-0 flex-1 space-y-2">
                    <div className="flex flex-wrap items-center gap-2">
                      <span className="font-semibold text-fd-link">{item.work_order_number}</span>
                      <UnitBadge unitNumber={item.unit_number} size="sm" />
                      <span className="text-sm text-surface-700">
                        {formatOperationLabel(item.operation_number)}
                        {item.operation_name ? ` · ${item.operation_name}` : ''}
                      </span>
                      <span className="text-sm text-surface-500 truncate">
                        {item.part_number || '—'}
                        {item.part_name ? ` · ${item.part_name}` : ''}
                      </span>
                      <span className="text-sm font-medium text-surface-700 tabular-nums">
                        {item.quantity_complete}/{item.quantity_ordered}
                      </span>
                    </div>

                    {/* WHY it stopped, BEFORE the button. Clearing a hold you
                        cannot see the reason for is how somebody else's real
                        quality stop gets lifted by accident. */}
                    <OperationHoldReason
                      hold={item.hold}
                      testId={`shop-floor-hold-reason-${item.operation_id}`}
                    />
                  </div>

                  <div className="shrink-0 lg:w-44">
                    <Button
                      variant="secondary"
                      size="sm"
                      className="w-full"
                      onClick={() => handleClearHold(item)}
                      disabled={clearingHoldOperationId !== null}
                      aria-label={`Clear hold on ${item.work_order_number}, operation ${
                        item.operation_name || operationNumberText(item.operation_number) || ''
                      }`}
                    >
                      {clearingHoldOperationId === item.operation_id ? (
                        <ArrowPathIcon className="h-4 w-4 mr-1.5 animate-spin" />
                      ) : (
                        <PlayIcon className="h-4 w-4 mr-1.5" />
                      )}
                      {clearingHoldOperationId === item.operation_id ? 'Clearing...' : 'Clear Hold'}
                    </Button>
                    {/* Resume does NOT close the blocker — the backend leaves the
                        two decoupled on purpose. Say so before the tap, not only
                        in the toast after it. */}
                    <p className="mt-1.5 text-[11px] leading-snug text-surface-500">
                      Lifts the hold only. Any blocker stays open for a supervisor to resolve.
                    </p>
                  </div>
                </div>
              </li>
            ))}
          </ul>
        </div>
      )}

      {/* Clock Out Modal */}
      <Modal open={clockOutModal} onClose={closeClockOutModal} size="md" closeOnBackdrop={!clockingOut}>
        <div className="flex items-center justify-between mb-4">
          <h3 className="text-lg font-semibold text-surface-900">Clock Out</h3>
          <button
            onClick={closeClockOutModal}
            disabled={clockingOut}
            className="p-2 rounded-sm text-surface-400 hover:text-surface-600 hover:bg-fd-sunken"
          >
            <XMarkIcon className="h-5 w-5" />
          </button>
        </div>

        <div className="space-y-4">
          <div className="bg-fd-sunken rounded-sm p-3 mb-4 border border-fd-line">
            <p className="text-sm text-surface-500 mb-1">Completing work on</p>
            <p className="font-semibold text-surface-900">
              {clockOutJob?.work_order_number} — {clockOutJob?.operation_name}
            </p>
            {clockOutJob?.quantity_ordered ? (
              <p className="text-xs text-surface-500 mt-1 tabular-nums">
                {clockOutJob.quantity_complete || 0} of {clockOutJob.quantity_ordered} previously completed
              </p>
            ) : null}
          </div>

          <FormField label="Quantity Produced">
            {(field) => (
              <input
                {...field}
                type="number"
                min="0"
                value={clockOutData.quantity_produced}
                onChange={(e) => setClockOutData({ ...clockOutData, quantity_produced: parseFloat(e.target.value) || 0 })}
                className="input text-center text-2xl font-semibold h-14 tabular-nums"
                autoFocus
              />
            )}
          </FormField>

          {!clockOutShowMore ? (
            <button
              type="button"
              onClick={() => setClockOutShowMore(true)}
              className="text-sm text-fd-link hover:text-sky-200 font-medium"
            >
              + Add scrap count or notes
            </button>
          ) : (
            <>
              <FormField label="Quantity Scrapped">
                {(field) => (
                  <input
                    {...field}
                    type="number"
                    min="0"
                    value={clockOutData.quantity_scrapped}
                    onChange={(e) => setClockOutData({ ...clockOutData, quantity_scrapped: parseFloat(e.target.value) || 0 })}
                    className="input text-center text-lg font-semibold tabular-nums"
                  />
                )}
              </FormField>
              <FormField label="Notes">
                {(field) => (
                  <textarea
                    {...field}
                    value={clockOutData.notes}
                    onChange={(e) => setClockOutData({ ...clockOutData, notes: e.target.value })}
                    className="input"
                    rows={2}
                    placeholder="Any issues, observations, or notes..."
                  />
                )}
              </FormField>
            </>
          )}
        </div>

        <div className="flex justify-end gap-3 mt-6">
          <Button
            variant="secondary"
            onClick={closeClockOutModal}
            disabled={clockingOut}
          >
            Cancel
          </Button>
          <Button
            onClick={handleClockOut}
            disabled={clockingOut}
          >
            {clockingOut ? (
              <ArrowPathIcon className="h-5 w-5 mr-2 animate-spin" />
            ) : (
              <CheckCircleIcon className="h-5 w-5 mr-2" />
            )}
            {clockingOut ? 'Saving...' : 'Complete Clock Out'}
          </Button>
        </div>
      </Modal>

      {/* Missing-material blocker note (replaces the native window.prompt) */}
      <InputDialog
        open={materialBlockerDialog.open}
        title="Report Missing Material"
        message={
          materialBlockerDialog.item
            ? `Report missing material for ${materialBlockerDialog.item.work_order_number}? This puts the operation on hold.`
            : undefined
        }
        label="Note"
        defaultValue={DEFAULT_MATERIAL_BLOCKER_NOTE}
        submitLabel="Report"
        pending={
          materialBlockerDialog.item !== null &&
          reportingBlockerOperationId === materialBlockerDialog.item.operation_id
        }
        onSubmit={handleReportMaterialBlocker}
        onCancel={() => {
          if (reportingBlockerOperationId === null) setMaterialBlockerDialog({ open: false, item: null });
        }}
      />
    </div>
  );
}
