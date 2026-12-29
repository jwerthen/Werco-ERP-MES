import React, { useCallback, useEffect, useState } from 'react';
import api from '../../services/api';
import { Button } from '../ui';

interface WlcWorkCenter {
  work_center_id: number;
  code: string;
  name: string;
  capacity_hours_per_day: number;
  direct_load_hours: number;
  corrected_aggregate_load_hours: number;
  projected_corrected_load_hours: number;
  workload_norm_hours: number;
  starvation_threshold_hours: number;
  norm_utilization_pct: number;
  projected_norm_utilization_pct: number;
  queued_op_count: number;
  upstream_pending_op_count: number;
  status: 'starving' | 'balanced' | 'congested';
}

interface PreShopJob {
  work_order_id: number;
  work_order_number: string;
  part_number: string | null;
  customer_name: string | null;
  priority: number;
  due_date: string | null;
  slack_hours: number | null;
  quantity_ordered: number;
  total_routing_hours: number;
  step_count: number;
  first_work_center_code: string | null;
  action: 'release' | 'hold_in_pool';
  release_reason: string;
  reason_detail: string;
  blocking_work_center_code: string | null;
  projected_bottleneck_pct: number | null;
}

interface WlcReport {
  as_of: string;
  parameters: { norm_days: number; starvation_days: number };
  summary: {
    active_work_centers: number;
    starving_work_centers: number;
    congested_work_centers: number;
    draft_pool_count: number;
    recommended_release_count: number;
    starvation_trigger_count: number;
    held_in_pool_count: number;
  };
  recommended_release_ids: number[];
  work_centers: WlcWorkCenter[];
  pre_shop_pool: PreShopJob[];
}

interface QueueKpi {
  job_count: number;
  late_job_count: number;
  total_tardiness_hours: number;
  weighted_tardiness_hours: number;
  mean_flow_time_hours: number;
}

interface DispatchRankedItem {
  recommended_rank: number;
  current_position: number;
  position_delta: number;
  operation_id: number;
  work_order_id: number;
  work_order_number: string;
  operation_name: string;
  part_number: string | null;
  priority: number;
  due_date: string | null;
  processing_hours: number;
  slack_hours: number | null;
  is_late_risk: boolean;
  atc_score: number;
  covert_score: number;
}

interface DispatchWcReport {
  work_center_id: number;
  code: string;
  name: string;
  rule: 'atc' | 'covert' | 'edd';
  lookahead_k: number;
  recommended_operation_ids: number[];
  items: DispatchRankedItem[];
  kpi_comparison: {
    current: QueueKpi;
    edd: QueueKpi;
    atc: QueueKpi;
    covert: QueueKpi;
    selected_rule: QueueKpi;
    weighted_tardiness_reduction_pct: number;
  };
}

interface Props {
  onClose: () => void;
  onChanged: () => void;
}

