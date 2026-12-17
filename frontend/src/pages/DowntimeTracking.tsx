import React, { useEffect, useState, useRef, useCallback, useMemo } from 'react';
import api from '../services/api';
import { Modal } from '../components/ui/Modal';
import { PageHeader } from '../components/ui/PageHeader';
import { formatCentralDate } from '../utils/centralTime';
import {
  PlusIcon,
  XMarkIcon,
  ClockIcon,
  ExclamationTriangleIcon,
  CheckCircleIcon,
  StopIcon,
  ArrowPathIcon,
  CalendarDaysIcon,
  WrenchIcon,
  ChartBarIcon,
} from '@heroicons/react/24/outline';
import { BarChart, Bar, XAxis, YAxis, CartesianGrid, Tooltip, ResponsiveContainer, Cell } from 'recharts';
import { MiniStat, MiniStatStrip, CockpitPanel } from '../components/cockpit';
import {
  EmptyState,
  ErrorState,
  useToast,
  DataTable,
  DataTableColumn,
  MobileDataCard,
  FormField,
} from '../components/ui';

// ============== Types ==============

interface WorkCenter {
  id: number;
  code: string;
  name: string;
  current_status: string;
  is_active: boolean;
}

interface DowntimeEvent {
  id: number;
  work_center_id: number;
  work_order_id?: number;
  start_time: string;
  end_time?: string;
  duration_minutes?: number;
  category: string;
  planned_type: string;
  reason_code?: string;
  description?: string;
  resolution?: string;
  reported_by: number;
  resolved_by?: number;
  created_at: string;
  updated_at: string;
  work_center?: { id: number; code: string; name: string };
  reporter?: { id: number; username?: string | null; full_name?: string | null };
  resolver?: { id: number; username?: string | null; full_name?: string | null };
  work_order?: { id: number; wo_number?: string };
}

interface ReasonCode {
  id: number;
  code: string;
  name: string;
  category: string;
  description?: string;
  is_active: boolean;
  display_order: number;
}

interface DowntimeSummary {
  total_downtime_hours: number;
  planned_hours: number;
  unplanned_hours: number;
  planned_percentage: number;
  unplanned_percentage: number;
  by_category: { category: string; hours: number }[];
  top_reasons: { reason: string; hours: number }[];
  event_count: number;
}

interface WorkCenterDowntime {
  work_center_id: number;
  work_center_code: string;
  work_center_name: string;
  total_hours: number;
  event_count: number;
}

// ============== Constants ==============

const CATEGORIES = [
  { value: 'mechanical', label: 'Mechanical' },
  { value: 'electrical', label: 'Electrical' },
  { value: 'tooling', label: 'Tooling' },
  { value: 'material', label: 'Material' },
  { value: 'operator', label: 'Operator' },
  { value: 'quality', label: 'Quality' },
  { value: 'changeover', label: 'Changeover' },
  { value: 'planned_maintenance', label: 'Planned Maintenance' },
  { value: 'break', label: 'Break' },
  { value: 'meeting', label: 'Meeting' },
  { value: 'no_work', label: 'No Work' },
  { value: 'other', label: 'Other' },
];

const categoryLabel = (cat: string) => {
  const found = CATEGORIES.find(c => c.value === cat);
  return found ? found.label : cat;
};

function formatDuration(minutes: number): string {
  const hrs = Math.floor(minutes / 60);
  const mins = Math.round(minutes % 60);
  if (hrs > 0) return `${hrs}h ${mins}m`;
  return `${mins}m`;
}

function getElapsedMinutes(startTime: string): number {
  const start = new Date(startTime).getTime();
  const now = Date.now();
  return Math.max(0, (now - start) / 60000);
}

// ============== Component ==============

