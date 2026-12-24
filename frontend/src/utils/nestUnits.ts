/** Derived assembly / unit display for laser nests (Phase 1). */

export interface NestUnit {
  part_id: number;
  part_number: string;
  part_name: string;
  drawing_number?: string | null;
}

export interface NestUnitsDisplay {
  label: string;
  description: string;
  title: string;
}

/** Compact label: one unit as P/N, several as "P/N +N more". Null when empty. */
export function formatNestUnits(units: NestUnit[] | null | undefined): NestUnitsDisplay | null {
  if (!units || units.length === 0) return null;
  const first = units[0];
  const title = units.map(unit => `${unit.part_number} — ${unit.part_name}`).join('\n');
  if (units.length === 1) {
    return { label: first.part_number, description: first.part_name, title };
  }
  return {
    label: `${first.part_number} +${units.length - 1} more`,
    description: first.part_name,
    title,
  };
}

export function nestUnitsTitle(units: NestUnit[] | null | undefined): string {
  return formatNestUnits(units)?.title ?? '';
}

/**
 * Stable identity of the job's current assembly set. Order does not matter:
 * a concurrent retag that leaves the first unit in place still changes this
 * key, so the editor's lost-update check cannot miss it.
 */
export function nestUnitsFingerprint(units: NestUnit[] | null | undefined): string {
  return (units ?? [])
    .map(unit => unit.part_id)
    .slice()
    .sort((a, b) => a - b)
    .join(',');
}
