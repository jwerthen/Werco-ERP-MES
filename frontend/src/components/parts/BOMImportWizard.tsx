import React, { useEffect, useMemo, useState } from 'react';
import { useNavigate } from 'react-router-dom';
import api from '../../services/api';
import {
  BOMSourcing,
  BOM_SOURCING_LABELS,
  ImportAssembly,
  ImportCommitRequest,
  ImportCommitResponse,
  ImportItem,
  ImportPreview,
  ImportReusedPart,
} from '../../types/engineering';
import type { CustomerNameOption } from '../../types/api';
import { normalizeSourcingCell } from '../../utils/bomSourcing';
import {
  isSharedNumberLine,
  parseLineCell,
  splicePrefix,
  unitComponentPartNumber,
  unitDefaultItemType,
  unitNumberingProblems,
} from '../../utils/unitSetupNumbering';
import { Modal } from '../ui/Modal';
import { useToast } from '../ui/Toast';
import { FormField } from '../ui/FormField';
import { ComboBox } from '../ui/ComboBox';
import useUnsavedChanges from '../../hooks/useUnsavedChanges';
import { ArrowUturnLeftIcon, TrashIcon, XMarkIcon } from '@heroicons/react/24/outline';

interface Props {
  onComplete: () => Promise<void>;
  onClose: () => void;
}

type Step = 'upload' | 'preview';
type RemovedImportItem = { item: ImportItem; index: number };

const COLUMN_FIELDS = [
  { key: 'line_number', label: 'Line #' },
  { key: 'part_number', label: 'Part #' },
  { key: 'name', label: 'Name' },
  { key: 'description', label: 'Description' },
  { key: 'material', label: 'Material' },
  { key: 'quantity', label: 'Qty' },
  { key: 'unit_of_measure', label: 'UOM' },
  { key: 'item_type', label: 'Item Type' },
  { key: 'line_type', label: 'Line Type' },
  { key: 'find_number', label: 'Find #' },
  { key: 'sourcing', label: 'Sourcing' },
  { key: 'splice_group', label: 'Splice Group' },
];

/**
 * Items for the commit body. With Unit Setup off the rows go as reviewed, minus
 * `customer_supplied` — the one per-item key that switches the server into
 * unit-setup mode (owner decision D7 allows it on that path only) — so an
 * old-shape preview commits the exact pre-PR-4b body. With it
 * on, a blank item type is sent as `unitDefaultItemType` — what the table shows,
 * and the server's own unit-setup default: BUY for hardware / consumable,
 * customer-supplied and outsourced lines, MAKE otherwise (a drawing BOM is fab
 * work unless a row says otherwise; blank → BUY made every cut part PURCHASED).
 */
export function buildCommitItems(items: ImportItem[], unitSetup: boolean): ImportItem[] {
  if (!unitSetup) {
    return items.map(item => {
      const legacy: ImportItem = { ...item };
      delete legacy.customer_supplied;
      return legacy;
    });
  }
  return items.map(item => ({ ...item, item_type: unitDefaultItemType(item) }));
}

/**
 * Turn the raw spreadsheet grid into review rows under a column mapping. The
 * mapping itself comes from the server's `suggested_mapping` (`bom.py::
 * _suggest_mapping`); this is its row-reading twin and must read the cells the
 * way `_items_from_table` does:
 *   - only a whole number is a line sequence; `18a` / `29-2` is the item number
 *     AS PRINTED and lands in the find # (`parseInt` used to truncate it to 18 /
 *     29 and renumber the row);
 *   - a PART NAME column feeds `name`, never the part number or description.
 */
export function buildItemsFromRaw(rawRows: string[][], mapping: Record<string, number | null>): ImportItem[] {
  const items: ImportItem[] = [];
  let nextLine = 10;
  rawRows.forEach(row => {
    const hasData = row.some(cell => (cell || '').toString().trim() !== '');
    if (!hasData) return;
    const getVal = (field: string) => {
      const idx = mapping[field];
      if (idx === null || idx === undefined || idx >= row.length) return '';
      return (row[idx] || '').toString().trim();
    };
    const line = parseLineCell(getVal('line_number'));
    const lineNumber = line.lineNumber ?? nextLine;
    nextLine = lineNumber + 10;
    const quantityVal = getVal('quantity');
    const quantity = quantityVal ? parseFloat(quantityVal) : 1;
    items.push({
      line_number: lineNumber,
      part_number: getVal('part_number') || undefined,
      name: getVal('name') || undefined,
      description: getVal('description') || undefined,
      material: getVal('material') || undefined,
      quantity: isNaN(quantity) || quantity <= 0 ? 1 : quantity,
      unit_of_measure: getVal('unit_of_measure') || undefined,
      item_type: getVal('item_type') || undefined,
      line_type: (getVal('line_type') as ImportItem['line_type']) || undefined,
      find_number: getVal('find_number') || line.findNumber || undefined,
      sourcing: normalizeSourcingCell(getVal('sourcing')),
      splice_group: getVal('splice_group') || undefined,
    });
  });
  return items;
}