export default function WorkloadDispatchPanel({ onClose, onChanged }: Props) {
  const [subTab, setSubTab] = useState<'wlc' | 'dispatch'>('wlc');
  const [normDays, setNormDays] = useState('3');
  const [starvationDays, setStarvationDays] = useState('0.5');
  const [wlc, setWlc] = useState<WlcReport | null>(null);
  const [selectedWoIds, setSelectedWoIds] = useState<number[]>([]);

  const [rule, setRule] = useState<'atc' | 'covert' | 'edd'>('atc');
  const [lookaheadK, setLookaheadK] = useState('2.0');
  const [dispatchWcs, setDispatchWcs] = useState<DispatchWcReport[]>([]);
  const [selectedWcId, setSelectedWcId] = useState<number | null>(null);

  const [loading, setLoading] = useState(true);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState('');
  const [notice, setNotice] = useState('');

  const loadWlc = useCallback(async () => {
    setLoading(true);
    setError('');
    try {
      const data = await api.request<WlcReport>({
        method: 'GET',
        url: '/scheduling/workload-control',
        params: { norm_days: Number(normDays) || 3, starvation_days: Number(starvationDays) || 0.5 },
      });
      setWlc(data);
      setSelectedWoIds(data.recommended_release_ids);
    } catch {
      setError('Could not load LUMS COR workload control data.');
    } finally {
      setLoading(false);
    }
  }, [normDays, starvationDays]);

  const loadDispatch = useCallback(async () => {
    setLoading(true);
    setError('');
    try {
      const data = await api.request<{ work_centers: DispatchWcReport[] }>({
        method: 'GET',
        url: '/scheduling/dispatch-ranking',
        params: { rule, lookahead_k: Number(lookaheadK) || 2.0 },
      });
      setDispatchWcs(data.work_centers);
      setSelectedWcId(prev =>
        prev && data.work_centers.some(w => w.work_center_id === prev)
          ? prev
          : data.work_centers[0]?.work_center_id ?? null
      );
    } catch {
      setError('Could not load ATC/COVERT dispatch ranking.');
    } finally {
      setLoading(false);
    }
  }, [rule, lookaheadK]);

  useEffect(() => {
    if (subTab === 'wlc') void loadWlc();
    else void loadDispatch();
  }, [subTab, loadWlc, loadDispatch]);

  const toggleWo = (woId: number) => {
    setSelectedWoIds(prev => (prev.includes(woId) ? prev.filter(id => id !== woId) : [...prev, woId]));
  };

  const releaseSelected = async () => {
    if (!selectedWoIds.length || busy) return;
    setBusy(true);
    setError('');
    setNotice('');
    try {
      const resp = await api.request<{ released_count: number; failed_count: number }>({
        method: 'POST',
        url: '/scheduling/workload-control/release-recommended',
        data: { work_order_ids: selectedWoIds },
      });
      setNotice(`Released ${resp.released_count} work order(s) from pre-shop pool.`);
      onChanged();
      await loadWlc();
    } catch {
      setError('Could not release selected work orders.');
    } finally {
      setBusy(false);
    }
  };

  const activeWc = dispatchWcs.find(w => w.work_center_id === selectedWcId) ?? dispatchWcs[0] ?? null;

  const applyDispatch = async () => {
    if (!activeWc || !activeWc.recommended_operation_ids.length || busy) return;
    setBusy(true);
    setError('');
    setNotice('');
    try {
      const resp = await api.request<{ work_center_code: string; applied_operation_ids: number[] }>({
        method: 'POST',
        url: '/scheduling/dispatch-ranking/apply',
        data: {
          work_center_id: activeWc.work_center_id,
          rule,
          lookahead_k: Number(lookaheadK) || 2.0,
          respect_work_order_plan: true,
        },
      });
      setNotice(
        `Applied ${rule.toUpperCase()} dispatch order to ${resp.work_center_code} (${resp.applied_operation_ids.length} ops).`
      );
      onChanged();
      await loadDispatch();
    } catch {
      setError('Could not apply dispatch ranking.');
    } finally {
      setBusy(false);
    }
  };

  return (
    <section
      aria-label="Workload Control and Dispatch Panel"
      className="rounded-md border border-fd-line bg-fd-panel p-4 space-y-3"
    >
      <div className="flex flex-wrap items-center justify-between gap-2 border-b border-fd-line pb-2">
        <div>
          <h2 className="text-sm font-semibold text-fd-ink">Active Flow &amp; Dispatch Control</h2>
          <p className="text-xs text-fd-mute">
            LUMS COR corrected-load pre-shop release gate &amp; ATC/COVERT priority dispatch ranking.
          </p>
        </div>
        <div className="flex items-center gap-2">
          <Button size="sm" variant={subTab === 'wlc' ? 'primary' : 'secondary'} onClick={() => setSubTab('wlc')}>
            LUMS COR Workload Control
          </Button>
          <Button
            size="sm"
            variant={subTab === 'dispatch' ? 'primary' : 'secondary'}
            onClick={() => setSubTab('dispatch')}
          >
            ATC / COVERT Dispatch
          </Button>
          <Button size="sm" variant="secondary" onClick={onClose}>
            Close
          </Button>
        </div>
      </div>

      {error && (
        <div role="alert" className="rounded border border-red-500/40 bg-red-500/10 px-3 py-2 text-xs text-red-300">
          {error}
        </div>
      )}
      {notice && (
        <div role="status" className="rounded border border-emerald-500/40 bg-emerald-500/10 px-3 py-2 text-xs text-emerald-300">
          {notice}
        </div>
      )}

      {subTab === 'wlc' && (
        <div className="space-y-3">
          <div className="flex flex-wrap items-end gap-3">
            <label className="text-xs text-fd-mute flex flex-col gap-1">
              Norm cap (days)
              <input
                aria-label="Norm cap days"
                type="number"
                step="0.5"
                min="0.5"
                max="30"
                value={normDays}
                onChange={e => setNormDays(e.target.value)}
                className="w-24 rounded border border-fd-line bg-fd-bg px-2 py-1 text-xs text-fd-ink"
              />
            </label>
            <label className="text-xs text-fd-mute flex flex-col gap-1">
              Starvation floor (days)
              <input
                aria-label="Starvation floor days"
                type="number"
                step="0.1"
                min="0.1"
                max="5"
                value={starvationDays}
                onChange={e => setStarvationDays(e.target.value)}
                className="w-24 rounded border border-fd-line bg-fd-bg px-2 py-1 text-xs text-fd-ink"
              />
            </label>
            <Button size="sm" variant="secondary" disabled={loading || busy} onClick={() => void loadWlc()}>
              Recalculate
            </Button>
            {wlc && (
              <div className="ml-auto flex gap-3 text-xs text-fd-mute">
                <span>Starving: <strong className="text-amber-300">{wlc.summary.starving_work_centers}</strong></span>
                <span>Congested: <strong className="text-red-300">{wlc.summary.congested_work_centers}</strong></span>
                <span>Release rec: <strong className="text-emerald-300">{wlc.summary.recommended_release_count}</strong></span>
                <span>Hold in pool: <strong>{wlc.summary.held_in_pool_count}</strong></span>
              </div>
            )}
          </div>

          {loading && !wlc ? (
            <p className="text-xs text-fd-mute">Evaluating LUMS COR workload norms…</p>
          ) : (
            wlc && (
              <>
                <div className="grid grid-cols-1 md:grid-cols-3 gap-2">
                  {wlc.work_centers.map(wc => (
                    <div key={wc.work_center_id} className="rounded border border-fd-line bg-fd-bg p-2.5 text-xs">
                      <div className="flex items-center justify-between">
                        <strong className="text-fd-ink">{wc.code} · {wc.name}</strong>
                        <span
                          className={`rounded px-1.5 py-0.5 text-[10px] font-semibold uppercase ${
                            wc.status === 'starving'
                              ? 'bg-amber-500/20 text-amber-300'
                              : wc.status === 'congested'
                              ? 'bg-red-500/20 text-red-300'
                              : 'bg-emerald-500/20 text-emerald-300'
                          }`}
                        >
                          {wc.status}
                        </span>
                      </div>
                      <div className="mt-1 text-fd-mute">
                        Direct: {wc.direct_load_hours}h · Corrected: {wc.corrected_aggregate_load_hours}h / {wc.workload_norm_hours}h ({wc.norm_utilization_pct}%)
                      </div>
                    </div>
                  ))}
                </div>

                <div className="space-y-2">
                  <div className="flex items-center justify-between">
                    <h3 className="text-xs font-semibold uppercase tracking-wide text-fd-mute">
                      Pre-Shop DRAFT Pool ({wlc.pre_shop_pool.length})
                    </h3>
                    <Button
                      size="sm"
                      disabled={busy || !selectedWoIds.length}
                      onClick={() => void releaseSelected()}
                    >
                      {busy ? 'Releasing…' : `Release selected (${selectedWoIds.length})`}
                    </Button>
                  </div>
                  {!wlc.pre_shop_pool.length ? (
                    <p className="text-xs text-fd-mute">No DRAFT work orders waiting in the pre-shop pool.</p>
                  ) : (
                    <div className="overflow-x-auto">
                      <table className="w-full text-left text-xs">
                        <thead className="border-b border-fd-line text-fd-mute">
                          <tr>
                            <th className="py-1.5 pr-2">Sel</th>
                            <th className="py-1.5 pr-2">Work Order</th>
                            <th className="py-1.5 pr-2">Prio</th>
                            <th className="py-1.5 pr-2">1st WC</th>
                            <th className="py-1.5 pr-2">Hours</th>
                            <th className="py-1.5 pr-2">Recommendation</th>
                            <th className="py-1.5">Basis</th>
                          </tr>
                        </thead>
                        <tbody>
                          {wlc.pre_shop_pool.map(job => (
                            <tr key={job.work_order_id} className="border-b border-fd-line/50">
                              <td className="py-1.5 pr-2">
                                <input
                                  type="checkbox"
                                  aria-label={`Select ${job.work_order_number}`}
                                  checked={selectedWoIds.includes(job.work_order_id)}
                                  onChange={() => toggleWo(job.work_order_id)}
                                />
                              </td>
                              <td className="py-1.5 pr-2 font-medium text-fd-ink">{job.work_order_number}</td>
                              <td className="py-1.5 pr-2">P{job.priority}</td>
                              <td className="py-1.5 pr-2">{job.first_work_center_code ?? '—'}</td>
                              <td className="py-1.5 pr-2">{job.total_routing_hours}h</td>
                              <td className="py-1.5 pr-2">
                                <span
                                  className={`rounded px-1.5 py-0.5 text-[10px] font-semibold ${
                                    job.action === 'release'
                                      ? 'bg-emerald-500/20 text-emerald-300'
                                      : 'bg-slate-500/20 text-slate-300'
                                  }`}
                                >
                                  {job.action === 'release'
                                    ? job.release_reason === 'starvation_trigger'
                                      ? 'RELEASE · STARVATION'
                                      : 'RELEASE · NORM OK'
                                    : 'HOLD IN POOL'}
                                </span>
                              </td>
                              <td className="py-1.5 text-fd-mute">{job.reason_detail}</td>
                            </tr>
                          ))}
                        </tbody>
                      </table>
                    </div>
                  )}
                </div>
              </>
            )
          )}
        </div>
      )}

      {subTab === 'dispatch' && (
        <div className="space-y-3">
          <div className="flex flex-wrap items-end gap-3">
            <label className="text-xs text-fd-mute flex flex-col gap-1">
              Work center
              <select
                aria-label="Dispatch work center"
                value={selectedWcId ?? ''}
                onChange={e => setSelectedWcId(Number(e.target.value) || null)}
                className="rounded border border-fd-line bg-fd-bg px-2 py-1 text-xs text-fd-ink"
              >
                {dispatchWcs.map(wc => (
                  <option key={wc.work_center_id} value={wc.work_center_id}>
                    {wc.code} · {wc.name} ({wc.items.length})
                  </option>
                ))}
              </select>
            </label>
            <label className="text-xs text-fd-mute flex flex-col gap-1">
              Dispatch rule
              <select
                aria-label="Dispatch rule"
                value={rule}
                onChange={e => setRule(e.target.value as 'atc' | 'covert' | 'edd')}
                className="rounded border border-fd-line bg-fd-bg px-2 py-1 text-xs text-fd-ink"
              >
                <option value="atc">ATC (Apparent Tardiness Cost)</option>
                <option value="covert">COVERT (Cost Over Time)</option>
                <option value="edd">EDD (Earliest Due Date)</option>
              </select>
            </label>
            <label className="text-xs text-fd-mute flex flex-col gap-1">
              Lookahead K
              <input
                aria-label="ATC lookahead K"
                type="number"
                step="0.5"
                min="0.5"
                max="10"
                value={lookaheadK}
                onChange={e => setLookaheadK(e.target.value)}
                className="w-20 rounded border border-fd-line bg-fd-bg px-2 py-1 text-xs text-fd-ink"
              />
            </label>
            <Button
              size="sm"
              disabled={busy || !activeWc || !activeWc.recommended_operation_ids.length}
              onClick={() => void applyDispatch()}
            >
              {busy ? 'Applying…' : `Apply ${rule.toUpperCase()} run order`}
            </Button>
          </div>

          {activeWc && (
            <>
              <div className="grid grid-cols-2 md:grid-cols-4 gap-2 text-xs">
                <div className="rounded border border-fd-line bg-fd-bg p-2">
                  <div className="text-fd-mute">Current weighted tardiness</div>
                  <strong className="text-fd-ink">{activeWc.kpi_comparison.current.weighted_tardiness_hours}h</strong>
                </div>
                <div className="rounded border border-fd-line bg-fd-bg p-2">
                  <div className="text-fd-mute">{rule.toUpperCase()} weighted tardiness</div>
                  <strong className="text-emerald-300">
                    {activeWc.kpi_comparison.selected_rule.weighted_tardiness_hours}h
                  </strong>
                </div>
                <div className="rounded border border-fd-line bg-fd-bg p-2">
                  <div className="text-fd-mute">Weighted tardiness reduction</div>
                  <strong className="text-emerald-300">
                    {activeWc.kpi_comparison.weighted_tardiness_reduction_pct}%
                  </strong>
                </div>
                <div className="rounded border border-fd-line bg-fd-bg p-2">
                  <div className="text-fd-mute">Late jobs (curr → {rule.toUpperCase()})</div>
                  <strong className="text-fd-ink">
                    {activeWc.kpi_comparison.current.late_job_count} → {activeWc.kpi_comparison.selected_rule.late_job_count}
                  </strong>
                </div>
              </div>

              {!activeWc.items.length ? (
                <p className="text-xs text-fd-mute">No live queued operations at {activeWc.code}.</p>
              ) : (
                <div className="overflow-x-auto">
                  <table className="w-full text-left text-xs">
                    <thead className="border-b border-fd-line text-fd-mute">
                      <tr>
                        <th className="py-1.5 pr-2">Rank</th>
                        <th className="py-1.5 pr-2">Shift</th>
                        <th className="py-1.5 pr-2">Work Order</th>
                        <th className="py-1.5 pr-2">Operation</th>
                        <th className="py-1.5 pr-2">Prio</th>
                        <th className="py-1.5 pr-2">Proc h</th>
                        <th className="py-1.5 pr-2">Slack h</th>
                        <th className="py-1.5">ATC / COVERT</th>
                      </tr>
                    </thead>
                    <tbody>
                      {activeWc.items.map(item => (
                        <tr key={item.operation_id} className="border-b border-fd-line/50">
                          <td className="py-1.5 pr-2 font-semibold text-fd-ink">#{item.recommended_rank}</td>
                          <td className="py-1.5 pr-2 text-fd-mute">
                            {item.position_delta > 0
                              ? `+${item.position_delta}`
                              : item.position_delta < 0
                              ? `${item.position_delta}`
                              : '—'}
                          </td>
                          <td className="py-1.5 pr-2 font-medium text-fd-ink">{item.work_order_number}</td>
                          <td className="py-1.5 pr-2">{item.operation_name}</td>
                          <td className="py-1.5 pr-2">P{item.priority}</td>
                          <td className="py-1.5 pr-2">{item.processing_hours}h</td>
                          <td className={`py-1.5 pr-2 ${item.is_late_risk ? 'text-red-300 font-semibold' : 'text-fd-mute'}`}>
                            {item.slack_hours ?? '—'}
                          </td>
                          <td className="py-1.5 text-fd-mute">
                            {item.atc_score} / {item.covert_score}
                          </td>
                        </tr>
                      ))}
                    </tbody>
                  </table>
                </div>
              )}
            </>
          )}
        </div>
      )}
    </section>
  );
}
