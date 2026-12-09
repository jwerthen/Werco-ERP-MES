import { formatCentralTime, formatCompactCentralDateTime } from './centralTime';

describe('centralTime', () => {
  it('treats timezone-less backend datetimes as UTC before formatting for Tulsa', () => {
    expect(formatCentralTime('2026-05-01T18:17:00', { timeZoneName: 'short' })).toBe(
      '1:17 PM CDT'
    );
  });

  it('formats explicit offsets in Tulsa time', () => {
    expect(formatCentralTime('2026-05-01T13:17:00-05:00', { timeZoneName: 'short' })).toBe(
      '1:17 PM CDT'
    );
  });
});

describe('formatCompactCentralDateTime', () => {
  const now = '2026-12-09T18:00:00Z';

  it('drops the year and the zone for a timestamp in the current Central year', () => {
    // 2026-12-05 03:24 UTC is Dec 4, 9:24 PM in Chicago (CST).
    expect(formatCompactCentralDateTime('2026-12-05T03:24:00Z', now)).toBe('Dec 4, 9:24 PM');
  });

  it('keeps the year for a timestamp from an earlier year', () => {
    expect(formatCompactCentralDateTime('2025-07-04T15:05:00Z', now)).toBe('Jul 4, 2025, 10:05 AM');
  });

  it('judges "this year" on the Central calendar, not UTC', () => {
    // 2027-01-01 03:00 UTC is still Dec 31, 2026 in Chicago, so no year is shown.
    expect(formatCompactCentralDateTime('2027-01-01T03:00:00Z', now)).toBe('Dec 31, 9:00 PM');
  });

  it('renders a dash for a missing or unparseable value', () => {
    expect(formatCompactCentralDateTime(null, now)).toBe('-');
    expect(formatCompactCentralDateTime('not a date', now)).toBe('-');
  });
});
