import { Part } from '../../types';
import {
  buildPartsCsv,
  clearPartsFilters,
  computeFacetCounts,
  countComponentParts,
  DEFAULT_PARTS_FILTERS,
  filterParts,
  groupPartsByCustomer,
  hasActivePartsFilters,
  matchesSearch,
  parsePartsFilters,
  PartsListFilters,
  serializePartsFilters,
} from './partsListModel';

const part = (overrides: Partial<Part> & Pick<Part, 'id' | 'part_number'>): Part => ({
  version: 1,
  revision: 'A',
  name: `Part ${overrides.part_number}`,
  part_type: 'manufactured',
  unit_of_measure: 'EA',
  standard_cost: 10,
  is_critical: false,
  requires_inspection: true,
  backflush_components: false,
  is_active: true,
  status: 'active',
  created_at: '2026-01-01T00:00:00Z',
  updated_at: '2026-01-01T00:00:00Z',
  ...overrides,
});

const PARTS: Part[] = [
  part({ id: 1, part_number: 'ASM-1', part_type: 'assembly', customer_name: 'Customer B', is_critical: true }),
  part({ id: 2, part_number: 'MFG-2', customer_name: 'customer a', standard_cost: 0 }),
  part({ id: 3, part_number: 'MFG-3', status: 'obsolete', customer_name: 'Customer A' }),
  part({ id: 4, part_number: 'MFG-4', status: 'pending_approval', is_critical: true, standard_cost: 0 }),
  part({ id: 5, part_number: 'CMP-5', customer_name: '  ' }),
];
const COMPONENTS = new Set([5]);
const f = (patch: Partial<PartsListFilters> = {}): PartsListFilters => ({ ...DEFAULT_PARTS_FILTERS, ...patch });
const ids = (rows: Part[]) => rows.map(row => row.id);

describe('filterParts', () => {
  it('top level hides BOM components; every part shows them', () => {
    expect(ids(filterParts(PARTS, f(), COMPONENTS))).toEqual([1, 2, 3, 4]);
    expect(ids(filterParts(PARTS, f({ show: 'all' }), COMPONENTS))).toEqual([1, 2, 3, 4, 5]);
  });

  it('ORs values within Type and Status, ANDs across groups', () => {
    expect(ids(filterParts(PARTS, f({ statuses: ['obsolete', 'pending_approval'] }), COMPONENTS))).toEqual([3, 4]);
    expect(ids(filterParts(PARTS, f({ types: ['assembly'], statuses: ['active'] }), COMPONENTS))).toEqual([1]);
    expect(ids(filterParts(PARTS, f({ types: ['assembly', 'manufactured'] }), COMPONENTS))).toEqual([1, 2, 3, 4]);
  });

  it('ANDs the flags', () => {
    expect(ids(filterParts(PARTS, f({ flags: ['critical'] }), COMPONENTS))).toEqual([1, 4]);
    expect(ids(filterParts(PARTS, f({ flags: ['uncosted'] }), COMPONENTS))).toEqual([2, 4]);
    expect(ids(filterParts(PARTS, f({ flags: ['critical', 'uncosted'] }), COMPONENTS))).toEqual([4]);
  });

  it('searches part number, name and customer, case-insensitively', () => {
    expect(matchesSearch(PARTS[1], 'CUSTOMER A')).toBe(true);
    expect(ids(filterParts(PARTS, f({ search: 'mfg' }), COMPONENTS))).toEqual([2, 3, 4]);
  });
});

describe('computeFacetCounts', () => {
  it('counts each value against the search, Show and every OTHER facet', () => {
    const counts = computeFacetCounts(PARTS, f({ types: ['manufactured'], statuses: ['active'] }), COMPONENTS);
    // Type counts ignore the Type selection but honor Status = active.
    expect(counts.types).toEqual({ manufactured: 1, assembly: 1 });
    // Status counts ignore the Status selection but honor Type = manufactured.
    expect(counts.statuses).toEqual({ active: 1, pending_approval: 1, obsolete: 1 });
    // Flags honor both groups.
    expect(counts.flags).toEqual({ critical: 0, uncosted: 1 });
  });

  it('a flag count is the result size with that flag added to the ticked flags', () => {
    expect(computeFacetCounts(PARTS, f(), COMPONENTS).flags).toEqual({ critical: 2, uncosted: 2 });
    expect(computeFacetCounts(PARTS, f({ flags: ['critical'] }), COMPONENTS).flags).toEqual({
      critical: 2,
      uncosted: 1,
    });
  });

  it('excludes hidden components in top level and includes them for every part', () => {
    expect(computeFacetCounts(PARTS, f(), COMPONENTS).statuses.active).toBe(2);
    expect(computeFacetCounts(PARTS, f({ show: 'all' }), COMPONENTS).statuses.active).toBe(3);
    expect(countComponentParts(PARTS, new Set([5, 99]))).toBe(1);
  });
});

