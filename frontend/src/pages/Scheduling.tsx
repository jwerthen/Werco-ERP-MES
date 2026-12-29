import MaterialReadinessSummary from '../components/workorders/MaterialReadinessSummary';
import { getPriorityClasses, getPriorityLabel } from '../utils/priority';
import React, { useEffect, useState, useCallback, useMemo, useRef } from 'react';
import { useSearchParams } from 'react-router-dom';
import api from '../services/api';
import { isBefore, isAfter, isSameDay } from 'date-fns';
import { useWebSocket } from '../hooks/useWebSocket';
import { buildWsUrl, getAccessToken } from '../services/realtime';
import { usePermissions } from '../hooks/usePermissions';
import { KioskRunOrderChip } from '../components/kiosk/KioskQueueCard';
import {
  formatCentralDate,
  formatInCentralTime,
  getCentralDateStamp,
  getCentralTodayDate,
  getCentralTodayISODate,
  toCentralCalendarDate,
} from '../utils/centralTime';
import {
  ChevronLeftIcon,
  ChevronRightIcon,
  CalendarIcon,
  BoltIcon,
  ExclamationTriangleIcon,
  MagnifyingGlassIcon,
  FunnelIcon,
  ChevronDownIcon,
  XMarkIcon,
  ClockIcon,
  CheckCircleIcon,
  Squares2X2Icon,
} from '@heroicons/react/24/outline';
import { Modal } from '../components/ui/Modal';
import { Button, EmptyState, ErrorState, FormField, statusVariant, useToast } from '../components/ui';
import type { StatusVariant } from '../components/ui';
import WorkingCalendarEditor from '../components/scheduling/WorkingCalendarEditor';
import WorkloadDispatchPanel from '../components/scheduling/WorkloadDispatchPanel';
import type { SchedulingImpactRequest, SchedulingImpactResponse } from '../types/schedulingImpact';
import { MiniStat, MiniStatStrip } from '../components/cockpit';
import { PageHeader } from '../components/ui/PageHeader';

interface WorkCenter {
  id: number;
  code: string;
  name: string;
  capacity_hours_per_day: number;
}

interface ScheduledJob {
  id: number;
  work_order_id: number;
  work_order_number: string;
  current_operation_id: number;
  current_operation_name: string;
  current_operation_number?: string;
  current_operation_sequence: number;
  part_number: string;
  part_name: string;
  work_center_id: number;
  status: string;
  operation_status: string;
  scheduled_start?: string;
  scheduled_end?: string;
  due_date?: string;
  quantity: number;
  quantity_complete: number;
  priority: number;
  total_operations: number;
  operations_complete: number;
  remaining_hours: number;
  setup_hours: number;
  run_hours: number;
  /** Current op's work-center code, straight off the payload (chip context on a cross-machine list). */
  work_center_code?: string | null;
  /**
   * Manager-dictated run order (Dispatch Board): the CURRENT operation's
   * gap-free display position within its work center's live dispatch queue.
   * `null`/absent = unranked or not on the live queue. Display-only — a
   * per-machine rank is never a sort key on this cross-machine list.
   */
  run_order?: number | null;
}

interface DragState {
  job: ScheduledJob | null;
  isDragging: boolean;
}

interface DropTarget {
  wcId: number;
  date: string; // ISO date string
}

interface CapacityCellFocus {
  wcId: number;
  date: string;
}

interface CapacityForDate {
  work_center_id: number;
  work_center_code: string;
  date: string;
  capacity_hours: number;
  existing_hours?: number;
  projected_hours?: number;
  projected_total_hours?: number;
  used_hours: number;
  available_hours: number;
  utilization_pct: number;
  overloaded: boolean;
  jobs_on_date: { work_order_id: number; work_order_number: string; operation_name: string; hours: number; projected?: boolean }[];
}

interface CapacityHeatmapDay {
  date: string;
  scheduled_hours: number;
  capacity_hours: number;
  utilization_pct: number;
  job_count: number;
  overloaded: boolean;
}

interface CapacityHeatmapRow {
  work_center_id: number;
  work_center_code: string;
  work_center_name: string;
  capacity_hours_per_day: number;
  days: CapacityHeatmapDay[];
}

interface CapacityHeatmapResponse {
  start_date: string;
  end_date: string;
  overload_cells: number;
  overloaded_work_centers: number[];
  work_centers: CapacityHeatmapRow[];
}

interface MachineCapacityOverview extends CapacityHeatmapRow {
  scheduled_hours: number;
  capacity_hours: number;
  utilization_pct: number;
  available_hours: number;
  overloaded_days: number;
}

// Solid-fill Gantt-bar color per canonical status variant. The bars are a
// page-specific solid-fill visualization (white text), not badge pills — but
// the variant is resolved through the central statusVariant() so shared
// statuses (in_progress, ready, on_hold, complete) stay in sync with the rest
// of the app instead of drifting.
const variantBarFill: Record<StatusVariant, string> = {
  green: 'bg-emerald-600',
  blue: 'bg-blue-500/100',
  amber: 'bg-amber-500/100',
  red: 'bg-red-500/100',
  slate: 'bg-slate-500',
};

const statusBarFill = (status: string): string => variantBarFill[statusVariant(status)];

// Calendar-only dates use the shared noon-UTC anchor. Host-local midnight can
// belong to the previous Central day (and DST can shift host-local additions).
const addCalendarDays = (day: Date, count: number): Date => {
  const next = new Date(day);
  next.setUTCDate(next.getUTCDate() + count);
  return next;
};

const getCurrentWeekStart = (): Date => {
  const today = getCentralTodayDate();
  return addCalendarDays(today, -((today.getUTCDay() + 6) % 7));
};

const priorityColors: Record<number, string> = {
  1: 'border-l-red-500',
  2: 'border-l-red-400',
  3: 'border-l-orange-500',
  5: 'border-l-blue-500',
  7: 'border-l-gray-400',
  10: 'border-l-gray-300',
};


