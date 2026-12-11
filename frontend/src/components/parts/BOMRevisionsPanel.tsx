/**
 * Part Detail → BOM: the part's BOM revisions (Unit Change Log PR 7b, D18).
 *
 * A part can now carry one BOM per customer revision, exactly one of them ACTIVE (the one new work
 * orders, MRP and readiness read). This strip lists every live revision with its status and an
 * Active badge, lets the user open any of them in the BOM tab below (`?bom=<id>`, so a reload or a
 * shared link lands on the same revision), and carries the two PR 7b verbs:
 *
 * - **New customer revision** (Admin / Manager / Supervisor by role): the revision door plus a
 *   server-side copy of the active BOM into a DRAFT, inactive BOM, plus the re-confirmation
 *   carry-forward. See CustomerRevisionDialog.
 * - **Activate** on a released, inactive revision (Admin / Manager by role): the server flips the
 *   old BOM inactive and this one active under the part's lock, and refuses (409) a draft, a
 *   blocking backflush diagnostic, or a lost race. Activation does not wait for the
 *   re-confirmation checklist (owner decision 3), and work orders already created keep the BOM
 *   they were built from (owner decision 1) — the confirm says both.
 *
 * Both verbs are server-gated, so both are NON-OPTIMISTIC: nothing changes on screen until the
 * server answers, and a refusal is shown verbatim.
 */

import React, { useMemo, useState } from 'react';
import { Button, ConfirmDialog, ErrorState, StatusBadge, useToast } from '../ui';
import api from '../../services/api';
import type { BOM, BOMActivateResult, CustomerRevisionResult } from '../../types/engineering';
import { toDisplayString } from '../../utils/apiError';
import { CustomerRevisionDialog } from './CustomerRevisionDialog';

interface BOMRevisionsPanelProps {
  part: { id: number; part_number: string; revision: string };
  /** Every live BOM of the part; `null` while loading. */
  boms: BOM[] | null;
  error?: boolean;
  onRetry?: () => void;
  /** The BOM shown in the tab below (defaults to the active one). */
  viewedBomId: number | null;
  onView: (bomId: number) => void;
  /** `canCopyBomRevision` — role only; the Engineering grant does not open it. */
  canCopy: boolean;
  /** `canActivateBomRevision` — role only. */
  canActivate: boolean;
  onCustomerRevision: (result: CustomerRevisionResult) => void;
  onActivated: (result: BOMActivateResult) => void;
}

/** Revision labels compared the way the server does: trimmed, case-folded. */
function sameRevision(a: string | null | undefined, b: string | null | undefined): boolean {
  return (a ?? '').trim().toUpperCase() === (b ?? '').trim().toUpperCase();
}

/** Active first, then newest row first. */
function orderRevisions(boms: BOM[]): BOM[] {
  return [...boms].sort((a, b) => Number(b.is_active) - Number(a.is_active) || b.id - a.id);
}

