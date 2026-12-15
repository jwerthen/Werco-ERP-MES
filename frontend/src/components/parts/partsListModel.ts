/**
 * Pure model for the Parts & Assemblies list (`pages/PartsNew.tsx`): the filter
 * shape, faceted filtering + counts, customer grouping, the saved-view
 * (de)serializer with its legacy migration, and the CSV builder.
 *
 * Everything here is client-side over the list the page already loads in full
 * (`api.getParts` pages through `/parts/` to completion), so no function here
 * talks to the network and none mutates its input.
 */
import { Part, PartType } from '../../types';
import { ENGINEERING_PART_TYPE_OPTIONS } from '../../utils/catalogGroups';
import { escapeCsvField } from '../../utils/csv';

/** `top` hides parts that sit on an active BOM (they show under their assembly). */
export type PartsShow = 'top' | 'all';
export type PartsGroupBy = 'none' | 'customer';
export type PartFlag = 'critical' | 'uncosted';

export interface PartsListFilters {
  search: string;
  types: PartType[];
  statuses: string[];
  flags: PartFlag[];
  show: PartsShow;
  groupBy: PartsGroupBy;
}

export const DEFAULT_PARTS_FILTERS: PartsListFilters = {
  search: '',
  types: [],
  statuses: [],
  flags: [],
  show: 'top',
  groupBy: 'none',
};

export const PART_TYPE_FACET_OPTIONS: { value: PartType; label: string }[] = ENGINEERING_PART_TYPE_OPTIONS;

export const PART_STATUS_OPTIONS: { value: string; label: string }[] = [
  { value: 'active', label: 'Active' },
  { value: 'pending_approval', label: 'Pending' },
  { value: 'obsolete', label: 'Obsolete' },
];

export const PART_FLAG_OPTIONS: { value: PartFlag; label: string }[] = [
  { value: 'critical', label: 'Critical' },
  { value: 'uncosted', label: 'Not costed' },
];

export const isUncosted = (part: Pick<Part, 'standard_cost'>) => !Number(part.standard_cost || 0);

const flagMatches = (part: Part, flag: PartFlag) => (flag === 'critical' ? !!part.is_critical : isUncosted(part));

export function matchesSearch(part: Part, search: string): boolean {
  const s = search.trim().toLowerCase();
  if (!s) return true;
  return [part.part_number, part.name, part.customer_name, part.customer_part_number, part.description].some(value =>
    (value || '').toLowerCase().includes(s)
  );
}

type Facet = 'types' | 'statuses' | 'flags';

/**
 * Base predicate: search + Show. These narrow every facet's count too, because
 * they are not facets — they decide which rows exist at all.
 */
function baseMatches(part: Part, filters: PartsListFilters, componentPartIds: ReadonlySet<number>) {
  if (filters.show === 'top' && componentPartIds.has(part.id)) return false;
  return matchesSearch(part, filters.search);
}

function facetMatches(part: Part, filters: PartsListFilters, facet: Facet) {
  if (facet === 'types') return filters.types.length === 0 || filters.types.includes(part.part_type);
  if (facet === 'statuses') return filters.statuses.length === 0 || filters.statuses.includes(part.status);
  return filters.flags.every(flag => flagMatches(part, flag));
}

/**
 * Type and Status are OR within the group (any checked value), AND across groups.
 * Flags are AND (Critical + Not costed = critical parts nobody has costed).
 */
export function filterParts(parts: Part[], filters: PartsListFilters, componentPartIds: ReadonlySet<number>): Part[] {
  return parts.filter(
    part =>
      baseMatches(part, filters, componentPartIds) &&
      facetMatches(part, filters, 'types') &&
      facetMatches(part, filters, 'statuses') &&
      facetMatches(part, filters, 'flags')
  );
}

export interface PartFacetCounts {
  types: Record<string, number>;
  statuses: Record<string, number>;
  flags: Record<PartFlag, number>;
}

/**
 * Standard faceted-search counts: a value's count is the number of parts matching
 * the search, Show and every OTHER facet group — so ticking an unticked Type adds
 * exactly its count to the result. Flags are an AND group, so a flag's count is
 * the result size with that flag (and the other ticked flags) applied.
 */
export function computeFacetCounts(
  parts: Part[],
  filters: PartsListFilters,
  componentPartIds: ReadonlySet<number>
): PartFacetCounts {
  const counts: PartFacetCounts = {
    types: Object.fromEntries(PART_TYPE_FACET_OPTIONS.map(option => [option.value, 0])),
    statuses: Object.fromEntries(PART_STATUS_OPTIONS.map(option => [option.value, 0])),
    flags: { critical: 0, uncosted: 0 },
  };
  for (const part of parts) {
    if (!baseMatches(part, filters, componentPartIds)) continue;
    const type = facetMatches(part, filters, 'types');
    const status = facetMatches(part, filters, 'statuses');
    const flags = facetMatches(part, filters, 'flags');
    if (status && flags && part.part_type in counts.types) counts.types[part.part_type] += 1;
    if (type && flags && part.status in counts.statuses) counts.statuses[part.status] += 1;
    if (type && status) {
      for (const option of PART_FLAG_OPTIONS) {
        const others = filters.flags.filter(flag => flag !== option.value);
        if (flagMatches(part, option.value) && others.every(flag => flagMatches(part, flag))) {
          counts.flags[option.value] += 1;
        }
      }
    }
  }
  return counts;
}

