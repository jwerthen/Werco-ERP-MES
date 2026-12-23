/**
 * Flow Cockpit — stale draft triage and late-risk for Planning.
 *
 * Reads GET /work-orders/flow-cockpit. Release uses the existing single and
 * bulk release doors. Cancel sets status cancelled through PUT /work-orders/{id}
 * (or bulk-cancel). Archive is the existing soft-delete.
 */
import React, { useCallback, useEffect, useMemo, useRef, useState } from 'react';
import { Link, useSearchParams } from 'react-router-dom';
import { ClockIcon, ExclamationTriangleIcon, PauseCircleIcon } from '@heroicons/react/24/outline';
import { PageHeader } from '../components/ui/PageHeader';
import { MiniStat, MiniStatStrip } from '../components/cockpit';
import { Button, ConfirmDialog, EmptyState, ErrorState, Skeleton } from '../components/ui';
import { useToast } from '../components/ui/Toast';
import api from '../services/api';
import { useAuth } from '../context/AuthContext';
import { hasPermission, userCanReleaseWorkOrders } from '../utils/permissions';
import type {
  FlowCockpitDraftRow,
  FlowCockpitResponse,
  FlowCockpitStaleAge,
  WorkOrderBulkTriageResponse,
} from '../types/flowCockpit';
import type { WorkOrderBulkReleaseResponse } from '../types';

const AGE_OPTIONS: { value: FlowCockpitStaleAge; label: string }[] = [
  { value: '7', label: 'Older than 7 days' },
  { value: '14', label: 'Older than 14 days' },
  { value: '30', label: 'Older than 30 days' },
  { value: 'all', label: 'All drafts' },
];

const pickAge = (value: string | null): FlowCockpitStaleAge =>
  value === '7' || value === '14' || value === '30' || value === 'all' ? value : '14';

