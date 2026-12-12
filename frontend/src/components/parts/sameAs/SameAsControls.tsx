/**
 * The two small pieces the Change Log and Nests tabs share for same-as (Unit Change Log PR 10a):
 * the "Include same-as parts (n)" toggle and the "from <part>" chip on a sibling's row.
 *
 * The toggle renders only when the part is grouped, and its state lives in the URL (`?same_as=1`)
 * so a reload or a shared link lands on the same view. The combined read is display only.
 */

import React, { useId } from 'react';
import { useSearchParams } from 'react-router-dom';
import { readSameAsFlag, SAME_AS_PARAM } from '../../../utils/partSameAs';

/** The URL flag and its setter. `effective` is the flag only while the part has siblings. */
export function useSameAsFlag(siblingCount: number): {
  flag: boolean;
  effective: boolean;
  setFlag: (value: boolean) => void;
} {
  const [searchParams, setSearchParams] = useSearchParams();
  const flag = readSameAsFlag(searchParams);
  const setFlag = (value: boolean) => {
    const next = new URLSearchParams(searchParams);
    if (value) next.set(SAME_AS_PARAM, '1');
    else next.delete(SAME_AS_PARAM);
    setSearchParams(next, { replace: true });
  };
  return { flag, effective: flag && siblingCount > 0, setFlag };
}

export function SameAsToggle({
  siblingCount,
  checked,
  onChange,
}: {
  siblingCount: number;
  checked: boolean;
  onChange: (value: boolean) => void;
}) {
  const id = useId();
  if (siblingCount <= 0) return null;
  return (
    <div className="flex items-center gap-1.5 self-end pb-1">
      <input
        id={id}
        type="checkbox"
        className="h-3.5 w-3.5 rounded-none border-fd-line"
        checked={checked}
        onChange={event => onChange(event.target.checked)}
        data-testid="same-as-toggle"
      />
      <label htmlFor={id} className="text-xs text-slate-300">
        Include same-as parts ({siblingCount})
      </label>
    </div>
  );
}

export function SiblingChip({ partNumber }: { partNumber: string }) {
  return (
    <span
      data-testid="same-as-sibling-chip"
      title="Recorded against a part linked as the same physical item"
      className="mt-0.5 inline-block rounded-sm border border-werco-navy-400/50 bg-werco-navy-500/15 px-1 font-mono text-[10px] text-blue-200"
    >
      from {partNumber}
    </span>
  );
}

/** PR 10b: a change carried here from a same-as part's entry ("carried from CL-0011"). */
export function CarriedChip({ label }: { label: string }) {
  return (
    <span
      data-testid="carried-from-chip"
      title="A copy of a change carried from a part linked as the same physical item"
      className="mt-0.5 inline-block rounded-sm border border-werco-navy-400/50 bg-werco-navy-500/15 px-1 font-mono text-[10px] text-blue-200"
    >
      carried from {label}
    </span>
  );
}
