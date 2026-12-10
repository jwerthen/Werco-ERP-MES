import type { BOMSourcing } from '../types/engineering';

/**
 * Normalize a spreadsheet sourcing cell ("Outsourced", "Customer Supplied", "in-house") to the
 * API value. A blank cell is `undefined` (the server default, `in_house`). An unrecognized value
 * is passed through slugged so the server refuses it by name rather than the import silently
 * defaulting it to in-house.
 */
export function normalizeSourcingCell(raw: string): BOMSourcing | undefined {
  const slug = raw
    .trim()
    .toLowerCase()
    .replace(/[\s-]+/g, '_');
  if (!slug) return undefined;
  if (slug === 'inhouse') return 'in_house';
  if (slug === 'customer_furnished') return 'customer_supplied';
  return slug as BOMSourcing;
}
