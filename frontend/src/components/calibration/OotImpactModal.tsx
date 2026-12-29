import React, { useCallback, useEffect, useState } from 'react';
import { ExclamationTriangleIcon, ShieldCheckIcon, ArrowPathIcon } from '@heroicons/react/24/outline';
import api from '../../services/api';
import { Modal } from '../ui/Modal';
import { Button } from '../ui';
import type { OotImpactReport } from '../../types/shopFloorInterlocks';

interface EquipmentRef {
  id: number;
  equipment_id: string;
  name: string;
}

interface OotImpactModalProps {
  equipment: EquipmentRef | null;
  onClose: () => void;
}

export default function OotImpactModal({ equipment, onClose }: OotImpactModalProps) {
  const [report, setReport] = useState<OotImpactReport | null>(null);
  const [loading, setLoading] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [windowStart, setWindowStart] = useState('');
  const [windowEnd, setWindowEnd] = useState('');

  const loadReport = useCallback(
    async (eqId: number, start?: string, end?: string) => {
      setLoading(true);
      setError(null);
      try {
        const params: { window_start?: string; window_end?: string } = {};
        if (start) params.window_start = start;
        if (end) params.window_end = end;
        const data = await api.getEquipmentOotImpact(eqId, params);
        setReport(data);
        if (!start) setWindowStart(data.exposure_window.start_date);
        if (!end) setWindowEnd(data.exposure_window.end_date);
      } catch (err: any) {
        const detail = err?.response?.data?.detail;
        setError(typeof detail === 'string' ? detail : 'Failed to load Out-of-Tolerance impact analysis.');
      } finally {
        setLoading(false);
      }
    },
    []
  );

  useEffect(() => {
    if (!equipment) {
      setReport(null);
      setError(null);
      setWindowStart('');
      setWindowEnd('');
      return;
    }
    void loadReport(equipment.id);
  }, [equipment, loadReport]);

  if (!equipment) return null;

  return (
    <Modal open={Boolean(equipment)} onClose={onClose} size="4xl">
      <div className="space-y-4">
        <div className="flex items-center justify-between border-b border-fd-line pb-3">
          <h2 className="text-lg font-semibold text-fd-ink">
            AS9100D OOT Impact — {equipment.equipment_id} ({equipment.name})
          </h2>
        </div>
        <div className="flex flex-wrap items-end justify-between gap-3 rounded border border-fd-line bg-fd-sunken p-3">
          <div className="flex flex-wrap items-end gap-3">
            <label className="flex flex-col text-xs text-fd-mute">
              <span className="mb-1 uppercase tracking-wider">Window Start</span>
              <input
                type="date"
                aria-label="Exposure window start"
                value={windowStart}
                onChange={e => setWindowStart(e.target.value)}
                className="input py-1 text-sm"
              />
            </label>
            <label className="flex flex-col text-xs text-fd-mute">
              <span className="mb-1 uppercase tracking-wider">Window End</span>
              <input
                type="date"
                aria-label="Exposure window end"
                value={windowEnd}
                onChange={e => setWindowEnd(e.target.value)}
                className="input py-1 text-sm"
              />
            </label>
            <Button
              type="button"
              variant="secondary"
              disabled={loading}
              onClick={() => void loadReport(equipment.id, windowStart || undefined, windowEnd || undefined)}
            >
              <ArrowPathIcon className="h-4 w-4 mr-1.5 inline" />
              Recompute Window
            </Button>
          </div>
          {report?.exposure_window.latest_as_found && (
            <div className="text-xs text-fd-amber">
              Latest As-Found: <span className="font-mono font-semibold">{report.exposure_window.latest_as_found}</span>
            </div>
          )}
        </div>

        {loading && (
          <div role="status" className="py-8 text-center text-sm text-fd-mute">
            Tracing work orders, lots, serials, and NCR coverage…
          </div>
        )}

        {error && !loading && (
          <div role="alert" className="rounded border border-fd-red/50 bg-fd-red/10 p-3 text-sm text-fd-red">
            {error}
          </div>
        )}

        {report && !loading && (
          <>
            <div className="grid grid-cols-2 gap-2 sm:grid-cols-5">
              <div className="rounded border border-fd-line bg-fd-panel p-2.5">
                <div className="text-[11px] uppercase tracking-wider text-fd-mute">Exposed WOs</div>
                <div className="mt-1 font-mono text-xl font-bold text-fd-ink">
                  {report.summary.total_exposed_work_order_count}
                </div>
                <div className="text-[11px] text-fd-mute">
                  {report.summary.direct_affected_work_order_count} direct ·{' '}
                  {report.summary.station_exposed_work_order_count} station
                </div>
              </div>
              <div className="rounded border border-fd-line bg-fd-panel p-2.5">
                <div className="text-[11px] uppercase tracking-wider text-fd-mute">Direct Readings</div>
                <div className="mt-1 font-mono text-xl font-bold text-fd-ink">
                  {report.summary.direct_measurement_count}
                </div>
              </div>
              <div className="rounded border border-fd-line bg-fd-panel p-2.5">
                <div className="text-[11px] uppercase tracking-wider text-fd-mute">Customers</div>
                <div className="mt-1 font-mono text-xl font-bold text-fd-ink">
                  {report.summary.affected_customer_count}
                </div>
              </div>
              <div className="rounded border border-fd-line bg-fd-panel p-2.5">
                <div className="text-[11px] uppercase tracking-wider text-fd-mute">Lots / Serials</div>
                <div className="mt-1 font-mono text-xl font-bold text-fd-ink">
                  {report.summary.affected_lot_count} / {report.summary.affected_serial_count}
                </div>
              </div>
              <div className="rounded border border-fd-line bg-fd-panel p-2.5">
                <div className="text-[11px] uppercase tracking-wider text-fd-mute">NCR Coverage</div>
                <div
                  className={`mt-1 font-mono text-xl font-bold ${
                    report.summary.ncr_coverage_pct >= 100 ? 'text-fd-green' : 'text-fd-amber'
                  }`}
                >
                  {report.summary.ncr_coverage_pct.toFixed(1)}%
                </div>
                <div className="text-[11px] text-fd-mute">
                  {report.summary.work_orders_with_ncr} / {report.summary.total_exposed_work_order_count} WOs
                </div>
              </div>
            </div>

            {(report.affected_customers.length > 0 ||
              report.affected_lots.length > 0 ||
              report.affected_serials.length > 0) && (
              <div className="rounded border border-fd-line bg-fd-sunken p-3 text-xs space-y-1.5">
                {report.affected_customers.length > 0 && (
                  <div>
                    <span className="font-semibold text-fd-mute uppercase tracking-wider mr-2">Customers:</span>
                    <span className="text-fd-ink">{report.affected_customers.join(', ')}</span>
                  </div>
                )}
                {report.affected_lots.length > 0 && (
                  <div>
                    <span className="font-semibold text-fd-mute uppercase tracking-wider mr-2">Lots:</span>
                    <span className="font-mono text-fd-ink">{report.affected_lots.join(', ')}</span>
                  </div>
                )}
                {report.affected_serials.length > 0 && (
                  <div>
                    <span className="font-semibold text-fd-mute uppercase tracking-wider mr-2">Serials:</span>
                    <span className="font-mono text-fd-ink">{report.affected_serials.join(', ')}</span>
                  </div>
                )}
              </div>
            )}

            {report.summary.total_exposed_work_order_count === 0 ? (
              <div className="flex items-center gap-2 rounded border border-fd-green/40 bg-fd-green/10 p-4 text-sm text-fd-green">
                <ShieldCheckIcon className="h-5 w-5 shrink-0" />
                No work orders recorded direct measurements or station exposure for this gauge in the selected window.
              </div>
            ) : (
              <div className="space-y-4">
                {report.direct_affected_work_orders.length > 0 && (
                  <div>
                    <h4 className="mb-2 flex items-center gap-1.5 text-xs font-semibold uppercase tracking-wider text-fd-ink">
                      <ExclamationTriangleIcon className="h-4 w-4 text-fd-amber" />
                      Direct Gauge Measurements ({report.direct_affected_work_orders.length})
                    </h4>
                    <div className="overflow-x-auto rounded border border-fd-line">
                      <table className="min-w-full divide-y divide-fd-line text-xs">
                        <thead className="bg-fd-sunken text-fd-mute">
                          <tr>
                            <th className="px-3 py-2 text-left">Work Order</th>
                            <th className="px-3 py-2 text-left">Part</th>
                            <th className="px-3 py-2 text-left">Customer</th>
                            <th className="px-3 py-2 text-left">Lot / Serials</th>
                            <th className="px-3 py-2 text-right">Readings</th>
                            <th className="px-3 py-2 text-center">NCR</th>
                          </tr>
                        </thead>
                        <tbody className="divide-y divide-fd-line bg-fd-panel">
                          {report.direct_affected_work_orders.map(wo => (
                            <tr key={wo.work_order_id}>
                              <td className="px-3 py-2 font-mono font-semibold text-fd-ink">
                                {wo.work_order_number}
                              </td>
                              <td className="px-3 py-2 font-mono text-fd-body">{wo.part_number || '—'}</td>
                              <td className="px-3 py-2 text-fd-body">{wo.customer_name || '—'}</td>
                              <td className="px-3 py-2 font-mono text-fd-body">
                                {[wo.lot_number, ...wo.serial_numbers].filter(Boolean).join(', ') || '—'}
                              </td>
                              <td className="px-3 py-2 text-right font-mono text-fd-ink">{wo.measurement_count}</td>
                              <td className="px-3 py-2 text-center">
                                {wo.has_ncr ? (
                                  <span className="rounded bg-fd-green/15 px-2 py-0.5 font-mono text-[11px] font-semibold text-fd-green">
                                    NCR Open
                                  </span>
                                ) : (
                                  <span className="rounded bg-fd-amber/15 px-2 py-0.5 font-mono text-[11px] font-semibold text-fd-amber">
                                    Needs Review
                                  </span>
                                )}
                              </td>
                            </tr>
                          ))}
                        </tbody>
                      </table>
                    </div>
                  </div>
                )}

                {report.station_exposed_work_orders.length > 0 && (
                  <div>
                    <h4 className="mb-2 text-xs font-semibold uppercase tracking-wider text-fd-ink">
                      Station Location Exposure ({report.station_exposed_work_orders.length})
                    </h4>
                    <div className="overflow-x-auto rounded border border-fd-line">
                      <table className="min-w-full divide-y divide-fd-line text-xs">
                        <thead className="bg-fd-sunken text-fd-mute">
                          <tr>
                            <th className="px-3 py-2 text-left">Work Order</th>
                            <th className="px-3 py-2 text-left">Part</th>
                            <th className="px-3 py-2 text-left">Customer</th>
                            <th className="px-3 py-2 text-left">Work Center</th>
                            <th className="px-3 py-2 text-right">Punches</th>
                            <th className="px-3 py-2 text-center">NCR</th>
                          </tr>
                        </thead>
                        <tbody className="divide-y divide-fd-line bg-fd-panel">
                          {report.station_exposed_work_orders.map(wo => (
                            <tr key={wo.work_order_id}>
                              <td className="px-3 py-2 font-mono font-semibold text-fd-ink">
                                {wo.work_order_number}
                              </td>
                              <td className="px-3 py-2 font-mono text-fd-body">{wo.part_number || '—'}</td>
                              <td className="px-3 py-2 text-fd-body">{wo.customer_name || '—'}</td>
                              <td className="px-3 py-2 font-mono text-fd-body">{wo.work_center_code || '—'}</td>
                              <td className="px-3 py-2 text-right font-mono text-fd-ink">{wo.time_entry_count}</td>
                              <td className="px-3 py-2 text-center">
                                {wo.has_ncr ? (
                                  <span className="rounded bg-fd-green/15 px-2 py-0.5 font-mono text-[11px] font-semibold text-fd-green">
                                    NCR Open
                                  </span>
                                ) : (
                                  <span className="rounded bg-fd-amber/15 px-2 py-0.5 font-mono text-[11px] font-semibold text-fd-amber">
                                    Needs Review
                                  </span>
                                )}
                              </td>
                            </tr>
                          ))}
                        </tbody>
                      </table>
                    </div>
                  </div>
                )}
              </div>
            )}
          </>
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
