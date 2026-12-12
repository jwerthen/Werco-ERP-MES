/**
 * Unit Change Log PR 4c — the extra half of RecordChangeDialog when it is opened from a BOM row.
 *
 * The change is recorded on the UNIT; the optional revision bump moves the line's COMPONENT,
 * never the unit (whose revision is the customer's drawing revision). The server resolves the
 * component from the line and refuses a stale `expected_current_revision`, so nothing here is
 * authoritative — it only keeps the form honest about what the server will accept.
 *
 * Owner decisions (2026-12-10):
 * - a component other units also use may be bumped only after the user confirms the where-used
 *   list (a failed or pending where-used read blocks the bump: the confirmation needs the list);
 * - a sub-assembly (a component with its own BOM) may be bumped. PR 9: a user who may copy a BOM
 *   (`canCopyBomRevision`) is offered "Also copy its active BOM to the new revision", ticked by
 *   default; RecordChangeDialog sends that copy as a SECOND request after the change is saved, so a
 *   failed copy never undoes the recorded change. Anyone else keeps the "does not create a new BOM"
 *   warning, with where the copy can be made;
 * - a customer-supplied component is never offered a bump — its revision is the customer's;
 * - a splice piece is recorded on the piece only.
 *
 * PR 11: a ticked bump also sends the COMPONENT's open all-units engineering changes back to "needs
 * re-confirmation". While the bump is ticked the section reads the component's carry preview and
 * says so before the click (`RevisionCarryDisclosure`); the preview is re-read after a 409.
 *
 * A document uploaded from here is its own request. Its id is kept in state, so a retry of a
 * refused entry re-sends the same `document_id` and never uploads twice.
 */

import React, { useCallback, useEffect, useMemo, useState } from 'react';
import api from '../../../services/api';
import { Button, ComboBox, FormField } from '../../ui';
import { DocumentUploadModal, type DocumentUploadTypeChoice } from '../../documents/DocumentUploadModal';
import type { Part } from '../../../types';
import type { BOMItem, PartEcoSummary, PartWhereUsedRow } from '../../../types/engineering';
import type { DocumentUploadResult } from '../../../types/documentAccess';
import type { PartChangeComponentBump } from '../../../types/partChange';
import { RevisionCarryDisclosure, useRevisionCarryPreview } from '../RevisionCarryDisclosure';
import {
  BOM_COPY_REASON_MAX_LENGTH,
  PART_REVISION_LABEL,
  nextRevisionLabelOrBlank,
} from '../../../utils/revisionLabel';

/** The part revision door's label rule (`part_revision_service`): 1-5 letters or digits. */
export { PART_REVISION_LABEL };

/** ECO statuses that are finished; hidden from the picker unless "show all" is ticked. */
const TERMINAL_ECO_STATUSES: ReadonlySet<string> = new Set(['completed', 'rejected', 'cancelled']);

const DOCUMENT_LIMIT = 200;

/** The fields of a `GET /documents` row the picker reads. */
export interface BomChangeDocument {
  id: number;
  document_number: string;
  revision: string;
  title: string;
  document_type: string;
}

const DOCUMENT_TYPE_SHORT: Readonly<Record<string, string>> = { cad: 'CAD', drawing: 'Drawing' };
const documentTypeLabel = (type: string) => DOCUMENT_TYPE_SHORT[type] ?? type.replace(/_/g, ' ');

/** The next label for a part, or '' when it would not pass the part door (the user types one). */
export function prefillComponentRevision(current: string | null | undefined): string {
  const next = nextRevisionLabelOrBlank(current);
  return PART_REVISION_LABEL.test(next) ? next : '';
}

interface UseBomItemChangeArgs {
  open: boolean;
  unitPartId: number;
  item: BOMItem | null;
  canViewDocuments: boolean;
  canUploadDocuments: boolean;
  /** `canCopyBomRevision` (Admin / Manager / Supervisor by role): offer the sub-assembly BOM copy. */
  canCopyBom?: boolean;
}