export default function DowntimeTracking() {
  const { showToast } = useToast();
  const [actionBusy, setActionBusy] = useState(false);
  const [actionError, setActionError] = useState('');
  const [workCenters, setWorkCenters] = useState<WorkCenter[]>([]);
  const [activeEvents, setActiveEvents] = useState<DowntimeEvent[]>([]);
  const [allEvents, setAllEvents] = useState<DowntimeEvent[]>([]);
  const [reasonCodes, setReasonCodes] = useState<ReasonCode[]>([]);
  const [summary, setSummary] = useState<DowntimeSummary | null>(null);
  // eslint-disable-next-line @typescript-eslint/no-unused-vars
  const [wcDowntime, setWcDowntime] = useState<WorkCenterDowntime[]>([]);
  const loadRequest = useRef(0);
  const [loading, setLoading] = useState(true);
  const [loadError, setLoadError] = useState(false);
  // eslint-disable-next-line @typescript-eslint/no-unused-vars
  const [tick, setTick] = useState(0);

  // Filters
  const [filterWorkCenter, setFilterWorkCenter] = useState<string>('');
  const [filterCategory, setFilterCategory] = useState<string>('');
  const [filterPlannedType, setFilterPlannedType] = useState<string>('');
  const [filterDateFrom, setFilterDateFrom] = useState<string>('');
  const [filterDateTo, setFilterDateTo] = useState<string>('');

  // Modal
  const [showNewModal, setShowNewModal] = useState(false);
  const [showResolveModal, setShowResolveModal] = useState(false);
  const [resolvingEvent, setResolvingEvent] = useState<DowntimeEvent | null>(null);

  const [newForm, setNewForm] = useState({
    work_center_id: 0,
    category: 'other',
    planned_type: 'unplanned',
    reason_code: '',
    description: '',
  });

  const [resolveForm, setResolveForm] = useState({
    resolution: '',
  });

  // Tick for elapsed timers
  useEffect(() => {
    const interval = setInterval(() => setTick((t: number) => t + 1), 30000);
    return () => clearInterval(interval);
  }, []);

  const loadData = useCallback(async () => {
    const request = ++loadRequest.current;
    setLoading(true);
    try {
      setLoading(true);
      setLoadError(false);
      const params: Record<string, any> = {};
      if (filterWorkCenter) params.work_center_id = parseInt(filterWorkCenter);
      if (filterCategory) params.category = filterCategory;
      if (filterPlannedType) params.planned_type = filterPlannedType;
      if (filterDateFrom) params.date_from = filterDateFrom;
      if (filterDateTo) params.date_to = filterDateTo;

      const summaryParams: Record<string, any> = {};
      if (filterDateFrom) summaryParams.date_from = filterDateFrom;
      if (filterDateTo) summaryParams.date_to = filterDateTo;
      if (filterWorkCenter) summaryParams.work_center_id = parseInt(filterWorkCenter);

      const dateParams: Record<string, any> = {};
      if (filterDateFrom) dateParams.date_from = filterDateFrom;
      if (filterDateTo) dateParams.date_to = filterDateTo;

      const [wcRes, activeRes, eventsRes, rcRes, summaryRes, wcDtRes] = await Promise.all([
        api.getWorkCenters(true),
        api.getActiveDowntime(),
        api.getDowntimeEvents(params),
        api.getDowntimeReasonCodes({ active_only: true }),
        api.getDowntimeSummary(summaryParams),
        api.getDowntimeByWorkCenter(dateParams),
      ]);

      if (request !== loadRequest.current) return;
      setWorkCenters(wcRes);
      setActiveEvents(activeRes as DowntimeEvent[]);
      setAllEvents(eventsRes as DowntimeEvent[]);
      setReasonCodes(rcRes as ReasonCode[]);
      setSummary(summaryRes as DowntimeSummary);
      setWcDowntime(wcDtRes as WorkCenterDowntime[]);
    } catch (err) {
      if (request !== loadRequest.current) return;
      console.error('Failed to load downtime data:', err);
      setLoadError(true);
    } finally {
      if (request === loadRequest.current) setLoading(false);
    }
  }, [filterWorkCenter, filterCategory, filterPlannedType, filterDateFrom, filterDateTo]);

  useEffect(() => {
    loadData();
  }, [loadData]);

  const handleCreateDowntime = async (e: React.FormEvent) => {
    e.preventDefault();
    if (!newForm.work_center_id) {
      showToast('error', 'Please select a work center');
      return;
    }
    if (actionBusy) return;
    setActionBusy(true);
    setActionError('');
    try {
      await api.createDowntimeEvent({
        work_center_id: newForm.work_center_id,
        category: newForm.category,
        planned_type: newForm.planned_type,
        reason_code: newForm.reason_code || null,
        description: newForm.description || null,
      });
      setShowNewModal(false);
      setNewForm({ work_center_id: 0, category: 'other', planned_type: 'unplanned', reason_code: '', description: '' });
      loadData();
    } catch (err: any) {
      const detail = err.response?.data?.detail;
      setActionError(
        typeof detail === 'string'
          ? detail
          : Array.isArray(detail)
            ? detail.map((item: any) => item.msg).join('; ')
            : 'Unable to save. Check your entries and try again.'
      );
      showToast('error', err.response?.data?.detail || err.message || 'Failed to create downtime event');
    } finally {
      setActionBusy(false);
    }
  };

  const handleResolve = async (e: React.FormEvent) => {
    e.preventDefault();
    if (!resolvingEvent) return;
    if (actionBusy) return;
    setActionBusy(true);
    setActionError('');
    try {
      await api.resolveDowntimeEvent(resolvingEvent.id, {
        resolution: resolveForm.resolution || null,
      });
      setShowResolveModal(false);
      setResolvingEvent(null);
      setResolveForm({ resolution: '' });
      loadData();
    } catch (err: any) {
      const detail = err.response?.data?.detail;
      setActionError(
        typeof detail === 'string'
          ? detail
          : Array.isArray(detail)
            ? detail.map((item: any) => item.msg).join('; ')
            : 'Unable to save. Check your entries and try again.'
      );
      showToast('error', err.response?.data?.detail || err.message || 'Failed to resolve downtime event');
    } finally {
      setActionBusy(false);
    }
  };

  const openResolveModal = useCallback((event: DowntimeEvent) => {
    setResolvingEvent(event);
    setResolveForm({ resolution: '' });
    setShowResolveModal(true);
  }, []);

  // Shared cell helpers (used by both the table and the mobile cards)
  const eventDuration = (evt: DowntimeEvent): string =>
    evt.duration_minutes
      ? formatDuration(evt.duration_minutes)
      : evt.end_time
        ? '-'
        : formatDuration(getElapsedMinutes(evt.start_time));

  const renderTypeBadge = (evt: DowntimeEvent) => (
    <span
      className={`text-xs px-2 py-0.5 rounded-full font-medium ${
        evt.planned_type === 'planned' ? 'bg-blue-500/20 text-blue-300' : 'bg-red-500/20 text-red-300'
      }`}
    >
      {evt.planned_type === 'planned' ? 'Planned' : 'Unplanned'}
    </span>
  );

  const renderStatus = (evt: DowntimeEvent) =>
    evt.end_time ? (
      <span className="text-xs px-2 py-0.5 rounded-full bg-green-500/20 text-green-300">Resolved</span>
    ) : (
      <button
        onClick={e => {
          e.stopPropagation();
          openResolveModal(evt);
        }}
        className="text-xs px-2 py-0.5 rounded-full bg-red-500/20 text-red-300 hover:bg-red-200 cursor-pointer"
      >
        Active
      </button>
    );

  // ---- Downtime Log table columns ----
  const logColumns = useMemo<Array<DataTableColumn<DowntimeEvent>>>(
    () => [
      {
        key: 'work_center',
        header: 'Work Center',
        sortable: true,
        className: 'font-medium',
        accessor: evt => evt.work_center?.code || `WC-${evt.work_center_id}`,
      },
      {
        key: 'start',
        header: 'Start',
        sortable: true,
        className: 'text-sm',
        accessor: evt => evt.start_time,
        render: evt => formatCentralDate(evt.start_time),
        csv: evt => formatCentralDate(evt.start_time),
      },
      {
        key: 'end',
        header: 'End',
        sortable: true,
        className: 'text-sm',
        accessor: evt => evt.end_time ?? '',
        render: evt => (evt.end_time ? formatCentralDate(evt.end_time) : '-'),
        csv: evt => (evt.end_time ? formatCentralDate(evt.end_time) : ''),
      },
      {
        key: 'duration',
        header: 'Duration',
        sortable: true,
        className: 'text-sm font-mono',
        // Sort/CSV by raw minutes so live elapsed compares correctly.
        accessor: evt => evt.duration_minutes ?? (evt.end_time ? 0 : getElapsedMinutes(evt.start_time)),
        render: evt => eventDuration(evt),
        csv: evt => eventDuration(evt),
      },
      {
        key: 'category',
        header: 'Category',
        sortable: true,
        accessor: evt => categoryLabel(evt.category),
        render: evt => <span className="text-xs">{categoryLabel(evt.category)}</span>,
      },
      {
        key: 'reason',
        header: 'Reason',
        sortable: true,
        className: 'text-sm text-slate-400 max-w-[200px] truncate',
        accessor: evt => evt.reason_code || evt.description || '',
        render: evt => evt.reason_code || evt.description || '-',
      },
      {
        key: 'type',
        header: 'Type',
        sortable: true,
        accessor: evt => evt.planned_type,
        render: evt => renderTypeBadge(evt),
      },
      {
        key: 'status',
        header: 'Status',
        sortable: true,
        accessor: evt => (evt.end_time ? 'Resolved' : 'Active'),
        render: evt => renderStatus(evt),
      },
    ],
    [openResolveModal]
  );

  const renderLogCard = useCallback(
    (evt: DowntimeEvent) => (
      <MobileDataCard
        title={evt.work_center?.code || `WC-${evt.work_center_id}`}
        subtitle={categoryLabel(evt.category)}
        badge={renderTypeBadge(evt)}
        fields={[
          { label: 'Start', value: formatCentralDate(evt.start_time) },
          { label: 'End', value: evt.end_time ? formatCentralDate(evt.end_time) : '-' },
          { label: 'Duration', value: eventDuration(evt), className: 'font-mono' },
          { label: 'Reason', value: evt.reason_code || evt.description || '-' },
          { label: 'Status', value: renderStatus(evt) },
        ]}
      />
    ),
    [openResolveModal]
  );

  // Determine which work centers currently have active downtime
  const activeWcIds = new Set(activeEvents.map((e: DowntimeEvent) => e.work_center_id));

  const getWcDisplayStatus = (wc: WorkCenter) => {
    if (activeWcIds.has(wc.id)) return 'down';
    if (wc.current_status === 'maintenance' || wc.current_status === 'offline') return 'idle';
    return 'running';
  };

  const wcStatusColor = (st: string) => {
    if (st === 'down') return 'bg-fd-red';
    if (st === 'idle') return 'bg-fd-mute';
    return 'bg-fd-green';
  };

  const wcStatusLabel = (st: string) => {
    if (st === 'down') return 'Down';
    if (st === 'idle') return 'Idle';
    return 'Running';
  };

  if (loading) {
    return (
      <div className="space-y-4">
        <PageHeader title="Downtime Tracking" description="Monitor and manage machine downtime events" />
        <p className="sr-only" role="status">
          Loading downtime
        </p>
        <div className="grid grid-cols-2 gap-2 lg:grid-cols-4">
          {Array.from({ length: 4 }, (_, i) => (
            <div key={i} className="h-16 animate-pulse rounded-sm border border-fd-line bg-fd-panel" />
          ))}
        </div>
      </div>
    );
  }

  if (loadError) {
    return (
      <div className="space-y-4">
        <PageHeader title="Downtime Tracking" description="Monitor and manage machine downtime events" />
        <ErrorState message="Could not load downtime data." onRetry={loadData} />
      </div>
    );
  }

  const filteredReasonCodes = newForm.category
    ? reasonCodes.filter((rc: ReasonCode) => rc.category === newForm.category)
    : reasonCodes;

  const paretoData = summary?.top_reasons?.slice(0, 10) || [];

  const downtimeAlarm = (summary?.total_downtime_hours ?? 0) > 0;
  const unplannedAlarm = (summary?.unplanned_hours ?? 0) > 0;

  return (
    <div className="space-y-4">
      <PageHeader
        title="Downtime Tracking"
        description="Monitor and manage machine downtime events"
        actions={
          <>
            <button onClick={() => loadData()} className="btn btn-ghost btn-sm" title="Refresh" aria-label="Refresh">
              <ArrowPathIcon className="h-5 w-5" />
            </button>
            <button
              onClick={() => {
                setNewForm({
                  work_center_id: 0,
                  category: 'other',
                  planned_type: 'unplanned',
                  reason_code: '',
                  description: '',
                });
                setShowNewModal(true);
              }}
              className="btn btn-primary btn-sm"
            >
              <PlusIcon className="h-5 w-5 mr-1" />
              Log Downtime
            </button>
          </>
        }
      />

      {/* Total and unplanned hours are exceptions. Planned and the top reason are totals. */}
      {summary && (
        <MiniStatStrip className="grid grid-cols-2 lg:grid-cols-4 gap-2">
          <MiniStat
            icon={ClockIcon}
            iconBg={downtimeAlarm ? 'bg-fd-red/15' : 'bg-fd-green/15'}
            iconColor={downtimeAlarm ? 'text-fd-red' : 'text-fd-green'}
            label="Total Downtime"
            value={`${summary.total_downtime_hours}h`}
            valueColor={downtimeAlarm ? 'text-fd-red' : 'text-fd-green'}
            subtitle={`${summary.event_count} events`}
          />
          <MiniStat
            icon={CalendarDaysIcon}
            iconBg="bg-fd-raised"
            iconColor="text-fd-mute"
            label="Planned"
            value={`${summary.planned_hours}h`}
            subtitle={`${summary.planned_percentage}%`}
          />
          <MiniStat
            icon={WrenchIcon}
            iconBg={unplannedAlarm ? 'bg-fd-amber/15' : 'bg-fd-green/15'}
            iconColor={unplannedAlarm ? 'text-fd-amber' : 'text-fd-green'}
            label="Unplanned"
            value={`${summary.unplanned_hours}h`}
            valueColor={unplannedAlarm ? 'text-fd-amber' : 'text-fd-green'}
            subtitle={`${summary.unplanned_percentage}%`}
          />
          <MiniStat
            icon={ChartBarIcon}
            iconBg="bg-fd-raised"
            iconColor="text-fd-mute"
            label="Top Reason"
            value={summary.top_reasons?.[0]?.reason || 'None yet'}
            subtitle={summary.top_reasons?.[0]?.hours ? `${summary.top_reasons[0].hours}h` : undefined}
          />
        </MiniStatStrip>
      )}

      {/* COCKPIT GRID — WC status, active downtime, and Pareto side-by-side */}
      <div className="grid grid-cols-1 lg:grid-cols-2 xl:grid-cols-12 gap-4 items-start">
        {/* Work Center Status Board */}
        <CockpitPanel
          className="xl:col-span-4"
          title="Work Center Status"
          subtitle="Live machine state"
          footer={`${workCenters.length} work center${workCenters.length === 1 ? '' : 's'}`}
          headerExtra={
            <span
              className={`text-xs font-bold tabular-nums ${activeWcIds.size > 0 ? 'text-fd-red' : 'text-fd-green'}`}
            >
              {activeWcIds.size} down
            </span>
          }
        >
          <div className="grid grid-cols-2 sm:grid-cols-3 gap-2">
            {workCenters.map(wc => {
              const st = getWcDisplayStatus(wc);
              return (
                <div
                  key={wc.id}
                  className={`rounded-sm p-2 text-center border min-w-0 ${
                    st === 'down'
                      ? 'border-fd-red/40 bg-fd-red/10'
                      : st === 'idle'
                        ? 'border-fd-line bg-fd-panel'
                        : 'border-fd-green/40 bg-fd-green/10'
                  }`}
                >
                  <div className="flex items-center justify-center gap-1 mb-0.5">
                    <span className={`inline-block w-2 h-2 rounded-full ${wcStatusColor(st)}`}></span>
                    <span className="text-[10px] font-medium uppercase tracking-wide text-slate-400">
                      {wcStatusLabel(st)}
                    </span>
                  </div>
                  <div className="critical-text font-bold text-sm tabular-nums text-fd-ink">{wc.code}</div>
                  <div className="text-[10px] text-slate-400 truncate">{wc.name}</div>
                </div>
              );
            })}
          </div>
        </CockpitPanel>

        {/* Active Downtime Events — canonical active render, cross-linked to status by work_center_id */}
        <CockpitPanel
          className="xl:col-span-4"
          title="Active Downtime"
          subtitle="Open events, live elapsed"
          footer={`${activeEvents.length} active`}
          headerExtra={
            activeEvents.length > 0 ? <ExclamationTriangleIcon className="h-4 w-4 text-fd-red" /> : undefined
          }
        >
          {activeEvents.length === 0 ? (
            <EmptyState
              icon={CheckCircleIcon}
              title="No active downtime"
              description="All work centers are running. Open events will appear here."
              action={<a href="#downtime-log" className="btn-primary">View downtime log</a>}
            />
          ) : (
            <div className="divide-y divide-fd-line">
              {activeEvents.map(evt => {
                const elapsed = getElapsedMinutes(evt.start_time);
                return (
                  <div key={evt.id} className="py-2 flex items-center gap-2 min-w-0">
                    <span
                      className={`inline-block w-1.5 h-7 rounded-sm flex-shrink-0 ${
                        evt.planned_type === 'planned' ? 'bg-fd-blue' : 'bg-fd-red'
                      }`}
                    />
                    <div className="min-w-0 flex-1">
                      <div className="flex items-center gap-1.5 min-w-0">
                        <span className="critical-text font-bold text-sm tabular-nums text-fd-ink">
                          {evt.work_center?.code || `WC-${evt.work_center_id}`}
                        </span>
                        <span
                          className={`text-[10px] px-1.5 py-0.5 rounded-sm font-medium flex-shrink-0 ${
                            evt.planned_type === 'planned'
                              ? 'bg-blue-500/20 text-blue-300'
                              : 'bg-red-500/20 text-red-300'
                          }`}
                        >
                          {evt.planned_type === 'planned' ? 'Planned' : 'Unplanned'}
                        </span>
                      </div>
                      <div className="text-[11px] text-slate-400 truncate">
                        {categoryLabel(evt.category)}
                        {evt.reason_code && <span className="text-slate-500"> ({evt.reason_code})</span>}
                        {evt.description && <span className="text-slate-500"> · {evt.description}</span>}
                      </div>
                    </div>
                    <span className="flex items-center gap-1 flex-shrink-0 tabular-nums">
                      <ClockIcon className="h-3.5 w-3.5 text-slate-500" />
                      <span className="font-mono text-sm font-bold tabular-nums text-fd-ink">{formatDuration(elapsed)}</span>
                    </span>
                    <button
                      onClick={() => openResolveModal(evt)}
                      className="btn btn-xs btn-success flex-shrink-0"
                      title="Resolve"
                    >
                      <CheckCircleIcon className="h-3.5 w-3.5" />
                    </button>
                  </div>
                );
              })}
            </div>
          )}
        </CockpitPanel>

        {/* Pareto Chart */}
        {paretoData.length > 0 && (
          <CockpitPanel
            className="xl:col-span-4"
            title="Downtime by Reason"
            subtitle="Pareto, top 10"
            bodyClassName="lg:max-h-none"
          >
            <ResponsiveContainer width="100%" height={300}>
              <BarChart data={paretoData} margin={{ top: 5, right: 20, left: 10, bottom: 60 }}>
                <CartesianGrid strokeDasharray="3 3" stroke="#334155" />
                <XAxis
                  dataKey="reason"
                  angle={-35}
                  textAnchor="end"
                  interval={0}
                  height={80}
                  tick={{ fontSize: 11, fill: '#94a3b8' }}
                  stroke="#334155"
                />
                <YAxis
                  label={{ value: 'Hours', angle: -90, position: 'insideLeft', fill: '#94a3b8' }}
                  tick={{ fill: '#94a3b8' }}
                  stroke="#334155"
                />
                <Tooltip
                  contentStyle={{
                    backgroundColor: '#1a1f2e',
                    border: '1px solid #334155',
                    borderRadius: '3px',
                    color: '#e2e8f0',
                  }}
                  formatter={(value: number | undefined) => [`${value ?? 0}h`, 'Downtime']}
                />
                <Bar dataKey="hours" fill="#ef4444" radius={[4, 4, 0, 0]}>
                  {paretoData.map((entry, index) => (
                    <Cell key={`cell-${index}`} fill={index === 0 ? '#ef4444' : index < 3 ? '#f97316' : '#fbbf24'} />
                  ))}
                </Bar>
              </BarChart>
            </ResponsiveContainer>
          </CockpitPanel>
        )}
      </div>

      {/* Filters */}
      <div className="card card-compact">
        <div className="card-header !pb-2 !mb-3">
          <h2 id="downtime-log" tabIndex={-1} className="card-title scroll-mt-20">Downtime Log</h2>
        </div>
        <div className="flex flex-wrap gap-2 mb-4">
          <select
            className="select select-bordered select-sm"
            value={filterWorkCenter}
            onChange={e => setFilterWorkCenter(e.target.value)}
          >
            <option value="">All Work Centers</option>
            {workCenters.map(wc => (
              <option key={wc.id} value={wc.id}>
                {wc.code} - {wc.name}
              </option>
            ))}
          </select>
          <select
            className="select select-bordered select-sm"
            value={filterCategory}
            onChange={e => setFilterCategory(e.target.value)}
          >
            <option value="">All Categories</option>
            {CATEGORIES.map(cat => (
              <option key={cat.value} value={cat.value}>
                {cat.label}
              </option>
            ))}
          </select>
          <select
            className="select select-bordered select-sm"
            value={filterPlannedType}
            onChange={e => setFilterPlannedType(e.target.value)}
          >
            <option value="">Planned & Unplanned</option>
            <option value="planned">Planned Only</option>
            <option value="unplanned">Unplanned Only</option>
          </select>
          <input
            type="date"
            className="input input-bordered input-sm"
            value={filterDateFrom}
            onChange={e => setFilterDateFrom(e.target.value)}
            placeholder="From"
            aria-label="Filter from date"
          />
          <input
            type="date"
            className="input input-bordered input-sm"
            value={filterDateTo}
            onChange={e => setFilterDateTo(e.target.value)}
            placeholder="To"
            aria-label="Filter to date"
          />
          {(filterWorkCenter || filterCategory || filterPlannedType || filterDateFrom || filterDateTo) && (
            <button
              className="btn btn-ghost btn-sm"
              onClick={() => {
                setFilterWorkCenter('');
                setFilterCategory('');
                setFilterPlannedType('');
                setFilterDateFrom('');
                setFilterDateTo('');
              }}
            >
              Clear Filters
            </button>
          )}
        </div>

        {/* Downtime Log Table */}
        <DataTable
          columns={logColumns}
          data={allEvents}
          rowKey={evt => evt.id}
          defaultSort={{ key: 'start', dir: 'desc' }}
          pageSize={25}
          csvExport={{ filename: 'downtime-log' }}
          mobileCards={renderLogCard}
          empty={{
            icon: ClockIcon,
            title: 'No downtime events found',
            description: 'No events match the current filters. Log a downtime event to start tracking.',
            action: {
              label: 'Log Downtime',
              onClick: () => {
                setNewForm({
                  work_center_id: 0,
                  category: 'other',
                  planned_type: 'unplanned',
                  reason_code: '',
                  description: '',
                });
                setShowNewModal(true);
              },
            },
          }}
        />
      </div>

      {/* New Downtime Modal */}
      {showNewModal && (
        <Modal
          open
          onClose={() => {
            if (!actionBusy) setShowNewModal(false);
          }}
          size="lg"
          ariaLabel="Log downtime"
          closeOnBackdrop={false}
        >
          <div className="flex items-center justify-between mb-4">
            <h3 className="text-lg font-bold">Log Downtime Event</h3>
            <button
              onClick={() => setShowNewModal(false)}
              disabled={actionBusy}
              aria-label="Close dialog"
              className="btn btn-ghost btn-sm btn-circle"
            >
              <XMarkIcon className="h-5 w-5" />
            </button>
          </div>
          <form onSubmit={handleCreateDowntime} className="space-y-4">
            <FormField label={<span className="label-text font-medium">Work Center</span>} required>
              {field => (
                <select
                  {...field}
                  className="select select-bordered w-full"
                  value={newForm.work_center_id}
                  onChange={e => setNewForm({ ...newForm, work_center_id: parseInt(e.target.value) })}
                  required
                >
                  <option value={0} disabled>
                    Select work center...
                  </option>
                  {workCenters.map(wc => (
                    <option key={wc.id} value={wc.id}>
                      {wc.code} - {wc.name}
                    </option>
                  ))}
                </select>
              )}
            </FormField>
            <div className="grid grid-cols-2 gap-3">
              <FormField label={<span className="label-text font-medium">Category</span>}>
                {field => (
                  <select
                    {...field}
                    className="select select-bordered w-full"
                    value={newForm.category}
                    onChange={e => setNewForm({ ...newForm, category: e.target.value, reason_code: '' })}
                  >
                    {CATEGORIES.map(cat => (
                      <option key={cat.value} value={cat.value}>
                        {cat.label}
                      </option>
                    ))}
                  </select>
                )}
              </FormField>
              <FormField label={<span className="label-text font-medium">Type</span>}>
                {field => (
                  <select
                    {...field}
                    className="select select-bordered w-full"
                    value={newForm.planned_type}
                    onChange={e => setNewForm({ ...newForm, planned_type: e.target.value })}
                  >
                    <option value="unplanned">Unplanned</option>
                    <option value="planned">Planned</option>
                  </select>
                )}
              </FormField>
            </div>
            <FormField label={<span className="label-text font-medium">Reason Code</span>}>
              {field => (
                <select
                  {...field}
                  className="select select-bordered w-full"
                  value={newForm.reason_code}
                  onChange={e => setNewForm({ ...newForm, reason_code: e.target.value })}
                >
                  <option value="">None</option>
                  {filteredReasonCodes.map(rc => (
                    <option key={rc.id} value={rc.code}>
                      {rc.code} - {rc.name}
                    </option>
                  ))}
                </select>
              )}
            </FormField>
            <FormField label={<span className="label-text font-medium">Description</span>}>
              {field => (
                <textarea
                  {...field}
                  className="textarea textarea-bordered w-full"
                  rows={3}
                  value={newForm.description}
                  onChange={e => setNewForm({ ...newForm, description: e.target.value })}
                  placeholder="Describe the downtime reason..."
                />
              )}
            </FormField>
            <div className="modal-action">
              <button type="button" onClick={() => setShowNewModal(false)} className="btn btn-ghost">
                Cancel
              </button>
              <button disabled={actionBusy} type="submit" className="btn btn-primary">
                <StopIcon className="h-4 w-4 mr-1" />
                Start Downtime
              </button>
            </div>
          </form>
          {actionError && (
            <p role="alert" className="text-red-300 mt-3">
              {actionError}
            </p>
          )}
          {actionBusy && (
            <p role="status" className="text-slate-400 mt-3">
              Saving…
            </p>
          )}
        </Modal>
      )}

      {/* Resolve Downtime Modal */}
      {showResolveModal && resolvingEvent && (
        <Modal
          open
          onClose={() => {
            if (!actionBusy) setShowResolveModal(false);
          }}
          size="md"
          ariaLabel="Resolve downtime"
          closeOnBackdrop={false}
        >
          <div className="flex items-center justify-between mb-4">
            <h3 className="text-lg font-bold">Resolve Downtime</h3>
            <button
              onClick={() => setShowResolveModal(false)}
              disabled={actionBusy}
              aria-label="Close dialog"
              className="btn btn-ghost btn-sm btn-circle"
            >
              <XMarkIcon className="h-5 w-5" />
            </button>
          </div>
          <div className="mb-4 p-3 bg-slate-800/50 rounded-lg text-sm">
            <div>
              <strong>Work Center:</strong> {resolvingEvent.work_center?.code} - {resolvingEvent.work_center?.name}
            </div>
            <div>
              <strong>Category:</strong> {categoryLabel(resolvingEvent.category)}
            </div>
            <div>
              <strong>Started:</strong> {formatCentralDate(resolvingEvent.start_time)}
            </div>
            <div>
              <strong>Elapsed:</strong> {formatDuration(getElapsedMinutes(resolvingEvent.start_time))}
            </div>
          </div>
          <form onSubmit={handleResolve} className="space-y-4">
            <FormField label={<span className="label-text font-medium">Resolution Notes</span>}>
              {field => (
                <textarea
                  {...field}
                  className="textarea textarea-bordered w-full"
                  rows={3}
                  value={resolveForm.resolution}
                  onChange={e => setResolveForm({ ...resolveForm, resolution: e.target.value })}
                  placeholder="Describe what was done to resolve..."
                />
              )}
            </FormField>
            <div className="modal-action">
              <button type="button" onClick={() => setShowResolveModal(false)} className="btn btn-ghost">
                Cancel
              </button>
              <button disabled={actionBusy} type="submit" className="btn btn-success">
                <CheckCircleIcon className="h-4 w-4 mr-1" />
                Resolve
              </button>
            </div>
          </form>
          {actionError && (
            <p role="alert" className="text-red-300 mt-3">
              {actionError}
            </p>
          )}
          {actionBusy && (
            <p role="status" className="text-slate-400 mt-3">
              Saving…
            </p>
          )}
        </Modal>
      )}
    </div>
  );
}