function failureLines(
  results: { work_order_id: number; work_order_number: string | null; status: string; detail: string | null }[],
  numbers: Map<number, string>
): string[] {
  return results
    .filter(result => result.status === 'error')
    .map(
      result =>
        `${result.work_order_number || numbers.get(result.work_order_id) || `Work order #${result.work_order_id}`}: ${
          result.detail || 'Not updated'
        }`
    );
}

export default function FlowCockpit() {
  const { user } = useAuth();
  const { showToast } = useToast();
  const [searchParams, setSearchParams] = useSearchParams();
  const staleAge = pickAge(searchParams.get('age'));
  const search = searchParams.get('search') ?? '';
  const customer = searchParams.get('customer') ?? '';
  const assembly = searchParams.get('assembly') ?? '';
  const skip = Math.max(0, Number(searchParams.get('skip') || '0') || 0);
  const pageSize = 50;

  const canRelease = userCanReleaseWorkOrders(user);
  const canCancel = hasPermission(user?.role, 'work_orders:edit') || !!user?.is_superuser;
  const canArchive = hasPermission(user?.role, 'work_orders:delete') || !!user?.is_superuser;

  const [data, setData] = useState<FlowCockpitResponse | null>(null);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState<string | null>(null);
  const [selected, setSelected] = useState<number[]>([]);
  const [pending, setPending] = useState(false);
  const [dialog, setDialog] = useState<null | { kind: 'release' | 'cancel' | 'archive'; ids: number[] }>(null);
  const [searchDraft, setSearchDraft] = useState(search);
  const loadSeq = useRef(0);
  const loadAbort = useRef<AbortController | null>(null);

  const load = useCallback(async () => {
    loadAbort.current?.abort();
    const controller = new AbortController();
    loadAbort.current = controller;
    const seq = ++loadSeq.current;
    setLoading(true);
    setError(null);
    try {
      const response = await api.getFlowCockpit(
        {
          stale_age: staleAge,
          search: search || undefined,
          customer: customer || undefined,
          assembly_part_id: assembly ? Number(assembly) : undefined,
          skip,
          limit: pageSize,
        },
        controller.signal
      );
      if (seq !== loadSeq.current || controller.signal.aborted) return;
      setData(response);
      setSelected(current => current.filter(id => response.stale_drafts.some(row => row.id === id)));
    } catch (err: unknown) {
      if (controller.signal.aborted || seq !== loadSeq.current) return;
      const detail = (err as { response?: { data?: { detail?: unknown } } })?.response?.data?.detail;
      setError(typeof detail === 'string' ? detail : 'Could not load Flow Cockpit');
    } finally {
      if (seq === loadSeq.current) setLoading(false);
    }
  }, [staleAge, search, customer, assembly, skip]);

  useEffect(() => {
    void load();
    return () => {
      loadAbort.current?.abort();
    };
  }, [load]);

  useEffect(() => {
    setSearchDraft(search);
  }, [search]);

  const updateParams = (changes: Record<string, string | null>) => {
    setSearchParams(
      previous => {
        const next = new URLSearchParams(previous);
        Object.entries(changes).forEach(([key, value]) => {
          if (value === null || value === '') next.delete(key);
          else next.set(key, value);
        });
        if (!('skip' in changes)) next.delete('skip');
        return next;
      },
      { replace: true }
    );
  };

  const numbers = useMemo(() => {
    const map = new Map<number, string>();
    data?.stale_drafts.forEach(row => map.set(row.id, row.work_order_number));
    return map;
  }, [data]);

  const toggle = (id: number) => {
    setSelected(current => (current.includes(id) ? current.filter(item => item !== id) : [...current, id]));
  };

  const allSelected =
    !!data && data.stale_drafts.length > 0 && data.stale_drafts.every(row => selected.includes(row.id));

  const runBulk = async () => {
    if (!dialog) return;
    setPending(true);
    try {
      if (dialog.kind === 'release') {
        const response: WorkOrderBulkReleaseResponse = await api.bulkReleaseWorkOrders(dialog.ids);
        const failures = failureLines(response.results, numbers);
        if (response.error_count === 0) showToast('success', `Released ${response.released_count} work order(s)`);
        else if (response.released_count > 0)
          showToast(
            'warning',
            `Released ${response.released_count}; ${response.error_count} not released:\n${failures.join('\n')}`
          );
        else showToast('error', `No work orders released:\n${failures.join('\n')}`);
      } else if (dialog.kind === 'cancel') {
        const response: WorkOrderBulkTriageResponse = await api.bulkCancelWorkOrders(dialog.ids);
        const failures = failureLines(response.results, numbers);
        if (response.error_count === 0) showToast('success', `Cancelled ${response.succeeded_count} work order(s)`);
        else if (response.succeeded_count > 0)
          showToast(
            'warning',
            `Cancelled ${response.succeeded_count}; ${response.error_count} not cancelled:\n${failures.join('\n')}`
          );
        else showToast('error', `No work orders cancelled:\n${failures.join('\n')}`);
      } else {
        const response: WorkOrderBulkTriageResponse = await api.bulkArchiveWorkOrders(dialog.ids);
        const failures = failureLines(response.results, numbers);
        if (response.error_count === 0) showToast('success', `Archived ${response.succeeded_count} work order(s)`);
        else if (response.succeeded_count > 0)
          showToast(
            'warning',
            `Archived ${response.succeeded_count}; ${response.error_count} not archived:\n${failures.join('\n')}`
          );
        else showToast('error', `No work orders archived:\n${failures.join('\n')}`);
      }
      setDialog(null);
      setSelected([]);
      await load();
    } catch (err: unknown) {
      const detail = (err as { response?: { data?: { detail?: unknown } } })?.response?.data?.detail;
      showToast('error', typeof detail === 'string' ? detail : 'The bulk action failed');
      setDialog(null);
    } finally {
      setPending(false);
    }
  };

  const runSingle = async (row: FlowCockpitDraftRow, kind: 'release' | 'cancel' | 'archive') => {
    if (kind !== 'release') {
      setDialog({ kind, ids: [row.id] });
      return;
    }
    setPending(true);
    try {
      await api.releaseWorkOrder(row.id);
      showToast('success', `Released ${row.work_order_number}`);
      await load();
    } catch (err: unknown) {
      const detail = (err as { response?: { data?: { detail?: unknown } } })?.response?.data?.detail;
      showToast('error', typeof detail === 'string' ? detail : `Could not release ${row.work_order_number}`);
    } finally {
      setPending(false);
    }
  };

  const dialogCopy = (() => {
    if (!dialog) return { title: '', message: '', confirm: 'Confirm' };
    const count = dialog.ids.length;
    const noun = count === 1 ? 'work order' : 'work orders';
    if (dialog.kind === 'release') {
      return {
        title: `Release ${count} ${noun}?`,
        message: 'Each draft is released with the same checks as a single release. Failures are listed per work order.',
        confirm: 'Release',
      };
    }
    if (dialog.kind === 'cancel') {
      return {
        title: `Cancel ${count} ${noun}?`,
        message: 'Cancelled drafts stay on record as cancelled. This cannot be undone from this screen.',
        confirm: 'Cancel work orders',
      };
    }
    return {
      title: `Archive ${count} ${noun}?`,
      message:
        'Archive soft-deletes the draft. The row, foreign keys, and audit log stay intact and can be restored from Deleted work orders.',
      confirm: 'Archive',
    };
  })();

  return (
    <div className="space-y-4">
      <PageHeader
        title="Flow Cockpit"
        description="Triage stale drafts and watch late, at-risk, and blocked work orders."
      />

      {loading && !data ? (
        <Skeleton className="h-24" />
      ) : error ? (
        <ErrorState message={error} onRetry={() => void load()} />
      ) : data ? (
        <>
          <MiniStatStrip className="grid grid-cols-2 lg:grid-cols-4 gap-2">
            <MiniStat
              icon={ClockIcon}
              iconBg="bg-amber-500/15"
              iconColor="text-amber-400"
              label="Stale drafts"
              value={data.kpis.stale_drafts}
              subtitle="Older than 14 days"
            />
            <MiniStat
              icon={ExclamationTriangleIcon}
              iconBg="bg-red-500/15"
              iconColor="text-red-400"
              label="Overdue"
              value={data.kpis.overdue}
              subtitle="Past promise date"
            />
            <MiniStat
              icon={ClockIcon}
              iconBg="bg-orange-500/15"
              iconColor="text-orange-400"
              label="At risk"
              value={data.kpis.at_risk}
              subtitle="Due within 72 hours"
            />
            <MiniStat
              icon={PauseCircleIcon}
              iconBg="bg-violet-500/15"
              iconColor="text-violet-400"
              label="Blocked"
              value={data.kpis.blocked}
              subtitle="On hold or blocked"
            />
          </MiniStatStrip>

          <div className="space-y-4">
            <section className="card card-compact space-y-3">
              <div>
                <h2 className="card-title">Stale Draft Triage</h2>
                <p className="card-subtitle">
                  {data.stale_drafts_total} draft{data.stale_drafts_total === 1 ? '' : 's'}
                </p>
              </div>
              <div className="flex flex-wrap gap-2">
                <label className="sr-only" htmlFor="flow-age">
                  Draft age
                </label>
                <select
                  id="flow-age"
                  className="input"
                  value={staleAge}
                  onChange={event => updateParams({ age: event.target.value === '14' ? null : event.target.value })}
                >
                  {AGE_OPTIONS.map(option => (
                    <option key={option.value} value={option.value}>
                      {option.label}
                    </option>
                  ))}
                </select>
                <label className="sr-only" htmlFor="flow-search">
                  Search drafts
                </label>
                <input
                  id="flow-search"
                  className="input min-w-[12rem] flex-1"
                  placeholder="Search WO, part, or customer"
                  value={searchDraft}
                  onChange={event => setSearchDraft(event.target.value)}
                  onBlur={() => updateParams({ search: searchDraft.trim() || null })}
                  onKeyDown={event => {
                    if (event.key === 'Enter') updateParams({ search: searchDraft.trim() || null });
                  }}
                />
                <label className="sr-only" htmlFor="flow-customer">
                  Customer
                </label>
                <select
                  id="flow-customer"
                  className="input"
                  value={customer}
                  onChange={event => updateParams({ customer: event.target.value || null })}
                >
                  <option value="">All customers</option>
                  {data.customers.map(name => (
                    <option key={name} value={name}>
                      {name}
                    </option>
                  ))}
                </select>
                <label className="sr-only" htmlFor="flow-assembly">
                  Assembly
                </label>
                <select
                  id="flow-assembly"
                  className="input"
                  value={assembly}
                  onChange={event => updateParams({ assembly: event.target.value || null })}
                >
                  <option value="">All assemblies</option>
                  {data.assemblies.map(item => (
                    <option key={item.id} value={String(item.id)}>
                      {item.part_number} — {item.name}
                    </option>
                  ))}
                </select>
              </div>

              {(canRelease || canCancel || canArchive) && selected.length > 0 && (
                <div className="flex flex-wrap gap-2" data-testid="flow-bulk-bar">
                  <span className="text-sm text-fd-mute self-center">{selected.length} selected</span>
                  {canRelease && (
                    <Button type="button" onClick={() => setDialog({ kind: 'release', ids: selected })}>
                      Release {selected.length}
                    </Button>
                  )}
                  {canCancel && (
                    <Button
                      type="button"
                      variant="secondary"
                      onClick={() => setDialog({ kind: 'cancel', ids: selected })}
                    >
                      Cancel {selected.length}
                    </Button>
                  )}
                  {canArchive && (
                    <Button
                      type="button"
                      variant="danger"
                      onClick={() => setDialog({ kind: 'archive', ids: selected })}
                    >
                      Archive {selected.length}
                    </Button>
                  )}
                </div>
              )}

              {data.stale_drafts.length === 0 ? (
                <EmptyState title="No stale drafts" description="No draft work orders match these filters." />
              ) : (
                <div className="overflow-x-auto">
                  <table className="min-w-full text-sm">
                    <thead>
                      <tr className="text-left text-fd-mute">
                        {(canRelease || canCancel || canArchive) && (
                          <th className="py-2 pr-2">
                            <input
                              type="checkbox"
                              aria-label="Select all drafts on this page"
                              checked={allSelected}
                              onChange={() => setSelected(allSelected ? [] : data.stale_drafts.map(row => row.id))}
                            />
                          </th>
                        )}
                        <th className="py-2 pr-2">Work order</th>
                        <th className="py-2 pr-2">Customer</th>
                        <th className="py-2 pr-2">Age</th>
                        <th className="py-2 pr-2">Due</th>
                        <th className="py-2">Actions</th>
                      </tr>
                    </thead>
                    <tbody>
                      {data.stale_drafts.map(row => (
                        <tr key={row.id} className="border-t border-fd-line">
                          {(canRelease || canCancel || canArchive) && (
                            <td className="py-2 pr-2">
                              <input
                                type="checkbox"
                                aria-label={`Select ${row.work_order_number}`}
                                checked={selected.includes(row.id)}
                                onChange={() => toggle(row.id)}
                              />
                            </td>
                          )}
                          <td className="py-2 pr-2 whitespace-nowrap">
                            <Link className="text-fd-accent hover:underline" to={`/work-orders/${row.id}`}>
                              {row.work_order_number}
                            </Link>
                            <div className="text-xs text-fd-mute">
                              {row.part_number || 'No part'} {row.part_name ? `· ${row.part_name}` : ''}
                            </div>
                          </td>
                          <td className="py-2 pr-2 whitespace-nowrap">{row.customer_name || '—'}</td>
                          <td className="py-2 pr-2 whitespace-nowrap">{row.age_days}d</td>
                          <td className="py-2 pr-2 whitespace-nowrap">{row.due_date || '—'}</td>
                          <td className="py-2">
                            <div className="flex flex-wrap gap-1">
                              {canRelease && (
                                <Button
                                  type="button"
                                  size="sm"
                                  disabled={pending}
                                  onClick={() => void runSingle(row, 'release')}
                                >
                                  Release
                                </Button>
                              )}
                              {canCancel && (
                                <Button
                                  type="button"
                                  size="sm"
                                  variant="secondary"
                                  disabled={pending}
                                  onClick={() => void runSingle(row, 'cancel')}
                                >
                                  Cancel
                                </Button>
                              )}
                              {canArchive && (
                                <Button
                                  type="button"
                                  size="sm"
                                  variant="danger"
                                  disabled={pending}
                                  onClick={() => void runSingle(row, 'archive')}
                                >
                                  Archive
                                </Button>
                              )}
                            </div>
                          </td>
                        </tr>
                      ))}
                    </tbody>
                  </table>
                </div>
              )}
              {data.stale_drafts_total > data.stale_drafts_limit && (
                <div className="flex items-center justify-between gap-2 text-sm">
                  <Button
                    type="button"
                    variant="secondary"
                    size="sm"
                    disabled={data.stale_drafts_skip <= 0}
                    onClick={() =>
                      updateParams({
                        skip: String(Math.max(0, data.stale_drafts_skip - data.stale_drafts_limit)),
                      })
                    }
                  >
                    Previous
                  </Button>
                  <span className="text-fd-mute">
                    {data.stale_drafts_skip + 1}–
                    {Math.min(data.stale_drafts_skip + data.stale_drafts.length, data.stale_drafts_total)} of{' '}
                    {data.stale_drafts_total}
                  </span>
                  <Button
                    type="button"
                    variant="secondary"
                    size="sm"
                    disabled={data.stale_drafts_skip + data.stale_drafts.length >= data.stale_drafts_total}
                    onClick={() => updateParams({ skip: String(data.stale_drafts_skip + data.stale_drafts_limit) })}
                  >
                    Next
                  </Button>
                </div>
              )}
            </section>

            <section className="card card-compact space-y-3">
              <div>
                <h2 className="card-title">Late-Risk</h2>
                <p className="card-subtitle">Overdue, due within 72 hours, or blocked</p>
              </div>
              {data.late_risk.length === 0 ? (
                <EmptyState title="No late-risk jobs" description="No overdue, at-risk, or blocked work orders." />
              ) : (
                <div className="overflow-x-auto">
                  <table className="min-w-full text-sm">
                    <thead>
                      <tr className="text-left text-fd-mute">
                        <th className="py-2 pr-2">Work order</th>
                        <th className="py-2 pr-2">Urgency</th>
                        <th className="py-2 pr-2">Current operation</th>
                        <th className="py-2 pr-2">Work center</th>
                        <th className="py-2">Blocker</th>
                      </tr>
                    </thead>
                    <tbody>
                      {data.late_risk.map(row => (
                        <tr key={row.id} className="border-t border-fd-line">
                          <td className="py-2 pr-2 whitespace-nowrap">
                            <Link className="text-fd-accent hover:underline" to={`/work-orders/${row.id}`}>
                              {row.work_order_number}
                            </Link>
                            <div className="text-xs text-fd-mute">{row.customer_name || '—'}</div>
                          </td>
                          <td className="py-2 pr-2 whitespace-nowrap">
                            {row.risk === 'overdue'
                              ? `${row.days_late}d late`
                              : row.risk === 'blocked'
                                ? 'Blocked'
                                : row.days_until_due === 0
                                  ? 'Due today'
                                  : `Due in ${row.days_until_due}d`}
                          </td>
                          <td className="py-2 pr-2">
                            {row.current_operation || '—'}
                            {row.current_operation_status ? (
                              <div className="text-xs text-fd-mute">{row.current_operation_status}</div>
                            ) : null}
                          </td>
                          <td className="py-2 pr-2">{row.work_center_code || '—'}</td>
                          <td className="py-2">
                            {row.on_hold || row.blocker_title
                              ? [row.on_hold ? 'On hold' : null, row.blocker_title].filter(Boolean).join(' · ')
                              : '—'}
                            {row.blocker_status ? (
                              <div className="text-xs text-fd-mute">{row.blocker_status}</div>
                            ) : null}
                          </td>
                        </tr>
                      ))}
                    </tbody>
                  </table>
                </div>
              )}
            </section>
          </div>
        </>
      ) : null}

      <ConfirmDialog
        open={!!dialog}
        title={dialogCopy.title}
        message={dialogCopy.message}
        confirmLabel={dialogCopy.confirm}
        variant={dialog?.kind === 'release' ? 'warning' : 'danger'}
        pending={pending}
        onConfirm={() => void runBulk()}
        onCancel={() => {
          if (!pending) setDialog(null);
        }}
      />
    </div>
  );
}
