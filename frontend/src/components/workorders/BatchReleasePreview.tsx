import React, { useEffect, useMemo, useRef, useState } from 'react';
import { Link } from 'react-router-dom';
import api from '../../services/api';
import { FormField } from '../ui';
import { BOM, WorkCenter } from '../../types/engineering';

export interface BatchReleasePreviewOperation {
  name: string;
  part_number: string | null;
  component_part_id: number | null;
  component_quantity: number | null;
  work_center_id: number | null;
  work_center_name: string | null;
  sequence: number;
}

export interface BatchReleasePreviewWorkOrder {
  role: 'batch_child' | 'unit';
  release_group: string | null;
  part_id: number | null;
  part_number: string | null;
  quantity_ordered: number;
  sequential_operations: boolean;
  unit_number: string | null;
  work_order_id?: number | null;
  work_order_number?: string | null;
  operations: BatchReleasePreviewOperation[];
}

export interface BatchReleaseEligibleUnit {
  id: number;
  work_order_number: string;
  unit_number: string | null;
  customer_name: string | null;
  customer_po: string | null;
  quantity_ordered: number;
  status: string;
  work_order_type: string;
  part_id: number | null;
}

export interface BatchReleasePreviewResult {
  part_id: number;
  part_number: string;
  batch_quantity: number;
  customer_po: string | null;
  due_date: string | null;
  customer_name: string | null;
  work_orders: BatchReleasePreviewWorkOrder[];
  warnings: { code: string; message: string }[];
}

export interface BatchReleaseCreatedWorkOrder extends BatchReleasePreviewWorkOrder {
  id: number;
  work_order_number: string;
  status: string;
  work_order_type: string;
}

export interface BatchReleaseCreateResult {
  batch_id: number;
  part_id: number;
  part_number: string;
  batch_quantity: number;
  customer_po: string | null;
  due_date: string | null;
  customer_name: string | null;
  work_orders: BatchReleaseCreatedWorkOrder[];
  warnings: { code: string; message: string }[];
}

interface Props {
  partId: number;
  customerName: string;
  customerPo: string;
  dueDate: string;
}

const MAX_BATCH_QUANTITY = 20;

const ROUTINE_WARNING_CODES = new Set([
  'unset_make_line',
  'synthesized_operation',
  'extra_routing_steps',
  'attach_strips_overlapping_operations',
]);

function splitPreviewWarnings(warnings: { code: string; message: string }[]) {
  const blockers: { code: string; message: string }[] = [];
  const routine: { code: string; message: string }[] = [];
  for (const warning of warnings) {
    if (ROUTINE_WARNING_CODES.has(warning.code)) routine.push(warning);
    else blockers.push(warning);
  }
  return { blockers, routine };
}

function labelsFromText(text: string): string[] {
  return text
    .split(/\r?\n/)
    .map((line) => line.trim())
    .filter(Boolean);
}