describe('groupPartsByCustomer', () => {
  it('sorts customers A-Z case-insensitively, merges spellings by case, and puts No customer last', () => {
    const groups = groupPartsByCustomer(PARTS);
    expect(groups.map(group => group.label)).toEqual(['customer a', 'Customer B', 'No customer']);
    expect(groups.map(group => ids(group.parts))).toEqual([[2, 3], [1], [4, 5]]);
  });

  it('keeps the incoming row order inside each group', () => {
    const reversed = [...PARTS].reverse();
    expect(ids(groupPartsByCustomer(reversed)[0].parts)).toEqual([3, 2]);
  });
});

describe('saved-view (de)serialization', () => {
  it('round-trips the current shape', () => {
    const filters = f({
      search: 'bracket',
      types: ['assembly'],
      statuses: ['active', 'obsolete'],
      flags: ['uncosted'],
      show: 'all',
      groupBy: 'customer',
    });
    expect(serializePartsFilters(filters)).toEqual({
      search: 'bracket',
      types: 'assembly',
      statuses: 'active,obsolete',
      flags: 'uncosted',
      show: 'all',
      groupBy: 'customer',
    });
    expect(parsePartsFilters(serializePartsFilters(filters))).toEqual(filters);
  });

  it('migrates a legacy server view (single selects, showBOMComponents "1", viewMode)', () => {
    expect(
      parsePartsFilters({
        search: 'x',
        typeFilter: 'assembly',
        statusFilter: 'pending_approval',
        showBOMComponents: '1',
        viewMode: 'grid',
      })
    ).toEqual(f({ search: 'x', types: ['assembly'], statuses: ['pending_approval'], show: 'all' }));
    expect(parsePartsFilters({ typeFilter: '', statusFilter: '', showBOMComponents: '', viewMode: 'table' })).toEqual(
      DEFAULT_PARTS_FILTERS
    );
  });

  it('migrates a legacy device filter (boolean showBOMComponents)', () => {
    expect(
      parsePartsFilters({ id: 'old', name: 'Old', search: '', typeFilter: 'manufactured', showBOMComponents: true })
    ).toEqual(f({ types: ['manufactured'], show: 'all' }));
    expect(parsePartsFilters({ showBOMComponents: false })).toEqual(DEFAULT_PARTS_FILTERS);
  });

  it('prefers new keys over legacy twins and drops unknown values', () => {
    expect(
      parsePartsFilters({
        types: 'assembly,widget',
        typeFilter: 'manufactured',
        statuses: '',
        statusFilter: 'active',
        show: 'top',
        showBOMComponents: '1',
        flags: 'critical,bogus',
        groupBy: 'vendor',
      })
    ).toEqual(f({ types: ['assembly'], flags: ['critical'] }));
    expect(parsePartsFilters(undefined)).toEqual(DEFAULT_PARTS_FILTERS);
  });
});

describe('filter helpers', () => {
  it('Clear all keeps Group by', () => {
    const filters = f({ search: 'a', types: ['assembly'], show: 'all', groupBy: 'customer' });
    expect(hasActivePartsFilters(filters)).toBe(true);
    expect(clearPartsFilters(filters)).toEqual(f({ groupBy: 'customer' }));
    expect(hasActivePartsFilters(f({ groupBy: 'customer' }))).toBe(false);
  });

  it('builds a formula-safe CSV', () => {
    const csv = buildPartsCsv([part({ id: 9, part_number: 'P-9', name: '=HYPERLINK("x")' })]);
    const [header, row] = csv.split('\n');
    expect(header.startsWith('part_number,name,revision')).toBe(true);
    expect(row).toContain(`"'=HYPERLINK(""x"")"`);
  });
});
