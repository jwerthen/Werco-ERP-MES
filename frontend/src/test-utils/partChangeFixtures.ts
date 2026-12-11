/**
 * Fictitious change-log fixtures (public repo): unit TU-1000-A, items 7 / 7-1 / 7-2, users
 * "Pat Example" (id 5) and "Lee Sample" (id 6). Never real drawing numbers or initials.
 */
import type { PartChangeEntryDetail, PartChangeEvent } from '../types/partChange';
import type { BOMItem } from '../types/engineering';
import type { User } from '../types';

export function makeEvent(overrides: Partial<PartChangeEvent> = {}): PartChangeEvent {
  return {
    id: 1,
    entry_id: 11,
    kind: 'recorded',
    from_status: null,
    to_status: 'recorded',
    body: null,
    actor_id: 5,
    actor_name: 'Pat Example',
    changes: {},
    created_at: '2026-12-01T15:00:00Z',
    ...overrides,
  };
}

export function makeEntry(overrides: Partial<PartChangeEntryDetail> = {}): PartChangeEntryDetail {
  return {
    id: 11,
    label: 'CL-0011',
    part_id: 7,
    part_number: 'TU-1000-A',
    part_revision: '0',
    kind: 'engineering_change',
    status: 'recorded',
    title: 'Widen slot on item 7-1',
    description: 'Customer original 0.50 slot; Werco change 0.56 slot for fit-up.',
    find_number: '7-1',
    component_part_id: 71,
    component_part_number: 'TU-1000-A-7-1',
    bom_item_id: 701,
    scope: 'all_units',
    author_id: 5,
    author_name: 'Pat Example',
    legacy_initials: null,
    occurred_on: '2026-12-01',
    source: 'app',
    created_by: 5,
    created_at: '2026-12-01T15:00:00Z',
    updated_at: '2026-12-01T15:00:00Z',
    version: 1,
    events: [makeEvent()],
    ...overrides,
  };
}

export function makeSuggestion(overrides: Partial<PartChangeEntryDetail> = {}): PartChangeEntryDetail {
  return makeEntry({
    id: 12,
    label: 'CL-0012',
    kind: 'floor_suggestion',
    status: 'open',
    title: 'Add a relief cut on item 7-2',
    description: 'Hard to bend without a relief.',
    find_number: '7-2',
    component_part_number: 'TU-1000-A-7-2',
    author_id: 6,
    author_name: 'Lee Sample',
    events: [makeEvent({ id: 2, entry_id: 12, to_status: 'open', actor_id: 6, actor_name: 'Lee Sample' })],
    ...overrides,
  });
}

export function makeUser(overrides: Partial<User> = {}): User {
  return {
    id: 9,
    version: 1,
    employee_id: 'E009',
    email: 'someone@example.com',
    first_name: 'Sam',
    last_name: 'Tester',
    role: 'supervisor',
    is_active: true,
    is_superuser: false,
    engineering_authorized: false,
    created_at: '2026-01-01T00:00:00Z',
    updated_at: '2026-01-01T00:00:00Z',
    ...overrides,
  };
}

export const bomItems: BOMItem[] = [
  { id: 700, find_number: '7', item_number: 1 },
  { id: 701, find_number: '7-1', item_number: 2, splice_group: '7' },
  { id: 702, find_number: '7-2', item_number: 3, splice_group: '7' },
].map(row => ({
  bom_id: 1,
  component_part_id: row.id - 630,
  quantity: 1,
  item_type: 'make',
  line_type: 'component',
  unit_of_measure: 'EA',
  scrap_factor: 0,
  is_optional: false,
  is_alternate: false,
  component_part: {
    id: row.id - 630,
    part_number: `TU-1000-A-${row.find_number}`,
    name: `Plate ${row.find_number}`,
    revision: '0',
    part_type: 'manufactured',
  },
  ...row,
}));