export function useBomItemChange({
  open,
  unitPartId,
  item,
  canViewDocuments,
  canUploadDocuments,
  canCopyBom = false,
}: UseBomItemChangeArgs) {
  const componentId = item?.component_part_id ?? 0;
  const active = open && !!item;

  const [component, setComponent] = useState<Part | null>(null);
  const [whereUsed, setWhereUsed] = useState<PartWhereUsedRow[] | null>(null);
  const [whereUsedError, setWhereUsedError] = useState(false);
  const [documents, setDocuments] = useState<BomChangeDocument[]>([]);
  const [documentsError, setDocumentsError] = useState(false);
  const [uploadedDocument, setUploadedDocument] = useState<BomChangeDocument | null>(null);
  const [documentTypes, setDocumentTypes] = useState<DocumentUploadTypeChoice[]>([]);
  const [ecos, setEcos] = useState<PartEcoSummary[]>([]);
  const [documentId, setDocumentId] = useState('');
  const [ecoId, setEcoId] = useState('');
  const [showAllEcos, setShowAllEcos] = useState(false);
  const [bump, setBump] = useState(false);
  const [newRevision, setNewRevision] = useState('');
  const [bumpReason, setBumpReason] = useState('');
  const [sharedConfirmed, setSharedConfirmed] = useState(false);
  // PR 9, owner Q3: ticked by default — unticked, most sub-assembly bumps would leave the new
  // revision without a BOM, which is the gap the copy closes.
  const [copyBom, setCopyBom] = useState(true);
  const [uploadOpen, setUploadOpen] = useState(false);
  const [uploadBusy, setUploadBusy] = useState(false);
  const [whereUsedReload, setWhereUsedReload] = useState(0);
  const [componentReload, setComponentReload] = useState(0);

  // A fresh open (or another line) starts blank.
  useEffect(() => {
    if (!active) return;
    setComponent(null);
    setWhereUsed(null);
    setWhereUsedError(false);
    setDocuments([]);
    setDocumentsError(false);
    setUploadedDocument(null);
    setEcos([]);
    setDocumentId('');
    setEcoId('');
    setShowAllEcos(false);
    setBump(false);
    setNewRevision('');
    setBumpReason('');
    setSharedConfirmed(false);
    setCopyBom(true);
    setUploadOpen(false);
    setUploadBusy(false);
  }, [active, componentId]);

  useEffect(() => {
    if (!active || !componentId) return;
    let cancelled = false;
    // The component's live revision (the CAS value) and its customer-supplied flag. On failure the
    // BOM line's embedded revision stands in; the server's 409 still guards a stale one.
    api
      .getPart(componentId)
      .then(data => !cancelled && setComponent(data))
      .catch(() => undefined);
    return () => {
      cancelled = true;
    };
  }, [active, componentId, componentReload]);

  useEffect(() => {
    if (!active || !componentId) return;
    let cancelled = false;
    const unitEcos = api.getECOs({ part_id: unitPartId });
    const componentEcos = api.getECOs({ part_id: componentId });
    Promise.allSettled([unitEcos, componentEcos]).then(results => {
      if (cancelled) return;
      const merged = new Map<number, PartEcoSummary>();
      results.forEach(result => {
        if (result.status === 'fulfilled' && Array.isArray(result.value)) {
          (result.value as PartEcoSummary[]).forEach(eco => merged.set(eco.id, eco));
        }
      });
      setEcos(Array.from(merged.values()).sort((a, b) => a.eco_number.localeCompare(b.eco_number)));
    });
    if (canUploadDocuments) {
      api
        .getDocumentTypes()
        .then(types => !cancelled && setDocumentTypes(Array.isArray(types) ? types : []))
        .catch(() => !cancelled && setDocumentTypes([]));
    }
    return () => {
      cancelled = true;
    };
  }, [active, componentId, unitPartId, canUploadDocuments]);

  useEffect(() => {
    if (!active || !componentId) return;
    let cancelled = false;
    setWhereUsedError(false);
    api
      .getPartWhereUsed(componentId)
      .then(data => !cancelled && setWhereUsed(data.used_in ?? []))
      .catch(() => {
        if (cancelled) return;
        setWhereUsed(null);
        setWhereUsedError(true);
      });
    return () => {
      cancelled = true;
    };
  }, [active, componentId, whereUsedReload]);

  const loadDocuments = useCallback(async () => {
    if (!componentId || !canViewDocuments) return;
    try {
      const rows = await api.getDocuments({ part_id: componentId, latest_only: true, limit: DOCUMENT_LIMIT });
      setDocuments(Array.isArray(rows) ? (rows as BomChangeDocument[]) : []);
      setDocumentsError(false);
    } catch {
      setDocumentsError(true);
    }
  }, [componentId, canViewDocuments]);

  useEffect(() => {
    if (active) void loadDocuments();
  }, [active, loadDocuments]);

  // A blank legacy revision reads as 'A' -- what the server's CAS and the revision writer both use.
  const currentRevision = (component?.revision ?? item?.component_part?.revision ?? '').trim() || 'A';
  const customerSupplied = item?.sourcing === 'customer_supplied' || component?.customer_supplied === true;
  const isSubAssembly = item?.component_part?.has_bom === true;
  const canBump = !customerSupplied && !!item && item.component_part_id !== unitPartId;
  // The component's carry preview, read only while a bump is ticked (and re-read after a 409).
  const carryPreview = useRevisionCarryPreview(componentId, active && bump && canBump, componentReload);

  /** Every OTHER unit (parent) this component is on, once each. */
  const otherUnits = useMemo(() => {
    const seen = new Map<number, PartWhereUsedRow>();
    (whereUsed ?? []).forEach(row => {
      if (row.parent_part_id !== unitPartId && !seen.has(row.parent_part_id)) seen.set(row.parent_part_id, row);
    });
    return Array.from(seen.values());
  }, [whereUsed, unitPartId]);

  // A confirmation covers exactly the units the user saw: a reload that changes the set clears it,
  // so an assembly that started using the component since cannot ride on an earlier tick.
  const otherUnitsKey = otherUnits.map(row => row.parent_part_id).join(',');
  useEffect(() => {
    setSharedConfirmed(false);
  }, [otherUnitsKey]);

  /** After the server refuses the bump (409: stale revision or an unconfirmed unit), re-read both. */
  const refreshAfterConflict = useCallback(() => {
    setComponentReload(n => n + 1);
    setWhereUsedReload(n => n + 1);
  }, []);

  const toggleBump = (next: boolean) => {
    setBump(next);
    if (next && !newRevision.trim()) setNewRevision(prefillComponentRevision(currentRevision));
    if (!next) setSharedConfirmed(false);
  };

  const trimmedRevision = newRevision.trim();
  const trimmedReason = bumpReason.trim();

  /** Why the bump cannot be sent yet, or '' when it can (or no bump is asked for). */
  let bumpBlocker = '';
  if (bump) {
    if (!canBump) bumpBlocker = 'This component cannot be moved to a new revision here.';
    else if (whereUsedError) bumpBlocker = 'Where-used could not be loaded; the bump needs it confirmed.';
    else if (whereUsed === null) bumpBlocker = 'Loading where-used…';
    else if (!PART_REVISION_LABEL.test(trimmedRevision)) bumpBlocker = 'New revision: 1-5 letters or digits.';
    else if (trimmedRevision.toUpperCase() === currentRevision.trim().toUpperCase())
      bumpBlocker = 'The new revision must differ from the current one.';
    else if (!trimmedReason) bumpBlocker = 'Give a reason for the new revision.';
    else if (otherUnits.length > 0 && !sharedConfirmed) bumpBlocker = 'Confirm the other units that use it.';
  }

  const bumpPayload: PartChangeComponentBump | null =
    bump && !bumpBlocker
      ? {
          new_revision: trimmedRevision,
          reason: trimmedReason,
          expected_current_revision: currentRevision,
          confirm_used_on_part_ids: otherUnits.map(row => row.parent_part_id),
        }
      : null;

  const onUploaded = (saved: DocumentUploadResult) => {
    if (saved && typeof saved.id === 'number') {
      setUploadedDocument({
        id: saved.id,
        document_number: saved.document_number,
        revision: saved.revision,
        title: saved.title,
        document_type: typeof saved.document_type === 'string' ? saved.document_type : 'other',
      });
      setDocumentId(String(saved.id));
    }
    void loadDocuments();
  };

  /** The sub-assembly BOM copy is offered (bump on a sub-assembly, by a user who may copy). */
  const copyBomOffered = bump && isSubAssembly && canCopyBom;
  /**
   * The follow-up BOM copy to send after the change saves, or null. Built from the same values as
   * the bump it follows; `expected_revision` is the bump label (the server compares it upper-cased).
   */
  const bomCopyRequest =
    bumpPayload && copyBomOffered && copyBom && item
      ? {
          componentPartId: item.component_part_id,
          partNumber: item.component_part?.part_number ?? `Part ${item.component_part_id}`,
          label: bumpPayload.new_revision.trim().toUpperCase(),
          // The bump reason may already use the whole limit; the prefix must not push it over (422).
          reason: `Copied with revision change: ${bumpPayload.reason}`.slice(0, BOM_COPY_REASON_MAX_LENGTH),
        }
      : null;

  const isDirty = active && (documentId !== '' || ecoId !== '' || bump);

  return {
    active,
    item,
    component,
    currentRevision,
    customerSupplied,
    isSubAssembly,
    canBump,
    whereUsed,
    whereUsedError,
    retryWhereUsed: () => setWhereUsedReload(n => n + 1),
    refreshAfterConflict,
    otherUnits,
    documents,
    documentsError,
    uploadedDocument,
    documentTypes,
    ecos,
    documentId,
    setDocumentId,
    ecoId,
    setEcoId,
    showAllEcos,
    setShowAllEcos,
    bump,
    toggleBump,
    newRevision,
    setNewRevision,
    bumpReason,
    setBumpReason,
    sharedConfirmed,
    setSharedConfirmed,
    canCopyBom,
    copyBom,
    setCopyBom,
    copyBomOffered,
    bomCopyRequest,
    uploadOpen,
    setUploadOpen,
    uploadBusy,
    setUploadBusy,
    onUploaded,
    canViewDocuments,
    canUploadDocuments,
    bumpBlocker,
    bumpPayload,
    carryPreview,
    isDirty,
  };
}