export function BOMImportWizard({ onComplete, onClose }: Props) {
  const navigate = useNavigate();
  const { showToast } = useToast();

  const [step, setStep] = useState<Step>('upload');
  const [file, setFile] = useState<File | null>(null);
  const [createMissingParts, setCreateMissingParts] = useState(true);
  const [loading, setLoading] = useState(false);

  // Preview state
  const [preview, setPreview] = useState<ImportPreview | null>(null);
  const [warnings, setWarnings] = useState<string[]>([]);
  const [columnMap, setColumnMap] = useState<Record<string, number | null>>({});
  const [derivedItems, setDerivedItems] = useState<ImportItem[]>([]);
  const [removedItems, setRemovedItems] = useState<RemovedImportItem[]>([]);

  // Unit Setup (PR 4b). Off = the legacy import, byte-identical payload.
  const [unitSetup, setUnitSetup] = useState(false);
  const [componentRevision, setComponentRevision] = useState('');
  const [reconcileExisting, setReconcileExisting] = useState(false);
  const [customerOptions, setCustomerOptions] = useState<CustomerNameOption[] | null>(null);
  // The last dry run, keyed by the exact body it checked. Create in Unit Setup
  // mode is allowed only while that key still matches the current body: any edit
  // after the check makes the listed reuses and conflicts stale.
  const [plan, setPlan] = useState<{ key: string; result: ImportCommitResponse } | null>(null);
  const [checking, setChecking] = useState(false);

  // Customers load only once Unit Setup is switched on: the legacy import never
  // links a customer and should not pay for (or fail on) the list.
  useEffect(() => {
    if (!unitSetup || customerOptions !== null) return;
    let cancelled = false;
    api
      .getCustomerNames()
      .then(customers => {
        if (cancelled) return;
        setCustomerOptions([...customers].sort((a, b) => a.name.localeCompare(b.name)));
      })
      .catch(() => {
        if (cancelled) return;
        setCustomerOptions([]);
        showToast('error', 'Could not load customers');
      });
    return () => {
      cancelled = true;
    };
  }, [unitSetup, customerOptions, showToast]);

  // ── Helpers ──────────────────────────────────────────────────────────

  // ── Actions ──────────────────────────────────────────────────────────

  const handlePreview = async (e: React.FormEvent) => {
    e.preventDefault();
    if (!file) return;
    setLoading(true);
    try {
      const formData = new FormData();
      formData.append('file', file);
      const result = await api.previewBOMImport(formData);
      setPreview(result);
      setWarnings(result.warnings || []);
      if (result.raw_columns?.length && result.raw_rows) {
        const mapping = result.suggested_mapping || {};
        setColumnMap(mapping);
        setDerivedItems(buildItemsFromRaw(result.raw_rows, mapping));
      } else {
        setDerivedItems(result.items || []);
      }
      setRemovedItems([]);
      setStep('preview');
    } catch (err: any) {
      showToast('error', err.response?.data?.detail || 'Failed to generate preview');
    } finally {
      setLoading(false);
    }
  };

  const updateAssembly = (field: keyof ImportAssembly, value: string | number | null) => {
    if (!preview) return;
    setPreview({ ...preview, assembly: { ...preview.assembly, [field]: value } });
  };

  // Sourcing and the customer-supplied flag are two views of one choice: the
  // server refuses 422 a customer_supplied line whose part is not flagged (and
  // the reverse), and an outsourced line must be BUY. Keep them consistent here
  // so the table cannot build a row the server is certain to refuse.
  const setRowSourcing = (index: number, sourcing: BOMSourcing | undefined) => {
    const patch: Partial<ImportItem> = { sourcing };
    if (sourcing === 'customer_supplied') {
      patch.item_type = 'buy';
      patch.customer_supplied = true;
    } else {
      patch.customer_supplied = false;
      if (sourcing === 'outsourced') patch.item_type = 'buy';
    }
    updateDerivedItem(index, patch);
  };

  const setRowCustomerSupplied = (index: number, checked: boolean) => {
    const current = derivedItems[index];
    if (checked) {
      setRowSourcing(index, 'customer_supplied');
    } else {
      updateDerivedItem(index, {
        customer_supplied: false,
        sourcing: current?.sourcing === 'customer_supplied' ? undefined : current?.sourcing,
      });
    }
  };

  const handleColumnMapChange = (field: string, value: string) => {
    if (!preview?.raw_columns || !preview.raw_rows) return;
    const idx = value === '' ? null : parseInt(value);
    const nextMap = { ...columnMap, [field]: idx };
    setColumnMap(nextMap);
    setDerivedItems(buildItemsFromRaw(preview.raw_rows, nextMap));
    setRemovedItems([]);
  };

  const updateDerivedItem = (index: number, patch: Partial<ImportItem>) => {
    setDerivedItems(items => items.map((item, idx) => (idx === index ? { ...item, ...patch } : item)));
  };

  const removeDerivedItem = (index: number) => {
    const item = derivedItems[index];
    if (!item) return;
    setDerivedItems(items => items.filter((_, idx) => idx !== index));
    setRemovedItems(items => [{ item, index }, ...items]);
  };

  const restoreLastRemovedItem = () => {
    const lastRemoved = removedItems[0];
    if (!lastRemoved) return;
    setDerivedItems(items => {
      const next = [...items];
      next.splice(Math.min(lastRemoved.index, next.length), 0, lastRemoved.item);
      return next;
    });
    setRemovedItems(items => items.slice(1));
  };

  /**
   * The commit body. Unit Setup off = the legacy body key for key (no customer
   * link, no unit-only fields, no dry_run), so the old import is byte-identical
   * on the wire. Unit Setup on = numbering, component revision, reconcile.
   */
  const buildRequest = (dryRun: boolean): ImportCommitRequest => {
    if (!preview) throw new Error('No preview');
    if (!unitSetup) {
      const assembly: ImportAssembly = { ...preview.assembly };
      delete assembly.customer_id;
      return {
        document_type: preview.document_type,
        assembly,
        items: buildCommitItems(derivedItems, false),
        create_missing_parts: createMissingParts,
      };
    }
    const request: ImportCommitRequest = {
      document_type: preview.document_type,
      assembly: preview.assembly,
      items: buildCommitItems(derivedItems, true),
      create_missing_parts: createMissingParts,
      unit_setup: true,
      number_components_from_drawing: true,
      component_revision: componentRevision.trim() || preview.assembly.revision || undefined,
      reconcile_existing_draft: reconcileExisting,
    };
    if (dryRun) request.dry_run = true;
    return request;
  };

  const handleCheckPlan = async () => {
    if (!preview) return;
    if (numberingProblems.length > 0) {
      showToast('error', numberingProblems[0]);
      return;
    }
    setChecking(true);
    try {
      const result = await api.commitBOMImport(buildRequest(true));
      setPlan({ key: planKey, result });
    } catch (err: any) {
      setPlan(null);
      showToast('error', err.response?.data?.detail || 'Failed to check existing parts');
    } finally {
      setChecking(false);
    }
  };

  const handleCommit = async () => {
    if (!preview) return;
    if (preview.document_type === 'bom' && derivedItems.length === 0) {
      showToast('error', 'Add at least one BOM line before creating');
      return;
    }
    if (unitSetup && numberingProblems.length > 0) {
      showToast('error', numberingProblems[0]);
      return;
    }
    if (unitSetup && preview.document_type === 'bom' && !planIsCurrent) {
      showToast('error', 'Check existing parts again: the import changed since the last check.');
      return;
    }
    setLoading(true);
    try {
      const request = buildRequest(false);
      const result = await api.commitBOMImport(request);
      markSaved();
      // The SECOND surface for the same commit endpoint (Parts → BOM tab), and
      // it owes the planner what the BOM page's copy owes them: `warning`
      // (role="alert") rather than `info` (role="status"), because every
      // sentence here reports an import that SUCCEEDED without doing everything
      // asked — including the parent part that could NOT be reclassified as an
      // assembly while unfinished work orders tie it as material. A bare COUNT is the
      // other half of that gap: it says something was left undone and never says
      // what, so the sentences are quoted here the same way.
      if (result.warnings?.length) {
        showToast('warning', `Import completed with warnings:\n- ${result.warnings.join('\n- ')}`);
      } else {
        showToast('success', 'Import completed');
      }
      await onComplete();
      if (result.bom_id) {
        // Navigate to the part's BOM tab
        const bom = await api.getBOM(result.bom_id);
        if (bom?.part_id) {
          navigate(`/parts/${bom.part_id}?tab=bom`);
        }
      }
    } catch (err: any) {
      showToast('error', err.response?.data?.detail || 'Failed to import');
    } finally {
      setLoading(false);
    }
  };

  const displayItems = derivedItems;
  const drawing = preview?.assembly.drawing_number;
  const selectedCustomerId = preview?.assembly.customer_id ?? null;

  const numberingProblems = useMemo(
    () =>
      unitSetup && preview?.document_type === 'bom'
        ? unitNumberingProblems(drawing, derivedItems, { reconcile: reconcileExisting })
        : [],
    [unitSetup, preview?.document_type, drawing, derivedItems, reconcileExisting]
  );

  // Identity of the body a dry run checked; '' outside Unit Setup.
  const planKey = unitSetup && preview ? JSON.stringify(buildRequest(false)) : '';
  const planIsCurrent = !!plan && plan.key === planKey;
  const reusedParts: ImportReusedPart[] = planIsCurrent ? plan!.result.reused_parts || [] : [];
  const conflicts = reusedParts.filter(part => !!part.conflict);

  const customerComboOptions = useMemo(
    () => (customerOptions || []).map(customer => ({ value: String(customer.id), label: customer.name })),
    [customerOptions]
  );

  // Unsaved-progress guard: a chosen file or a parsed/edited preview (column
  // remapping, line edits/removals) is real work — every close path (Cancel,
  // header X, Escape, backdrop) prompts before discarding it, and beforeunload
  // is covered while dirty. A successful commit closes through the host's
  // onComplete, never through requestClose, so finishing never prompts.
  const isDirty = file !== null || step === 'preview';
  const { confirmDiscard, markSaved } = useUnsavedChanges(isDirty);
  const requestClose = () => {
    if (!confirmDiscard()) return;
    onClose();
  };

  // ── Render ───────────────────────────────────────────────────────────

  return (
    <Modal open onClose={requestClose} size={step === 'preview' ? '6xl' : 'lg'} padded={false} scroll={false}>
      <div className="flex flex-col max-h-[90vh]">
        {/* Header */}
        <div className="flex items-center justify-between px-6 py-4 border-b">
          <div>
            <h3 className="text-lg font-semibold">{step === 'upload' ? 'Import BOM / Drawing' : 'Review Import'}</h3>
            {step === 'preview' && preview && (
              <p className="text-sm text-slate-400">
                {preview.document_type === 'bom' ? 'Assembly BOM' : 'Single Part'}
                {preview.extraction_confidence && ` · Confidence: ${preview.extraction_confidence}`}
              </p>
            )}
          </div>
          <button onClick={requestClose} className="text-slate-400 hover:text-slate-200" aria-label="Close">
            <XMarkIcon className="h-5 w-5" />
          </button>
        </div>

        {/* Body */}
        <div className="flex-1 overflow-y-auto px-6 py-4">
          {step === 'upload' && (
            <form onSubmit={handlePreview} id="upload-form" className="space-y-4">
              <FormField label="PDF, Word, or Excel Document">
                {field => (
                  <input
                    {...field}
                    type="file"
                    accept=".pdf,.doc,.docx,.xlsx,.xls"
                    onChange={e => setFile(e.target.files?.[0] || null)}
                    className="input"
                    required
                  />
                )}
              </FormField>
              <label className="flex items-center gap-2">
                <input
                  type="checkbox"
                  checked={createMissingParts}
                  onChange={e => setCreateMissingParts(e.target.checked)}
                  className="rounded border-slate-600 text-werco-navy-400"
                  aria-label="Create missing parts automatically"
                />
                <span className="text-sm">Create missing parts automatically</span>
              </label>
            </form>
          )}

          {step === 'preview' && preview && (
            <div className="space-y-4">
              {warnings.length > 0 && (
                <div className="bg-amber-500/10 border border-amber-500/30 rounded-lg p-3 text-sm text-amber-300">
                  {warnings.map((w, i) => (
                    <div key={i}>{w}</div>
                  ))}
                </div>
              )}

              {/* Assembly Info */}
              <div className="grid grid-cols-1 md:grid-cols-3 gap-3">
                <FormField label="Part Number">
                  {field => (
                    <input
                      {...field}
                      className="input"
                      value={preview.assembly.part_number || ''}
                      onChange={e => updateAssembly('part_number', e.target.value)}
                    />
                  )}
                </FormField>
                <FormField label="Revision">
                  {field => (
                    <input
                      {...field}
                      className="input"
                      value={preview.assembly.revision || ''}
                      onChange={e => updateAssembly('revision', e.target.value)}
                    />
                  )}
                </FormField>
                <FormField label="Part Type">
                  {field => (
                    <select
                      {...field}
                      className="input"
                      value={preview.assembly.part_type || 'assembly'}
                      onChange={e => updateAssembly('part_type', e.target.value)}
                    >
                      <option value="manufactured">Manufactured</option>
                      <option value="assembly">Assembly</option>
                      <option value="purchased">Purchased</option>
                      <option value="raw_material">Raw Material</option>
                      <option value="hardware">Hardware</option>
                      <option value="consumable">Consumable</option>
                    </select>
                  )}
                </FormField>
                <FormField label="Name" className="md:col-span-2">
                  {field => (
                    <input
                      {...field}
                      className="input"
                      value={preview.assembly.name || ''}
                      onChange={e => updateAssembly('name', e.target.value)}
                    />
                  )}
                </FormField>
                <FormField label="Drawing #">
                  {field => (
                    <input
                      {...field}
                      className="input"
                      value={preview.assembly.drawing_number || ''}
                      onChange={e => updateAssembly('drawing_number', e.target.value)}
                    />
                  )}
                </FormField>
              </div>

              {/* Unit Setup */}
              {preview.document_type === 'bom' && (
                <div className="border border-slate-700 bg-fd-panel p-3 space-y-3">
                  <label className="flex items-start gap-2">
                    <input
                      type="checkbox"
                      checked={unitSetup}
                      onChange={e => setUnitSetup(e.target.checked)}
                      className="mt-0.5 rounded border-slate-600 text-werco-navy-400"
                      aria-label="Number components {drawing}-{find#}"
                    />
                    <span className="text-sm">
                      <span className="font-medium">Number components {'{drawing}-{find#}'}</span>
                      <span className="block text-xs text-slate-400">
                        Unit Setup: each fabricated part becomes{' '}
                        {drawing ? `${drawing}-<find #>` : '<drawing #>-<find #>'}. Hardware keeps a shared Werco
                        number. Existing parts are reused, never changed. The BOM is created as a draft.
                      </span>
                    </span>
                  </label>
                  {unitSetup && (
                    <div className="grid grid-cols-1 md:grid-cols-3 gap-3">
                      <FormField label="Customer" help="Links the unit and its new parts to this customer.">
                        {field => (
                          <ComboBox
                            id={field.id}
                            ariaDescribedBy={field['aria-describedby']}
                            options={customerComboOptions}
                            value={selectedCustomerId ? String(selectedCustomerId) : ''}
                            onChange={value => updateAssembly('customer_id', value ? Number(value) : null)}
                            emptyOptionLabel="No customer"
                            placeholder={customerOptions === null ? 'Loading customers…' : 'Search customers'}
                            noResultsLabel="No matching customers"
                            className="input"
                          />
                        )}
                      </FormField>
                      <FormField label="Component revision" help={'For new parts only. "0" is valid.'}>
                        {field => (
                          <input
                            {...field}
                            className="input"
                            value={componentRevision}
                            placeholder={preview.assembly.revision || 'Same as assembly'}
                            onChange={e => setComponentRevision(e.target.value)}
                          />
                        )}
                      </FormField>
                      <label className="flex items-start gap-2 md:pt-6">
                        <input
                          type="checkbox"
                          checked={reconcileExisting}
                          onChange={e => setReconcileExisting(e.target.checked)}
                          className="mt-0.5 rounded border-slate-600 text-werco-navy-400"
                          aria-label="Add new find numbers to the existing draft BOM"
                        />
                        <span className="text-sm">
                          Add new find #s to the existing draft BOM
                          <span className="block text-xs text-slate-400">
                            Lines already on it are reported, never edited or removed. A released BOM is refused.
                          </span>
                        </span>
                      </label>
                    </div>
                  )}
                  {numberingProblems.length > 0 && (
                    <div role="alert" className="border border-red-500/40 bg-red-500/10 px-3 py-2 text-sm text-red-300">
                      <p className="font-medium">Fix before Create:</p>
                      <ul className="list-disc pl-5">
                        {numberingProblems.map(problem => (
                          <li key={problem}>{problem}</li>
                        ))}
                      </ul>
                    </div>
                  )}
                </div>
              )}

              {/* Unit Setup plan: existing parts that will be reused, checked by a dry run */}
              {unitSetup && preview.document_type === 'bom' && (
                <div className="border border-slate-700 p-3 space-y-2" data-testid="unit-setup-plan">
                  {!plan ? (
                    <p className="text-sm text-slate-400">
                      Check existing parts before Create: it lists every part the import would reuse instead of
                      creating.
                    </p>
                  ) : !planIsCurrent ? (
                    <p className="text-sm text-amber-300">
                      The import changed since the last check. Check existing parts again.
                    </p>
                  ) : (
                    <>
                      <p className="text-sm font-medium text-slate-300">
                        {reusedParts.length === 0
                          ? 'No existing parts will be reused: every part is new.'
                          : `${reusedParts.length} existing part${reusedParts.length !== 1 ? 's' : ''} will be reused as-is`}
                        {plan.result.created_parts > 0 && ` · ${plan.result.created_parts} new`}
                      </p>
                      {reusedParts.length > 0 && (
                        <>
                          <p className="text-xs text-slate-400">
                            These are linked, never changed. Create is refused while any row shows a conflict.
                          </p>
                          <table className="min-w-full text-sm" aria-label="Existing parts that will be reused">
                            <thead>
                              <tr className="text-left text-xs uppercase text-slate-400">
                                <th className="px-2 py-1">Find #</th>
                                <th className="px-2 py-1">Part #</th>
                                <th className="px-2 py-1">Rev</th>
                                <th className="px-2 py-1">Customer</th>
                                <th className="px-2 py-1">Drawing #</th>
                              </tr>
                            </thead>
                            <tbody className="divide-y divide-slate-700">
                              {reusedParts.map(part => (
                                <tr key={`${part.role}-${part.part_id}-${part.find_number ?? ''}`}>
                                  <td className="px-2 py-1">
                                    {part.role === 'assembly' ? 'Unit' : part.find_number || '—'}
                                  </td>
                                  <td className="px-2 py-1 font-mono">
                                    {part.part_number}
                                    {part.matched_alias && (
                                      <span className="block text-xs text-amber-300">
                                        Requested {part.matched_alias} (retired number)
                                      </span>
                                    )}
                                    {part.conflict && (
                                      <span className="block text-xs text-red-300">{part.conflict}</span>
                                    )}
                                  </td>
                                  <td className="px-2 py-1">{part.revision || '—'}</td>
                                  <td className="px-2 py-1">{part.customer_name || '—'}</td>
                                  <td className="px-2 py-1">{part.drawing_number || '—'}</td>
                                </tr>
                              ))}
                            </tbody>
                          </table>
                        </>
                      )}
                      {(plan.result.skipped_find_numbers?.length ?? 0) > 0 && (
                        <p className="text-xs text-slate-400">
                          Already on the draft BOM, left unchanged: {plan.result.skipped_find_numbers!.join(', ')}
                        </p>
                      )}
                      {plan.result.warnings.length > 0 && (
                        <ul className="list-disc pl-5 text-xs text-amber-300">
                          {plan.result.warnings.map(warning => (
                            <li key={warning}>{warning}</li>
                          ))}
                        </ul>
                      )}
                    </>
                  )}
                </div>
              )}

              {/* Column Mapping */}
              {preview.raw_columns?.length ? (
                <div>
                  <p className="text-sm text-slate-300 mb-2 font-medium">Column Mapping</p>
                  <div className="grid grid-cols-2 md:grid-cols-4 gap-2">
                    {COLUMN_FIELDS.map(f => (
                      <div key={f.key}>
                        <label className="text-xs text-slate-400">{f.label}</label>
                        <select
                          className="input text-sm py-1"
                          value={columnMap[f.key] ?? ''}
                          onChange={e => handleColumnMapChange(f.key, e.target.value)}
                        >
                          <option value="">Not mapped</option>
                          {preview.raw_columns!.map((col, idx) => (
                            <option key={`${col}-${idx}`} value={idx}>
                              {col || `Col ${idx + 1}`}
                            </option>
                          ))}
                        </select>
                      </div>
                    ))}
                  </div>
                </div>
              ) : null}

              {/* Items Table */}
              {preview.document_type === 'bom' && (
                <div className="space-y-2">
                  <div className="flex flex-col sm:flex-row sm:items-center sm:justify-between gap-2">
                    <p className="text-sm text-slate-400">
                      {displayItems.length} line{displayItems.length !== 1 ? 's' : ''} ready
                      {removedItems.length > 0 && ` · ${removedItems.length} removed`}
                    </p>
                    {removedItems.length > 0 && (
                      <button
                        type="button"
                        onClick={restoreLastRemovedItem}
                        className="btn-secondary btn-sm inline-flex items-center gap-1 self-start sm:self-auto"
                      >
                        <ArrowUturnLeftIcon className="h-4 w-4" />
                        Undo Remove
                      </button>
                    )}
                  </div>
                  <div className="overflow-x-auto">
                    <table className="min-w-full divide-y divide-slate-700 text-sm">
                      <thead className="bg-slate-800">
                        <tr>
                          <th className="px-3 py-2 text-left text-xs font-medium text-slate-400 uppercase">Line</th>
                          <th className="px-3 py-2 text-left text-xs font-medium text-slate-400 uppercase">Find #</th>
                          <th className="px-3 py-2 text-left text-xs font-medium text-slate-400 uppercase">Part #</th>
                          <th className="px-3 py-2 text-left text-xs font-medium text-slate-400 uppercase">Name</th>
                          <th className="px-3 py-2 text-left text-xs font-medium text-slate-400 uppercase">
                            Description
                          </th>
                          <th className="px-3 py-2 text-right text-xs font-medium text-slate-400 uppercase">Qty</th>
                          <th className="px-3 py-2 text-left text-xs font-medium text-slate-400 uppercase">UOM</th>
                          <th className="px-3 py-2 text-left text-xs font-medium text-slate-400 uppercase">Type</th>
                          <th className="px-3 py-2 text-left text-xs font-medium text-slate-400 uppercase">
                            Line Type
                          </th>
                          <th className="px-3 py-2 text-left text-xs font-medium text-slate-400 uppercase">Sourcing</th>
                          {unitSetup && (
                            <th className="px-3 py-2 text-center text-xs font-medium text-slate-400 uppercase">
                              Cust. Supplied
                            </th>
                          )}
                          <th className="px-3 py-2 text-left text-xs font-medium text-slate-400 uppercase">Splice</th>
                          <th className="px-3 py-2 text-center text-xs font-medium text-slate-400 uppercase">Remove</th>
                        </tr>
                      </thead>
                      <tbody className="bg-fd-panel divide-y divide-slate-700">
                        {displayItems.map((item, idx) => {
                          // Unit Setup numbers lines in table order (position × 10, server-side);
                          // the Line # cell shows that and is read-only there.
                          const lineNumber = unitSetup ? (idx + 1) * 10 : item.line_number || (idx + 1) * 10;
                          const sharedNumber = unitSetup && isSharedNumberLine(item.line_type);
                          const computedNumber =
                            unitSetup && !sharedNumber ? unitComponentPartNumber(drawing, item.find_number) : null;
                          const derivedSplice = splicePrefix(item.find_number);
                          return (
                            <tr key={`${lineNumber}-${item.part_number || 'line'}-${idx}`}>
                              <td className="px-3 py-2">
                                <input
                                  className="input w-16 py-1 text-sm"
                                  type="number"
                                  value={lineNumber}
                                  readOnly={unitSetup}
                                  title={unitSetup ? 'Unit Setup numbers lines in table order' : undefined}
                                  onChange={e => updateDerivedItem(idx, { line_number: parseInt(e.target.value) })}
                                  aria-label={`Line number for line ${lineNumber}`}
                                />
                              </td>
                              <td className="px-3 py-2">
                                <input
                                  className="input w-20 py-1 text-sm"
                                  value={item.find_number || ''}
                                  onChange={e => updateDerivedItem(idx, { find_number: e.target.value })}
                                  aria-label={`Find number for line ${lineNumber}`}
                                />
                              </td>
                              <td className="px-3 py-2">
                                {unitSetup && !sharedNumber ? (
                                  <span
                                    className="block w-40 font-mono text-sm text-slate-200"
                                    data-testid={`computed-part-number-${idx}`}
                                  >
                                    {computedNumber || <span className="text-red-300">needs find #</span>}
                                  </span>
                                ) : (
                                  <>
                                    <input
                                      className="input py-1 text-sm w-32"
                                      value={item.part_number || ''}
                                      onChange={e => updateDerivedItem(idx, { part_number: e.target.value })}
                                      aria-label={`Part number for line ${lineNumber}`}
                                    />
                                    {sharedNumber && (
                                      <span className="block text-xs text-slate-400">
                                        shared Werco #{item.part_number ? '' : ' (generated)'}
                                      </span>
                                    )}
                                  </>
                                )}
                              </td>
                              <td className="px-3 py-2">
                                <input
                                  className="input py-1 text-sm w-40"
                                  value={item.name || ''}
                                  placeholder={item.description || ''}
                                  onChange={e => updateDerivedItem(idx, { name: e.target.value })}
                                  aria-label={`Name for line ${lineNumber}`}
                                />
                              </td>
                              <td className="px-3 py-2">
                                <input
                                  className="input py-1 text-sm"
                                  value={item.description || ''}
                                  onChange={e => updateDerivedItem(idx, { description: e.target.value })}
                                  aria-label={`Description for line ${lineNumber}`}
                                />
                              </td>
                              <td className="px-3 py-2">
                                <input
                                  className="input w-20 py-1 text-sm text-right"
                                  type="number"
                                  step="1"
                                  value={item.quantity ?? 1}
                                  onChange={e => updateDerivedItem(idx, { quantity: parseFloat(e.target.value) })}
                                  aria-label={`Quantity for line ${lineNumber}`}
                                />
                              </td>
                              <td className="px-3 py-2">
                                <input
                                  className="input w-16 py-1 text-sm"
                                  value={item.unit_of_measure || ''}
                                  onChange={e => updateDerivedItem(idx, { unit_of_measure: e.target.value })}
                                  aria-label={`Unit of measure for line ${lineNumber}`}
                                />
                              </td>
                              <td className="px-3 py-2">
                                <select
                                  className="input py-1 text-sm"
                                  value={unitSetup ? unitDefaultItemType(item) : item.item_type || 'buy'}
                                  onChange={e => updateDerivedItem(idx, { item_type: e.target.value })}
                                  aria-label={`Item type for line ${lineNumber}`}
                                >
                                  <option value="make">Make</option>
                                  <option value="buy">Buy</option>
                                  <option value="phantom">Phantom</option>
                                </select>
                              </td>
                              <td className="px-3 py-2">
                                <select
                                  className="input py-1 text-sm"
                                  value={item.line_type || 'component'}
                                  onChange={e => updateDerivedItem(idx, { line_type: e.target.value as any })}
                                  aria-label={`Line type for line ${lineNumber}`}
                                >
                                  <option value="component">Component</option>
                                  <option value="hardware">Hardware</option>
                                  <option value="consumable">Consumable</option>
                                  <option value="reference">Reference</option>
                                </select>
                              </td>
                              <td className="px-3 py-2">
                                <select
                                  className="input py-1 text-sm"
                                  value={item.sourcing || ''}
                                  onChange={e =>
                                    setRowSourcing(idx, (e.target.value || undefined) as BOMSourcing | undefined)
                                  }
                                  aria-label={`Sourcing for line ${lineNumber}`}
                                >
                                  <option value="">Default</option>
                                  {(Object.keys(BOM_SOURCING_LABELS) as BOMSourcing[]).map(value => (
                                    <option key={value} value={value}>
                                      {BOM_SOURCING_LABELS[value]}
                                    </option>
                                  ))}
                                </select>
                              </td>
                              {unitSetup && (
                                <td className="px-3 py-2 text-center">
                                  <input
                                    type="checkbox"
                                    checked={!!item.customer_supplied}
                                    onChange={e => setRowCustomerSupplied(idx, e.target.checked)}
                                    className="rounded border-slate-600 text-werco-navy-400"
                                    aria-label={`Customer-supplied for line ${lineNumber}`}
                                    title="New parts only. An existing part is never flagged by an import."
                                  />
                                </td>
                              )}
                              <td className="px-3 py-2">
                                <input
                                  className="input w-16 py-1 text-sm"
                                  value={item.splice_group || ''}
                                  placeholder={unitSetup && item.splice_group == null ? derivedSplice || '' : ''}
                                  onChange={e => updateDerivedItem(idx, { splice_group: e.target.value })}
                                  aria-label={`Splice group for line ${lineNumber}`}
                                />
                              </td>
                              <td className="px-3 py-2 text-center">
                                <button
                                  type="button"
                                  onClick={() => removeDerivedItem(idx)}
                                  className="rounded-lg p-2 text-slate-500 hover:bg-red-500/10 hover:text-red-300 focus:outline-none focus:ring-2 focus:ring-red-500/40"
                                  title={`Remove line ${lineNumber}`}
                                  aria-label={`Remove line ${lineNumber}`}
                                >
                                  <TrashIcon className="h-4 w-4" />
                                </button>
                              </td>
                            </tr>
                          );
                        })}
                      </tbody>
                    </table>
                    {displayItems.length === 0 && (
                      <p className="text-sm text-slate-400 py-4 text-center">No BOM items selected.</p>
                    )}
                  </div>
                </div>
              )}
            </div>
          )}
        </div>

        {/* Footer */}
        <div className="flex justify-end gap-3 px-6 py-4 border-t bg-slate-800 rounded-b-xl">
          {step === 'upload' && (
            <>
              <button type="button" onClick={requestClose} className="btn-secondary">
                Cancel
              </button>
              <button type="submit" form="upload-form" className="btn-primary" disabled={loading || !file}>
                {loading ? 'Analyzing...' : 'Preview'}
              </button>
            </>
          )}
          {step === 'preview' && (
            <>
              <button type="button" onClick={() => setStep('upload')} className="btn-secondary">
                Back
              </button>
              {unitSetup && preview?.document_type === 'bom' && (
                <button
                  type="button"
                  onClick={handleCheckPlan}
                  className="btn-secondary"
                  disabled={checking || loading || displayItems.length === 0 || numberingProblems.length > 0}
                >
                  {checking ? 'Checking...' : 'Check existing parts'}
                </button>
              )}
              <button
                type="button"
                onClick={handleCommit}
                className="btn-primary"
                disabled={
                  loading ||
                  checking ||
                  (preview?.document_type === 'bom' && displayItems.length === 0) ||
                  numberingProblems.length > 0 ||
                  (unitSetup && preview?.document_type === 'bom' && (!planIsCurrent || conflicts.length > 0))
                }
              >
                {loading ? 'Creating...' : 'Create'}
              </button>
            </>
          )}
        </div>
      </div>
    </Modal>
  );
}
