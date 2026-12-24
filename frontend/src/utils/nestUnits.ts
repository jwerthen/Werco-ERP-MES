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
 * Stable identity of one nest's or one job's current assembly set. Order does
 * not matter: a concurrent retag that leaves the first unit in place still
 * changes this key.
 */
export function nestUnitsFingerprint(units: NestUnit[] | null | undefined): string {
  return (units ?? [])
    .map(unit => unit.part_id)
    .slice()
    .sort((a, b) => a - b)
    .join(',');
}

interface LaserAssemblyNest {
  id: number;
  nest_units?: NestUnit[] | null;
}

interface LaserAssemblySource {
  nest_units?: NestUnit[] | null;
  operations?: Array<{ laser_nest?: LaserAssemblyNest | null } | null> | null;
}

/**
 * Lost-update key for the laser work-order Assembly editor. The job's
 * `nest_units` is a distinct union, so a concurrent change that retags one
 * nest onto a unit already in that union leaves the union unchanged. Include
 * each live nest's own units so that save still raises the conflict dialog
 * instead of stamping every nest over the other change.
 */
export function laserAssemblyFingerprint(workOrder: LaserAssemblySource | null | undefined): string {
  const union = nestUnitsFingerprint(workOrder?.nest_units);
  const nests = (workOrder?.operations ?? [])
    .map(operation => operation?.laser_nest)
    .filter((nest): nest is LaserAssemblyNest => nest != null && typeof nest.id === 'number');
  if (nests.length === 0) return union;
  const perNest = nests
    .slice()
    .sort((a, b) => a.id - b.id)
    .map(nest => `${nest.id}:${nestUnitsFingerprint(nest.nest_units)}`)
    .join('|');
  return `${union}#${perNest}`;
}