export default function Scheduling() {
  const { can } = usePermissions();
  const { showToast } = useToast();
  const [calendarCenter, setCalendarCenter] = useState<WorkCenter | null>(null);
  const [showFlowControl, setShowFlowControl] = useState(false);
  const [workCenters, setWorkCenters] = useState<WorkCenter[]>([]);
  const [jobs, setJobs] = useState<ScheduledJob[]>([]);
  const [capacityHeatmap, setCapacityHeatmap] = useState<CapacityHeatmapResponse | null>(null);
  const [loading, setLoading] = useState(true);
  const [loadError, setLoadError] = useState(false);
  // Stays false until a fetch succeeds, so an empty initial list is unknown
  // rather than a clear zero. A later failed refresh keeps the last good counts.
  const [scheduleLoaded, setScheduleLoaded] = useState(false);
  const [weekStart, setWeekStart] = useState(getCurrentWeekStart);
  const [daysToShow, setDaysToShow] = useState(7);
  const [selectedJob, setSelectedJob] = useState<ScheduledJob | null>(null);
  const [showScheduleModal, setShowScheduleModal] = useState(false);
  const [scheduleForm, setScheduleForm] = useState({ scheduled_start: '', scheduled_end: '', work_center_id: 0 });
  const [updatingPriorityWorkOrderId, setUpdatingPriorityWorkOrderId] = useState<number | null>(null);
  const [schedulingEarliestWorkOrderId, setSchedulingEarliestWorkOrderId] = useState<number | null>(null);
  const [priorityReason, setPriorityReason] = useState('');
  const [showScheduledRows, setShowScheduledRows] = useState(true);
  const [selectedWorkOrderIds, setSelectedWorkOrderIds] = useState<Set<number>>(new Set());
  const [bulkPriority, setBulkPriority] = useState(5);
  const [bulkWorkCenterId, setBulkWorkCenterId] = useState<number | ''>('');
  const [bulkShiftDays, setBulkShiftDays] = useState(1);
  const [schedulePending, setSchedulePending] = useState(false);
  const schedulePendingRef = useRef(false);
  const pendingJobsRef = useRef(new Set<number>());
  const [pendingJobIds, setPendingJobIds] = useState(new Set<number>());
  const capacityRequestRef = useRef(0);
  const loadRequestRef = useRef(0);
  const publishedLoadRef = useRef(new Map<string, number>());
  const loadDataRef = useRef<() => void>(() => undefined);
  const visibleRangeRef = useRef('');
  const beginJob = (id: number) => {
    if (pendingJobsRef.current.has(id) || bulkPendingRef.current) return false;
    pendingJobsRef.current.add(id);
    setPendingJobIds(new Set(pendingJobsRef.current));
    return true;
  };
  const endJob = (id: number) => {
    pendingJobsRef.current.delete(id);
    setPendingJobIds(new Set(pendingJobsRef.current));
  };
  const bulkPendingRef = useRef(false);
  const impactPendingRef = useRef(false);
  const [impactRequest, setImpactRequest] = useState<SchedulingImpactRequest | null>(null);
  const [impactPlan, setImpactPlan] = useState<SchedulingImpactResponse | null>(null);
  const [impactPending, setImpactPending] = useState<'preview' | 'apply' | null>(null);
  const [impactError, setImpactError] = useState<string | null>(null);
  const [impactStale, setImpactStale] = useState(false);
  const [impactUnconfirmed, setImpactUnconfirmed] = useState(false);
  const [bulkResults, setBulkResults] = useState<Array<{ number: string; result: string }>>([]);
  const retryBulkRef = useRef<(() => Promise<void>) | null>(null);
  const [bulkActionRunning, setBulkActionRunning] = useState<string | null>(null);
  const realtimeRefreshRef = useRef<NodeJS.Timeout | null>(null);
  const scheduleBoardRef = useRef<HTMLDivElement | null>(null);
  const scheduleQueueRef = useRef<HTMLDivElement | null>(null);
  const realtimeUrl = useMemo(() => {
    const token = getAccessToken();
    return buildWsUrl('/ws/updates', token ? { token } : undefined);
  }, []);
  
  // Drag and drop state
  const [dragState, setDragState] = useState<DragState>({ job: null, isDragging: false });
  const [dropTarget, setDropTarget] = useState<DropTarget | null>(null);
  const [capacityCellFocus, setCapacityCellFocus] = useState<CapacityCellFocus | null>(null);
  const canEditPriority = can('work_orders:edit');

  // Enhanced schedule modal state
  const [capacityPreview, setCapacityPreview] = useState<CapacityForDate | null>(null);
  const [loadingCapacity, setLoadingCapacity] = useState(false);
  const [forwardSchedule, setForwardSchedule] = useState(true);

  // Inline date editing
  const [inlineEditJobId, setInlineEditJobId] = useState<number | null>(null);
  const [inlineEditDate, setInlineEditDate] = useState('');

  // Auto-schedule state

  // Search and filter
  const [searchQuery, setSearchQuery] = useState('');
  // The work-center filter lives in the URL (`?work_center=<id>`, ProcessSheets
  // idiom) so a filtered queue survives reload and can be shared; an absent or
  // non-numeric param falls back to '' (all work centers, clean URL).
  const [searchParams, setSearchParams] = useSearchParams();
  const workCenterParam = parseInt(searchParams.get('work_center') ?? '', 10);
  const filterWorkCenter: number | '' = Number.isNaN(workCenterParam) ? '' : workCenterParam;
  const setFilterWorkCenter = (value: number | '') => {
    const next = new URLSearchParams(searchParams);
    if (value === '') {
      next.delete('work_center');
    } else {
      next.set('work_center', String(value));
    }
    setSearchParams(next);
  };
  const [showBulkActions, setShowBulkActions] = useState(false);

  // Collapsible Machine Capacity section
  const [showMachineCapacity, setShowMachineCapacity] = useState(false);
  const initialCapacityReviewedRef = useRef(false);

  // Generate days for display: Monday-Saturday only (skip Sundays)
  const days = useMemo(
    () =>
      Array.from({ length: daysToShow }, (_, i) => addCalendarDays(weekStart, i)).filter(
        (day) => formatInCentralTime(day, { weekday: 'short' }) !== 'Sun'
      ),
    [daysToShow, weekStart]
  );
  const visibleStart = days[0] || weekStart;
  const visibleEnd = days[days.length - 1] || addCalendarDays(weekStart, daysToShow - 1);
  const todayStamp = getCentralTodayISODate();
  visibleRangeRef.current = `${getCentralDateStamp(visibleStart)}|${getCentralDateStamp(visibleEnd)}`;

  const openJobs = useMemo(() => jobs.filter((job) => job.status !== 'complete'), [jobs]);

  // The queue renders in SERVER order — no client re-sort. GET
  // /scheduling/work-orders already orders by priority -> due date -> WO number,
  // and `run_order` (the current op's rank on its work center's live dispatch
  // queue) is display-only chip context: a per-machine rank is NOT a global
  // sort key on this cross-machine list.
  const scheduleQueue = openJobs;

  const queueRows = useMemo(
    () => (showScheduledRows ? scheduleQueue : scheduleQueue.filter((job) => !job.scheduled_start)),
    [scheduleQueue, showScheduledRows]
  );

  const filteredQueueRows = useMemo(() => {
    let rows = queueRows;
    if (searchQuery) {
      const q = searchQuery.toLowerCase();
      rows = rows.filter(
        (job) =>
          job.work_order_number.toLowerCase().includes(q) ||
          job.part_number.toLowerCase().includes(q) ||
          job.part_name.toLowerCase().includes(q)
      );
    }
    if (filterWorkCenter) {
      rows = rows.filter((job) => job.work_center_id === filterWorkCenter);
    }
    return rows;
  }, [queueRows, searchQuery, filterWorkCenter]);

  const selectedQueueJobs = useMemo(
    () => scheduleQueue.filter((job) => selectedWorkOrderIds.has(job.work_order_id)),
    [scheduleQueue, selectedWorkOrderIds]
  );

  const selectedVisibleQueueJobs = useMemo(
    () => filteredQueueRows.filter(job => selectedWorkOrderIds.has(job.work_order_id)),
    [filteredQueueRows, selectedWorkOrderIds]
  );

  useEffect(() => {
    setSelectedWorkOrderIds((previous) => {
      const activeIds = new Set(scheduleQueue.map((job) => job.work_order_id));
      return new Set(Array.from(previous).filter((id) => activeIds.has(id)));
    });
  }, [scheduleQueue]);

  const stats = useMemo(() => {
    const unscheduledCount = openJobs.filter((j) => !j.scheduled_start).length;
    const scheduledCount = openJobs.filter((j) => j.scheduled_start).length;
    const overdueCount = openJobs.filter((j) => j.due_date && j.due_date < todayStamp).length;
    const overloadedWcCount = capacityHeatmap?.overloaded_work_centers?.length || 0;
    const totalHoursRemaining = openJobs.reduce((sum, j) => sum + j.remaining_hours, 0);
    return { unscheduledCount, scheduledCount, overdueCount, overloadedWcCount, totalHoursRemaining };
  }, [openJobs, todayStamp, capacityHeatmap]);

  const machineCapacityOverview = useMemo<MachineCapacityOverview[]>(() => {
    return (capacityHeatmap?.work_centers || [])
      .map((row) => {
        const scheduledHours = row.days.reduce((sum, day) => sum + day.scheduled_hours, 0);
        const capacityHours = row.days.reduce((sum, day) => sum + day.capacity_hours, 0);
        const overloadedDays = row.days.filter((day) => day.overloaded).length;
        const utilizationPct = capacityHours > 0 ? (scheduledHours / capacityHours) * 100 : 0;
        return {
          ...row,
          scheduled_hours: scheduledHours,
          capacity_hours: capacityHours,
          utilization_pct: utilizationPct,
          available_hours: Math.max(0, capacityHours - scheduledHours),
          overloaded_days: overloadedDays,
        };
      })
      .sort((a, b) => b.utilization_pct - a.utilization_pct);
  }, [capacityHeatmap]);

  const loadData = useCallback(async () => {
    // Overlapping loads are kept or dropped by the week they fetched. A success
    // for the week still on screen is published when no newer success for that
    // same week has already landed, including after a later call failed. A
    // success for another week does not block this one. A success for a week
    // the user left, or an older success after a newer one for the same week,
    // is dropped. A failure is shown only when that call is still the latest
    // one for the week on screen.
    const requestId = ++loadRequestRef.current;
    const startDate = getCentralDateStamp(visibleStart);
    const endDate = getCentralDateStamp(visibleEnd);
    const rangeKey = `${startDate}|${endDate}`;
    const current = () => requestId === loadRequestRef.current;
    const rangeStillVisible = () => visibleRangeRef.current === rangeKey;
    try {
      const [wcRes, jobsRes, heatmapRes] = await Promise.all([
        api.getWorkCenters(),
        api.getSchedulableWorkOrders({
          start_date: startDate,
          end_date: endDate
        }),
        api.getCapacityHeatmap(startDate, endDate),
      ]);
      const publishedForWeek = publishedLoadRef.current.get(rangeKey) ?? 0;
      if (!rangeStillVisible() || requestId < publishedForWeek) return;
      publishedLoadRef.current.set(rangeKey, requestId);
      setWorkCenters(wcRes);
      // Scheduling stores date-level values in legacy DateTime columns. Keep
      // their calendar date; interpreting midnight as a UTC instant shifts the
      // reviewed day backward in Central time.
      setJobs(jobsRes.map((job: ScheduledJob) => ({
        ...job,
        scheduled_start: job.scheduled_start?.split('T')[0],
        scheduled_end: job.scheduled_end?.split('T')[0],
      })));
      setCapacityHeatmap(heatmapRes);
      setScheduleLoaded(true);
      setLoadError(false);
      if (!initialCapacityReviewedRef.current) {
        initialCapacityReviewedRef.current = true;
        setShowMachineCapacity(Boolean(
          heatmapRes.overloaded_work_centers?.length || heatmapRes.overload_cells ||
          heatmapRes.work_centers?.some((center: CapacityHeatmapRow) => center.days.some(day => day.overloaded || day.scheduled_hours > day.capacity_hours))
        ));
      }
    } catch (err) {
      if (!rangeStillVisible() || !current()) return;
      console.error('Failed to load scheduling data:', err);
      setLoadError(true);
    } finally {
      if (current()) setLoading(false);
    }
  }, [visibleEnd, visibleStart]);
  loadDataRef.current = () => {
    void loadData();
  };

  const scheduleRealtimeRefresh = useCallback(() => {
    if (realtimeRefreshRef.current) return;
    realtimeRefreshRef.current = setTimeout(() => {
      realtimeRefreshRef.current = null;
      loadDataRef.current();
    }, 800);
  }, []);

  useWebSocket({
    url: realtimeUrl,
    enabled: true,
    onMessage: (message) => {
      if (message.type === 'connected' || message.type === 'ping') return;
      if (['work_order_update', 'shop_floor_update', 'dashboard_update'].includes(message.type)) {
        scheduleRealtimeRefresh();
      }
    }
  });

  useEffect(() => {
    void loadData();
    return () => {
      // A refresh scheduled on the previous week must not fire after the
      // visible week changes. Its closure would fetch the old range.
      if (realtimeRefreshRef.current) {
        clearTimeout(realtimeRefreshRef.current);
        realtimeRefreshRef.current = null;
      }
    };
  }, [loadData]);

  // Get jobs that START on a specific day OR are continuing from a previous week
  const getJobsStartingOnDay = (wcId: number, day: Date, dayIdx: number): ScheduledJob[] => {
    return jobs.filter(job => {
      if (job.work_center_id !== wcId) return false;
      if (!job.scheduled_start) return false;
      
      const jobStart = toCentralCalendarDate(job.scheduled_start);
      const jobEnd = toCentralCalendarDate(job.scheduled_end || job.scheduled_start);
      if (!jobStart || !jobEnd) return false;
      
      // Job starts on this exact day
      if (isSameDay(jobStart, day)) return true;
      
      // Job started before this week but continues into it - show on first visible day
      if (dayIdx === 0 && isBefore(jobStart, day) && (isAfter(jobEnd, day) || isSameDay(jobEnd, day))) {
        return true;
      }
      
      return false;
    });
  };

  // Calculate span of a job in days within the visible range (counting only visible days)
  const getJobSpan = (job: ScheduledJob, day: Date, dayIdx: number): number => {
    if (!job.scheduled_start) return 1;
    
    const jobStart = toCentralCalendarDate(job.scheduled_start);
    const jobEnd = toCentralCalendarDate(job.scheduled_end || job.scheduled_start);
    if (!jobStart || !jobEnd) return 1;
    
    // If job started before current view, calculate from current day
    const effectiveStart = isBefore(jobStart, day) ? day : jobStart;
    
    // Count how many visible days this job spans
    let spanCount = 0;
    for (let i = dayIdx; i < days.length; i++) {
      const checkDay = days[i];
      if (isBefore(checkDay, effectiveStart)) continue;
      if (isAfter(checkDay, jobEnd)) break;
      spanCount++;
    }
    
    return Math.max(1, spanCount);
  };

  // Check if a job spans through a specific day (but doesn't start on it and isn't continuing from prev week)
  const isJobSpanningDay = (wcId: number, day: Date, dayIdx: number): ScheduledJob | null => {
    for (const job of jobs) {
      if (job.work_center_id !== wcId) continue;
      if (!job.scheduled_start || !job.scheduled_end) continue;
      
      const jobStart = toCentralCalendarDate(job.scheduled_start);
      const jobEnd = toCentralCalendarDate(job.scheduled_end);
      if (!jobStart || !jobEnd) continue;
      
      // Skip if this is the first day (those are handled by getJobsStartingOnDay)
      if (dayIdx === 0) continue;
      
      // Check if day is between start and end (exclusive of start day)
      if (isAfter(day, jobStart) && (isBefore(day, jobEnd) || isSameDay(day, jobEnd))) {
        return job;
      }
    }
    return null;
  };

  const getUnscheduledJobs = (wcId: number) => {
    return openJobs.filter((job) => job.work_center_id === wcId && !job.scheduled_start);
  };

  const openScheduleModal = (job: ScheduledJob) => {
    setSelectedJob(job);
    setScheduleForm({
      scheduled_start: job.scheduled_start ? getCentralDateStamp(job.scheduled_start) : getCentralTodayISODate(),
      scheduled_end: job.scheduled_end ? job.scheduled_end.split('T')[0] : '',
      work_center_id: job.work_center_id
    });
    setShowScheduleModal(true);
  };

  // Drag and drop handlers
  const handleDragStart = (e: React.DragEvent, job: ScheduledJob) => {
    if (pendingJobsRef.current.has(job.work_order_id) || bulkPendingRef.current) { e.preventDefault(); return; }
    setDragState({ job, isDragging: true });
    e.dataTransfer.effectAllowed = 'move';
    e.dataTransfer.setData('text/plain', job.work_order_id.toString());
  };

  const handleDragEnd = () => {
    setDragState({ job: null, isDragging: false });
    setDropTarget(null);
  };

  const handleDragOverCell = (e: React.DragEvent, wcId: number, dateStr: string) => {
    e.preventDefault();
    e.stopPropagation();
    e.dataTransfer.dropEffect = 'move';
    if (!dropTarget || dropTarget.wcId !== wcId || dropTarget.date !== dateStr) {
      setDropTarget({ wcId, date: dateStr });
    }
  };

  const handleDragLeaveCell = (e: React.DragEvent) => {
    // Only clear if leaving the cell entirely (not entering a child)
    const related = e.relatedTarget as HTMLElement | null;
    if (!related || !e.currentTarget.contains(related)) {
      setDropTarget(null);
    }
  };

  const handleDropOnCell = async (e: React.DragEvent, targetWcId: number, targetDate: string) => {
    e.preventDefault();
    e.stopPropagation();
    setDropTarget(null);

    const job = dragState.job;
    if (!job) {
      setDragState({ job: null, isDragging: false });
      return;
    }

    if (!beginJob(job.work_order_id)) return;
    try {
      // If work center changed, move it first
      if (job.work_center_id !== targetWcId) {
        await api.updateOperationWorkCenter(job.current_operation_id, targetWcId);
      }
      // Schedule to the target date
      await api.scheduleWorkOrder(job.work_order_id, {
        scheduled_start: targetDate,
        work_center_id: targetWcId,
      });
    } catch (err: any) {
      showToast('error', `${job.work_order_number}: ${err.response?.data?.detail || 'Scheduling failed'}. Refreshing the saved machine and date; a machine move may already have succeeded. Review the refreshed job before retrying.`);
    } finally {
      await loadData();
      endJob(job.work_order_id);
    }

    setDragState({ job: null, isDragging: false });
  };

  // Drop on work center row header (no specific date - just move work center)
  const handleDropOnRow = async (e: React.DragEvent, targetWcId: number) => {
    e.preventDefault();
    e.stopPropagation();
    setDropTarget(null);

    const job = dragState.job;
    if (!job || job.work_center_id === targetWcId) {
      setDragState({ job: null, isDragging: false });
      return;
    }

    if (!beginJob(job.work_order_id)) return;
    try {
      await api.updateOperationWorkCenter(job.current_operation_id, targetWcId);
    } catch (err: any) {
      showToast('error', `${job.work_order_number}: ${err.response?.data?.detail || 'Failed to move work order'}. Review the refreshed machine assignment before retrying.`);
    } finally {
      await loadData();
      endJob(job.work_order_id);
      setDragState({ job: null, isDragging: false });
    }
  };

  const handleSchedule = async (e: React.FormEvent) => {
    e.preventDefault();
    if (!selectedJob || schedulePendingRef.current) return;
    schedulePendingRef.current = true;
    setSchedulePending(true);
    try {
      await api.scheduleWorkOrder(selectedJob.work_order_id, {
        scheduled_start: scheduleForm.scheduled_start,
        work_center_id: scheduleForm.work_center_id || selectedJob.work_center_id,
        forward_schedule: forwardSchedule,
      });
      setShowScheduleModal(false);
      setCapacityPreview(null);
      await loadData();
    } catch (err: any) {
      showToast('error', err.response?.data?.detail || 'Failed to schedule');
    } finally {
      schedulePendingRef.current = false;
      setSchedulePending(false);
    }
  };

  const handleUnschedule = async (job: ScheduledJob) => {
    if (!beginJob(job.work_order_id)) return;
    try {
      await api.unscheduleWorkOrder(job.work_order_id);
      setShowScheduleModal(false);
      setCapacityPreview(null);
      await loadData();
    } catch (err: any) {
      showToast('error', err.response?.data?.detail || 'Failed to unschedule');
    } finally { endJob(job.work_order_id); }
  };

  const loadCapacityPreview = useCallback(async (workCenterId: number, dateStr: string, job: ScheduledJob | null, shouldForwardSchedule: boolean) => {
    if (!workCenterId || !dateStr) {
      setCapacityPreview(null);
      return;
    }
    const requestId = ++capacityRequestRef.current;
    setLoadingCapacity(true);
    try {
      const data = await api.getCapacityForDate(workCenterId, dateStr, {
        work_order_id: job?.work_order_id,
        forward_schedule: shouldForwardSchedule,
      });
      if (requestId === capacityRequestRef.current) setCapacityPreview(data);
    } catch {
      if (requestId === capacityRequestRef.current) setCapacityPreview(null);
    } finally {
      if (requestId === capacityRequestRef.current) setLoadingCapacity(false);
    }
  }, []);

  // Load capacity when schedule form changes
  useEffect(() => {
    if (showScheduleModal && scheduleForm.scheduled_start && scheduleForm.work_center_id) {
      loadCapacityPreview(scheduleForm.work_center_id, scheduleForm.scheduled_start, selectedJob, forwardSchedule);
    } else {
      setCapacityPreview(null);
    }
  }, [showScheduleModal, scheduleForm.scheduled_start, scheduleForm.work_center_id, selectedJob, forwardSchedule, loadCapacityPreview]);

  const handleInlineDateSave = async (job: ScheduledJob) => {
    if (pendingJobsRef.current.has(job.work_order_id)) return;
    if (!inlineEditDate) {
      setInlineEditJobId(null);
      return;
    }
    if (!beginJob(job.work_order_id)) return;
    try {
      await api.scheduleWorkOrder(job.work_order_id, {
        scheduled_start: inlineEditDate,
        work_center_id: job.work_center_id,
      });
      setInlineEditJobId(null);
      setInlineEditDate('');
      await loadData();
    } catch (err: any) {
      showToast('error', err.response?.data?.detail || 'Failed to reschedule');
    } finally { endJob(job.work_order_id); }
  };

  const requestImpactPreview = async (request: SchedulingImpactRequest, refresh = false) => {
    if (impactPendingRef.current || pendingJobsRef.current.size > 0 || (bulkPendingRef.current && !refresh)) return;
    if (!request.work_order_ids.length) {
      showToast('info', 'Select at least one visible work order first.');
      return;
    }
    if (request.work_order_ids.length > 50) {
      showToast('error', 'Review up to 50 work orders at a time. Narrow the visible selection.');
      return;
    }
    if (request.action === 'shift' && (!request.shift_days || Math.abs(request.shift_days) > 30)) {
      showToast('error', 'Choose a shift from −30 to 30 days, excluding zero.');
      return;
    }
    bulkPendingRef.current = true;
    impactPendingRef.current = true;
    setImpactRequest(request);
    setImpactPending('preview');
    setImpactPlan(null);
    setImpactError(null);
    setImpactStale(false);
    setImpactUnconfirmed(false);
    try {
      setImpactPlan(await api.previewSchedulingImpact(request));
    } catch (err: any) {
      setImpactError(
        err.response?.data?.detail ||
          'Could not load the impact preview. No scheduling changes were requested. Try again.'
      );
    } finally {
      impactPendingRef.current = false;
      setImpactPending(null);
    }
  };

  const closeImpactPreview = () => {
    if (impactPendingRef.current) return;
    if (impactUnconfirmed || impactStale) void loadData();
    bulkPendingRef.current = false;
    setImpactRequest(null);
    setImpactPlan(null);
    setImpactError(null);
  };

  const applyImpactPlan = async () => {
    if (impactPendingRef.current || !impactPlan?.plan_token || impactStale) return;
    impactPendingRef.current = true;
    setImpactPending('apply');
    setImpactError(null);
    try {
      const result = await api.applySchedulingImpact(impactPlan.plan_token);
      const applied = new Set(result.applied_work_order_ids);
      setBulkResults(
        impactPlan.jobs.map(job => ({
          number: job.work_order_number,
          result: applied.has(job.work_order_id)
            ? result.already_applied
              ? 'Reviewed plan already applied'
              : 'Reviewed plan applied'
            : `${job.outcome === 'blocked' ? 'Blocked' : 'Skipped'}: ${job.reason}`,
        }))
      );
      // Remove only the reviewed successes; hidden selections and blocked jobs survive.
      setSelectedWorkOrderIds(
        previous =>
          new Set([
            ...Array.from(previous).filter(id => !applied.has(id)),
            ...impactPlan.jobs.filter(job => !applied.has(job.work_order_id)).map(job => job.work_order_id),
          ])
      );
      retryBulkRef.current = null;
      await loadData();
      setImpactRequest(null);
      setImpactPlan(null);
      setImpactUnconfirmed(false);
      bulkPendingRef.current = false;
      showToast('success', result.message);
    } catch (err: any) {
      const stale = err.response?.status === 409;
      setImpactStale(stale);
      setImpactUnconfirmed(!stale);
      setImpactError(
        err.response?.data?.detail ||
          'The result could not be confirmed. Retry this same reviewed plan to check or finish it without shifting dates twice.'
      );
      if (stale) await loadData();
    } finally {
      impactPendingRef.current = false;
      setImpactPending(null);
    }
  };

  const handleAutoScheduleAll = () =>
    requestImpactPreview({
      action: 'earliest',
      work_order_ids: filteredQueueRows.filter(job => !job.scheduled_start).map(job => job.work_order_id),
    });

  const handleScheduleEarliest = async (job: ScheduledJob) => {
    if (!beginJob(job.work_order_id)) return;
    setSchedulingEarliestWorkOrderId(job.work_order_id);
    try {
      await api.scheduleWorkOrderEarliest(job.work_order_id, {
        work_center_id: job.work_center_id,
        forward_schedule: forwardSchedule,
      });
      await loadData();
    } catch (err: any) {
      showToast('error', err.response?.data?.detail || 'Failed to schedule earliest');
    } finally {
      endJob(job.work_order_id);
      setSchedulingEarliestWorkOrderId(null);
    }
  };

  const handlePriorityChange = async (workOrderId: number, priorityRaw: string) => {
    const priority = parseInt(priorityRaw, 10);
    if (Number.isNaN(priority)) return;

    const existing = jobs.find((job) => job.work_order_id === workOrderId);
    if (!existing || existing.priority === priority) return;

    if (!beginJob(workOrderId)) return;
    setUpdatingPriorityWorkOrderId(workOrderId);
    try {
      const reason = priorityReason.trim() || undefined;
      await api.updateWorkOrderPriority(workOrderId, priority, reason);
      setJobs((prev) =>
        prev.map((job) =>
          job.work_order_id === workOrderId ? { ...job, priority } : job
        )
      );
      if (reason) {
        setPriorityReason('');
      }
    } catch (err: any) {
      showToast('error', err.response?.data?.detail || 'Failed to update priority');
    } finally {
      endJob(workOrderId);
      setUpdatingPriorityWorkOrderId(null);
    }
  };

  const runBulkAction = async (
    actionKey: string,
    actionRunner: (job: ScheduledJob) => Promise<'success' | 'skipped'>,
    targetJobs: ScheduledJob[] = selectedQueueJobs
  ) => {
    if (bulkPendingRef.current || pendingJobsRef.current.size > 0) return;
    if (targetJobs.length === 0) {
      showToast('info', 'Select at least one work order first.');
      return;
    }

    bulkPendingRef.current = true;
    setBulkActionRunning(actionKey);
    const outcomes: Array<{ number: string; result: string }> = [];
    const failedJobs: ScheduledJob[] = [];
    let success = 0;
    let skipped = 0;
    let failed = 0;

    for (const job of targetJobs) {
      try {
        const result = await actionRunner(job);
        outcomes.push({ number: job.work_order_number, result: result === 'skipped' ? 'Skipped: no applicable change' : 'Updated' });
        if (result === 'skipped') {
          skipped += 1;
        } else {
          success += 1;
        }
      } catch (err: any) {
        failedJobs.push(job);
        outcomes.push({ number: job.work_order_number, result: err.response?.data?.detail || 'Update failed. Retry this work order.' });
        failed += 1;
        console.error(`Bulk action failed for ${job.work_order_number}`, err);
      }
    }

    bulkPendingRef.current = false;
    setBulkActionRunning(null);
    setBulkResults(outcomes);
    setSelectedWorkOrderIds(new Set(failedJobs.map(job => job.work_order_id)));
    retryBulkRef.current = failedJobs.length ? () => runBulkAction(actionKey, actionRunner, failedJobs) : null;
    await loadData();
    showToast(
      failed > 0 ? 'error' : 'success',
      `Bulk action complete. Updated: ${success}, skipped: ${skipped}, failed: ${failed}.`
    );
  };

  const handleBulkSetPriority = async () => {
    const reason = priorityReason.trim() || undefined;
    await runBulkAction('priority', async (job) => {
      await api.updateWorkOrderPriority(job.work_order_id, bulkPriority, reason);
      return 'success';
    });
    if (reason) {
      setPriorityReason('');
    }
  };

  const handleBulkMoveWorkCenter = async () => {
    if (!bulkWorkCenterId) {
      showToast('info', 'Select a target work center first.');
      return;
    }
    await runBulkAction('work-center', async (job) => {
      await api.updateOperationWorkCenter(job.current_operation_id, bulkWorkCenterId);
      return 'success';
    });
  };

  const handleBulkShiftDates = () =>
    requestImpactPreview({
      action: 'shift',
      shift_days: bulkShiftDays,
      work_order_ids: selectedVisibleQueueJobs.map(job => job.work_order_id),
    });

  const handleBulkScheduleEarliest = () =>
    requestImpactPreview({
      action: 'earliest',
      work_order_ids: selectedVisibleQueueJobs.map(job => job.work_order_id),
    });

  const toggleRowSelection = (workOrderId: number) => {
    setSelectedWorkOrderIds((previous) => {
      const next = new Set(previous);
      if (next.has(workOrderId)) {
        next.delete(workOrderId);
      } else {
        next.add(workOrderId);
      }
      return next;
    });
  };

  const selectAllVisibleRows = () => {
    setSelectedWorkOrderIds(new Set(filteredQueueRows.map((job) => job.work_order_id)));
  };

  const clearSelections = () => {
    setSelectedWorkOrderIds(new Set());
  };



  const capacityDayClass = (day: CapacityHeatmapDay) => {
    if (day.overloaded || day.utilization_pct > 100) return 'bg-red-500 text-white border-red-400';
    if (day.utilization_pct >= 90) return 'bg-amber-500 text-slate-950 border-amber-300';
    if (day.utilization_pct >= 70) return 'bg-yellow-400 text-slate-950 border-yellow-200';
    if (day.scheduled_hours > 0) return 'bg-emerald-500 text-slate-950 border-emerald-300';
    return 'bg-slate-700 text-slate-300 border-slate-600';
  };

  const capacityStatusLabel = (day: CapacityHeatmapDay) => {
    if (day.overloaded || day.utilization_pct > 100) return 'Over capacity';
    if (day.utilization_pct >= 90) return 'Near full';
    if (day.utilization_pct >= 70) return 'Busy';
    if (day.scheduled_hours > 0) return 'Scheduled';
    return day.capacity_hours === 0 ? 'Closed' : 'Open';
  };

  const handleCapacityDaySelect = (workCenterId: number, date: string) => {
    setCapacityCellFocus({ wcId: workCenterId, date });
    scheduleBoardRef.current?.scrollIntoView({ behavior: 'smooth', block: 'start' });
    window.requestAnimationFrame(() => {
      const cell = document.querySelector<HTMLElement>(`[data-capacity-cell="${workCenterId}-${date}"]`);
      cell?.scrollIntoView({ behavior: 'smooth', block: 'center', inline: 'center' });
    });
  };

  const navigateWeek = (direction: number) => {
    setWeekStart(addCalendarDays(weekStart, direction * 7));
    setCapacityCellFocus(null);
  };

  const goToToday = () => {
    setWeekStart(getCurrentWeekStart());
    setCapacityCellFocus(null);
  };

  if (loading) {
    return (
      <div className="space-y-4">
        <p className="sr-only" role="status">
          Loading production schedule
        </p>
        <div className="flex min-w-0 flex-col gap-3 sm:flex-row sm:items-start sm:justify-between">
          <div>
            <div className="h-8 w-56 rounded-sm bg-fd-sunken" />
            <div className="mt-2 h-4 w-40 rounded-sm bg-fd-sunken" />
          </div>
          <div className="flex gap-2">
            <div className="h-8 w-40 rounded-sm bg-fd-raised" />
            <div className="h-8 w-28 rounded-sm bg-fd-raised" />
          </div>
        </div>
        <div className="grid grid-cols-2 gap-2 sm:grid-cols-3 lg:grid-cols-5">
          {Array.from({ length: 5 }).map((_, i) => (
            <div
              key={i}
              data-testid="schedule-stat-skeleton"
              className="animate-pulse rounded-sm border border-fd-line bg-fd-panel p-2.5"
            >
              <div className="h-3 w-20 rounded-sm bg-fd-sunken" />
              <div className="mt-2 h-6 w-12 rounded-sm bg-fd-raised" />
            </div>
          ))}
        </div>
        <div className="card p-0">
          <div className="skeleton h-96 w-full" />
        </div>
      </div>
    );
  }

  return (
    <div className="space-y-3">
      <PageHeader
        title="Production Schedule"
        description={
          <>
            {formatCentralDate(visibleStart, { month: 'short', day: 'numeric', year: undefined })} &ndash;{' '}
            {formatCentralDate(visibleEnd)}
          </>
        }
        actions={
          <>
            <Button
              variant="secondary"
              size="sm"
              onClick={() => setShowFlowControl(v => !v)}
              title="LUMS COR Workload Control and ATC/COVERT priority dispatch ranking"
            >
              {showFlowControl ? 'Hide WLC & Dispatch' : 'WLC & Dispatch'}
            </Button>
            <Button
              onClick={handleAutoScheduleAll}
              disabled={!!impactRequest || !!bulkActionRunning || pendingJobIds.size > 0}
              size="sm"
              className="flex items-center disabled:opacity-50"
              title="Auto-schedule all unscheduled work orders to their earliest available capacity"
            >
              <BoltIcon className="h-4 w-4 mr-1" />
              Preview Visible Unscheduled
            </Button>
            <div className="flex items-center gap-0.5 border-l border-fd-line pl-2 ml-1">
              <button
                type="button"
                onClick={() => navigateWeek(-1)}
                aria-label="Previous week"
                className="rounded-sm p-1.5 text-fd-mute hover:bg-white/5 hover:text-fd-ink"
              >
                <ChevronLeftIcon className="h-4 w-4" aria-hidden="true" />
              </button>
              <Button variant="secondary" size="sm" onClick={goToToday} className="flex items-center">
                <CalendarIcon className="h-3.5 w-3.5 mr-1" />
                Today
              </Button>
              <button
                type="button"
                onClick={() => navigateWeek(1)}
                aria-label="Next week"
                className="rounded-sm p-1.5 text-fd-mute hover:bg-white/5 hover:text-fd-ink"
              >
                <ChevronRightIcon className="h-4 w-4" aria-hidden="true" />
              </button>
            </div>
          </>
        }
      />

      {calendarCenter && <WorkingCalendarEditor center={calendarCenter} onClose={() => setCalendarCenter(null)} onSaved={() => { setImpactStale(true); void loadData(); }} />}
      {showFlowControl && <WorkloadDispatchPanel onClose={() => setShowFlowControl(false)} onChanged={() => { setImpactStale(true); void loadData(); }} />}

      {/* Load error */}
      {loadError && (
        <ErrorState
          message="Could not load scheduling data."
          onRetry={loadData}
        />
      )}

      {/* Unscheduled and overdue follow the dashboard exception rule once a
          load has succeeded. Until then the counts are unknown, not a clear
          zero. Scheduled and the machine totals stay neutral. */}
      <MiniStatStrip>
        <MiniStat
          icon={CalendarIcon}
          iconBg={!scheduleLoaded ? 'bg-fd-raised' : stats.unscheduledCount > 0 ? 'bg-fd-amber/15' : 'bg-fd-green/15'}
          iconColor={!scheduleLoaded ? 'text-fd-mute' : stats.unscheduledCount > 0 ? 'text-fd-amber' : 'text-fd-green'}
          label="Unscheduled"
          value={scheduleLoaded ? stats.unscheduledCount : '—'}
          valueColor={!scheduleLoaded ? undefined : stats.unscheduledCount > 0 ? 'text-fd-amber' : 'text-fd-green'}
        />
        <MiniStat
          icon={CheckCircleIcon}
          iconBg="bg-fd-raised"
          iconColor="text-fd-mute"
          label="Scheduled"
          value={scheduleLoaded ? stats.scheduledCount : '—'}
        />
        <MiniStat
          icon={ExclamationTriangleIcon}
          iconBg={!scheduleLoaded ? 'bg-fd-raised' : stats.overdueCount > 0 ? 'bg-fd-red/15' : 'bg-fd-green/15'}
          iconColor={!scheduleLoaded ? 'text-fd-mute' : stats.overdueCount > 0 ? 'text-fd-red' : 'text-fd-green'}
          label="Overdue"
          value={scheduleLoaded ? stats.overdueCount : '—'}
          valueColor={!scheduleLoaded ? undefined : stats.overdueCount > 0 ? 'text-fd-red' : 'text-fd-green'}
        />
        <MiniStat
          icon={Squares2X2Icon}
          iconBg="bg-fd-raised"
          iconColor="text-fd-mute"
          label="Overloaded WCs"
          value={scheduleLoaded ? stats.overloadedWcCount : '—'}
        />
        <MiniStat
          icon={ClockIcon}
          iconBg="bg-fd-raised"
          iconColor="text-fd-mute"
          label="Hours Remaining"
          value={scheduleLoaded ? `${stats.totalHoursRemaining.toFixed(0)}h` : '—'}
        />
      </MiniStatStrip>

      {stats.unscheduledCount > 0 && (
        <div className="flex flex-wrap items-center justify-between gap-3 rounded-lg border border-amber-500/40 bg-amber-500/10 p-4">
          <div>
            <h2 className="font-semibold text-amber-200">
              {stats.unscheduledCount} {stats.unscheduledCount === 1 ? 'job awaits' : 'jobs await'} scheduling
            </h2>
            <p className="mt-1 text-sm text-slate-200">These jobs have no start date yet. Open the queue to review and schedule them.</p>
          </div>
          <Button onClick={() => {
            setShowScheduledRows(false);
            setSearchQuery('');
            setFilterWorkCenter('');
            scheduleQueueRef.current?.focus({ preventScroll: true });
            scheduleQueueRef.current?.scrollIntoView({ behavior: 'smooth', block: 'start' });
          }}>
            View unscheduled jobs ({stats.unscheduledCount})
          </Button>
        </div>
      )}

      {/* Machine Capacity Overview */}
      <div className="card">
        <div className="card-header items-start gap-3">
          <button
            type="button"
            onClick={() => setShowMachineCapacity((prev) => !prev)}
            className="flex items-center gap-2 text-left"
            aria-expanded={showMachineCapacity}
          >
            <ChevronDownIcon className={`h-4 w-4 text-slate-400 transition-transform ${showMachineCapacity ? '' : '-rotate-90'}`} />
            <div>
              <h2 className="card-title">Machine Capacity</h2>
              <p className="card-subtitle">Weekly total above; Mon-Sat daily load chips below</p>
            </div>
          </button>
          {showMachineCapacity && (
            <div className="flex flex-wrap items-center justify-end gap-2 text-[11px] text-slate-400">
              {[
                { label: 'Open', className: 'bg-slate-700' },
                { label: 'Scheduled', className: 'bg-emerald-500' },
                { label: '70%+', className: 'bg-yellow-400' },
                { label: '90%+', className: 'bg-amber-500' },
                { label: 'Over', className: 'bg-red-500' },
              ].map((item) => (
                <span key={item.label} className="flex items-center gap-1 whitespace-nowrap">
                  <span className={`h-2.5 w-2.5 rounded-sm ${item.className}`} />
                  {item.label}
                </span>
              ))}
            </div>
          )}
        </div>
        {showMachineCapacity && (
        <div className="grid grid-cols-1 md:grid-cols-2 xl:grid-cols-3 gap-3 max-h-[28rem] overflow-y-auto lg:pr-1">
          {machineCapacityOverview.map((machine) => {
            const utilization = machine.utilization_pct;
            const barClass =
              utilization > 100 ? 'bg-red-500/100' :
              utilization >= 90 ? 'bg-amber-500/100' :
              utilization >= 70 ? 'bg-yellow-400' : 'bg-emerald-500/100';

            return (
              <div key={machine.work_center_id} className="rounded-sm border border-fd-line bg-fd-sunken p-3">
                <div className="flex items-start justify-between gap-3">
                  <div className="min-w-0">
                    <p className="critical-text text-sm font-semibold text-white">{machine.work_center_code}</p>
                    <p className="truncate text-xs text-slate-400">{machine.work_center_name}</p>
                  </div>
                  <span className={`text-sm font-bold ${utilization > 100 ? 'text-red-500' : utilization >= 90 ? 'text-amber-400' : 'text-emerald-400'}`}>
                    {Math.round(utilization)}%
                  </span>
                </div>
                <div className="mt-3 h-2 rounded-full bg-slate-800">
                  <div className={`h-2 rounded-full ${barClass}`} style={{ width: `${Math.min(100, utilization)}%` }} />
                </div>
                <div className="mt-2 flex justify-between text-xs text-slate-400">
                  <span>{machine.scheduled_hours.toFixed(1)}h scheduled</span>
                  <span>{machine.capacity_hours.toFixed(1)}h cap</span>
                </div>
                <div className="mt-3 flex items-center justify-between text-[11px] font-medium uppercase text-slate-500">
                  <span>Daily load</span>
                  <span>{machine.overloaded_days > 0 ? `${machine.overloaded_days} over` : `${machine.available_hours.toFixed(1)}h open`}</span>
                </div>
                <div className="mt-1.5 grid grid-cols-6 gap-1">
                  {machine.days.map((day) => {
                    const isFocused = capacityCellFocus?.wcId === machine.work_center_id && capacityCellFocus?.date === day.date;
                    const statusLabel = capacityStatusLabel(day);
                    return (
                      <button
                        type="button"
                        key={`${machine.work_center_id}-${day.date}`}
                        onClick={() => handleCapacityDaySelect(machine.work_center_id, day.date)}
                        className={`h-12 rounded border px-1 text-center transition hover:brightness-110 focus:outline-none focus:ring-2 focus:ring-cyan-400 ${capacityDayClass(day)} ${
                          isFocused ? 'ring-2 ring-cyan-300 ring-offset-2 ring-offset-slate-900' : ''
                        }`}
                        title={`${formatCentralDate(day.date, { year: undefined })} - ${statusLabel}: ${day.scheduled_hours.toFixed(1)}h scheduled of ${day.capacity_hours.toFixed(1)}h capacity (${day.capacity_hours === 0 ? (day.overloaded ? 'Over' : 'Closed') : `${Math.round(day.utilization_pct)}%`})`}
                        aria-label={`${machine.work_center_code} ${formatCentralDate(day.date, { year: undefined })}: ${statusLabel}, ${day.scheduled_hours.toFixed(1)} scheduled hours of ${day.capacity_hours.toFixed(1)} capacity hours`}
                      >
                        <span className="block text-[10px] font-semibold leading-4">
                          {formatInCentralTime(day.date, { weekday: 'short' })}
                        </span>
                        <span className="block text-[11px] font-bold leading-4 tabular-nums">
                          {day.capacity_hours === 0 ? (day.overloaded ? 'Over' : 'Closed') : `${Math.round(day.utilization_pct)}%`}
                        </span>
                        <span className="block truncate text-[9px] leading-3 opacity-80">
                          {day.scheduled_hours > 0 ? `${day.scheduled_hours.toFixed(1)}h` : day.capacity_hours === 0 ? '0h capacity' : 'open'}
                        </span>
                      </button>
                    );
                  })}
                </div>
                {machine.overloaded_days > 0 && (
                  <p className="mt-2 flex items-center gap-1 text-xs font-medium text-red-500">
                    <ExclamationTriangleIcon className="h-3.5 w-3.5" />
                    {machine.overloaded_days} overloaded day{machine.overloaded_days === 1 ? '' : 's'}
                  </p>
                )}
              </div>
            );
          })}
        </div>
        )}
      </div>

      <div className="flex flex-wrap gap-3 items-center"><label htmlFor="schedule-days">Date window</label><select id="schedule-days" className="input w-36" value={daysToShow} onChange={e => setDaysToShow(Number(e.target.value))}><option value={3}>3 days</option><option value={7}>1 week</option><option value={14}>2 weeks</option></select><a href="#schedule-queue" className="text-blue-300">Jump to job queue</a></div>
      {/* Gantt Chart with Continuous Bars and Drag-Drop */}
      <div ref={scheduleBoardRef} className="card overflow-hidden">
        <div className="overflow-x-auto lg:max-h-[32rem] lg:overflow-y-auto">
          <table className="min-w-full border-collapse" style={{ tableLayout: 'fixed' }}>
            <thead>
              <tr className="bg-slate-800/50">
                <th className="sticky left-0 bg-slate-800/50 z-10 px-3 py-2 text-left text-xs font-medium text-slate-400 uppercase w-48 border-r">
                  Work Center
                </th>
                {days.map((day, idx) => {
                  const dateKey = getCentralDateStamp(day);
                  const isToday = dateKey === todayStamp;
                  const isSat = formatInCentralTime(day, { weekday: 'short' }) === 'Sat';
                  // Aggregate utilization across all work centers for this day
                  let totalUsed = 0;
                  let totalCapacity = 0;
                  capacityHeatmap?.work_centers?.forEach((wc) => {
                    const dayData = wc.days.find((d) => d.date === dateKey);
                    totalUsed += dayData?.scheduled_hours || 0;
                    totalCapacity += dayData?.capacity_hours ?? 0;
                  });
                  const dayUtil = totalCapacity > 0 ? (totalUsed / totalCapacity) * 100 : 0;
                  return (
                    <th
                      key={idx}
                      className={`px-2 py-1.5 text-center text-xs font-medium w-28 border-r ${
                        isToday ? 'bg-blue-500/10 text-blue-400' : isSat ? 'bg-slate-800 text-slate-400' : 'text-slate-400'
                      }`}
                    >
                      <div className="leading-tight">{formatInCentralTime(day, { weekday: 'short' })}</div>
                      <div className="text-sm font-bold leading-tight">{formatInCentralTime(day, { day: 'numeric' })}</div>
                      <div className="mt-1 mx-auto w-full">
                        <div className="w-full bg-slate-700 rounded-full h-1.5">
                          <div
                            className={`h-1.5 rounded-full transition-all ${
                              dayUtil > 100 ? 'bg-red-500/100' : dayUtil >= 90 ? 'bg-amber-500/100' : dayUtil >= 70 ? 'bg-yellow-400' : 'bg-emerald-500/100'
                            }`}
                            style={{ width: `${Math.min(100, dayUtil)}%` }}
                          />
                        </div>
                        <div className={`text-[10px] mt-0.5 ${dayUtil > 100 ? 'text-red-600 font-semibold' : ''}`}>
                          {Math.round(dayUtil)}%
                        </div>
                      </div>
                    </th>
                  );
                })}
              </tr>
            </thead>
            <tbody>
              {workCenters.map((wc) => {
                const unscheduled = getUnscheduledJobs(wc.id);
                const isRowDropTarget = dropTarget?.wcId === wc.id;

                return (
                  <tr
                    key={wc.id}
                    className={`border-b transition-colors hover:bg-slate-800/50`}
                  >
                    <td
                      className={`sticky left-0 z-10 px-3 py-2 border-r ${isRowDropTarget ? 'bg-blue-500/20' : 'bg-fd-panel'}`}
                      onDragOver={(e) => { e.preventDefault(); e.dataTransfer.dropEffect = 'move'; }}
                      onDrop={(e) => handleDropOnRow(e, wc.id)}
                    >
                      <div className="font-medium text-sm">{wc.code}</div>
                      <div className="text-xs text-slate-400">{wc.name}</div>
                      <button type="button" className="mt-1 text-xs text-fd-link hover:underline" onClick={() => setCalendarCenter(wc)} aria-label={`Working calendar for ${wc.code}`}>Working calendar</button>
                      {unscheduled.length > 0 && (
                        <div className="mt-1 text-xs text-orange-600">
                          {unscheduled.length} unscheduled
                        </div>
                      )}
                    </td>
                    {days.map((day, dayIdx) => {
                      const jobsStartingToday = getJobsStartingOnDay(wc.id, day, dayIdx);
                      const spanningJob = isJobSpanningDay(wc.id, day, dayIdx);
                      const isWeekend = formatInCentralTime(day, { weekday: 'short' }) === 'Sat';
                      const isToday = getCentralDateStamp(day) === todayStamp;
                      const cellDateStr = getCentralDateStamp(day);
                      const isCellDropTarget = dropTarget?.wcId === wc.id && dropTarget?.date === cellDateStr;
                      const isCapacityFocus = capacityCellFocus?.wcId === wc.id && capacityCellFocus?.date === cellDateStr;

                      // If a job is spanning through this day (but didn't start here), render empty cell
                      // The bar from the start day will cover this cell via colspan
                      if (spanningJob && jobsStartingToday.length === 0) {
                        return null; // Cell is covered by colspan from previous day
                      }

                      return (
                        <td
                          key={dayIdx}
                          colSpan={jobsStartingToday.length > 0 ? 1 : 1}
                          data-capacity-cell={`${wc.id}-${cellDateStr}`}
                          className={`px-1 py-1 border-r align-top h-16 relative transition-colors ${
                            isCellDropTarget
                              ? 'bg-blue-200 ring-2 ring-inset ring-blue-400'
                              : isCapacityFocus ? 'bg-cyan-500/15 ring-2 ring-inset ring-cyan-400'
                              : isToday ? 'bg-blue-500/10' : isWeekend ? 'bg-slate-800/50' : ''
                          }`}
                          onDragOver={(e) => handleDragOverCell(e, wc.id, cellDateStr)}
                          onDragLeave={handleDragLeaveCell}
                          onDrop={(e) => handleDropOnCell(e, wc.id, cellDateStr)}
                        >
                          {isCellDropTarget && dragState.job && (
                            <div className="absolute inset-0 flex items-center justify-center pointer-events-none z-10">
                              <span className="bg-blue-600 text-white text-[10px] font-medium px-1.5 py-0.5 rounded shadow">
                                Drop here
                              </span>
                            </div>
                          )}
                          <div className="space-y-1">
                            {jobsStartingToday.map((job) => {
                              const span = getJobSpan(job, day, dayIdx);
                              // Calculate width: span * cell width (96px) - padding
                              const widthPx = span * 96 - 8;

                              return (
                                <div
                                  key={job.work_order_id}
                                  draggable
                                  role="button"
                                  tabIndex={0}
                                  onDragStart={(e) => handleDragStart(e, job)}
                                  onDragEnd={handleDragEnd}
                                  onClick={() => openScheduleModal(job)}
                                  onKeyDown={(e) => {
                                    if (e.key === 'Enter' || e.key === ' ') {
                                      e.preventDefault();
                                      openScheduleModal(job);
                                    }
                                  }}
                                  className={`text-xs p-1.5 rounded cursor-move hover:opacity-90 border-l-4 shadow-sm ${
                                    priorityColors[job.priority] || 'border-l-gray-400'
                                  } ${statusBarFill(job.operation_status || job.status)} text-white ${
                                    dragState.job?.work_order_id === job.work_order_id ? 'opacity-50' : ''
                                  }`}
                                  style={{
                                    width: span > 1 ? `${widthPx}px` : 'auto',
                                    position: span > 1 ? 'absolute' : 'relative',
                                    zIndex: span > 1 ? 5 : 1,
                                    minWidth: '88px'
                                  }}
                                  title={`${job.work_order_number} - ${job.part_number}\nOp ${job.operations_complete + 1}/${job.total_operations}: ${job.current_operation_name}\n${span > 1 ? `${span} days` : '1 day'}\nDrag to reschedule or move to another work center`}
                                >
                                  <div className="font-medium critical-text">{job.work_order_number}</div>
                                  <div className="truncate opacity-90">Op {job.operations_complete + 1}/{job.total_operations}</div>
                                  {span > 1 && (
                                    <div className="text-[10px] opacity-75 mt-0.5">
                                      {span} days
                                    </div>
                                  )}
                                </div>
                              );
                            })}
                          </div>
                        </td>
                      );
                    })}
                  </tr>
                );
              })}
            </tbody>
          </table>
        </div>
      </div>
      
      {/* Drag hint */}
      {dragState.isDragging && (
        <div className="fixed bottom-4 left-1/2 transform -translate-x-1/2 bg-gray-800 text-white px-4 py-2 rounded-lg shadow-lg text-sm z-50">
          Dragging: {dragState.job?.work_order_number} - Drop on a date cell to schedule, or row header to move
        </div>
      )}

      {bulkResults.length > 0 && <div className="card p-3" role="status"><h2 className="font-semibold">Bulk action results</h2><ul>{bulkResults.map(row => <li key={row.number}>{row.number}: {row.result}</li>)}</ul>{retryBulkRef.current && <button className="btn-secondary mt-2" disabled={!!bulkActionRunning} onClick={() => retryBulkRef.current?.()}>Retry failed jobs</button>}</div>}
      {pendingJobIds.size > 0 && <p role="status" className="text-sm text-slate-300">Saving changes for {Array.from(pendingJobIds).map(id => jobs.find(job => job.work_order_id === id)?.work_order_number || `work order ${id}`).join(', ')}…</p>}
      {/* Dispatch Queue */}
      <div id="schedule-queue" ref={scheduleQueueRef} role="region" tabIndex={-1} aria-label="Dispatch Queue" className="card scroll-mt-4">
        <div className="flex flex-wrap items-center justify-between gap-3 mb-3">
          <div className="flex items-center gap-3">
            <h2 className="text-lg font-semibold">Dispatch Queue</h2>
            <span className="badge badge-neutral text-xs">{filteredQueueRows.length} jobs</span>
            {stats.unscheduledCount > 0 && (
              <span className="badge badge-warning text-xs">{stats.unscheduledCount} unscheduled</span>
            )}
          </div>
          <div className="flex flex-wrap items-center gap-2">
            <div className="relative">
              <MagnifyingGlassIcon className="h-4 w-4 absolute left-2.5 top-1/2 -translate-y-1/2 text-slate-500" />
              <input
                type="text"
                value={searchQuery}
                onChange={(e) => setSearchQuery(e.target.value)}
                className="input text-sm pl-8 w-48"
                placeholder="Search WO#, part..."
                aria-label="Search WO#, part"
              />
              {searchQuery && (
                <button onClick={() => setSearchQuery('')} className="absolute right-2 top-1/2 -translate-y-1/2 text-slate-500 hover:text-slate-400">
                  <XMarkIcon className="h-3.5 w-3.5" />
                </button>
              )}
            </div>
            <select
              value={filterWorkCenter}
              onChange={(e) => setFilterWorkCenter(e.target.value ? parseInt(e.target.value, 10) : '')}
              className="input text-sm w-40"
              aria-label="Filter by work center"
            >
              <option value="">All Work Centers</option>
              {workCenters.map((wc) => (
                <option key={`fwc-${wc.id}`} value={wc.id}>{wc.code}</option>
              ))}
            </select>
            <label className="text-xs text-slate-400 flex items-center gap-1.5 whitespace-nowrap">
              <input
                type="checkbox"
                checked={showScheduledRows}
                onChange={(e) => setShowScheduledRows(e.target.checked)}
                aria-label="Show scheduled rows"
              />
              Scheduled
            </label>
            <Button
              variant="secondary"
              size="sm"
              onClick={() => setShowBulkActions(!showBulkActions)}
              className={`flex items-center gap-1 ${showBulkActions ? 'bg-slate-700' : ''}`}
            >
              <FunnelIcon className="h-3.5 w-3.5" />
              Bulk
              <ChevronDownIcon className={`h-3 w-3 transition-transform ${showBulkActions ? 'rotate-180' : ''}`} />
            </Button>
          </div>
        </div>
        {showBulkActions && (
        <div className="border rounded-lg p-3 mb-3 bg-slate-800/50 animate-fade-in">
          <div className="flex flex-wrap items-center gap-2 mb-2">
            <span className="text-xs font-medium text-slate-300">Selected: {selectedQueueJobs.length}{selectedQueueJobs.some(job => !filteredQueueRows.some(row => row.work_order_id === job.work_order_id)) ? ' (includes jobs hidden by filters)' : ''}</span>
            <button type="button" onClick={selectAllVisibleRows} className="text-xs text-werco-primary hover:underline">
              Select visible
            </button>
            <button type="button" onClick={clearSelections} className="text-xs text-slate-400 hover:underline">
              Clear
            </button>
            {canEditPriority && (
              <div className="ml-auto w-full sm:w-64">
                <input
                  type="text"
                  value={priorityReason}
                  onChange={(e) => setPriorityReason(e.target.value)}
                  className="input text-xs py-1"
                  maxLength={500}
                  placeholder="Priority reason (optional)"
                  aria-label="Priority reason (optional)"
                />
              </div>
            )}
          </div>
          <p className="text-xs text-slate-400 mb-2">Date previews include {selectedVisibleQueueJobs.length} selected visible jobs. Jobs hidden by filters are excluded from date changes.</p>
          <div className="grid grid-cols-1 xl:grid-cols-4 gap-2">
            {canEditPriority && (
              <div className="flex gap-2">
                <select
                  value={bulkPriority}
                  onChange={(e) => setBulkPriority(parseInt(e.target.value, 10))}
                  className="input text-sm"
                >
                  {[1, 2, 3, 4, 5, 6, 7, 8, 9, 10].map((p) => (
                    <option key={`bulk-p-${p}`} value={p}>
                      Set {getPriorityLabel(p)}
                    </option>
                  ))}
                </select>
                <Button
                  variant="secondary"
                  className="text-sm"
                  disabled={bulkActionRunning !== null}
                  onClick={handleBulkSetPriority}
                >
                  Apply Priority
                </Button>
              </div>
            )}
            <div className="flex gap-2">
              <select
                value={bulkWorkCenterId}
                onChange={(e) => setBulkWorkCenterId(e.target.value ? parseInt(e.target.value, 10) : '')}
                className="input text-sm"
              >
                <option value="">Move to work center</option>
                {workCenters.map((wc) => (
                  <option key={`bulk-wc-${wc.id}`} value={wc.id}>
                    {wc.code}
                  </option>
                ))}
              </select>
              <Button
                variant="secondary"
                className="text-sm"
                disabled={bulkActionRunning !== null}
                onClick={handleBulkMoveWorkCenter}
              >
                Move
              </Button>
            </div>
            <div className="flex gap-2">
              <input
                type="number"
                value={bulkShiftDays}
                onChange={(e) => setBulkShiftDays(parseInt(e.target.value, 10) || 0)}
                className="input text-sm w-24"
                min={-30}
                max={30}
                aria-label="Shift dates by days"
              />
              <Button
                variant="secondary"
                className="text-sm"
                disabled={bulkActionRunning !== null}
                onClick={handleBulkShiftDates}
              >
                Preview Shift Dates
              </Button>
            </div>
            <Button
              className="text-sm flex items-center justify-center"
              disabled={bulkActionRunning !== null}
              onClick={handleBulkScheduleEarliest}
            >
              <BoltIcon className="h-4 w-4 mr-1" />
              Preview Selected Earliest
            </Button>
          </div>
        </div>
        )}
        <div className="overflow-x-auto lg:max-h-[32rem] lg:overflow-y-auto">
          <table className="min-w-full divide-y divide-slate-700">
            <thead className="bg-slate-800/50 lg:sticky lg:top-0 lg:z-10">
              <tr>
                <th className="px-3 py-2 text-center">
                  <input
                    type="checkbox"
                    checked={filteredQueueRows.length > 0 && filteredQueueRows.every((job) => selectedWorkOrderIds.has(job.work_order_id))}
                    onChange={(e) => (e.target.checked ? selectAllVisibleRows() : clearSelections())}
                    aria-label="Select all visible work orders"
                  />
                </th>
                <th className="px-3 py-2 text-left text-xs font-medium text-slate-400 uppercase">WO #</th>
                <th className="px-3 py-2 text-center text-xs font-medium text-slate-400 uppercase">Run</th>
                <th className="px-3 py-2 text-left text-xs font-medium text-slate-400 uppercase">Current Op</th>
                <th className="px-3 py-2 text-left text-xs font-medium text-slate-400 uppercase">Progress</th>
                <th className="px-3 py-2 text-left text-xs font-medium text-slate-400 uppercase">Part</th>
                <th className="px-3 py-2 text-left text-xs font-medium text-slate-400 uppercase">Work Center</th>
                <th className="px-3 py-2 text-right text-xs font-medium text-slate-400 uppercase">Hours Left</th>
                <th className="px-3 py-2 text-left text-xs font-medium text-slate-400 uppercase">Due</th>
                <th className="px-3 py-2 text-left text-xs font-medium text-slate-400 uppercase">Scheduled</th>
                <th className="px-3 py-2 text-center text-xs font-medium text-slate-400 uppercase">Priority</th>
                <th className="px-3 py-2 text-center text-xs font-medium text-slate-400 uppercase">Actions</th>
              </tr>
            </thead>
            <tbody className="divide-y divide-slate-700">
              {filteredQueueRows.map((job) => (
                <tr key={job.work_order_id} className={`hover:bg-slate-800/50 ${selectedWorkOrderIds.has(job.work_order_id) ? 'bg-blue-500/10/50' : ''}`}>
                  <td className="px-3 py-2 text-center">
                    <input
                      type="checkbox"
                      checked={selectedWorkOrderIds.has(job.work_order_id)}
                      onChange={() => toggleRowSelection(job.work_order_id)}
                      aria-label={`Select work order ${job.work_order_number}`}
                    />
                  </td>
                  <td className="px-3 py-2 font-medium text-werco-primary">{job.work_order_number}</td>
                  <td className="px-3 py-2 text-center">
                    <KioskRunOrderChip item={job} size="sm" />
                  </td>
                  <td className="px-3 py-2 text-sm">{job.current_operation_name}</td>
                  <td className="px-3 py-2">
                    <span className="text-sm font-medium">Op {job.operations_complete + 1}/{job.total_operations}</span>
                  </td>
                  <td className="px-3 py-2">
                    <div className="text-sm">{job.part_number}</div>
                    <div className="text-xs text-slate-400">{job.part_name}</div>
                  </td>
                  <td className="px-3 py-2 text-sm">
                    {job.work_center_code || workCenters.find(wc => wc.id === job.work_center_id)?.code}
                  </td>
                  <td className="px-3 py-2 text-right text-sm">
                    {job.remaining_hours.toFixed(1)}h
                  </td>
                  <td className="px-3 py-2 text-sm">
                    {job.due_date ? formatCentralDate(job.due_date, { year: undefined }) : '-'}
                  </td>
                  <td className="px-3 py-2 text-sm">
                    {inlineEditJobId === job.work_order_id ? (
                      <div className="flex items-center gap-1">
                        <input
                          type="date"
                          value={inlineEditDate}
                          onChange={(e) => setInlineEditDate(e.target.value)}
                          className="input text-xs w-32 py-0.5"
                          autoFocus
                          aria-label="Scheduled date"
                          onKeyDown={(e) => {
                            if (e.key === 'Enter') handleInlineDateSave(job);
                            if (e.key === 'Escape') setInlineEditJobId(null);
                          }}
                        />
                        <button
                          disabled={pendingJobIds.has(job.work_order_id)}
                          onClick={() => handleInlineDateSave(job)}
                          className="text-green-600 hover:text-green-300 text-xs font-medium"
                        >
                          Save
                        </button>
                        <button
                          onClick={() => setInlineEditJobId(null)}
                          className="text-slate-500 hover:text-slate-400 text-xs"
                        >
                          Cancel
                        </button>
                      </div>
                    ) : (
                      <span
                        role="button"
                        tabIndex={0}
                        className={`cursor-pointer hover:underline ${job.scheduled_start ? 'text-white' : 'text-orange-600 italic'}`}
                        onClick={() => {
                          setInlineEditJobId(job.work_order_id);
                          setInlineEditDate(
                            job.scheduled_start ? getCentralDateStamp(job.scheduled_start) : getCentralTodayISODate()
                          );
                        }}
                        onKeyDown={(e) => {
                          if (e.key === 'Enter' || e.key === ' ') {
                            e.preventDefault();
                            setInlineEditJobId(job.work_order_id);
                            setInlineEditDate(
                              job.scheduled_start ? getCentralDateStamp(job.scheduled_start) : getCentralTodayISODate()
                            );
                          }
                        }}
                        title="Click to edit date"
                      >
                        {job.scheduled_start ? formatCentralDate(job.scheduled_start, { year: undefined }) : 'Unscheduled'}
                      </span>
                    )}
                  </td>
                  <td className="px-3 py-2 text-center">
                    {canEditPriority ? (
                      <select
                        value={job.priority}
                        onChange={(e) => handlePriorityChange(job.work_order_id, e.target.value)}
                        disabled={updatingPriorityWorkOrderId === job.work_order_id}
                        className={`px-2 py-1 rounded text-xs font-bold border border-transparent ${getPriorityClasses(job.priority)}`}
                        title="Update priority"
                      >
                        {[1, 2, 3, 4, 5, 6, 7, 8, 9, 10].map((p) => (
                          <option key={p} value={p}>
                            {getPriorityLabel(p)}
                          </option>
                        ))}
                      </select>
                    ) : (
                      <span className={`inline-flex items-center justify-center w-6 h-6 rounded-full text-xs font-bold ${getPriorityClasses(job.priority)}`}>
                        {getPriorityLabel(job.priority)}
                      </span>
                    )}
                  </td>
                  <td className="px-3 py-2 text-center">
                    <div className="flex justify-center gap-2">
                      <button
                        onClick={() => openScheduleModal(job)}
                        className="text-werco-primary hover:underline text-sm"
                      >
                        Schedule
                      </button>
                      <button
                        onClick={() => handleScheduleEarliest(job)}
                        disabled={schedulingEarliestWorkOrderId === job.work_order_id}
                        className="text-blue-400 hover:underline text-sm disabled:text-slate-500"
                        title="One-click earliest slot"
                      >
                        {schedulingEarliestWorkOrderId === job.work_order_id ? '...' : 'Earliest'}
                      </button>
                      {job.scheduled_start && (
                        <button
                          disabled={pendingJobIds.has(job.work_order_id)}
                          onClick={() => handleUnschedule(job)}
                          className="text-red-500 hover:underline text-sm"
                          title="Clear this work order's schedule"
                        >
                          Clear
                        </button>
                      )}
                    </div>
                  </td>
                </tr>
              ))}
            </tbody>
          </table>
          {filteredQueueRows.length === 0 && (
            searchQuery || filterWorkCenter ? (
              <EmptyState
                icon={MagnifyingGlassIcon}
                title="No matching work orders"
                description="No work orders match your search or filter. Try clearing them."
              />
            ) : (
              <EmptyState
                icon={CalendarIcon}
                title="No work orders to display"
                description="Schedulable work orders will appear here as they are released to the floor."
              />
            )
          )}
        </div>
      </div>

      {/* Compact Legend */}
      <div className="flex flex-wrap gap-4 text-xs text-slate-400 px-1">
        <div className="flex items-center gap-1.5">
          <span className="w-2 h-2 rounded bg-blue-500/100" /> Ready / In Progress
          <span className="w-2 h-2 rounded bg-amber-500/100 ml-1" /> On Hold
          <span className="w-2 h-2 rounded bg-emerald-600 ml-1" /> Complete
        </div>
        <div className="flex items-center gap-1.5">
          <span className="w-2 h-0.5 bg-red-500/100" /> High Priority
          <span className="w-2 h-0.5 bg-blue-500/100 ml-1" /> Normal
          <span className="w-2 h-0.5 bg-slate-500 ml-1" /> Low
        </div>
        <div className="flex items-center gap-1.5">
          <span className="w-4 h-1.5 rounded-full bg-emerald-500/100" /> &lt;70%
          <span className="w-4 h-1.5 rounded-full bg-yellow-400 ml-1" /> 70-90%
          <span className="w-4 h-1.5 rounded-full bg-red-500/100 ml-1" /> &gt;100%
        </div>
      </div>

      <Modal
        open={!!impactRequest}
        onClose={closeImpactPreview}
        size="5xl"
        closeOnBackdrop={!impactPending}
        closeOnEscape={!impactPending}
        ariaLabel="Review scheduling impact"
      >
        <div className="space-y-4">
          <div className="flex items-start justify-between gap-3">
            <div>
              <h2 className="text-xl font-semibold">Review scheduling impact</h2>
              <p className="text-sm text-slate-300 mt-1">
                {impactRequest?.action === 'shift'
                  ? `Shift scheduled remaining operations by ${impactRequest.shift_days} ${Math.abs(impactRequest.shift_days || 0) === 1 ? 'day' : 'days'}, then respect working days and operation sequence.`
                  : 'Schedule remaining operations at the earliest available capacity, in the visible queue order.'}
              </p>
              <p className="text-xs text-slate-400 mt-1">
                No changes are saved until you apply this reviewed plan. Dates use the manufacturing calendar in Central
                time. Capacity uses each center’s working calendar when configured; delivery dates are projections.
              </p>
            </div>
            <button
              className="p-1 text-slate-400 hover:text-slate-200 disabled:opacity-50"
              aria-label="Close impact preview"
              disabled={!!impactPending}
              onClick={closeImpactPreview}
            >
              <XMarkIcon className="h-5 w-5" />
            </button>
          </div>
          {impactPending === 'preview' && <p role="status">Calculating operation dates and capacity impact…</p>}
          {impactError && (
            <div
              role="alert"
              className="rounded-lg border border-amber-500/40 bg-amber-500/10 p-3 text-sm text-amber-200"
            >
              {impactError}
              {impactStale && (
                <p className="mt-2">
                  The schedule has been refreshed. Review a new preview before applying. If an earlier response was
                  lost, check the new before dates to confirm what was saved.
                </p>
              )}
            </div>
          )}
          {impactPlan && (
            <>
              <div
                className="flex flex-wrap gap-x-5 gap-y-2 rounded-lg bg-slate-800 p-3 text-sm"
                aria-label="Impact summary"
              >
                <span>
                  <strong>{impactPlan.summary.changed_jobs}</strong> of {impactPlan.summary.selected_jobs} jobs change
                </span>
                <span>
                  <strong>{impactPlan.summary.changed_operations}</strong> operations change
                </span>
                <span>
                  <strong>{impactPlan.summary.blocked_jobs}</strong> blocked ·{' '}
                  <strong>{impactPlan.summary.skipped_jobs}</strong> skipped
                </span>
                <span className={impactPlan.summary.late_jobs ? 'text-amber-200' : ''}>
                  <strong>{impactPlan.summary.late_jobs}</strong> projected late
                </span>
                <span className={impactPlan.summary.overloaded_days ? 'text-amber-200' : ''}>
                  <strong>{impactPlan.summary.overloaded_days}</strong> affected center-days overloaded
                </span>
              </div>
              <section aria-label="Operation date changes" className="space-y-3">
                {impactPlan.jobs.map(job => (
                  <div key={job.work_order_id} className="rounded-lg border border-slate-700 p-3">
                    <div className="flex flex-wrap justify-between gap-2">
                      <h3 className="font-semibold">
                        {job.work_order_number}{' '}
                        <span className="text-xs font-normal text-slate-400">{job.outcome}</span>
                      </h3>
                      <p className="text-sm text-slate-300">
                        Due {job.due_date ? formatCentralDate(job.due_date) : 'not set'} · Finish{' '}
                        {job.before_finish ? formatCentralDate(job.before_finish) : 'unknown'} →{' '}
                        {job.after_finish ? formatCentralDate(job.after_finish) : 'unknown'}
                        {job.late_days !== null && (
                          <span className={job.late_days > 0 ? 'text-amber-200' : 'text-emerald-300'}>
                            {' '}
                            ·{' '}
                            {job.late_days > 0
                              ? `${job.late_days} ${job.late_days === 1 ? 'day' : 'days'} late (was ${job.before_late_days ?? 'unknown'})`
                              : 'On time'}
                          </span>
                        )}
                      </p>
                    </div>
                    {job.reason && <p className="mt-2 text-sm text-amber-200">{job.reason}</p>}
                    {job.materials && <MaterialReadinessSummary materials={job.materials} />}
                    {job.operations.length > 0 && (
                      <div className="overflow-x-auto mt-2">
                        <table className="min-w-[560px] w-full text-sm">
                          <thead className="text-left text-slate-400">
                            <tr>
                              <th className="py-2 pr-3">Operation / center</th>
                              <th className="py-2 pr-3">Before</th>
                              <th className="py-2">After</th>
                            </tr>
                          </thead>
                          <tbody>
                            {job.operations.map(op => (
                              <tr key={op.operation_id} className="border-t border-slate-700">
                                <td className="py-2 pr-3">
                                  {op.operation_number} {op.operation_name}
                                  <div className="text-xs text-slate-400">
                                    {op.work_center_code}
                                    {op.before_status !== op.after_status &&
                                      ` · ${op.before_status} → ${op.after_status}`}
                                  </div>
                                </td>
                                <td className="py-2 pr-3">
                                  {op.before_start
                                    ? `${formatCentralDate(op.before_start.slice(0, 10))} – ${formatCentralDate((op.before_end || op.before_start).slice(0, 10))}`
                                    : 'Unscheduled'}
                                </td>
                                <td className="py-2">
                                  {formatCentralDate(op.after_start.slice(0, 10))} –{' '}
                                  {formatCentralDate(op.after_end.slice(0, 10))}
                                </td>
                              </tr>
                            ))}
                          </tbody>
                        </table>
                      </div>
                    )}
                  </div>
                ))}
              </section>
              <section aria-label="Capacity impact">
                <h3 className="font-semibold">Affected capacity and other jobs</h3>
                {impactPlan.capacity.length === 0 ? (
                  <p className="text-sm text-slate-400 mt-1">No affected daily load exceeds capacity.</p>
                ) : (
                  <ul className="space-y-2 mt-2">
                    {impactPlan.capacity.map(row => (
                      <li
                        key={`${row.work_center_id}-${row.date}`}
                        className="rounded-lg border border-slate-700 p-3 text-sm"
                      >
                        <strong>
                          {row.work_center_code} · {formatCentralDate(row.date)}
                        </strong>
                        <p>
                          {row.before_hours}h → {row.after_hours}h against {row.capacity_hours}h capacity ·{' '}
                          <span className={row.overload_hours > 0 ? 'text-amber-200' : 'text-emerald-300'}>
                            {row.overload_hours > 0 ? `${row.overload_hours}h overload` : 'Overload resolved'}
                          </span>
                        </p>
                        <p className="text-slate-400">
                          Jobs on this date after the change:{' '}
                          {row.affected_jobs.map(job => job.work_order_number).join(', ') || 'none'}
                        </p>
                      </li>
                    ))}
                  </ul>
                )}
              </section>
              <p className="text-xs text-slate-400">
                Preview expires{' '}
                {formatInCentralTime(impactPlan.expires_at, {
                  month: 'short',
                  day: 'numeric',
                  hour: 'numeric',
                  minute: '2-digit',
                })}
                . Changes to these jobs or shared capacity require a new review. Blocked and skipped jobs keep their
                dates.
              </p>
            </>
          )}
          <div className="flex flex-wrap justify-end gap-2 border-t border-slate-700 pt-4">
            <Button variant="secondary" onClick={closeImpactPreview} disabled={!!impactPending}>
              Cancel
            </Button>
            {impactRequest && !impactUnconfirmed && (
              <Button
                variant="secondary"
                onClick={() => requestImpactPreview(impactRequest, true)}
                disabled={!!impactPending}
              >
                {impactPlan ? 'Regenerate preview' : 'Retry preview'}
              </Button>
            )}
            <Button onClick={applyImpactPlan} disabled={!!impactPending || !impactPlan?.plan_token || impactStale}>
              {impactPending === 'apply'
                ? 'Applying reviewed plan…'
                : impactUnconfirmed
                  ? 'Retry reviewed plan'
                  : 'Apply reviewed plan'}
            </Button>
          </div>
        </div>
      </Modal>

      {/* Schedule Modal */}
      <Modal
        open={showScheduleModal && !!selectedJob}
        onClose={() => { setShowScheduleModal(false); setCapacityPreview(null); }}
        size="lg"
      >
        {selectedJob && (
          <>
            <h3 className="text-lg font-semibold mb-4">Schedule Work Order</h3>
            <div className="bg-slate-800/50 rounded p-3 mb-4">
              <div className="flex justify-between items-start">
                <div>
                  <p className="font-medium">{selectedJob.work_order_number}</p>
                  <p className="text-sm text-slate-400">{selectedJob.part_number} - {selectedJob.part_name}</p>
                </div>
                {selectedJob.due_date && (
                  <div className="text-right">
                    <span className="text-xs text-slate-400">Due</span>
                    <p className={`text-sm font-medium ${
                      selectedJob.due_date < getCentralTodayISODate() ? 'text-red-600' : 'text-white'
                    }`}>
                      {formatCentralDate(selectedJob.due_date, { year: undefined })}
                    </p>
                  </div>
                )}
              </div>
              <div className="flex gap-4 mt-2 text-sm text-slate-400">
                <span>Op {selectedJob.operations_complete + 1}/{selectedJob.total_operations}</span>
                <span>{selectedJob.remaining_hours.toFixed(1)}h remaining</span>
                <span>Qty: {selectedJob.quantity}</span>
              </div>
              <p className="text-sm text-werco-primary mt-1">
                Next: {selectedJob.current_operation_name}
                ({selectedJob.setup_hours.toFixed(1)}h setup + {selectedJob.run_hours.toFixed(1)}h run)
              </p>
            </div>
            <form onSubmit={handleSchedule} className="space-y-4">
              <div className="grid grid-cols-2 gap-3">
                <FormField label="Start Date" required>
                  {(field) => (
                    <input
                      {...field}
                      type="date"
                      value={scheduleForm.scheduled_start}
                      onChange={(e) => setScheduleForm({ ...scheduleForm, scheduled_start: e.target.value })}
                      className="input"
                      required
                    />
                  )}
                </FormField>
                <FormField label="Work Center">
                  {(field) => (
                    <select
                      {...field}
                      value={scheduleForm.work_center_id}
                      onChange={(e) => setScheduleForm({ ...scheduleForm, work_center_id: parseInt(e.target.value, 10) })}
                      className="input"
                    >
                      {workCenters.map((wc) => (
                        <option key={wc.id} value={wc.id}>{wc.code} - {wc.name}</option>
                      ))}
                    </select>
                  )}
                </FormField>
              </div>

              {/* Capacity Preview */}
              {scheduleForm.scheduled_start && scheduleForm.work_center_id > 0 && (
                <div className={`rounded p-3 text-sm ${
                  loadingCapacity ? 'bg-slate-800/50 text-slate-400' :
                  capacityPreview?.overloaded ? 'bg-red-500/10 border border-red-500/30' :
                  capacityPreview ? 'bg-green-500/10 border border-green-500/30' : 'bg-slate-800/50'
                }`}>
                  {loadingCapacity ? (
                    <span>Loading capacity...</span>
                  ) : capacityPreview ? (
                    <div>
                      <div className="flex justify-between items-center mb-1">
                        <span className="font-medium">
                          Capacity on {formatCentralDate(capacityPreview.date, { year: undefined })}
                        </span>
                        <span className={`font-bold ${capacityPreview.overloaded ? 'text-red-600' : 'text-green-400'}`}>
                          {Math.round(capacityPreview.utilization_pct)}% used
                        </span>
                      </div>
                      <div className="w-full bg-slate-700 rounded-full h-2 mb-2">
                        <div
                          className={`h-2 rounded-full ${
                            capacityPreview.overloaded ? 'bg-red-500/100' :
                            capacityPreview.utilization_pct >= 90 ? 'bg-amber-500/100' :
                            capacityPreview.utilization_pct >= 70 ? 'bg-yellow-400' : 'bg-green-500/100'
                          }`}
                          style={{ width: `${Math.min(100, capacityPreview.utilization_pct)}%` }}
                        />
                      </div>
                      <div className="flex justify-between text-xs text-slate-400">
                        <span>{capacityPreview.available_hours.toFixed(1)}h available</span>
                        <span>{capacityPreview.used_hours.toFixed(1)}h / {capacityPreview.capacity_hours}h</span>
                      </div>
                      {capacityPreview.projected_total_hours !== undefined && capacityPreview.projected_total_hours > 0 && (
                        <div className="mt-2 text-xs text-slate-300">
                          This work order adds {Number(capacityPreview.projected_hours || 0).toFixed(1)}h here
                          {forwardSchedule && capacityPreview.projected_total_hours > Number(capacityPreview.projected_hours || 0)
                            ? `; total remaining routing is ${capacityPreview.projected_total_hours.toFixed(1)}h`
                            : ''}
                          .
                        </div>
                      )}
                      {capacityPreview.overloaded && (
                        <p className="text-xs text-red-600 mt-1 flex items-center gap-1">
                          <ExclamationTriangleIcon className="h-3.5 w-3.5" />
                          This date is already over capacity
                        </p>
                      )}
                      {capacityPreview.jobs_on_date.length > 0 && (
                        <div className="mt-2 border-t pt-1">
                          <span className="text-xs text-slate-400">{capacityPreview.jobs_on_date.length} jobs on this date:</span>
                          {capacityPreview.jobs_on_date.slice(0, 3).map((j, idx) => (
                            <div key={idx} className="text-xs text-slate-400">
                              {j.work_order_number} - {j.operation_name} ({j.hours.toFixed(1)}h){j.projected ? ' pending schedule' : ''}
                            </div>
                          ))}
                          {capacityPreview.jobs_on_date.length > 3 && (
                            <span className="text-xs text-slate-500">+{capacityPreview.jobs_on_date.length - 3} more</span>
                          )}
                        </div>
                      )}
                    </div>
                  ) : null}
                </div>
              )}

              <label className="flex items-center gap-2 text-sm text-slate-300">
                <input
                  type="checkbox"
                  checked={forwardSchedule}
                  onChange={(e) => setForwardSchedule(e.target.checked)}
                  aria-label="Forward-schedule all remaining operations"
                />
                Forward-schedule all remaining operations
                <span className="text-xs text-slate-500">(cascades dates through routing)</span>
              </label>

              <div className="flex justify-between gap-3 pt-4 border-t">
                <div className="flex gap-2">
                  <Button
                    variant="secondary"
                    className="flex items-center text-sm"
                    onClick={() => handleScheduleEarliest(selectedJob)}
                    disabled={schedulingEarliestWorkOrderId === selectedJob.work_order_id}
                  >
                    <BoltIcon className="h-4 w-4 mr-1" />
                    Earliest Slot
                  </Button>
                  {selectedJob.scheduled_start && (
                    <button
                      type="button"
                      className="text-red-500 hover:text-red-400 text-sm font-medium px-2"
                      disabled={pendingJobIds.has(selectedJob.work_order_id)}
                      onClick={() => handleUnschedule(selectedJob)}
                    >
                      Unschedule
                    </button>
                  )}
                </div>
                <div className="flex gap-3">
                  <Button variant="secondary" onClick={() => { setShowScheduleModal(false); setCapacityPreview(null); }}>
                    Cancel
                  </Button>
                  <Button type="submit" disabled={schedulePending}>{schedulePending ? 'Scheduling…' : 'Schedule'}</Button>
                </div>
              </div>
            </form>
          </>
        )}
      </Modal>
    </div>
  );
}