export type BomItemChangeState = ReturnType<typeof useBomItemChange>;

/** The locked line header: find #, component part number, name and its current revision. */
export function BomItemHeader({ state }: { state: BomItemChangeState }) {
  const { item } = state;
  if (!item) return null;
  const find = item.find_number || String(item.item_number);
  return (
    <div className="rounded-sm border border-slate-700 bg-fd-sunken px-3 py-2 text-sm" aria-label="BOM item">
      <div className="text-xs uppercase tracking-wide text-slate-500">Item</div>
      <div className="mt-0.5 flex flex-wrap items-baseline gap-x-3 gap-y-1">
        <span className="font-semibold tabular-nums text-white">{find}</span>
        <span className="tabular-nums text-slate-100">
          {item.component_part?.part_number ?? `Part ${item.component_part_id}`}
        </span>
        {item.component_part?.name && <span className="text-slate-400">{item.component_part.name}</span>}
        <span className="tabular-nums text-slate-300" data-testid="component-current-revision">
          Rev {state.currentRevision || '—'}
        </span>
        {item.splice_group && <span className="text-xs text-slate-500">Splice {item.splice_group} piece</span>}
      </div>
    </div>
  );
}

/** Where else the component is used — information, and the confirmation a bump needs. */
function SharedComponentNotice({ state }: { state: BomItemChangeState }) {
  if (state.whereUsedError) {
    return (
      <div role="alert" className="flex items-center justify-between gap-2 text-xs text-fd-amber">
        <span>Could not load where this drawing is used.</span>
        <Button variant="ghost" size="sm" type="button" onClick={state.retryWhereUsed}>
          Retry
        </Button>
      </div>
    );
  }
  if (state.otherUnits.length === 0) return null;
  return (
    <div className="rounded-sm border border-fd-amber/30 bg-fd-amber/10 px-3 py-2 text-xs text-fd-amber">
      <p>This drawing is also used on:</p>
      <ul className="mt-1 space-y-0.5" aria-label="Other units using this component">
        {state.otherUnits.map(row => (
          <li key={row.parent_part_id} className="tabular-nums text-slate-200">
            {row.parent_part_number}
            {row.parent_part_revision ? ` · Rev ${row.parent_part_revision}` : ''}
            {row.find_number ? ` · item ${row.find_number}` : ''}
          </li>
        ))}
      </ul>
    </div>
  );
}