export function BOMRevisionsPanel({
  part,
  boms,
  error = false,
  onRetry,
  viewedBomId,
  onView,
  canCopy,
  canActivate,
  onCustomerRevision,
  onActivated,
}: BOMRevisionsPanelProps) {
  const { showToast } = useToast();
  const [copyOpen, setCopyOpen] = useState(false);
  const [activateTarget, setActivateTarget] = useState<BOM | null>(null);
  const [activating, setActivating] = useState(false);

  const rows = useMemo(() => (boms ? orderRevisions(boms) : []), [boms]);
  const activeBom = rows.find(row => row.is_active) ?? null;

  const confirmActivate = async () => {
    if (!activateTarget || activating) return;
    setActivating(true);
    try {
      const activated = await api.activateBOM(activateTarget.id);
      const armed = activated.backflush_armed_parts ?? [];
      showToast(
        'success',
        `BOM Rev ${activated.revision ?? activateTarget.revision} is now the active BOM.` +
          (armed.length > 0 ? ` Backflush re-checked for ${armed.join(', ')}.` : '')
      );
      setActivateTarget(null);
      onActivated(activated);
    } catch (err: any) {
      // The dialog closes either way; the refusal (draft, blocking diagnostic, lost race) is the
      // server's own sentence.
      setActivateTarget(null);
      showToast('error', toDisplayString(err?.response?.data?.detail) || 'Could not activate this BOM revision.');
    } finally {
      setActivating(false);
    }
  };

  return (
    <section aria-labelledby="bom-revisions-title" className="border border-fd-line bg-fd-panel p-3">
      <div className="flex flex-wrap items-center justify-between gap-2">
        <h2 id="bom-revisions-title" className="text-xs font-semibold uppercase tracking-wide text-slate-400">
          BOM revisions
        </h2>
        {canCopy && (
          <span className="flex items-center gap-2">
            {boms !== null && !activeBom && (
              <span className="text-xs text-slate-500">
                Needs an active BOM to copy. Use New revision to change the label alone.
              </span>
            )}
            <Button size="sm" variant="secondary" onClick={() => setCopyOpen(true)} disabled={!activeBom}>
              New customer revision
            </Button>
          </span>
        )}
      </div>

      {error ? (
        <ErrorState message="Unable to load the BOM revisions." onRetry={onRetry} />
      ) : boms === null ? (
        <p className="mt-2 text-xs text-slate-500">Loading revisions…</p>
      ) : rows.length === 0 ? (
        <p className="mt-2 text-xs text-slate-500">No BOM yet.</p>
      ) : (
        <ul className="mt-2 divide-y divide-fd-line border border-fd-line" data-testid="bom-revision-list">
          {rows.map(row => {
            const viewed = row.id === viewedBomId;
            const activatable = canActivate && !row.is_active && row.status === 'released';
            return (
              <li
                key={row.id}
                data-testid={`bom-revision-${row.id}`}
                className={`flex flex-wrap items-center gap-2 px-2 py-1.5 text-sm ${viewed ? 'bg-werco-navy-600/15' : ''}`}
              >
                <span className="w-16 tabular-nums text-slate-200">Rev {row.revision}</span>
                <StatusBadge status={row.status} />
                {row.is_active ? (
                  <span className="rounded-sm border border-fd-green/40 bg-fd-green/10 px-1.5 py-0.5 text-[11px] font-semibold uppercase tracking-wide text-fd-green">
                    Active
                  </span>
                ) : (
                  <span className="text-[11px] uppercase tracking-wide text-slate-500">Inactive</span>
                )}
                <span className="text-xs text-slate-500">
                  {row.items?.length ?? 0} line{(row.items?.length ?? 0) === 1 ? '' : 's'}
                </span>
                {!row.is_active && row.status === 'draft' && (
                  <span className="text-xs text-slate-500">Edit and release it, then activate it.</span>
                )}
                <span className="ml-auto flex gap-1">
                  {viewed ? (
                    <span className="px-2 text-xs text-slate-400">Showing</span>
                  ) : (
                    <Button size="sm" variant="ghost" onClick={() => onView(row.id)}>
                      View
                    </Button>
                  )}
                  {activatable && (
                    <Button size="sm" onClick={() => setActivateTarget(row)}>
                      Activate
                    </Button>
                  )}
                </span>
              </li>
            );
          })}
        </ul>
      )}

      {canCopy && activeBom && (
        <CustomerRevisionDialog
          open={copyOpen}
          part={part}
          activeBom={activeBom}
          onClose={() => setCopyOpen(false)}
          onCreated={result => {
            setCopyOpen(false);
            onCustomerRevision(result);
          }}
        />
      )}

      <ConfirmDialog
        open={activateTarget !== null}
        title={`Activate BOM Rev ${activateTarget?.revision ?? ''}`}
        message={
          `New work orders, MRP and readiness will read BOM Rev ${activateTarget?.revision ?? ''}` +
          (activeBom ? ` instead of Rev ${activeBom.revision}, which stays released but inactive` : '') +
          '. Work orders already created keep the BOM they were built from. ' +
          'Changes still waiting for re-confirmation stay open on the Change Log tab.' +
          (activateTarget && !sameRevision(activateTarget.revision, part.revision)
            ? ` Note: the part is at Rev ${part.revision}, so it will build from a BOM at a different revision ` +
              'than the one it is recorded at.'
            : '')
        }
        confirmLabel="Activate"
        variant="warning"
        pending={activating}
        onConfirm={() => void confirmActivate()}
        onCancel={() => setActivateTarget(null)}
      />
    </section>
  );
}

export default BOMRevisionsPanel;
