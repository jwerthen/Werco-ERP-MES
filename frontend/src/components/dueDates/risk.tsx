import React from 'react';
import { variantClass, type StatusVariant } from '../../utils/statusColors';
import type { DueDateBasis, DueDateRisk } from '../../types/workOrderDueDates';
import { RISK_ORDER } from './dueDateMath';

/** Risk → the canonical semantic variant from `utils/statusColors.ts`. */
export const RISK_VARIANT: Record<DueDateRisk, StatusVariant> = {
  late: 'red',
  at_risk: 'amber',
  on_track: 'blue',
  not_released: 'slate',
  complete: 'green',
};

export const BASIS_LABEL: Record<DueDateBasis, string> = {
  promise: 'Promise date',
  due: 'Due date',
  ship: 'Must ship by',
};

export const RISK_LABEL: Record<DueDateRisk, string> = {
  late: 'Late',
  at_risk: 'At risk',
  on_track: 'On track',
  not_released: 'Not released',
  complete: 'Complete',
};

interface RiskStyle {
  /** Left-border color alone (list rows). */
  border: string;
  /** Calendar chip / board card: left border + tint. */
  chip: string;
  /** Solid swatch (legend, Gantt bar). */
  solid: string;
  /** Gantt bar fill. */
  bar: string;
}

// Literal class strings so Tailwind's scanner sees every one of them.
export const RISK_STYLE: Record<DueDateRisk, RiskStyle> = {
  late: {
    border: 'border-l-fd-red',
    chip: 'border-l-fd-red bg-fd-red/10',
    solid: 'bg-fd-red',
    bar: 'bg-fd-red/80',
  },
  at_risk: {
    border: 'border-l-fd-amber',
    chip: 'border-l-fd-amber bg-fd-amber/10',
    solid: 'bg-fd-amber',
    bar: 'bg-fd-amber/80',
  },
  on_track: {
    border: 'border-l-fd-blue',
    chip: 'border-l-fd-blue bg-fd-blue/10',
    solid: 'bg-fd-blue',
    bar: 'bg-fd-blue/80',
  },
  not_released: {
    border: 'border-l-slate-500',
    chip: 'border-l-slate-500 bg-slate-500/10',
    solid: 'bg-slate-500',
    bar: 'bg-slate-500/80',
  },
  complete: {
    border: 'border-l-fd-green',
    chip: 'border-l-fd-green bg-fd-green/10',
    solid: 'bg-fd-green',
    bar: 'bg-fd-green/80',
  },
};

/**
 * Risk badge: StatusBadge's chrome and the central variant classes, with the
 * risk's own sentence-case label (StatusBadge would title-case "At Risk").
 */
export function RiskBadge({ risk, className = '' }: { risk: DueDateRisk; className?: string }) {
  return (
    <span
      className={`inline-flex items-center whitespace-nowrap px-2 py-0.5 rounded text-xs font-medium ${
        variantClass[RISK_VARIANT[risk] ?? 'slate']
      } ${className}`}
    >
      {RISK_LABEL[risk] ?? risk}
    </span>
  );
}

/** The five risk colors, in board order. */
export function RiskLegend({ className = '' }: { className?: string }) {
  return (
    <ul
      aria-label="Risk legend"
      className={`flex flex-wrap items-center gap-x-4 gap-y-1 text-xs text-fd-mute ${className}`}
    >
      {RISK_ORDER.map(risk => (
        <li key={risk} className="flex items-center gap-1.5">
          <span aria-hidden="true" className={`inline-block h-2.5 w-2.5 rounded-[1px] ${RISK_STYLE[risk].solid}`} />
          {RISK_LABEL[risk]}
        </li>
      ))}
    </ul>
  );
}

/** Thin percent-complete bar. */
export function ProgressBar({ value, label }: { value: number; label: string }) {
  const bounded = Math.max(0, Math.min(100, Number.isFinite(value) ? value : 0));
  return (
    <div className="flex items-center gap-2">
      <div
        role="progressbar"
        aria-label={label}
        aria-valuemin={0}
        aria-valuemax={100}
        aria-valuenow={Math.round(bounded)}
        className="h-1 flex-1 overflow-hidden rounded-sm bg-slate-700/60"
      >
        <div className="h-full bg-fd-blue" style={{ width: `${bounded}%` }} />
      </div>
      <span className="w-9 text-right font-mono text-[11px] tabular-nums text-fd-body">{Math.round(bounded)}%</span>
    </div>
  );
}

export const woLinkClass =
  'font-mono font-semibold text-fd-link hover:underline focus-visible:outline focus-visible:outline-2 focus-visible:outline-fd-blue';

/** "Acme Aerospace" → "Acme"; blank → "No customer". */
export function shortCustomer(name: string | null): string {
  const trimmed = (name ?? '').trim();
  if (!trimmed) return 'No customer';
  const first = trimmed.split(/\s+/)[0];
  return first.length > 12 ? `${first.slice(0, 11)}…` : first;
}

/** "Part number · Part name", tolerating part-less (laser) work orders. */
export function partLabel(row: { part_number: string | null; part_name: string | null }): string {
  return row.part_number || row.part_name || 'No part';
}

export function formatQuantity(value: number): string {
  return value.toLocaleString('en-US', { maximumFractionDigits: 2 });
}
