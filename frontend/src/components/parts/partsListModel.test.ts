import { Part } from '../../types';
import {
  buildPartsCsv,
  clearPartsFilters,
  computeFacetCounts,
  countComponentParts,
  customerKeyOf,
  customerParamOf,
  DEFAULT_PARTS_FILTERS,
  describeCustomerAttention,
  filterCustomerSummaries,
  filterParts,
  groupPartsByCustomer,
  hasActivePartsFilters,
  matchesSearch,
  parsePartsFilters,
  PartsListFilters,
  partsForCustomer,
  serializePartsFilters,
  sortCustomerSummaries,
  summarizeCustomers,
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

describe('customer summaries', () => {
  it('customerKeyOf trims, lower-cases and maps blank to the No customer key', () => {
    expect(customerKeyOf('  Customer A ')).toBe('customer a');
    expect(customerKeyOf('   ')).toBe(customerKeyOf(null));
    expect(customerKeyOf(undefined)).toBe(customerKeyOf(''));
  });

  it('summarizeCustomers counts every part per customer with the grouping normalization', () => {
    const summaries = summarizeCustomers(PARTS);
    expect(summaries.map(s => [s.label, s.total, s.isNone])).toEqual([
      ['customer a', 2, false],
      ['Customer B', 1, false],
      ['No customer', 2, true],
    ]);
    const [a, b, none] = summaries;
    expect(a.types).toEqual({ manufactured: 2 });
    expect(a.uncosted).toBe(1);
    expect(a.obsolete).toBe(1);
    expect(a.pending).toBe(0);
    expect(b.types).toEqual({ assembly: 1 });
    expect(none.pending).toBe(1);
    expect(none.uncosted).toBe(1);
  });

  it('summarizeCustomers counts top-level parts only, keeping a components-only customer at 0', () => {
    const summaries = summarizeCustomers(PARTS, new Set([2, 3]));
    const byLabel = Object.fromEntries(summaries.map(s => [s.label, s]));
    const all = summarizeCustomers(PARTS);
    const removed = PARTS.filter(p => p.id === 2 || p.id === 3);
    for (const summary of all) {
      const gone = removed.filter(p => customerKeyOf(p.customer_name) === summary.key).length;
      expect(byLabel[summary.label].total).toBe(summary.total - gone);
    }
    expect(summaries.map(s => s.label)).toEqual(all.map(s => s.label));
  });

  it('sortCustomerSummaries: most parts first (ties A-Z) or A-Z, No customer always last', () => {
    const extra = [
      ...PARTS,
      part({ id: 6, part_number: 'X-6', customer_name: 'Customer C' }),
      part({ id: 7, part_number: 'X-7', customer_name: 'Customer C' }),
      part({ id: 8, part_number: 'X-8', customer_name: 'Customer C' }),
      part({ id: 9, part_number: 'X-9' }),
    ];
    const summaries = summarizeCustomers(extra);
    expect(sortCustomerSummaries(summaries, 'parts').map(s => s.label)).toEqual([
      'Customer C',
      'customer a',
      'Customer B',
      'No customer',
    ]);
    expect(sortCustomerSummaries(summaries, 'name').map(s => s.label)).toEqual([
      'customer a',
      'Customer B',
      'Customer C',
      'No customer',
    ]);
    // Pure: the input order is untouched.
    expect(summaries.map(s => s.label)).toEqual(['customer a', 'Customer B', 'Customer C', 'No customer']);
  });

  it('filterCustomerSummaries matches the display name case-insensitively', () => {
    const summaries = summarizeCustomers(PARTS);
    expect(filterCustomerSummaries(summaries, ' CUSTOMER ').map(s => s.label)).toEqual(['customer a', 'Customer B']);
    expect(filterCustomerSummaries(summaries, 'b').map(s => s.label)).toEqual(['Customer B']);
    expect(filterCustomerSummaries(summaries, '')).toBe(summaries);
    expect(filterCustomerSummaries(summaries, 'zzz')).toEqual([]);
  });

  it('describeCustomerAttention names what needs attention, or says all is well', () => {
    const [a, b, none] = summarizeCustomers(PARTS);
    expect(describeCustomerAttention(a)).toEqual({ text: '1 not costed · 1 obsolete', needsAttention: true });
    expect(describeCustomerAttention(b)).toEqual({ text: 'All costed · all active', needsAttention: false });
    expect(describeCustomerAttention(none)).toEqual({ text: '1 not costed · 1 pending', needsAttention: true });
  });

  it('customerParamOf / partsForCustomer round-trip, with the empty value reserved for No customer', () => {
    const summaries = summarizeCustomers(PARTS);
    for (const summary of summaries) {
      const matched = partsForCustomer(PARTS, customerParamOf(summary));
      expect(matched).toHaveLength(summary.total);
    }
    expect(customerParamOf(summaries[2])).toBe('');
    expect(ids(partsForCustomer(PARTS, ''))).toEqual([4, 5]);
    expect(ids(partsForCustomer(PARTS, ' CUSTOMER A '))).toEqual([2, 3]);
    expect(partsForCustomer(PARTS, 'Customer Z')).toEqual([]);
  });
});
