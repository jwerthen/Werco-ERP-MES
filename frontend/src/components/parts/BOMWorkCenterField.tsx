import React from 'react';
import { FormField } from '../ui/FormField';
import { WorkCenter } from '../../types/engineering';

interface Props {
  value: number | '';
  workCenters: WorkCenter[];
  onChange: (value: number | '') => void;
}

/** Optional machine on a BOM line. Batch release uses it when the part has no routing. */
export function BOMWorkCenterField({ value, workCenters, onChange }: Props) {
  return (
    <FormField
      label="Work center"
      help="Used when this line is batch-released and the part has no released routing. Leave blank to use the batch group's default."
    >
      {(field) => (
        <select
          {...field}
          className="input"
          value={value === '' ? '' : String(value)}
          onChange={(event) => onChange(event.target.value ? Number(event.target.value) : '')}
        >
          <option value="">Not set</option>
          {value !== '' && !workCenters.some((center) => center.id === value) && (
            <option value={value}>{value}</option>
          )}
          {workCenters.map((center) => (
            <option key={center.id} value={center.id}>
              {center.code} · {center.name}
            </option>
          ))}
        </select>
      )}
    </FormField>
  );
}

export function workCenterLabel(workCenters: WorkCenter[], workCenterId?: number | null): string {
  if (!workCenterId) return '—';
  const center = workCenters.find((row) => row.id === workCenterId);
  return center ? `${center.code} · ${center.name}` : String(workCenterId);
}
