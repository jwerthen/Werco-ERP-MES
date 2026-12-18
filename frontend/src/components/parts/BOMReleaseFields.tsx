import React from 'react';
import { FormField } from '../ui/FormField';
import { ReleaseModeChoice } from '../../utils/bomRelease';

const HELP =
  'Not set is not a decision. Batch shares one later child work order with every line on this BOM that uses the same group. Skip leaves the line off those children. A laser blank stays off only when you choose Skip.';

interface Props {
  mode: ReleaseModeChoice | string;
  group: string;
  onModeChange: (mode: string) => void;
  onGroupChange: (group: string) => void;
  groupError?: string | null;
}

/** Release and Group. The caller decides whether a new line starts on the suggestion. */
export function BOMReleaseFields({ mode, group, onModeChange, onGroupChange, groupError }: Props) {
  const batch = mode === 'batch';
  return (
    <>
      <FormField label="Release" help={HELP}>
        {(field) => (
          <select {...field} className="input" value={mode} onChange={(e) => onModeChange(e.target.value)}>
            <option value="">Not set</option>
            <option value="batch">Batch</option>
            <option value="skip">Skip</option>
          </select>
        )}
      </FormField>
      <FormField
        label="Release group"
        required={batch}
        error={groupError}
        help="A name you type, such as BRAKE, ROLL, or WELD-SUB. Required for Batch. The batch size is chosen later, not stored on the line."
      >
        {(field) => (
          <input
            {...field}
            className="input"
            value={group}
            maxLength={60}
            disabled={!batch}
            onChange={(e) => onGroupChange(e.target.value)}
          />
        )}
      </FormField>
    </>
  );
}
