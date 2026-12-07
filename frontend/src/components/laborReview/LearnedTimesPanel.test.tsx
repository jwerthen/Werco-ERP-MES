/**
 * LearnedTimesPanel — the Labor Review "Learned times" tab.
 *
 * Pins: rows read in human units ("2.6 min/sheet"), an inconsistent standard is marked mixed,
 * setup shows only with two or more setup jobs, filters live in the URL (`std_*`) and go to
 * the server, malformed URL values are dropped, the empty state explains why, and a laser
 * key names its sheet descriptors (material / thickness / sheet size) under the label.
 *
 * Owner ruling A (2026-12-07): the tab opens on laser nests (`key_group=nest`), a kind implies
 * its own group, and each row shows its per-sheet rate beside the pooled totals (total sheets,
 * total hours, Σhours ÷ Σsheets), the work center and the last run in Central time; the page
 * exports through the shared CSV path.
 */
import React from 'react';
import { fireEvent, render, screen, waitFor, within } from '@testing-library/react';
import { MemoryRouter } from 'react-router-dom';
import api from '../../services/api';
import {
  LearnedTimesPanel,
  activeStandardGroup,
  formatPerUnit,
  pooledMathText,
  sheetDescriptorText,
  standardsParamsFromSearch,
  unitCountText,
} from './LearnedTimesPanel';
import type { LaborStandardsListResponse, LaborTimeStandard } from '../../types/laborAi';
import type { WorkCenter } from '../../types';
import { formatCentralDateTime } from '../../utils/centralTime';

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
  learner_version: 'labor-learner-3',
  hours_total: 1.65,
  units_total: 22,
  totals_jobs: 7,
  pooled_hours_per_unit: 0.075,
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
    // A malformed kind or group falls back to the default group, laser nests.
    expect(
      standardsParamsFromSearch(new URLSearchParams('std_kind=bogus&std_group=nope&std_wc=-1&std_page=x'))
    ).toEqual({
      page_size: 50,
      key_group: 'nest',
      page: 1,
    });
  });

  it('opens on laser nests; std_group picks another group and "all" drops the group', () => {
    expect(standardsParamsFromSearch(new URLSearchParams(''))).toEqual({ page_size: 50, key_group: 'nest', page: 1 });
    expect(standardsParamsFromSearch(new URLSearchParams('std_group=part')).key_group).toBe('part');
    expect(standardsParamsFromSearch(new URLSearchParams('std_group=all')).key_group).toBeUndefined();
    // A kind is narrower than its group: it is sent alone, and the group shown is its own.
    const params = standardsParamsFromSearch(new URLSearchParams('std_group=nest&std_kind=part_op'));
    expect(params.key_kind).toBe('part_op');
    expect(params.key_group).toBeUndefined();
    expect(activeStandardGroup(new URLSearchParams('std_group=nest&std_kind=part_op'))).toBe('part');
    expect(activeStandardGroup(new URLSearchParams('std_kind=laser_wc'))).toBe('laser_sheet');
    expect(activeStandardGroup(new URLSearchParams(''))).toBe('nest');
  });

  it('writes the pooled totals in the standard’s own unit', () => {
    expect(unitCountText(22, 'sheet')).toBe('22 sheets');
    expect(unitCountText(1, 'sheet')).toBe('1 sheet');
    expect(unitCountText(7.25, 'unit')).toBe('7.3 units');
    expect(unitCountText(3, 'entry')).toBe('3 entries');
    expect(unitCountText(null, 'sheet')).toBe('—');
    expect(pooledMathText(standard())).toBe('1.65 h ÷ 22 sheets over 7 jobs = 4.5 min/sheet');
    expect(pooledMathText(standard({ hours_total: null, units_total: null, pooled_hours_per_unit: null }))).toBeNull();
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

  it('asks the server for laser nests by default and shows the per-sheet math columns', async () => {
    mockedApi.listLaborStandards.mockResolvedValue(list([standard()]));
    renderPanel();
    await screen.findAllByText('CNC 1234 · 304 SS · 0.25');
    expect(mockedApi.listLaborStandards).toHaveBeenLastCalledWith(
      expect.objectContaining({ key_group: 'nest', page: 1 })
    );
    expect(screen.getByLabelText('Show')).toHaveValue('nest');
    const table = screen.getByTestId('data-table');
    for (const header of ['Typical', 'Pooled', 'Total', 'Total hours', 'Jobs', 'Work center', 'Last run']) {
      expect(within(table).getByRole('columnheader', { name: header })).toBeInTheDocument();
    }
    expect(within(table).getByText('2.6 min/sheet')).toBeInTheDocument(); // the nest's own median rate
    expect(within(table).getByText('4.5 min/sheet')).toBeInTheDocument(); // Σhours ÷ Σsheets
    expect(within(table).getByText('22 sheets')).toBeInTheDocument();
    expect(within(table).getByText('1.65 h')).toBeInTheDocument();
    expect(within(table).getByText('Laser One')).toBeInTheDocument();
    expect(within(table).getByText('7')).toBeInTheDocument();
    // Last run in shop-local Central time, not the viewer's zone.
    expect(within(table).getByText(formatCentralDateTime('2026-11-19T15:00:00Z'))).toBeInTheDocument();
    // The pooled division is spelled out for a screen reader.
    expect(within(table).getByText(/1\.65 h ÷ 22 sheets over 7 jobs/)).toHaveClass('sr-only');
  });

  it('switches group through the URL and clears a kind from the old group', async () => {
    mockedApi.listLaborStandards.mockResolvedValue(list([standard()]));
    renderPanel('/labor-review?tab=learned&std_kind=laser_file');
    await screen.findAllByText('CNC 1234 · 304 SS · 0.25');
    expect(screen.getByLabelText('Show')).toHaveValue('nest');
    // The kind list follows the group.
    const kindOptions = Array.from((screen.getByLabelText('Kind') as HTMLSelectElement).options).map(o => o.value);
    expect(kindOptions).toEqual(['', 'laser_program', 'laser_file']);

    fireEvent.change(screen.getByLabelText('Show'), { target: { value: 'part' } });
    await waitFor(() =>
      expect(mockedApi.listLaborStandards).toHaveBeenLastCalledWith(expect.objectContaining({ key_group: 'part' }))
    );
    expect(mockedApi.listLaborStandards.mock.lastCall?.[0]?.key_kind).toBeUndefined();

    fireEvent.change(screen.getByLabelText('Show'), { target: { value: 'all' } });
    await waitFor(() => expect(mockedApi.listLaborStandards.mock.lastCall?.[0]?.key_group).toBeUndefined());
  });

  it('keeps the group when a kind is picked and then cleared', async () => {
    mockedApi.listLaborStandards.mockResolvedValue(list([standard()]));
    renderPanel('/labor-review?tab=learned&std_group=part');
    await screen.findAllByText('CNC 1234 · 304 SS · 0.25');
    fireEvent.change(screen.getByLabelText('Kind'), { target: { value: 'part_op_wc' } });
    await waitFor(() => expect(mockedApi.listLaborStandards.mock.lastCall?.[0]?.key_kind).toBe('part_op_wc'));
    fireEvent.change(screen.getByLabelText('Kind'), { target: { value: '' } });
    await waitFor(() =>
      expect(mockedApi.listLaborStandards).toHaveBeenLastCalledWith(expect.objectContaining({ key_group: 'part' }))
    );
  });

  it('exports the page through the shared CSV path with the totals', async () => {
    // DataTable's csvExport serializes with buildCsv → escapeCsvField: record the Blob text.
    const RealBlob = window.Blob;
    const parts: BlobPart[][] = [];
    function RecordingBlob(blobParts?: BlobPart[], options?: BlobPropertyBag): Blob {
      parts.push(blobParts ?? []);
      return new RealBlob(blobParts, options);
    }
    window.Blob = RecordingBlob as unknown as typeof Blob;
    const click = jest.spyOn(HTMLAnchorElement.prototype, 'click').mockImplementation(() => {});
    Object.defineProperty(URL, 'createObjectURL', { value: jest.fn(() => 'blob:x'), configurable: true });
    Object.defineProperty(URL, 'revokeObjectURL', { value: jest.fn(), configurable: true });
    try {
      mockedApi.listLaborStandards.mockResolvedValue(list([standard({ label: '=CNC 9 · 304 SS' })]));
      renderPanel();
      await screen.findAllByText('=CNC 9 · 304 SS');
      fireEvent.click(screen.getByRole('button', { name: /Export page/ }));
      expect(click).toHaveBeenCalledTimes(1);
      const [header, row] = parts[0].join('').trim().split('\n');
      expect(header).toBe(
        'Kind,What,Work center,Jobs,Typical,Pooled,Total,Total hours,Usual range,Setup,Confidence,Last run'
      );
      // Formula-initiating text is neutralized by the shared serializer.
      expect(row).toContain("'=CNC 9 · 304 SS");
      expect(row).toContain('2.6 min/sheet,4.5 min/sheet,22 sheets,1.65 h');
      expect(row).toContain('Laser One');
    } finally {
      window.Blob = RealBlob;
      click.mockRestore();
    }
  });

  it('explains an empty nest list and points at everything learned', async () => {
    mockedApi.listLaborStandards.mockResolvedValue(list([]));
    renderPanel();
    expect(await screen.findByText('No laser nest has a learned time yet.')).toBeInTheDocument();
    expect(screen.getByText(/Everything learned/, { selector: 'p, div, span' })).toBeInTheDocument();
  });

  it('explains an empty list when nothing at all is learned', async () => {
    mockedApi.listLaborStandards.mockResolvedValue(list([]));
    renderPanel('/labor-review?tab=learned&std_group=all');
    expect(await screen.findByText(/Nothing learned yet/)).toBeInTheDocument();
  });
});
