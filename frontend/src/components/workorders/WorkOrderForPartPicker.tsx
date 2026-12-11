import React, { useEffect, useMemo, useState } from 'react';
import api from '../../services/api';
import { ComboBox } from '../ui';

export interface WorkOrderForPartOption {
  id: number;
  work_order_number: string;
  part_id?: number | null;
  unit_number?: string | null;
  status?: string | null;
}

interface WorkOrderForPartPickerProps {
  partId: number;
  value: string;
  /** Receives the id ('' for none) and the picked row, so a caller can default the unit #. */
  onChange: (value: string, workOrder: WorkOrderForPartOption | null) => void;
  id?: string;
  'aria-describedby'?: string;
  emptyOptionLabel?: string;
  /** More parts whose work orders are offered too (e.g. a change's component part). */
  extraPartIds?: number[];
  /** Work orders offered whatever their part (e.g. the part-less laser job carrying a nest). */
  extraWorkOrders?: WorkOrderForPartOption[];
  noResultsLabel?: string;
}

/**
 * The work orders of ONE part, any status (`GET /work-orders/?part_id=&all_statuses=true`) — a
 * change is usually verified on a unit that is already complete. The server filters by part; the
 * `part_id` check below only drops a row that somehow is not this part's. The unit # rides the hint.
 * `extraPartIds` adds those parts' work orders and `extraWorkOrders` adds rows the caller already
 * holds; duplicates are dropped by id. The server still decides what a verb accepts.
 */
export function WorkOrderForPartPicker({
  partId,
  value,
  onChange,
  id,
  emptyOptionLabel,
  extraPartIds,
  extraWorkOrders,
  noResultsLabel = 'No work orders for this part',
  ...aria
}: WorkOrderForPartPickerProps) {
  const [workOrders, setWorkOrders] = useState<WorkOrderForPartOption[]>([]);
  const [loading, setLoading] = useState(false);
  const [error, setError] = useState(false);
  const [attempt, setAttempt] = useState(0);

  // Stable keys so a caller passing a fresh array each render does not refetch.
  const extraPartKey = (extraPartIds ?? []).filter(other => other !== partId).join(',');
  const extraRowsKey = JSON.stringify(extraWorkOrders ?? []);

  useEffect(() => {
    let active = true;
    setLoading(true);
    setError(false);
    const partIds = [partId, ...(extraPartKey ? extraPartKey.split(',').map(Number) : [])];
    const extras: WorkOrderForPartOption[] = JSON.parse(extraRowsKey);
    Promise.all(
      partIds.map(pid =>
        api
          .getWorkOrders({ part_id: pid, all_statuses: true, limit: 200 })
          .then((rows: WorkOrderForPartOption[]) =>
            (Array.isArray(rows) ? rows : []).filter(row => row.part_id === pid)
          )
      )
    )
      .then(lists => {
        if (!active) return;
        const seen = new Set<number>();
        const merged: WorkOrderForPartOption[] = [];
        for (const row of [...lists.flat(), ...extras]) {
          if (seen.has(row.id)) continue;
          seen.add(row.id);
          merged.push(row);
        }
        setWorkOrders(merged);
      })
      .catch(() => {
        if (active) setError(true);
      })
      .finally(() => {
        if (active) setLoading(false);
      });
    return () => {
      active = false;
    };
  }, [partId, extraPartKey, extraRowsKey, attempt]);

  const options = useMemo(
    () =>
      workOrders.map(row => ({
        value: String(row.id),
        label: row.work_order_number,
        hint: [
          row.unit_number ? `Unit ${row.unit_number}` : 'No unit #',
          row.status ? row.status.replace(/_/g, ' ') : '',
        ]
          .filter(Boolean)
          .join(' · '),
      })),
    [workOrders]
  );

  return (
    <div className="space-y-1">
      <ComboBox
        id={id}
        ariaDescribedBy={aria['aria-describedby']}
        options={options}
        value={value}
        onChange={next => onChange(next, workOrders.find(row => String(row.id) === next) ?? null)}
        disabled={loading || error}
        placeholder={loading ? 'Loading work orders…' : 'Search by work order or unit #…'}
        emptyOptionLabel={emptyOptionLabel}
        noResultsLabel={noResultsLabel}
      />
      {error && (
        <p role="alert" className="text-sm text-red-300">
          Unable to load work orders.{' '}
          <button type="button" className="underline" onClick={() => setAttempt(n => n + 1)}>
            Retry
          </button>
        </p>
      )}
    </div>
  );
}

export default WorkOrderForPartPicker;
