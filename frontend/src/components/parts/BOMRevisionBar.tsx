/**
 * BOM revision picker for the Part Detail → BOM tab (Unit Change Log PR 7c).
 *
 * A part can carry one BOM per revision; exactly one (at most) is ACTIVE — the one work orders,
 * backflush, MRP and cost resolve. This bar lists every live BOM of the part (soft-deleted ones
 * never appear), lets the user view any of them, opens the two-column compare page, and exports
 * the revision on screen. Which BOM is shown lives in the URL (`?tab=bom&bom=<id>`, owned by
 * PartDetail, the same `bom` parameter the PR 7b revision strip writes) so a reload or a shared
 * link keeps it; no `bom` means the active BOM.
 *
 * Pure reads only: nothing here activates, copies or edits a BOM (those are the PR 7b verbs).
 */
import React, { useEffect, useMemo, useState } from 'react';
import { useNavigate } from 'react-router-dom';
import { ArrowDownTrayIcon, ArrowsRightLeftIcon } from '@heroicons/react/24/outline';
import api from '../../services/api';
import type { BOM } from '../../types/engineering';
import { Button, LoadingButton, StatusBadge, useToast } from '../ui';
import { toDisplayString } from '../../utils/apiError';
import { saveImportDownload } from '../imports/RecoverableImport';

export interface BOMRevisionBarProps {
  partId: number;
  /** The BOM on screen (null when the part has no active BOM and none is selected). */
  currentBom: BOM | null;
  /** View another BOM of this part; `null` returns to the active BOM. */
  onSelectBom: (bomId: number | null) => void;
  /** `canExportRecords` — the `/exports/*` roles (Admin / Manager). The server gate is the enforcement. */
  canExport: boolean;
}

/** "Rev B · released · Active" — the picker's option label. */
export function bomRevisionLabel(bom: Pick<BOM, 'revision' | 'status' | 'is_active'>): string {
  const rev = bom.revision?.trim() ? bom.revision : '(no revision)';
  return `Rev ${rev} · ${bom.status}${bom.is_active ? ' · Active' : ''}`;
}

/**
 * The default FROM side for a compare opened from `current`: the active BOM when another revision
 * is on screen, otherwise the newest other BOM (by id — creation order).
 */
export function defaultCompareFrom(boms: BOM[], current: BOM): BOM | null {
  const others = boms.filter(b => b.id !== current.id);
  if (others.length === 0) return null;
  const active = others.find(b => b.is_active);
  if (active) return active;
  const older = others.filter(b => b.id < current.id).sort((a, b) => b.id - a.id);
  if (older.length > 0) return older[0];
  return [...others].sort((a, b) => b.id - a.id)[0];
}

export function BOMRevisionBar({ partId, currentBom, onSelectBom, canExport }: BOMRevisionBarProps) {
  const navigate = useNavigate();
  const { showToast } = useToast();
  const [boms, setBoms] = useState<BOM[] | null>(null);
  const [exporting, setExporting] = useState(false);

  // Re-read when the BOM on screen changes identity or state (a release / unrelease elsewhere on
  // the tab changes the chip this list shows).
  const currentKey = currentBom ? `${currentBom.id}:${currentBom.status}:${currentBom.is_active}` : 'none';
  useEffect(() => {
    let cancelled = false;
    api
      .getBOMsForPart(partId)
      .then(rows => {
        if (!cancelled) setBoms([...rows].sort((a, b) => a.id - b.id));
      })
      .catch(() => {
        // The picker is a convenience: on a failed read the tab still shows the BOM it has.
        if (!cancelled) setBoms(null);
      });
    return () => {
      cancelled = true;
    };
  }, [partId, currentKey]);

  const active = useMemo(() => boms?.find(b => b.is_active) ?? null, [boms]);
  const options = useMemo(() => {
    const list = boms ? [...boms] : [];
    // The BOM on screen is always selectable, even before (or without) the list read.
    if (currentBom && !list.some(b => b.id === currentBom.id)) list.push(currentBom);
    return list;
  }, [boms, currentBom]);

  const compareFrom = currentBom && boms ? defaultCompareFrom(boms, currentBom) : null;
  const viewingInactive = !!currentBom && !currentBom.is_active;

  if (!currentBom && options.length === 0) return null;

  const exportCurrent = async () => {
    if (!currentBom || exporting) return;
    setExporting(true);
    try {
      const { blob, filename } = await api.exportBOM(currentBom.id, 'xlsx');
      saveImportDownload(blob, filename);
    } catch (err: any) {
      showToast('error', toDisplayString(err?.response?.data?.detail) || 'The BOM could not be exported.');
    } finally {
      setExporting(false);
    }
  };

  return (
    <div className="space-y-2 mb-4" data-testid="bom-revision-bar">
      <div className="flex flex-col sm:flex-row sm:items-end sm:justify-between gap-3 border border-slate-700 bg-fd-panel px-3 py-2">
        <div className="flex items-end gap-3 flex-wrap">
          <div>
            <label htmlFor="bom-revision-picker" className="block text-[11px] uppercase tracking-wide text-slate-500">
              BOM revision
            </label>
            <select
              id="bom-revision-picker"
              className="input py-1 text-sm min-w-[14rem]"
              value={currentBom ? String(currentBom.id) : ''}
              onChange={e => {
                const id = Number(e.target.value);
                onSelectBom(!id || boms?.find(b => b.id === id)?.is_active ? null : id);
              }}
            >
              {!currentBom && <option value="">Select a revision…</option>}
              {options.map(b => (
                <option key={b.id} value={b.id}>
                  {bomRevisionLabel(b)}
                </option>
              ))}
            </select>
          </div>
          {currentBom && (
            <div className="flex items-center gap-2 pb-1">
              <StatusBadge status={currentBom.status} />
              {currentBom.is_active ? (
                <span className="px-2 py-0.5 text-xs font-medium bg-blue-500/20 text-blue-300">Active</span>
              ) : (
                <span className="px-2 py-0.5 text-xs font-medium bg-slate-800/50 text-slate-400">Not active</span>
              )}
            </div>
          )}
        </div>
        <div className="flex items-center gap-2 flex-wrap">
          {currentBom && compareFrom && (
            <Button
              variant="secondary"
              size="sm"
              onClick={() => navigate(`/parts/${partId}/bom-compare?from=${compareFrom.id}&to=${currentBom.id}`)}
            >
              <ArrowsRightLeftIcon className="h-4 w-4 mr-1 inline" aria-hidden="true" />
              Compare revisions
            </Button>
          )}
          {currentBom && canExport && (
            <LoadingButton
              variant="secondary"
              size="sm"
              loading={exporting}
              loadingText="Exporting…"
              onClick={() => void exportCurrent()}
            >
              <ArrowDownTrayIcon className="h-4 w-4 mr-1 inline" aria-hidden="true" />
              Export Rev {currentBom.revision || '—'}
            </LoadingButton>
          )}
        </div>
      </div>
      {viewingInactive && (
        <div
          role="status"
          className="flex items-center justify-between gap-3 border border-amber-500/40 bg-amber-500/10 px-3 py-2 text-sm text-amber-200"
        >
          <span>
            Viewing Rev {currentBom?.revision || '—'}, which is not the active BOM.
            {active
              ? ` New work orders use the active Rev ${active.revision || '—'}; a job keeps the BOM it was built from.`
              : ''}
          </span>
          {active && (
            <Button variant="ghost" size="sm" onClick={() => onSelectBom(null)}>
              Show active BOM
            </Button>
          )}
        </div>
      )}
    </div>
  );
}

export default BOMRevisionBar;
