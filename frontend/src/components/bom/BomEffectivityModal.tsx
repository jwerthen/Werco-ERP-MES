import React, { useCallback, useEffect, useState } from 'react';
import { CheckCircleIcon, ExclamationTriangleIcon } from '@heroicons/react/24/outline';
import api from '../../services/api';
import { Modal } from '../ui/Modal';
import { Button } from '../ui';
import type { BomEffectivityAudit, BomEffectivityResolution } from '../../types/genealogyRecall';

interface BomEffectivityModalProps {
  partId: number | null;
  partLabel?: string;
  onClose: () => void;
}

export default function BomEffectivityModal({ partId, partLabel, onClose }: BomEffectivityModalProps) {
  const [asOfDate, setAsOfDate] = useState('');
  const [resolution, setResolution] = useState<BomEffectivityResolution | null>(null);
  const [audit, setAudit] = useState<BomEffectivityAudit | null>(null);
  const [loading, setLoading] = useState(false);
  const [error, setError] = useState<string | null>(null);

  const loadAll = useCallback(async (pid: number, targetDate?: string) => {
    setLoading(true);
    setError(null);
    try {
      const [auditRes, resolveRes] = await Promise.all([
        api.auditBomEffectivity(pid),
        api.resolveBomEffectivity(pid, targetDate || undefined),
      ]);
      setAudit(auditRes);
      setResolution(resolveRes);
      if (!targetDate) setAsOfDate(resolveRes.as_of_date);
    } catch (err: any) {
      const detail = err?.response?.data?.detail;
      setError(typeof detail === 'string' ? detail : 'Failed to load BOM effectivity audit.');
    } finally {
      setLoading(false);
    }
  }, []);

  useEffect(() => {
    if (partId == null) {
      setAudit(null);
      setResolution(null);
      setError(null);
      return;
    }
    void loadAll(partId);
  }, [partId, loadAll]);

  if (partId == null) return null;

  return (
    <Modal open={partId != null} onClose={onClose} size="4xl">
      <div className="space-y-4">
        <div className="border-b border-fd-line pb-3">
          <h2 className="text-lg font-semibold text-fd-ink">
            AS9100D BOM Effectivity Resolver &amp; Audit{partLabel ? ` — ${partLabel}` : ''}
          </h2>
        </div>

        <div className="flex flex-wrap items-end justify-between gap-3 rounded border border-fd-line bg-fd-sunken p-3">
          <div className="flex flex-wrap items-end gap-3">
            <div>
              <label htmlFor="bom-as-of-date" className="block text-[11px] uppercase tracking-wider text-fd-mute mb-1">
                Resolve As-Of Date
              </label>
              <input
                id="bom-as-of-date"
                type="date"
                value={asOfDate}
                onChange={e => setAsOfDate(e.target.value)}
                className="input py-1 text-sm font-mono"
              />
            </div>
            <Button
              type="button"
              variant="secondary"
              disabled={loading}
              onClick={() => void loadAll(partId, asOfDate || undefined)}
            >
              Resolve Date
            </Button>
          </div>
          {resolution && (
            <div className="text-xs">
              <span className="text-fd-mute uppercase tracking-wider mr-2">Effective on {resolution.as_of_date}:</span>
              {resolution.resolved ? (
                <span className="font-mono font-semibold text-fd-ink">
                  Rev {resolution.resolved.revision} ({resolution.resolved.component_count} components)
                </span>
              ) : (
                <span className="font-mono text-fd-amber">No released BOM effective</span>
              )}
              {resolution.overlap_conflict && (
                <span className="ml-2 rounded bg-fd-red/15 px-2 py-0.5 font-mono font-semibold text-fd-red">
                  Overlap Conflict ({resolution.matching_bom_count})
                </span>
              )}
            </div>
          )}
        </div>

        {loading && (
          <div role="status" className="py-6 text-center text-sm text-fd-mute">
            Checking BOM effectivity windows and component status…
          </div>
        )}

        {error && !loading && (
          <div role="alert" className="rounded border border-fd-red/50 bg-fd-red/10 p-3 text-sm text-fd-red">
            {error}
          </div>
        )}

        {audit && !loading && (
          <>
            {audit.is_clean ? (
              <div className="flex items-center gap-2 rounded border border-fd-green/40 bg-fd-green/10 p-3 text-sm text-fd-green">
                <CheckCircleIcon className="h-5 w-5 shrink-0" />
                All BOM revisions have non-overlapping, valid effectivity windows and active components.
              </div>
            ) : (
              <div className="space-y-2">
                <h3 className="text-xs font-semibold uppercase tracking-wider text-fd-ink">
                  Effectivity Findings ({audit.error_count} errors · {audit.warning_count} warnings)
                </h3>
                {audit.issues.map((issue, idx) => (
                  <div
                    key={`${issue.code}-${idx}`}
                    className={`flex items-start gap-2 rounded border p-2.5 text-xs ${
                      issue.severity === 'error'
                        ? 'border-fd-red/40 bg-fd-red/10 text-fd-red'
                        : 'border-fd-amber/40 bg-fd-amber/10 text-fd-amber'
                    }`}
                  >
                    <ExclamationTriangleIcon className="h-4 w-4 shrink-0 mt-0.5" />
                    <div>
                      <span className="font-mono uppercase font-semibold mr-2">[{issue.severity}]</span>
                      {issue.message}
                    </div>
                  </div>
                ))}
              </div>
            )}

            <div>
              <h3 className="mb-2 text-xs font-semibold uppercase tracking-wider text-fd-ink">
                Revision Effectivity Timeline ({audit.revisions.length})
              </h3>
              <div className="overflow-x-auto rounded border border-fd-line">
                <table className="min-w-full divide-y divide-fd-line text-xs">
                  <thead className="bg-fd-sunken text-fd-mute">
                    <tr>
                      <th className="px-3 py-2 text-left">Rev</th>
                      <th className="px-3 py-2 text-left">Status</th>
                      <th className="px-3 py-2 text-center">Active</th>
                      <th className="px-3 py-2 text-left">Effective Date</th>
                      <th className="px-3 py-2 text-left">Obsolete Date</th>
                      <th className="px-3 py-2 text-right">Lines</th>
                    </tr>
                  </thead>
                  <tbody className="divide-y divide-fd-line bg-fd-panel">
                    {audit.revisions.map(rev => (
                      <tr key={rev.bom_id}>
                        <td className="px-3 py-2 font-mono font-semibold text-fd-ink">{rev.revision}</td>
                        <td className="px-3 py-2 uppercase text-fd-body">{rev.status}</td>
                        <td className="px-3 py-2 text-center font-mono">
                          {rev.is_active ? (
                            <span className="text-fd-green font-semibold">YES</span>
                          ) : (
                            <span className="text-fd-mute">—</span>
                          )}
                        </td>
                        <td className="px-3 py-2 font-mono text-fd-body">{rev.effective_date?.slice(0, 10) || '—'}</td>
                        <td className="px-3 py-2 font-mono text-fd-body">
                          {rev.obsolete_date?.slice(0, 10) || 'Open'}
                        </td>
                        <td className="px-3 py-2 text-right font-mono text-fd-ink">{rev.component_count}</td>
                      </tr>
                    ))}
                  </tbody>
                </table>
              </div>
            </div>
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