export default function BatchReleasePreview({ partId, customerName, customerPo, dueDate }: Props) {
  const [unitMode, setUnitMode] = useState<'create' | 'attach'>('create');
  const [batchQuantity, setBatchQuantity] = useState('2');
  const [unitText, setUnitText] = useState('');
  const [prefix, setPrefix] = useState('');
  const [preview, setPreview] = useState<BatchReleasePreviewResult | null>(null);
  const [created, setCreated] = useState<BatchReleaseCreateResult | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [loading, setLoading] = useState(false);
  const [creating, setCreating] = useState(false);
  const [workCenters, setWorkCenters] = useState<WorkCenter[]>([]);
  const [releaseGroups, setReleaseGroups] = useState<string[]>([]);
  const [bomLoadError, setBomLoadError] = useState<string | null>(null);
  const [groupDefaults, setGroupDefaults] = useState<Record<string, string>>({});
  const [eligibleUnits, setEligibleUnits] = useState<BatchReleaseEligibleUnit[]>([]);
  const [eligibleError, setEligibleError] = useState<string | null>(null);
  const [unitFilter, setUnitFilter] = useState('');
  const [selectedUnitIds, setSelectedUnitIds] = useState<number[]>([]);
  const [eligibleReload, setEligibleReload] = useState(0);
  const previewRequestId = useRef(0);
  const createRequestId = useRef(0);
  const creatingRef = useRef(false);
  const createOutcomeRef = useRef(false);
  const previewedKey = useRef<string | null>(null);

  useEffect(() => {
    previewRequestId.current += 1;
    previewedKey.current = null;
    setPreview(null);
    setLoading(false);
    if (!creatingRef.current && !createOutcomeRef.current) {
      setCreated(null);
      setError(null);
    }
  }, [partId, customerName, customerPo, dueDate]);

  useEffect(() => {
    setGroupDefaults({});
    setSelectedUnitIds([]);
    setUnitFilter('');
    setEligibleUnits([]);
    setEligibleError(null);
    setBomLoadError(null);
  }, [partId]);

  useEffect(() => {
    if (!partId || unitMode !== 'attach') return;
    let cancelled = false;
    api.listBatchReleaseEligibleUnits?.({ part_id: partId, search: unitFilter.trim() || undefined })
      .then((result: { work_orders?: BatchReleaseEligibleUnit[] }) => {
        if (cancelled) return;
        setEligibleUnits(Array.isArray(result?.work_orders) ? result.work_orders : []);
        setEligibleError(null);
      })
      .catch(() => {
        if (cancelled) return;
        setEligibleUnits([]);
        setEligibleError('Could not load draft unit work orders.');
      });
    return () => {
      cancelled = true;
    };
  }, [partId, unitMode, unitFilter, eligibleReload]);

  useEffect(() => {
    let cancelled = false;
    api.getWorkCenters?.()
      .then((rows: WorkCenter[]) => {
        if (!cancelled) setWorkCenters(Array.isArray(rows) ? rows : []);
      })
      .catch(() => {
        if (!cancelled) setWorkCenters([]);
      });
    if (!partId) {
      setReleaseGroups([]);
      setBomLoadError(null);
      return () => {
        cancelled = true;
      };
    }
    if (typeof api.getBOMByPart !== 'function') {
      setReleaseGroups([]);
      setBomLoadError(null);
      return () => {
        cancelled = true;
      };
    }
    api.getBOMByPart(partId)
      .then((bom: BOM) => {
        if (cancelled) return;
        const groups = Array.from(
          new Set(
            (bom.items || [])
              .filter((item) => item.release_mode === 'batch' && item.release_group)
              .map((item) => item.release_group as string)
          )
        );
        setReleaseGroups(groups);
        setBomLoadError(null);
      })
      .catch((err: unknown) => {
        if (cancelled) return;
        setReleaseGroups([]);
        const status = (err as { response?: { status?: number } })?.response?.status;
        // GET /bom/by-part answers 404 when the part has no active BOM. That is
        // an empty group list, not a load failure.
        if (status === 404) {
          setBomLoadError(null);
          return;
        }
        setBomLoadError('Could not load BOM release groups for this part.');
      });
    return () => {
      cancelled = true;
    };
  }, [partId]);

  const quantity = unitMode === 'attach' ? selectedUnitIds.length : Number(batchQuantity);
  const unitNumbers = useMemo(() => labelsFromText(unitText), [unitText]);
  const children = preview?.work_orders.filter((row) => row.role === 'batch_child') ?? [];
  const units = preview?.work_orders.filter((row) => row.role === 'unit') ?? [];

  function fillLabels() {
    if (!Number.isInteger(quantity) || quantity < 1 || quantity > MAX_BATCH_QUANTITY) return;
    const stem = prefix.trim() || 'UNIT';
    setUnitText(Array.from({ length: quantity }, (_, index) => `${stem}-${index + 1}`).join('\n'));
    clearPreview();
  }

  function requestBody() {
    const groupWorkCenters: Record<string, number> = {};
    for (const [group, raw] of Object.entries(groupDefaults)) {
      const id = Number(raw);
      if (raw && Number.isInteger(id) && id > 0) groupWorkCenters[group] = id;
    }
    return {
      part_id: partId,
      batch_quantity: quantity,
      ...(unitMode === 'attach'
        ? { unit_work_order_ids: selectedUnitIds }
        : { unit_numbers: unitNumbers }),
      customer_name: customerName || null,
      customer_po: customerPo || null,
      due_date: dueDate || null,
      ...(Object.keys(groupWorkCenters).length > 0 ? { group_work_centers: groupWorkCenters } : {}),
    };
  }

  function payloadKey() {
    return JSON.stringify(requestBody());
  }

  function clearPreview() {
    previewRequestId.current += 1;
    previewedKey.current = null;
    createOutcomeRef.current = false;
    setPreview(null);
    setCreated(null);
    setError(null);
    setLoading(false);
  }

  function validateInputs(): string | null {
    if (!partId) return 'Choose a part before previewing a batch release.';
    if (unitMode === 'attach') {
      if (selectedUnitIds.length < 1 || selectedUnitIds.length > MAX_BATCH_QUANTITY) {
        return `Select from 1 through ${MAX_BATCH_QUANTITY} draft unit work orders.`;
      }
      return null;
    }
    if (!Number.isInteger(quantity) || quantity < 1 || quantity > MAX_BATCH_QUANTITY) {
      return `Batch size must be a whole number from 1 through ${MAX_BATCH_QUANTITY}.`;
    }
    if (unitNumbers.length !== quantity) return `Enter exactly ${quantity} unit numbers, one per line.`;
    return null;
  }

  function toggleUnit(id: number) {
    setSelectedUnitIds((current) => {
      if (current.includes(id)) return current.filter((value) => value !== id);
      if (current.length >= MAX_BATCH_QUANTITY) return current;
      return [...current, id];
    });
    clearPreview();
  }

  async function runPreview() {
    createOutcomeRef.current = false;
    setError(null);
    setPreview(null);
    setCreated(null);
    const invalid = validateInputs();
    if (invalid) {
      setError(invalid);
      return;
    }
    const requestedPart = partId;
    const id = previewRequestId.current + 1;
    previewRequestId.current = id;
    setLoading(true);
    try {
      const result = await api.previewBatchRelease({
        ...requestBody(),
        part_id: requestedPart,
      });
      if (id !== previewRequestId.current) return;
      setPreview(result);
      previewedKey.current = payloadKey();
    } catch (err: unknown) {
      if (id !== previewRequestId.current) return;
      const detail = (err as { response?: { data?: { detail?: unknown } } })?.response?.data?.detail;
      setError(typeof detail === 'string' ? detail : 'Could not preview the batch release.');
    } finally {
      if (id === previewRequestId.current) setLoading(false);
    }
  }

  async function runCreate() {
    setError(null);
    const invalid = validateInputs();
    if (invalid) {
      setError(invalid);
      return;
    }
    if (!preview || previewedKey.current !== payloadKey()) {
      setError('Preview the batch release before creating the draft work orders.');
      return;
    }
    const requestedPart = partId;
    const id = createRequestId.current + 1;
    createRequestId.current = id;
    creatingRef.current = true;
    createOutcomeRef.current = false;
    setCreating(true);
    try {
      const result = await api.createBatchRelease({
        ...requestBody(),
        part_id: requestedPart,
      });
      if (id !== createRequestId.current) return;
      createOutcomeRef.current = true;
      setCreated(result);
      if (unitMode === 'attach') {
        setSelectedUnitIds([]);
        setEligibleReload((count) => count + 1);
      }
    } catch (err: unknown) {
      if (id !== createRequestId.current) return;
      createOutcomeRef.current = true;
      const detail = (err as { response?: { data?: { detail?: unknown } } })?.response?.data?.detail;
      setError(typeof detail === 'string' ? detail : 'Could not create the batch release.');
    } finally {
      if (id === createRequestId.current) {
        creatingRef.current = false;
        setCreating(false);
      }
    }
  }

  return (
    <section id="batch-release" className="card mt-6 min-w-0" aria-labelledby="batch-release-preview-heading">
      <h2 id="batch-release-preview-heading" className="text-lg font-semibold text-white mb-2">
        Batch release preview
      </h2>
      <p className="text-sm text-slate-300 mb-4">
        Shows the grouped child jobs and the unit jobs in this batch. Preview writes nothing.
        Create batch release lands the grouped children as drafts. Batch size is a whole number from 1 through 20.
      </p>

      <fieldset className="mb-4">
        <legend className="text-sm font-medium text-slate-200 mb-2">Unit work orders</legend>
        <div className="flex flex-wrap gap-4">
          <label className="inline-flex items-center gap-2 text-sm text-slate-200">
            <input
              type="radio"
              name="batch-unit-mode"
              checked={unitMode === 'create'}
              disabled={creating}
              onChange={() => {
                setUnitMode('create');
                clearPreview();
              }}
            />
            Create new unit work orders
          </label>
          <label className="inline-flex items-center gap-2 text-sm text-slate-200">
            <input
              type="radio"
              name="batch-unit-mode"
              checked={unitMode === 'attach'}
              disabled={creating}
              onChange={() => {
                setUnitMode('attach');
                clearPreview();
              }}
            />
            Attach existing draft unit work orders
          </label>
        </div>
      </fieldset>

      {unitMode === 'create' ? (
        <>
          <div className="grid grid-cols-1 md:grid-cols-2 gap-4">
            <FormField label="Batch size">
              {(field) => (
                <input
                  {...field}
                  type="number"
                  min={1}
                  max={MAX_BATCH_QUANTITY}
                  step={1}
                  value={batchQuantity}
                  disabled={creating}
                  onChange={(event) => {
                    setBatchQuantity(event.target.value);
                    clearPreview();
                  }}
                  className="input"
                />
              )}
            </FormField>
            <FormField label="Unit number prefix">
              {(field) => (
                <input
                  {...field}
                  type="text"
                  value={prefix}
                  onChange={(event) => setPrefix(event.target.value)}
                  className="input"
                  placeholder="Optional, used only to fill the list"
                />
              )}
            </FormField>
          </div>

          <div className="mt-4">
            <FormField label="Unit numbers" help="One supplied label per line. The preview does not invent them.">
              {(field) => (
                <textarea
                  {...field}
                  value={unitText}
                  disabled={creating}
                  onChange={(event) => {
                    setUnitText(event.target.value);
                    clearPreview();
                  }}
                  className="input min-h-28"
                />
              )}
            </FormField>
          </div>
        </>
      ) : (
        <div className="mt-2">
          <FormField
            label="Find draft unit work orders"
            help="Draft production jobs for this part, quantity 1, not already in a batch. Select 1 through 20."
          >
            {(field) => (
              <input
                {...field}
                type="search"
                value={unitFilter}
                disabled={creating}
                onChange={(event) => setUnitFilter(event.target.value)}
                className="input"
                placeholder="WO number, unit, customer, or PO"
              />
            )}
          </FormField>
          <p className="mt-2 text-sm text-slate-300">
            {selectedUnitIds.length} selected. Batch size is {selectedUnitIds.length || 0}.
          </p>
          {eligibleError && (
            <p className="mt-2 text-sm text-amber-300" role="alert">
              {eligibleError}
            </p>
          )}
          <div className="mt-2 max-h-80 overflow-auto rounded-xl border border-slate-700">
            <table className="table">
              <thead>
                <tr>
                  <th>
                    <span className="sr-only">Select</span>
                  </th>
                  <th>Work order</th>
                  <th>Unit</th>
                  <th>Customer / PO</th>
                  <th>Qty</th>
                </tr>
              </thead>
              <tbody>
                {eligibleUnits.length === 0 ? (
                  <tr>
                    <td colSpan={5} className="text-slate-400">
                      No draft unit work orders match.
                    </td>
                  </tr>
                ) : (
                  eligibleUnits.map((row) => {
                    const checked = selectedUnitIds.includes(row.id);
                    const label = `Select ${row.work_order_number}`;
                    return (
                      <tr key={row.id}>
                        <td>
                          <input
                            type="checkbox"
                            aria-label={label}
                            checked={checked}
                            disabled={creating || (!checked && selectedUnitIds.length >= MAX_BATCH_QUANTITY)}
                            onChange={() => toggleUnit(row.id)}
                          />
                        </td>
                        <td>{row.work_order_number}</td>
                        <td>{row.unit_number || '—'}</td>
                        <td>{[row.customer_name, row.customer_po].filter(Boolean).join(' · ') || '—'}</td>
                        <td>{row.quantity_ordered}</td>
                      </tr>
                    );
                  })
                )}
              </tbody>
            </table>
          </div>
        </div>
      )}

      {bomLoadError && (
        <p className="mt-4 text-sm text-amber-300" role="alert">
          {bomLoadError}
        </p>
      )}

      {releaseGroups.length > 0 && (
        <div className="mt-4 grid grid-cols-1 md:grid-cols-3 gap-4">
          {releaseGroups.map((group) => (
            <FormField
              key={group}
              label={`${group} default work center`}
              help="Used when a part in this group has no released routing and its BOM line has no work center."
            >
              {(field) => (
                <select
                  {...field}
                  className="input"
                  value={groupDefaults[group] || ''}
                  disabled={creating}
                  onChange={(event) => {
                    setGroupDefaults((prev) => ({ ...prev, [group]: event.target.value }));
                    clearPreview();
                  }}
                >
                  <option value="">Not set</option>
                  {workCenters.map((center) => (
                    <option key={center.id} value={center.id}>
                      {center.code} · {center.name}
                    </option>
                  ))}
                </select>
              )}
            </FormField>
          ))}
        </div>
      )}

      <div className="mt-4 flex flex-wrap gap-3">
        {unitMode === 'create' && (
          <button type="button" className="btn-secondary" onClick={fillLabels} disabled={creating}>
            Fill unit numbers
          </button>
        )}
        <button type="button" className="btn-primary" onClick={() => void runPreview()} disabled={loading || creating}>
          {loading ? 'Previewing...' : 'Preview batch release'}
        </button>
        <button
          type="button"
          className="btn-primary"
          onClick={() => void runCreate()}
          disabled={!preview || previewedKey.current !== payloadKey() || loading || creating || Boolean(created)}
        >
          {creating ? 'Creating...' : 'Create batch release'}
        </button>
      </div>

      {error && (
        <p className="mt-3 text-sm text-amber-300" role="alert">
          {error}
        </p>
      )}

      {preview && (
        <div className="mt-6 space-y-4 min-w-0">
          <p className="text-sm text-slate-200">
            {children.length} grouped {children.length === 1 ? 'child' : 'children'} and {units.length} unit{' '}
            {units.length === 1 ? 'job' : 'jobs'} for {preview.part_number}.
          </p>

          {(() => {
            const { blockers, routine } = splitPreviewWarnings(preview.warnings);
            return (
              <>
                {blockers.length > 0 && (
                  <ul className="text-sm text-amber-200 space-y-1" aria-label="Batch release blockers">
                    {blockers.map((warning) => (
                      <li key={`${warning.code}-${warning.message}`}>{warning.message}</li>
                    ))}
                  </ul>
                )}
                {routine.length > 0 && (
                  <details className="rounded-xl border border-slate-700 p-3">
                    <summary className="cursor-pointer text-sm text-slate-300">
                      {routine.length} routine {routine.length === 1 ? 'notice' : 'notices'}
                    </summary>
                    <ul className="mt-2 text-sm text-slate-400 space-y-1">
                      {routine.map((warning) => (
                        <li key={`${warning.code}-${warning.message}`}>{warning.message}</li>
                      ))}
                    </ul>
                  </details>
                )}
              </>
            );
          })()}

          <div className="space-y-3">
            {children.map((child) => (
              <article key={child.release_group ?? 'child'} className="rounded-xl border border-slate-700 p-3 min-w-0">
                <h3 className="font-semibold text-white">
                  {child.release_group}
                  {child.part_number ? ` · ${child.part_number}` : ''}
                </h3>
                <p className="text-xs text-slate-400 mb-2">
                  Quantity {child.quantity_ordered} · parallel · {child.operations.length}{' '}
                  {child.operations.length === 1 ? 'operation' : 'operations'}
                </p>
                <div className="overflow-x-auto">
                  <table className="table">
                    <thead>
                      <tr>
                        <th>Part</th>
                        <th>Operation</th>
                        <th>Qty</th>
                        <th>Work center</th>
                        <th>Seq</th>
                      </tr>
                    </thead>
                    <tbody>
                      {child.operations.map((operation) => (
                        <tr key={`${child.release_group}-${operation.component_part_id}-${operation.name}`}>
                          <td>{operation.part_number}</td>
                          <td>{operation.name}</td>
                          <td>{operation.component_quantity}</td>
                          <td>{operation.work_center_name ?? '—'}</td>
                          <td>{operation.sequence}</td>
                        </tr>
                      ))}
                    </tbody>
                  </table>
                </div>
              </article>
            ))}
          </div>

          <div className="max-h-80 overflow-auto rounded-xl border border-slate-700">
            <table className="table">
              <thead>
                <tr>
                  <th>Work order</th>
                  <th>Unit</th>
                  <th>Part</th>
                  <th>Qty</th>
                  <th>Operations</th>
                </tr>
              </thead>
              <tbody>
                {units.map((unit) => (
                  <tr key={unit.work_order_id ?? unit.unit_number}>
                    <td>{unit.work_order_number || 'New'}</td>
                    <td>{unit.unit_number}</td>
                    <td>{unit.part_number}</td>
                    <td>{unit.quantity_ordered}</td>
                    <td>{unit.operations.map((operation) => operation.name).join(', ') || '—'}</td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        </div>
      )}

      {created && (
        <div className="mt-6 space-y-2" role="status">
          <p className="text-sm text-emerald-200">
            {unitMode === 'attach'
              ? (() => {
                  const childCount = created.work_orders.filter((row) => row.role === 'batch_child').length;
                  const unitCount = created.work_orders.filter((row) => row.role === 'unit').length;
                  return `Created ${childCount} grouped child work ${childCount === 1 ? 'order' : 'orders'} and attached ${unitCount} existing draft unit work ${unitCount === 1 ? 'order' : 'orders'} for ${created.part_number}.`;
                })()
              : `Created ${created.work_orders.length} draft work orders for ${created.part_number}.`}{' '}
            Batch #{created.batch_id}. Open a job below to review the drafts and release them together.
          </p>
          <ul className="text-sm text-slate-200 space-y-1">
            {created.work_orders.map((row) => (
              <li key={row.id}>
                <Link to={`/work-orders/${row.id}`} className="text-sky-300 underline">
                  {row.work_order_number}
                </Link>
                {' · '}
                {row.role === 'batch_child' ? row.release_group : row.unit_number}
                {' · '}
                {row.part_number}
              </li>
            ))}
          </ul>
        </div>
      )}
    </section>
  );
}
