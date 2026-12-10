/**
 * normalizeSourcingCell — spreadsheet sourcing cells to the API's `bom_items.sourcing` values.
 *
 * A blank cell is `undefined` (server default), known spellings map to the three API values,
 * and an unknown value passes through slugged so the server refuses it by name instead of the
 * import silently defaulting it to in-house.
 */
import { normalizeSourcingCell } from './bomSourcing';

describe('normalizeSourcingCell', () => {
  it.each([
    ['In House', 'in_house'],
    ['in-house', 'in_house'],
    ['INHOUSE', 'in_house'],
    ['  Outsourced ', 'outsourced'],
    ['Customer Supplied', 'customer_supplied'],
    ['customer-supplied', 'customer_supplied'],
    ['Customer Furnished', 'customer_supplied'],
  ])('maps %p to %p', (raw, expected) => {
    expect(normalizeSourcingCell(raw)).toBe(expected);
  });

  it('treats a blank cell as unstated', () => {
    expect(normalizeSourcingCell('')).toBeUndefined();
    expect(normalizeSourcingCell('   ')).toBeUndefined();
  });

  it('passes an unknown value through slugged rather than defaulting it', () => {
    expect(normalizeSourcingCell('Drop Ship')).toBe('drop_ship');
  });
});