/** Parts in the loaded list that sit on an active BOM (shown under their assembly in `top`). */
export function countComponentParts(parts: Part[], componentPartIds: ReadonlySet<number>): number {
  return parts.reduce((total, part) => total + (componentPartIds.has(part.id) ? 1 : 0), 0);
}

export interface PartGroup {
  key: string;
  label: string;
  parts: Part[];
}

export const NO_CUSTOMER_GROUP_KEY = '__none__';

/**
 * Customer sections, A–Z (case-insensitive), with "No customer" always last. The
 * rows inside a group keep the order they arrived in, so the list's own sort holds
 * within each group.
 */
export function groupPartsByCustomer(parts: Part[]): PartGroup[] {
  const groups = new Map<string, PartGroup>();
  for (const part of parts) {
    const name = (part.customer_name || '').trim();
    const key = name ? name.toLowerCase() : NO_CUSTOMER_GROUP_KEY;
    let group = groups.get(key);
    if (!group) {
      group = { key, label: name || 'No customer', parts: [] };
      groups.set(key, group);
    }
    group.parts.push(part);
  }
  return Array.from(groups.values()).sort((a, b) => {
    if (a.key === NO_CUSTOMER_GROUP_KEY) return 1;
    if (b.key === NO_CUSTOMER_GROUP_KEY) return -1;
    return a.label.localeCompare(b.label, undefined, { sensitivity: 'base', numeric: true });
  });
}

// ---------------------------------------------------------------------------
// Saved views (server workspace views + device-saved filters)
// ---------------------------------------------------------------------------

const splitList = (value: unknown): string[] =>
  typeof value === 'string'
    ? value
        .split(',')
        .map(item => item.trim())
        .filter(Boolean)
    : Array.isArray(value)
      ? value.filter((item): item is string => typeof item === 'string')
      : [];

const pick = <T extends string>(values: string[], allowed: readonly { value: T }[]): T[] => {
  const known = new Set<string>(allowed.map(option => option.value));
  return Array.from(new Set(values.filter(value => known.has(value)))) as T[];
};

/**
 * A filter saved in this browser (localStorage `werco.parts.savedFilters.v1`). New
 * entries carry the serialized keys flat beside id/name; entries written before the
 * redesign carry the legacy single-select keys. Both read through `parsePartsFilters`,
 * and a legacy entry is never rewritten in storage.
 */
export interface DevicePartFilter {
  id: string;
  name: string;
  createdAt: string;
  [key: string]: unknown;
}

/**
 * Saved-view payloads are `Record<string, string>` (the workspace API's shape), so
 * the multi-selects are comma-joined. Only the new keys are written.
 */
export function serializePartsFilters(filters: PartsListFilters): Record<string, string> {
  return {
    search: filters.search,
    types: filters.types.join(','),
    statuses: filters.statuses.join(','),
    flags: filters.flags.join(','),
    show: filters.show,
    groupBy: filters.groupBy,
  };
}

/**
 * Reads a saved view (server or device) into the current filter shape. Migrates
 * the legacy single-select shape on read — `typeFilter` / `statusFilter` become a
 * one-item list, `showBOMComponents` (`'1'` on the server, `true` on the device)
 * becomes `show: 'all'`, and `viewMode` (the retired grid toggle) is ignored. A new
 * key wins over its legacy twin when both are present; unknown values are dropped.
 */
export function parsePartsFilters(raw: Record<string, unknown> | null | undefined): PartsListFilters {
  const source = raw || {};
  const types = 'types' in source ? splitList(source.types) : splitList(source.typeFilter);
  const statuses = 'statuses' in source ? splitList(source.statuses) : splitList(source.statusFilter);
  const legacyShowAll = source.showBOMComponents === '1' || source.showBOMComponents === true;
  const show: PartsShow = source.show === 'all' || source.show === 'top' ? source.show : legacyShowAll ? 'all' : 'top';
  return {
    search: typeof source.search === 'string' ? source.search : '',
    types: pick(types, PART_TYPE_FACET_OPTIONS),
    statuses: pick(statuses, PART_STATUS_OPTIONS),
    flags: pick(splitList(source.flags), PART_FLAG_OPTIONS),
    show,
    groupBy: source.groupBy === 'customer' ? 'customer' : 'none',
  };
}

export const hasActivePartsFilters = (filters: PartsListFilters) =>
  Boolean(
    filters.search.trim() ||
    filters.types.length ||
    filters.statuses.length ||
    filters.flags.length ||
    filters.show === 'all'
  );

/** Clear all: drops every filter but keeps Group by (a layout choice, not a filter). */
export const clearPartsFilters = (filters: PartsListFilters): PartsListFilters => ({
  ...DEFAULT_PARTS_FILTERS,
  groupBy: filters.groupBy,
});

// ---------------------------------------------------------------------------
// CSV
// ---------------------------------------------------------------------------

export const PARTS_CSV_HEADERS = [
  'part_number',
  'name',
  'revision',
  'part_type',
  'status',
  'customer_name',
  'customer_part_number',
  'drawing_number',
  'standard_cost',
  'is_critical',
  'requires_inspection',
] as const;

/**
 * Cells carry tenant-supplied text (part name, drawing number, customer part
 * number), so they go through the shared escapeCsvField — formula-trigger
 * neutralization first, then RFC 4180 quoting. See utils/csv.ts.
 */
export function buildPartsCsv(rows: Part[]): string {
  return [
    PARTS_CSV_HEADERS.join(','),
    ...rows.map(part =>
      PARTS_CSV_HEADERS.map(header => escapeCsvField((part as unknown as Record<string, unknown>)[header])).join(',')
    ),
  ].join('\n');
}
