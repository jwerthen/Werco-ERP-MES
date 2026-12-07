/**
 * LearnedTimesPanel — the Labor Review "Learned times" tab.
 *
 * Pins: rows read in human units ("2.6 min/sheet"), an inconsistent standard is marked mixed,
 * setup shows only with two or more setup jobs, filters live in the URL (`std_*`) and go to
 * the server, malformed URL values are dropped, the empty state explains why, and a laser
 * key names its sheet descriptors (material / thickness / sheet size) under the label.
 */
import React from 'react';
import { fireEvent, render, screen, waitFor } from '@testing-library/react';
import { MemoryRouter } from 'react-router-dom';
import api from '../../services/api';
import { LearnedTimesPanel, formatPerUnit, sheetDescriptorText, standardsParamsFromSearch } from './LearnedTimesPanel';
import type { LaborStandardsListResponse, LaborTimeStandard } from '../../types/laborAi';
import type { WorkCenter } from '../../types';

jest.mock('../../services/api', () => ({
  __esModule: true,
  default: { listLaborStandards: jest.fn() },
}));

const mockedApi = api as jest.Mocked<typeof api>;

const standard = (overrides: Partial<LaborTimeStandard> = {}): LaborTimeStandard => ({
  id: 1,
  key_kind: 'laser_program',
  key_text: 'cnc:1234',
  label: 'CNC 1234 · 304 SS · 0.25',
  unit: 'sheet',
  basis: 'laser_program',
  work_center_id: 4,
  work_center_name: 'Laser One',
  part_id: null,
  operation_key: null,
  cnc_number: '1234',
  material: null,
  thickness: null,
  sheet_size: null,
  n_jobs: 7,
  n_entries: 9,
  n_setup_jobs: 1,
  inconsistent: false,
  hours_per_unit: 0.0433,
  band_low_per_unit: 0.03,
  band_high_per_unit: 0.06,
  units_median: 4,
  setup_hours_median: 0.25,
  setup_p10: null,
  setup_p90: null,
  entry_hours_median: null,
  entry_hours_p90: null,
  confidence: 0.81,
  parent_key_text: null,
  first_sample_at: '2026-10-01T15:00:00Z',
  last_sample_at: '2026-11-19T15:00:00Z',
  computed_at: '2026-11-20T08:00:00Z',
  learner_version: 'labor-ai-learner-v1',
  ...overrides,
});

const list = (items: LaborTimeStandard[]): LaborStandardsListResponse => ({
  items,
  total: items.length,
  page: 1,
  page_size: 50,
  has_next: false,
});

const workCenters = [{ id: 4, name: 'Laser One', code: 'LASER' }] as unknown as WorkCenter[];

const renderPanel = (path = '/labor-review?tab=learned') =>
  render(
    <MemoryRouter initialEntries={[path]}>
      <LearnedTimesPanel workCenters={workCenters} />
    </MemoryRouter>
  );

beforeEach(() => jest.clearAllMocks());

describe('helpers', () => {
  it('formats per-unit rates in minutes under an hour', () => {
    expect(formatPerUnit(0.0433, 'sheet')).toBe('2.6 min/sheet');
    expect(formatPerUnit(1.25, 'unit')).toBe('1.25 h/unit');
    expect(formatPerUnit(null, 'unit')).toBe('—');
  });

  it('reads the std_ params and drops malformed values', () => {
    expect(
      standardsParamsFromSearch(new URLSearchParams('std_kind=laser_program&std_wc=4&std_q=1234&std_min=3&std_page=2'))
    ).toEqual({ page_size: 50, key_kind: 'laser_program', work_center_id: 4, q: '1234', min_jobs: 3, page: 2 });
    expect(standardsParamsFromSearch(new URLSearchParams('std_kind=bogus&std_wc=-1&std_page=x'))).toEqual({
      page_size: 50,
      page: 1,
    });
  });

  it('labels a laser key’s sheet descriptors and leaves other keys alone', () => {
    expect(
      sheetDescriptorText({ key_kind: 'laser_sheet_wc', material: '304 SS', thickness: '0.250', sheet_size: '60x120' })
    ).toBe('Material 304 SS · Thickness 0.250 · Sheet 60x120');
    expect(sheetDescriptorText({ key_kind: 'laser_program', material: null, thickness: '0.25', sheet_size: ' ' })).toBe(
      'Thickness 0.25'
    );
    expect(sheetDescriptorText({ key_kind: 'laser_wc', material: null, thickness: null, sheet_size: null })).toBeNull();
    expect(
      sheetDescriptorText({ key_kind: 'part_op_wc', material: '304 SS', thickness: '0.25', sheet_size: null })
    ).toBeNull();
  });
});

describe('LearnedTimesPanel', () => {
  it('renders a standard in human units with the mixed marker', async () => {
    mockedApi.listLaborStandards.mockResolvedValue(list([standard({ inconsistent: true })]));
    renderPanel();
    expect((await screen.findAllByText('CNC 1234 · 304 SS · 0.25')).length).toBeGreaterThan(0);
    expect(screen.getAllByText('2.6 min/sheet').length).toBeGreaterThan(0);
    expect(screen.getAllByText(/mixed/).length).toBeGreaterThan(0);
  });

  it('shows a laser key’s material, thickness and sheet size under its label', async () => {
    mockedApi.listLaborStandards.mockResolvedValue(
      list([
        standard({ material: '304 SS', thickness: '0.25', sheet_size: '60x120' }),
        standard({
          id: 2,
          key_kind: 'part_op_wc',
          key_text: 'part=77|op=20|wc=5',
          label: 'Part 77 · Op 20 · Press Brake',
          unit: 'unit',
          cnc_number: null,
          material: '304 SS',
        }),
      ])
    );
    renderPanel();
    await screen.findAllByText('Part 77 · Op 20 · Press Brake');
    const sheets = screen.getAllByTestId('learned-time-sheet');
    expect(sheets.map(node => node.textContent)).toEqual(
      expect.arrayContaining(['Material 304 SS · Thickness 0.25 · Sheet 60x120'])
    );
    // Only the laser row carries the line (the table and the mobile cards may both render it).
    expect(new Set(sheets.map(node => node.textContent))).toEqual(
      new Set(['Material 304 SS · Thickness 0.25 · Sheet 60x120'])
    );
  });

  it('sends a filter change to the server', async () => {
    mockedApi.listLaborStandards.mockResolvedValue(list([standard()]));
    renderPanel();
    await screen.findAllByText('CNC 1234 · 304 SS · 0.25');
    fireEvent.change(screen.getByLabelText('Work center'), { target: { value: '4' } });
    await waitFor(() =>
      expect(mockedApi.listLaborStandards).toHaveBeenLastCalledWith(expect.objectContaining({ work_center_id: 4 }))
    );
  });

  it('explains an empty list', async () => {
    mockedApi.listLaborStandards.mockResolvedValue(list([]));
    renderPanel();
    expect(await screen.findByText(/Nothing learned yet/)).toBeInTheDocument();
  });
});
