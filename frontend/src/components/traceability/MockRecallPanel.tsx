import React, { useCallback, useEffect, useState } from 'react';
import {
  ExclamationTriangleIcon,
  ShieldCheckIcon,
  TruckIcon,
  CubeIcon,
  XMarkIcon,
} from '@heroicons/react/24/outline';
import api from '../../services/api';
import { Button } from '../ui';
import type { MockRecallReport, RecallDirection, RecallQueryType } from '../../types/genealogyRecall';

interface MockRecallPanelProps {
  initialQueryType?: RecallQueryType;
  initialQuery?: string;
  onClose: () => void;
}

export default function MockRecallPanel({
  initialQueryType = 'heat',
  initialQuery = '',
  onClose,
}: MockRecallPanelProps) {
  const [queryType, setQueryType] = useState<RecallQueryType>(initialQueryType);
  const [queryValue, setQueryValue] = useState(initialQuery);
  const [direction, setDirection] = useState<RecallDirection>('both');
  const [maxDepth, setMaxDepth] = useState(6);
  const [report, setReport] = useState<MockRecallReport | null>(null);
  const [loading, setLoading] = useState(false);
  const [error, setError] = useState<string | null>(null);

  const executeRecall = useCallback(
    async (type: RecallQueryType, value: string, dir: RecallDirection, depth: number) => {
      const trimmed = value.trim();
      if (!trimmed) return;
      setLoading(true);
      setError(null);
      try {
        const data = await api.runMockRecall({
          query_type: type,
          q: trimmed,
          direction: dir,
          max_depth: depth,
        });
        setReport(data);
      } catch (err: any) {
        const detail = err?.response?.data?.detail;
        setError(typeof detail === 'string' ? detail : 'Failed to execute AS9100D mock recall.');
      } finally {
        setLoading(false);
      }
    },
    []
  );

  useEffect(() => {
    if (initialQuery.trim()) {
      setQueryType(initialQueryType);
      setQueryValue(initialQuery);
      void executeRecall(initialQueryType, initialQuery, 'both', 6);
    }
  }, [initialQuery, initialQueryType, executeRecall]);

  const handleSubmit = (e: React.FormEvent) => {
    e.preventDefault();
    void executeRecall(queryType, queryValue, direction, maxDepth);
  };

  return (
    <section
      aria-label="AS9100D Mock Recall & Multi-Level Genealogy"
      className="rounded-sm border border-fd-line-bright bg-fd-panel p-4 space-y-4"
    >
      <div className="flex flex-wrap items-start justify-between gap-2 border-b border-fd-line pb-3">
        <div>
          <h2 className="text-base font-semibold text-fd-ink">
            AS9100D Multi-Level Mock Recall &amp; As-Built Genealogy
          </h2>
          <p className="text-xs text-fd-mute">
            Recursive forward &amp; backward containment across mill heats, supplier lots, multi-tier work orders,
            unplanned BOM alternates, quarantine stock, and customer shipments/CoCs.
          </p>
        </div>
        <button
          type="button"
          onClick={onClose}
          aria-label="Close mock recall"
          className="rounded border border-fd-line px-2 py-1 text-xs text-fd-body hover:border-fd-line-bright"
        >
          <XMarkIcon className="h-4 w-4 inline mr-1" />
          Close
        </button>
      </div>

      <form onSubmit={handleSubmit} className="grid grid-cols-1 gap-3 sm:grid-cols-12 items-end">
        <div className="sm:col-span-2">
          <label htmlFor="recall-query-type" className="block text-[11px] uppercase tracking-wider text-fd-mute mb-1">
            Identifier Type
          </label>
          <select
            id="recall-query-type"
            value={queryType}
            onChange={e => setQueryType(e.target.value as RecallQueryType)}
            className="input text-sm"
          >
            <option value="heat">Mill Heat #</option>
            <option value="lot">Supplier / WO Lot #</option>
            <option value="serial">Serial #</option>
          </select>
        </div>
        <div className="sm:col-span-4">
          <label htmlFor="recall-query-value" className="block text-[11px] uppercase tracking-wider text-fd-mute mb-1">
            Number to Recall
          </label>
          <input
            id="recall-query-value"
            type="text"
            value={queryValue}
            onChange={e => setQueryValue(e.target.value)}
            placeholder="e.g. HEAT-TI64-99 or LOT-RAW-01"
            className="input text-sm font-mono"
          />
        </div>
        <div className="sm:col-span-2">
          <label htmlFor="recall-direction" className="block text-[11px] uppercase tracking-wider text-fd-mute mb-1">
            Direction
          </label>
          <select
            id="recall-direction"
            value={direction}
            onChange={e => setDirection(e.target.value as RecallDirection)}
            className="input text-sm"
          >
            <option value="both">Both (Full Tree)</option>
            <option value="forward">Forward (Where Used)</option>
            <option value="backward">Backward (As-Built)</option>
          </select>
        </div>
        <div className="sm:col-span-2">
          <label htmlFor="recall-max-depth" className="block text-[11px] uppercase tracking-wider text-fd-mute mb-1">
            Max Depth
          </label>
          <input
            id="recall-max-depth"
            type="number"
            min={1}
            max={10}
            value={maxDepth}
            onChange={e => setMaxDepth(Math.max(1, Math.min(10, Number(e.target.value) || 6)))}
            className="input text-sm font-mono"
          />
        </div>
        <div className="sm:col-span-2">
          <Button type="submit" disabled={loading || !queryValue.trim()} className="w-full">
            {loading ? 'Tracing…' : 'Run Recall'}
          </Button>
        </div>
      </form>

      {error && (
        <div role="alert" className="rounded border border-fd-red/50 bg-fd-red/10 p-3 text-sm text-fd-red">
          {error}
        </div>
      )}

      {report && !loading && (
        <div className="space-y-4">
          <div className="flex flex-wrap items-center justify-between gap-2 text-xs text-fd-mute">
            <div>
              Seed lots:{' '}
              <span className="font-mono text-fd-ink">
                {report.query.seed_lots.length > 0 ? report.query.seed_lots.join(', ') : 'None found'}
              </span>
              {' · '}Depth reached: <span className="font-mono text-fd-ink">{report.summary.max_depth_reached}</span>
              {report.summary.cycle_detected && (
                <span className="ml-2 rounded bg-fd-amber/15 px-1.5 py-0.5 font-mono text-fd-amber">
                  Cycle guarded
                </span>
              )}
            </div>
            <div className="font-mono text-fd-cyan">Completed in {report.summary.elapsed_ms.toFixed(1)} ms</div>
          </div>

          <div className="grid grid-cols-2 gap-2 sm:grid-cols-6">
            <div className="rounded border border-fd-line bg-fd-sunken p-2.5">
              <div className="text-[11px] uppercase tracking-wider text-fd-mute">Affected WOs</div>
              <div className="mt-1 font-mono text-xl font-bold text-fd-ink">
                {report.summary.affected_work_order_count}
              </div>
              <div className="text-[11px] text-fd-mute">{report.summary.affected_lot_count} lots</div>
            </div>
            <div className="rounded border border-fd-line bg-fd-sunken p-2.5">
              <div className="text-[11px] uppercase tracking-wider text-fd-mute">Quarantine Stock</div>
              <div className="mt-1 font-mono text-xl font-bold text-fd-amber">
                {report.summary.on_hand_quarantine_qty}
              </div>
              <div className="text-[11px] text-fd-mute">{report.quarantine_stock.length} bin rows</div>
            </div>
            <div className="rounded border border-fd-line bg-fd-sunken p-2.5">
              <div className="text-[11px] uppercase tracking-wider text-fd-mute">Shipped Qty</div>
              <div className="mt-1 font-mono text-xl font-bold text-fd-red">{report.summary.shipped_qty}</div>
              <div className="text-[11px] text-fd-mute">{report.summary.affected_shipment_count} shipments</div>
            </div>
            <div className="rounded border border-fd-line bg-fd-sunken p-2.5">
              <div className="text-[11px] uppercase tracking-wider text-fd-mute">Containment</div>
              <div
                className={`mt-1 font-mono text-xl font-bold ${
                  report.summary.containment_ratio_pct >= 90 ? 'text-fd-green' : 'text-fd-amber'
                }`}
              >
                {report.summary.containment_ratio_pct.toFixed(1)}%
              </div>
              <div className="text-[11px] text-fd-mute">in-house vs. shipped</div>
            </div>
            <div className="rounded border border-fd-line bg-fd-sunken p-2.5">
              <div className="text-[11px] uppercase tracking-wider text-fd-mute">Unplanned Alts</div>
              <div
                className={`mt-1 font-mono text-xl font-bold ${
                  report.summary.unplanned_alternate_count > 0 ? 'text-fd-red' : 'text-fd-green'
                }`}
              >
                {report.summary.unplanned_alternate_count}
              </div>
              <div className="text-[11px] text-fd-mute">off-BOM consumes</div>
            </div>
            <div className="rounded border border-fd-line bg-fd-sunken p-2.5">
              <div className="text-[11px] uppercase tracking-wider text-fd-mute">NCR Coverage</div>
              <div className="mt-1 font-mono text-xl font-bold text-fd-ink">
                {report.summary.ncr_coverage_pct.toFixed(1)}%
              </div>
              <div className="text-[11px] text-fd-mute">{report.summary.ncr_count} NCRs</div>
            </div>
          </div>

          {report.summary.unplanned_alternate_count > 0 && (
            <div className="flex items-start gap-2 rounded border border-fd-red/40 bg-fd-red/10 p-3 text-xs text-fd-red">
              <ExclamationTriangleIcon className="h-4 w-4 shrink-0 mt-0.5" />
              <div>
                <strong>BOM As-Built Variance Detected:</strong> {report.summary.unplanned_alternate_count} consumption
                edge(s) used a component part not present on the work order&apos;s released BOM. Review highlighted rows
                below for MRB / concession sign-off.
              </div>
            </div>
          )}

          {report.shipments.length > 0 && (
            <div>
              <h3 className="mb-2 flex items-center gap-1.5 text-xs font-semibold uppercase tracking-wider text-fd-ink">
                <TruckIcon className="h-4 w-4 text-fd-red" />
                Shipped Customer Exposure ({report.shipments.length})
              </h3>
              <div className="overflow-x-auto rounded border border-fd-line">
                <table className="min-w-full divide-y divide-fd-line text-xs">
                  <thead className="bg-fd-sunken text-fd-mute">
                    <tr>
                      <th className="px-3 py-2 text-left">Shipment #</th>
                      <th className="px-3 py-2 text-left">Customer</th>
                      <th className="px-3 py-2 text-left">Work Order</th>
                      <th className="px-3 py-2 text-left">Lot</th>
                      <th className="px-3 py-2 text-left">CoC #</th>
                      <th className="px-3 py-2 text-right">Qty</th>
                      <th className="px-3 py-2 text-left">Ship Date</th>
                    </tr>
                  </thead>
                  <tbody className="divide-y divide-fd-line bg-fd-panel">
                    {report.shipments.map(sh => (
                      <tr key={sh.shipment_id}>
                        <td className="px-3 py-2 font-mono font-semibold text-fd-ink">{sh.shipment_number}</td>
                        <td className="px-3 py-2 text-fd-ink">{sh.customer_name || '—'}</td>
                        <td className="px-3 py-2 font-mono text-fd-body">{sh.work_order_number || '—'}</td>
                        <td className="px-3 py-2 font-mono text-fd-body">{sh.lot_number || '—'}</td>
                        <td className="px-3 py-2 font-mono text-fd-cyan">{sh.coc_number || '—'}</td>
                        <td className="px-3 py-2 text-right font-mono font-semibold text-fd-red">
                          {sh.quantity_shipped}
                        </td>
                        <td className="px-3 py-2 font-mono text-fd-mute">{sh.ship_date || '—'}</td>
                      </tr>
                    ))}
                  </tbody>
                </table>
              </div>
            </div>
          )}

          {report.quarantine_stock.length > 0 && (
            <div>
              <h3 className="mb-2 flex items-center gap-1.5 text-xs font-semibold uppercase tracking-wider text-fd-ink">
                <CubeIcon className="h-4 w-4 text-fd-amber" />
                Quarantineable Stock On Hand ({report.quarantine_stock.length})
              </h3>
              <div className="overflow-x-auto rounded border border-fd-line">
                <table className="min-w-full divide-y divide-fd-line text-xs">
                  <thead className="bg-fd-sunken text-fd-mute">
                    <tr>
                      <th className="px-3 py-2 text-left">Part</th>
                      <th className="px-3 py-2 text-left">Lot</th>
                      <th className="px-3 py-2 text-left">Mill Heat</th>
                      <th className="px-3 py-2 text-left">Location</th>
                      <th className="px-3 py-2 text-left">Status</th>
                      <th className="px-3 py-2 text-right">On Hand</th>
                    </tr>
                  </thead>
                  <tbody className="divide-y divide-fd-line bg-fd-panel">
                    {report.quarantine_stock.map(st => (
                      <tr key={st.inventory_item_id}>
                        <td className="px-3 py-2 font-mono text-fd-ink">{st.part_number || '—'}</td>
                        <td className="px-3 py-2 font-mono text-fd-body">{st.lot_number || '—'}</td>
                        <td className="px-3 py-2 font-mono text-fd-body">{st.heat_lot || '—'}</td>
                        <td className="px-3 py-2 font-mono text-fd-ink">{st.location || '—'}</td>
                        <td className="px-3 py-2 uppercase text-fd-mute">{st.status}</td>
                        <td className="px-3 py-2 text-right font-mono font-semibold text-fd-amber">
                          {st.quantity_on_hand}
                        </td>
                      </tr>
                    ))}
                  </tbody>
                </table>
              </div>
            </div>
          )}

          {report.genealogy_edges.length > 0 && (
            <div>
              <h3 className="mb-2 text-xs font-semibold uppercase tracking-wider text-fd-ink">
                Multi-Level As-Built Genealogy Chain ({report.genealogy_edges.length} edges)
              </h3>
              <div className="overflow-x-auto rounded border border-fd-line">
                <table className="min-w-full divide-y divide-fd-line text-xs">
                  <thead className="bg-fd-sunken text-fd-mute">
                    <tr>
                      <th className="px-3 py-2 text-left">Tier</th>
                      <th className="px-3 py-2 text-left">Consumed Lot / Part</th>
                      <th className="px-3 py-2 text-left">Work Order</th>
                      <th className="px-3 py-2 text-left">Produced Lot / Parent</th>
                      <th className="px-3 py-2 text-right">Net Qty</th>
                      <th className="px-3 py-2 text-center">BOM Match</th>
                    </tr>
                  </thead>
                  <tbody className="divide-y divide-fd-line bg-fd-panel">
                    {report.genealogy_edges.map((edge, idx) => (
                      <tr key={`${edge.direction}-${edge.work_order_id}-${edge.source_lot}-${edge.produced_lot}-${idx}`}>
                        <td className="px-3 py-2 font-mono text-fd-mute">
                          L{edge.depth} · {edge.direction === 'forward' ? 'FWD' : 'BWD'}
                        </td>
                        <td className="px-3 py-2 font-mono text-fd-ink">
                          {edge.source_lot || '—'}{' '}
                          <span className="text-fd-mute">({edge.component_part_number || '—'})</span>
                        </td>
                        <td className="px-3 py-2 font-mono text-fd-blue">{edge.work_order_number}</td>
                        <td className="px-3 py-2 font-mono text-fd-ink">
                          {edge.produced_lot || '—'}{' '}
                          <span className="text-fd-mute">({edge.parent_part_number || '—'})</span>
                        </td>
                        <td className="px-3 py-2 text-right font-mono text-fd-ink">{edge.net_qty}</td>
                        <td className="px-3 py-2 text-center">
                          {edge.unplanned_alternate ? (
                            <span className="rounded bg-fd-red/15 px-2 py-0.5 font-mono text-[11px] font-semibold text-fd-red">
                              Unplanned Alt
                            </span>
                          ) : (
                            <span className="rounded bg-fd-green/15 px-2 py-0.5 font-mono text-[11px] font-semibold text-fd-green">
                              On BOM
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

          {report.genealogy_edges.length === 0 &&
            report.shipments.length === 0 &&
            report.quarantine_stock.length === 0 && (
              <div className="flex items-center gap-2 rounded border border-fd-green/40 bg-fd-green/10 p-3 text-sm text-fd-green">
                <ShieldCheckIcon className="h-5 w-5 shrink-0" />
                No downstream production, stock on hand, or customer shipments found for this identifier.
              </div>
            )}
        </div>
      )}
    </section>
  );
}
