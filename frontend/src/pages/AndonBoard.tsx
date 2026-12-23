import React, { useCallback, useEffect, useState } from 'react';
import { ArrowPathIcon } from '@heroicons/react/24/outline';
import api from '../services/api';
import { useToast } from '../components/ui/Toast';
import { PageHeader } from '../components/ui/PageHeader';
import { usePermissions } from '../hooks/usePermissions';
import { offTheBoardSentence, resolveBlockerOutcome, stillHeldSentence } from '../components/kiosk/heldOperations';
import type { WorkOrderBlockerWriteResult } from '../types/aiForward';

export interface AndonCall {
  id: number;
  work_order_id: number;
  operation_id?: number | null;
  work_order_number?: string | null;
  operation_name?: string | null;
  category: string;
  severity: string;
  status: string;
  title: string;
  escalation_tier: number;
  sla_minutes?: number | null;
  raised_via?: string | null;
  reported_at: string;
  acknowledged_at?: string | null;
  responded_at?: string | null;
  elapsed_seconds: number;
}

const TIER_LABEL = ['Lead', 'Supervisor', 'Manager', 'Plant'];

function formatElapsed(seconds: number): string {
  const mins = Math.floor(seconds / 60);
  const secs = seconds % 60;
  return `${mins}:${secs.toString().padStart(2, '0')}`;
}

export function AndonBoard({ embedded = false }: { embedded?: boolean }) {
  const { showToast } = useToast();
  const { can } = usePermissions();
  const canAct = can('work_orders:edit');
  const [calls, setCalls] = useState<AndonCall[]>([]);
  const [loading, setLoading] = useState(true);
  const [nowTick, setNowTick] = useState(0);
  const [busyId, setBusyId] = useState<number | null>(null);

  const load = useCallback(async () => {
    try {
      const rows = await api.getAndonBoard();
      setCalls(rows);
      setNowTick(0);
    } catch (err: unknown) {
      const detail = (err as { response?: { data?: { detail?: string } } })?.response?.data?.detail;
      showToast('error', detail || 'Could not load the Andon board');
    } finally {
      setLoading(false);
    }
  }, [showToast]);

  useEffect(() => {
    void load();
    const poll = window.setInterval(() => void load(), 15000);
    const tick = window.setInterval(() => setNowTick(n => n + 1), 1000);
    return () => {
      window.clearInterval(poll);
      window.clearInterval(tick);
    };
  }, [load]);

  const act = async (id: number, verb: 'acknowledge' | 'respond' | 'resolve') => {
    setBusyId(id);
    try {
      if (verb === 'acknowledge') {
        await api.updateWorkOrderBlocker(id, { status: 'acknowledged' });
      } else if (verb === 'respond') {
        await api.respondAndonCall(id);
      } else {
        const result = (await api.resolveWorkOrderBlocker(id)) as WorkOrderBlockerWriteResult;
        const {
          stillHeld,
          landedPending,
          openBlockers: open,
          withheldReason,
          fellShort,
        } = resolveBlockerOutcome(result);
        if (fellShort) {
          const shortfalls: string[] = [];
          if (stillHeld) shortfalls.push(stillHeldSentence(withheldReason, open));
          if (landedPending) shortfalls.push(offTheBoardSentence('The hold cleared, but the job'));
          showToast('warning', `Resolved Andon call. ${shortfalls.join(' ')}`);
        }
      }
      await load();
    } catch (err: unknown) {
      const detail = (err as { response?: { data?: { detail?: string } } })?.response?.data?.detail;
      showToast('error', detail || 'Andon action failed');
    } finally {
      setBusyId(null);
    }
  };

  return (
    <div className="space-y-4">
      {!embedded && (
        <PageHeader
          title="Live Andon"
          description="Active help calls with elapsed time and escalation tier. Acknowledge, mark On My Way, or Resolve."
          actions={
            <button onClick={() => void load()} className="btn-secondary" disabled={loading}>
              <ArrowPathIcon aria-hidden="true" className={`h-5 w-5 mr-2 ${loading ? 'animate-spin' : ''}`} />
              Refresh
            </button>
          }
        />
      )}
      {embedded && (
        <div className="flex items-center justify-between">
          <h2 className="text-lg font-semibold text-fd-ink">Live Andon</h2>
          <button onClick={() => void load()} className="btn-secondary" disabled={loading}>
            Refresh board
          </button>
        </div>
      )}
      {calls.length === 0 && !loading ? (
        <p className="rounded border border-fd-line bg-fd-raised p-4 text-sm text-fd-mute">No active Andon calls.</p>
      ) : (
        <ul className="space-y-3" aria-label="Active Andon calls">
          {calls.map(call => {
            const elapsed = call.elapsed_seconds + nowTick;
            const tier = Math.min(call.escalation_tier || 0, 3);
            return (
              <li
                key={call.id}
                className={`rounded border p-4 ${
                  tier >= 2 ? 'border-red-500 bg-red-600/15' : 'border-amber-500/50 bg-amber-500/10'
                }`}
              >
                <div className="flex flex-wrap items-start justify-between gap-3">
                  <div>
                    <p className="font-semibold text-white">{call.title}</p>
                    <p className="text-sm text-fd-body">
                      {call.work_order_number || `WO ${call.work_order_id}`}
                      {call.operation_name ? ` · ${call.operation_name}` : ''}
                      {` · ${call.category.replace(/_/g, ' ')}`}
                    </p>
                    <p className="mt-1 font-mono text-sm text-amber-200">
                      {formatElapsed(elapsed)} elapsed · tier {tier} ({TIER_LABEL[tier]})
                      {call.status === 'acknowledged' ? ' · acknowledged' : ' · waiting'}
                      {call.responded_at ? ' · on my way' : ''}
                    </p>
                  </div>
                  {canAct && (
                    <div className="flex flex-wrap gap-2">
                      {call.status === 'open' && (
                        <button
                          type="button"
                          className="btn-secondary"
                          disabled={busyId === call.id}
                          onClick={() => void act(call.id, 'acknowledge')}
                        >
                          Acknowledge
                        </button>
                      )}
                      {!call.responded_at && (
                        <button
                          type="button"
                          className="btn-primary"
                          disabled={busyId === call.id}
                          onClick={() => void act(call.id, 'respond')}
                        >
                          On My Way
                        </button>
                      )}
                      <button
                        type="button"
                        className="btn-secondary"
                        disabled={busyId === call.id}
                        onClick={() => void act(call.id, 'resolve')}
                      >
                        Resolve
                      </button>
                    </div>
                  )}
                </div>
              </li>
            );
          })}
        </ul>
      )}
    </div>
  );
}

export default function AndonBoardPage() {
  return <AndonBoard />;
}