export function BomItemChangeFields({ state, disabled }: { state: BomItemChangeState; disabled: boolean }) {
  const { item } = state;

  const documentOptions = useMemo(() => {
    const rows = [...state.documents];
    if (state.uploadedDocument && !rows.some(row => row.id === state.uploadedDocument!.id)) {
      rows.unshift(state.uploadedDocument);
    }
    return rows.map(row => ({
      value: String(row.id),
      label: `${row.document_number} · ${row.title}`,
      hint: `Rev ${row.revision} · ${documentTypeLabel(row.document_type)}`,
    }));
  }, [state.documents, state.uploadedDocument]);

  const ecoOptions = useMemo(
    () =>
      state.ecos.filter(
        eco => state.showAllEcos || !TERMINAL_ECO_STATUSES.has(eco.status) || String(eco.id) === state.ecoId
      ),
    [state.ecos, state.showAllEcos, state.ecoId]
  );

  if (!item) return null;
  const partNumber = item.component_part?.part_number ?? `Part ${item.component_part_id}`;

  return (
    <div className="space-y-3">
      <SharedComponentNotice state={state} />

      {state.canViewDocuments && (
        <FormField
          label="Document"
          help={
            state.documentsError
              ? 'Could not load the documents for this component.'
              : `The CAD / drawing of ${partNumber} the change concerns. Optional.`
          }
        >
          {field => (
            <div className="flex items-start gap-2">
              <div className="min-w-0 flex-1">
                <ComboBox
                  id={field.id}
                  ariaDescribedBy={field['aria-describedby']}
                  options={documentOptions}
                  value={state.documentId}
                  onChange={state.setDocumentId}
                  emptyOptionLabel="No document"
                  placeholder="Search by number or title…"
                  noResultsLabel="No document matches"
                  disabled={disabled}
                />
              </div>
              {state.canUploadDocuments && (
                <Button
                  variant="secondary"
                  size="sm"
                  type="button"
                  disabled={disabled || state.uploadBusy}
                  onClick={() => state.setUploadOpen(true)}
                >
                  Upload new
                </Button>
              )}
            </div>
          )}
        </FormField>
      )}

      <FormField label="ECO" help="Optional: the engineering change order behind it (this unit's or the component's).">
        {field => (
          <div className="flex items-center gap-3">
            <select
              {...field}
              className="input flex-1"
              value={state.ecoId}
              onChange={e => state.setEcoId(e.target.value)}
              disabled={disabled}
            >
              <option value="">No ECO</option>
              {ecoOptions.map(eco => (
                <option key={eco.id} value={String(eco.id)}>
                  {eco.eco_number} · {eco.title} · {eco.status.replace(/_/g, ' ')}
                </option>
              ))}
            </select>
            <label className="flex items-center gap-1.5 whitespace-nowrap text-xs text-slate-400">
              <input
                type="checkbox"
                checked={state.showAllEcos}
                onChange={e => state.setShowAllEcos(e.target.checked)}
              />
              Show closed
            </label>
          </div>
        )}
      </FormField>

      {state.customerSupplied ? (
        <p className="text-xs text-slate-400">
          {partNumber} is customer-supplied: its revision is the customer&apos;s, so it is not moved from here.
        </p>
      ) : (
        state.canBump && (
          <fieldset className="space-y-3 rounded-sm border border-slate-700 px-3 py-2">
            <legend className="px-1 text-xs uppercase tracking-wide text-slate-500">Component revision</legend>
            <label className="flex items-center gap-2 text-sm text-slate-200">
              <input
                type="checkbox"
                checked={state.bump}
                onChange={e => state.toggleBump(e.target.checked)}
                disabled={disabled}
              />
              Also move {partNumber} to a new revision
            </label>
            {state.bump && (
              <>
                {state.copyBomOffered ? (
                  <label className="flex items-start gap-2 text-sm text-slate-200">
                    <input
                      type="checkbox"
                      className="mt-0.5"
                      checked={state.copyBom}
                      onChange={e => state.setCopyBom(e.target.checked)}
                      disabled={disabled}
                    />
                    <span>
                      Also copy {partNumber}&apos;s active BOM to the new revision (as a draft)
                      <span className="block text-xs text-slate-400">
                        Sent after the change is saved. The current BOM stays active until the copy is released and
                        activated; work orders are not changed.
                      </span>
                    </span>
                  </label>
                ) : (
                  state.isSubAssembly && (
                    <p role="note" className="text-xs text-fd-amber" data-testid="sub-assembly-bom-warning">
                      {partNumber} is a sub-assembly with its own BOM. The new revision does not create a new BOM.
                      {!state.canCopyBom && (
                        <> A supervisor or manager can copy its BOM from the part&apos;s BOM tab.</>
                      )}
                    </p>
                  )
                )}
                <div className="grid grid-cols-1 gap-3 sm:grid-cols-2">
                  <FormField
                    label="New revision"
                    required
                    help={`Now Rev ${state.currentRevision || '—'}. 1-5 letters or digits, not used before.`}
                  >
                    {field => (
                      <input
                        {...field}
                        className="input tabular-nums"
                        maxLength={5}
                        value={state.newRevision}
                        onChange={e => state.setNewRevision(e.target.value)}
                        autoComplete="off"
                        disabled={disabled}
                      />
                    )}
                  </FormField>
                  <FormField label="Revision reason" required help="Recorded on the component's revision history.">
                    {field => (
                      <input
                        {...field}
                        className="input"
                        maxLength={2000}
                        value={state.bumpReason}
                        onChange={e => state.setBumpReason(e.target.value)}
                        autoComplete="off"
                        disabled={disabled}
                      />
                    )}
                  </FormField>
                </div>
                {state.otherUnits.length > 0 && (
                  <label className="flex items-start gap-2 text-sm text-slate-200">
                    <input
                      type="checkbox"
                      className="mt-0.5"
                      checked={state.sharedConfirmed}
                      onChange={e => state.setSharedConfirmed(e.target.checked)}
                      disabled={disabled}
                    />
                    <span>
                      I confirm the new revision applies to {partNumber} on all {state.otherUnits.length + 1} units
                      listed above.
                    </span>
                  </label>
                )}
                <RevisionCarryDisclosure
                  state={state.carryPreview}
                  partNumber={partNumber}
                  newRevision={state.newRevision}
                />
                {state.bumpBlocker && (
                  <p className="text-xs text-slate-400" data-testid="bump-blocker">
                    {state.bumpBlocker}
                  </p>
                )}
              </>
            )}
          </fieldset>
        )
      )}
    </div>
  );
}

/**
 * The stacked "Upload new" form, locked to the component. Render it OUTSIDE the change form: a
 * portal still bubbles React events through its React parent, so an upload submitted from inside
 * the change form would submit the change too.
 */
export function BomItemUploadModal({ state }: { state: BomItemChangeState }) {
  const { item } = state;
  if (!item || !state.canUploadDocuments || !state.canViewDocuments) return null;
  const partNumber = item.component_part?.part_number ?? `Part ${item.component_part_id}`;
  return (
    <DocumentUploadModal
      key={item.component_part_id}
      open={state.uploadOpen}
      onClose={() => state.setUploadOpen(false)}
      parts={[{ id: item.component_part_id, part_number: partNumber, name: item.component_part?.name ?? '' }]}
      documentTypes={state.documentTypes}
      lockedPartId={item.component_part_id}
      onUploaded={state.onUploaded}
      onBusyChange={state.setUploadBusy}
    />
  );
}
