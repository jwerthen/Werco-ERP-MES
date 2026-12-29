import React, { useCallback, useEffect, useState } from 'react';
import { ShieldCheckIcon, ClockIcon } from '@heroicons/react/24/outline';
import api from '../../services/api';
import { Modal } from '../ui/Modal';
import { Button } from '../ui';
import type { LaborIntegrityReport, ShopFloorInterlockPolicy } from '../../types/shopFloorInterlocks';

interface InterlockPolicyModalProps {
  isOpen: boolean;
  onClose: () => void;
}

export default function InterlockPolicyModal({ isOpen, onClose }: InterlockPolicyModalProps) {
  const [policy, setPolicy] = useState<ShopFloorInterlockPolicy | null>(null);
  const [qualEnabled, setQualEnabled] = useState(false);
  const [calEnabled, setCalEnabled] = useState(false);
  const [days, setDays] = useState(30);
  const [integrity, setIntegrity] = useState<LaborIntegrityReport | null>(null);
  const [loading, setLoading] = useState(false);
  const [saving, setSaving] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [statusMessage, setStatusMessage] = useState<string | null>(null);

  const loadData = useCallback(async (lookbackDays: number) => {
    setLoading(true);
    setError(null);
    try {
      const [pol, rep] = await Promise.all([
        api.getShopFloorInterlockPolicy(),
        api.getRawVsAdjustedLaborIntegrity(lookbackDays),
      ]);
      setPolicy(pol);
      setQualEnabled(pol.enforce_qualification_interlock);
      setCalEnabled(pol.enforce_calibration_interlock);
      setIntegrity(rep);
    } catch (err: any) {
      const detail = err?.response?.data?.detail;
      setError(typeof detail === 'string' ? detail : 'Failed to load shop-floor interlock policy.');
    } finally {
      setLoading(false);
    }
  }, []);

  useEffect(() => {
    if (!isOpen) return;
    setStatusMessage(null);
    void loadData(days);
  }, [isOpen, days, loadData]);

  const handleSave = async () => {
    setSaving(true);
    setError(null);
    setStatusMessage(null);
    try {
      const updated = await api.updateShopFloorInterlockPolicy({
        enforce_qualification_interlock: qualEnabled,
        enforce_calibration_interlock: calEnabled,
      });
      setPolicy(updated);
      setQualEnabled(updated.enforce_qualification_interlock);
      setCalEnabled(updated.enforce_calibration_interlock);
      setStatusMessage('Shop-floor interlock policy updated and recorded in the audit log.');
    } catch (err: any) {
      const detail = err?.response?.data?.detail;
      setError(typeof detail === 'string' ? detail : 'Could not update interlock policy (Admin/Manager/Quality required).');
    } finally {
      setSaving(false);
    }
  };

  if (!isOpen) return null;

  const isDirty =
    policy !== null &&
    (qualEnabled !== policy.enforce_qualification_interlock ||
      calEnabled !== policy.enforce_calibration_interlock);

  return (
    <Modal open={isOpen} onClose={onClose} size="4xl">
      <div className="space-y-5">
        <div className="flex items-center justify-between border-b border-fd-line pb-3">
          <h2 className="text-lg font-semibold text-fd-ink">Shop-Floor Interlocks &amp; Labor Integrity</h2>
        </div>
        {loading && (
          <div role="status" className="py-6 text-center text-sm text-fd-mute">
            Loading interlock policy and raw-punch telemetry…
          </div>
        )}

        {error && (
          <div role="alert" className="rounded border border-fd-red/50 bg-fd-red/10 p-3 text-sm text-fd-red">
            {error}
          </div>
        )}

        {statusMessage && (
          <div role="status" className="rounded border border-fd-green/40 bg-fd-green/10 p-3 text-sm text-fd-green">
            {statusMessage}
          </div>
        )}

        {!loading && policy && (
          <section className="rounded border border-fd-line bg-fd-panel p-4 space-y-3">
            <div className="flex items-center justify-between gap-2">
              <div className="flex items-center gap-2">
                <ShieldCheckIcon className="h-5 w-5 text-fd-blue" />
                <h3 className="text-sm font-semibold uppercase tracking-wider text-fd-ink">
                  Server-Side Hard Interlocks (Opt-In)
                </h3>
              </div>
              <Button type="button" disabled={saving || !isDirty} onClick={() => void handleSave()}>
                {saving ? 'Saving…' : 'Save Policy'}
              </Button>
            </div>
            <p className="text-xs text-fd-mute">
              When enabled, floor clock-in and operation start requests fail with HTTP 403 and a tamper-evident audit
              entry if the operator lacks active qualification or a station gauge is overdue/out of service.
            </p>
            <div className="grid gap-3 sm:grid-cols-2">
              <div className="flex items-start gap-3 rounded border border-fd-line bg-fd-sunken p-3">
                <input
                  id="interlock-qualification-toggle"
                  type="checkbox"
                  checked={qualEnabled}
                  onChange={e => setQualEnabled(e.target.checked)}
                  className="mt-1 h-4 w-4 cursor-pointer"
                />
                <div>
                  <label
                    htmlFor="interlock-qualification-toggle"
                    className="block text-sm font-semibold text-fd-ink cursor-pointer"
                  >
                    Enforce Operator Qualification Interlock
                  </label>
                  <p className="text-xs text-fd-mute">
                    Blocks unqualified or expired-certification operators from starting work-center operations.
                  </p>
                </div>
              </div>
              <div className="flex items-start gap-3 rounded border border-fd-line bg-fd-sunken p-3">
                <input
                  id="interlock-calibration-toggle"
                  type="checkbox"
                  checked={calEnabled}
                  onChange={e => setCalEnabled(e.target.checked)}
                  className="mt-1 h-4 w-4 cursor-pointer"
                />
                <div>
                  <label
                    htmlFor="interlock-calibration-toggle"
                    className="block text-sm font-semibold text-fd-ink cursor-pointer"
                  >
                    Enforce Calibration Gauge Interlock
                  </label>
                  <p className="text-xs text-fd-mute">
                    Blocks starting operations at any work center assigned an overdue or out-of-service gauge.
                  </p>
                </div>
              </div>
            </div>
          </section>
        )}

        {!loading && integrity && (
          <section className="rounded border border-fd-line bg-fd-panel p-4 space-y-3">
            <div className="flex flex-wrap items-center justify-between gap-2">
              <div className="flex items-center gap-2">
                <ClockIcon className="h-5 w-5 text-fd-cyan" />
                <h3 className="text-sm font-semibold uppercase tracking-wider text-fd-ink">
                  Raw vs. Adjusted Labor Truth
                </h3>
              </div>
              <label className="flex items-center gap-2 text-xs text-fd-mute">
                <span>Window</span>
                <select
                  aria-label="Labor integrity window"
                  value={days}
                  onChange={e => setDays(Number(e.target.value))}
                  className="input py-1 text-xs"
                >
                  <option value={7}>Last 7 days</option>
                  <option value={30}>Last 30 days</option>
                  <option value={90}>Last 90 days</option>
                </select>
              </label>
            </div>

            <div className="grid grid-cols-2 gap-2 sm:grid-cols-4">
              <div className="rounded border border-fd-line bg-fd-sunken p-2.5">
                <div className="text-[11px] uppercase tracking-wider text-fd-mute">Raw Punches</div>
                <div className="mt-1 font-mono text-lg font-bold text-fd-ink">
                  {integrity.summary.entries_with_raw_punches} / {integrity.summary.total_time_entries}
                </div>
              </div>
              <div className="rounded border border-fd-line bg-fd-sunken p-2.5">
                <div className="text-[11px] uppercase tracking-wider text-fd-mute">Adjusted Rate</div>
                <div className="mt-1 font-mono text-lg font-bold text-fd-ink">
                  {integrity.summary.adjusted_rate_pct.toFixed(1)}%
                </div>
                <div className="text-[11px] text-fd-mute">{integrity.summary.adjusted_entry_count} adjusted</div>
              </div>
              <div className="rounded border border-fd-line bg-fd-sunken p-2.5">
                <div className="text-[11px] uppercase tracking-wider text-fd-mute">Total Drift</div>
                <div className="mt-1 font-mono text-lg font-bold text-fd-ink">
                  {integrity.summary.total_abs_drift_hours.toFixed(2)}h
                </div>
                <div className="text-[11px] text-fd-mute">
                  avg {integrity.summary.mean_drift_minutes_when_adjusted.toFixed(1)} min
                </div>
              </div>
              <div className="rounded border border-fd-line bg-fd-sunken p-2.5">
                <div className="text-[11px] uppercase tracking-wider text-fd-mute">Scrap Coding</div>
                <div className="mt-1 font-mono text-lg font-bold text-fd-green">
                  {integrity.summary.scrap_coding_coverage_pct.toFixed(1)}%
                </div>
                <div className="text-[11px] text-fd-mute">{integrity.summary.scrap_entry_count} scrap entries</div>
              </div>
            </div>

            {integrity.large_drift_entries.length > 0 ? (
              <div className="overflow-x-auto rounded border border-fd-line">
                <table className="min-w-full divide-y divide-fd-line text-xs">
                  <thead className="bg-fd-sunken text-fd-mute">
                    <tr>
                      <th className="px-3 py-2 text-left">Entry</th>
                      <th className="px-3 py-2 text-left">Raw In → Effective In</th>
                      <th className="px-3 py-2 text-left">Raw Out → Effective Out</th>
                      <th className="px-3 py-2 text-right">Drift (min)</th>
                      <th className="px-3 py-2 text-left">Source</th>
                    </tr>
                  </thead>
                  <tbody className="divide-y divide-fd-line bg-fd-panel">
                    {integrity.large_drift_entries.map(row => (
                      <tr key={row.time_entry_id}>
                        <td className="px-3 py-2 font-mono text-fd-ink">#{row.time_entry_id}</td>
                        <td className="px-3 py-2 font-mono text-fd-body">
                          {row.raw_clock_in?.slice(0, 16) || '—'} → {row.effective_clock_in?.slice(0, 16) || '—'}
                        </td>
                        <td className="px-3 py-2 font-mono text-fd-body">
                          {row.raw_clock_out?.slice(0, 16) || '—'} → {row.effective_clock_out?.slice(0, 16) || '—'}
                        </td>
                        <td className="px-3 py-2 text-right font-mono font-semibold text-fd-amber">
                          {row.total_drift_minutes.toFixed(1)}
                        </td>
                        <td className="px-3 py-2 font-mono text-fd-mute">{row.clock_out_source || '—'}</td>
                      </tr>
                    ))}
                  </tbody>
                </table>
              </div>
            ) : (
              <p className="text-xs text-fd-mute">
                No time entries drifted by 15 minutes or more from their raw floor punch in the last {days} days.
              </p>
            )}
          </section>
        )}

        <div className="flex justify-end border-t border-fd-line pt-3">
          <Button type="button" variant="secondary" onClick={onClose}>
            Close
          </Button>
        </div>
      </div>
    </Modal>
  );
}
