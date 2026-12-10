import React, { useEffect, useMemo, useState } from 'react';
import api from '../../services/api';
import { ComboBox } from '../ui';

export interface WorkOrderForPartOption {
  id: number;
  work_order_number: string;
  part_id?: number | null;
  unit_number?: string | null;
  status?: string;
}

interface WorkOrderForPartPickerProps {
  partId: number;
  value: string;
  /** Receives the id ('' for none) and the picked row, so a caller can default the unit #. */
  onChange: (value: string, workOrder: WorkOrderForPartOption | null) => void;
  id?: string;
  'aria-describedby'?: string;
  emptyOptionLabel?: string;
}

/**
 * The work orders of ONE part, any status (`GET /work-orders/?part_id=&all_statuses=true`) — a
 * change is usually verified on a unit that is already complete. The server filters by part; the
 * `part_id` check below only drops a row that somehow is not this part's. The unit # rides the hint.
 */
export function WorkOrderForPartPicker({
  partId,
  value,
  onChange,
  id,
  emptyOptionLabel,
  ...aria
}: WorkOrderForPartPickerProps) {
  const [workOrders, setWorkOrders] = useState<WorkOrderForPartOption[]>([]);
  const [loading, setLoading] = useState(false);
  const [error, setError] = useState(false);
  const [attempt, setAttempt] = useState(0);

  useEffect(() => {
    let active = true;
    setLoading(true);
    setError(false);
    api
      .getWorkOrders({ part_id: partId, all_statuses: true, limit: 200 })
      .then((rows: WorkOrderForPartOption[]) => {
        if (active) setWorkOrders((Array.isArray(rows) ? rows : []).filter(row => row.part_id === partId));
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
  }, [partId, attempt]);

  const options = useMemo(
    () =>
      workOrders.map(row => ({
        value: String(row.id),
        label: row.work_order_number,
        hint: [row.unit_number ? `Unit ${row.unit_number}` : 'No unit #', row.status ? row.status.replace(/_/g, ' ') : '']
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
        noResultsLabel="No work orders for this part"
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
