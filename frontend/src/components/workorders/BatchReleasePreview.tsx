import React, { useEffect, useMemo, useRef, useState } from 'react';
import api from '../../services/api';
import { FormField } from '../ui';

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
  operations: BatchReleasePreviewOperation[];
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

interface Props {
  partId: number;
  customerName: string;
  customerPo: string;
  dueDate: string;
}

/** Same cap as the preview API. Stops Fill unit numbers from allocating an unbounded list. */
export const MAX_BATCH_QUANTITY = 500;

const BATCH_SIZE_ERROR = 'Batch size must be a whole number from 1 through 500.';

function batchSizeIsAllowed(quantity: number): boolean {
  return Number.isInteger(quantity) && quantity >= 1 && quantity <= MAX_BATCH_QUANTITY;
}

function labelsFromText(text: string): string[] {
  return text
    .split(/\r?\n/)
    .map((line) => line.trim())
    .filter(Boolean);
}

export default function BatchReleasePreview({ partId, customerName, customerPo, dueDate }: Props) {
  const [batchQuantity, setBatchQuantity] = useState('2');
  const [unitText, setUnitText] = useState('');
  const [prefix, setPrefix] = useState('');
  const [preview, setPreview] = useState<BatchReleasePreviewResult | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [loading, setLoading] = useState(false);
  const requestId = useRef(0);

  useEffect(() => {
    requestId.current += 1;
    setPreview(null);
    setError(null);
    setLoading(false);
  }, [partId]);

  const quantity = Number(batchQuantity);
  const unitNumbers = useMemo(() => labelsFromText(unitText), [unitText]);
  const children = preview?.work_orders.filter((row) => row.role === 'batch_child') ?? [];
  const units = preview?.work_orders.filter((row) => row.role === 'unit') ?? [];

  function abandonInFlightPreview() {
    requestId.current += 1;
    setPreview(null);
    setLoading(false);
  }

  function fillLabels() {
    if (!batchSizeIsAllowed(quantity)) {
      abandonInFlightPreview();
      setError(BATCH_SIZE_ERROR);
      return;
    }
    setError(null);
    const stem = prefix.trim() || 'UNIT';
    setUnitText(Array.from({ length: quantity }, (_, index) => `${stem}-${index + 1}`).join('\n'));
  }

  async function runPreview() {
    setError(null);
    setPreview(null);
    if (!partId) {
      abandonInFlightPreview();
      setError('Choose a part before previewing a batch release.');
      return;
    }
    if (!batchSizeIsAllowed(quantity)) {
      abandonInFlightPreview();
      setError(BATCH_SIZE_ERROR);
      return;
    }
    if (unitNumbers.length !== quantity) {
      abandonInFlightPreview();
      setError(`Enter exactly ${quantity} unit numbers, one per line.`);
      return;
    }
    const requestedPart = partId;
    const id = requestId.current + 1;
    requestId.current = id;
    setLoading(true);
    try {
      const result = await api.previewBatchRelease({
        part_id: requestedPart,
        batch_quantity: quantity,
        unit_numbers: unitNumbers,
        customer_name: customerName || null,
        customer_po: customerPo || null,
        due_date: dueDate || null,
      });
      if (id !== requestId.current) return;
      setError(null);
      setPreview(result);
    } catch (err: unknown) {
      if (id !== requestId.current) return;
      const detail = (err as { response?: { data?: { detail?: unknown } } })?.response?.data?.detail;
      setError(typeof detail === 'string' ? detail : 'Could not preview the batch release.');
    } finally {
      if (id === requestId.current) setLoading(false);
    }
  }

  return (
    <section className="card mt-6 min-w-0" aria-labelledby="batch-release-preview-heading">
      <h2 id="batch-release-preview-heading" className="text-lg font-semibold text-white mb-2">
        Batch release preview
      </h2>
      <p className="text-sm text-slate-300 mb-4">
        Shows the grouped child jobs and one serialized unit job per label. This does not create work orders.
        Batch size is whatever you enter.
      </p>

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
              onChange={(event) => setBatchQuantity(event.target.value)}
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
              onChange={(event) => setUnitText(event.target.value)}
              className="input min-h-28"
            />
          )}
        </FormField>
      </div>

      <div className="mt-4 flex flex-wrap gap-3">
        <button type="button" className="btn-secondary" onClick={fillLabels}>
          Fill unit numbers
        </button>
        <button type="button" className="btn-primary" onClick={() => void runPreview()} disabled={loading}>
          {loading ? 'Previewing...' : 'Preview batch release'}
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

          {preview.warnings.length > 0 && (
            <ul className="text-sm text-amber-200 space-y-1">
              {preview.warnings.map((warning) => (
                <li key={`${warning.code}-${warning.message}`}>{warning.message}</li>
              ))}
            </ul>
          )}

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
                  <th>Unit</th>
                  <th>Part</th>
                  <th>Qty</th>
                  <th>Operations</th>
                </tr>
              </thead>
              <tbody>
                {units.map((unit) => (
                  <tr key={unit.unit_number}>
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
    </section>
  );
}
