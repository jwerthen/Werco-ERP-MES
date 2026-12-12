/**
 * MRP skipped-lines report (retired components).
 *
 * A run skips BOM lines whose component is deleted / inactive / not in this
 * company and reports them: `total_skipped_lines` on every run object, the
 * capped `skipped_lines` list only on GET /mrp/runs/{id}. Both are optional —
 * an API that predates them must render exactly as before.
 */

import React from 'react';
import { render, screen, fireEvent, within } from '@testing-library/react';
import { MemoryRouter } from 'react-router-dom';
import api from '../services/api';
import MRPPage from './MRP';
import { getTotalSkippedLines, isWorkOrderPartSkip, skipReasonLabel } from '../utils/mrpSkippedLines';

jest.mock('../hooks/usePermissions', () => ({ usePermissions: () => ({ role: 'manager' }) }));

jest.mock('../services/api', () => ({
  __esModule: true,
  default: {
    getMRPRuns: jest.fn(),
    getMRPRun: jest.fn(),
    getMRPShortages: jest.fn(),
    getMRPActions: jest.fn(),
    runMRP: jest.fn(),
    processMRPAction: jest.fn(),
  },
}));

const mockedApi = api as jest.Mocked<typeof api>;

const baseRun = {
  id: 12,
  run_number: 'MRP-ZZ-012',
  planning_horizon_days: 90,
  status: 'complete' as const,
  started_at: '2026-12-01T10:00:00Z',
  completed_at: '2026-12-01T10:05:00Z',
  total_parts_analyzed: 5,
  total_requirements: 3,
  total_actions: 0,
  created_at: '2026-12-01T10:00:00Z',
};

const emptyShortages = {
  mrp_run_id: 12,
  mrp_run_number: 'MRP-ZZ-012',
  total_shortages: 0,
  expedite_count: 0,
  shortages: [],
};

const skippedLines = [
  {
    work_order_number: 'WO-ZZ-0001',
    bom_id: 7,
    bom_revision: 'B',
    item_number: 10,
    component_part_id: 900,
    component_part_number: 'ZZ-900-TEST-A',
    reason: 'deleted' as const,
    quantity_skipped: 4,
    bom_level: 1,
  },
  {
    work_order_number: 'WO-ZZ-0001',
    bom_id: 7,
    bom_revision: 'B',
    item_number: 20,
    component_part_id: 901,
    component_part_number: 'ZZ-901-TEST-B',
    reason: 'inactive' as const,
    quantity_skipped: 2,
    bom_level: 1,
  },
  {
    work_order_number: null,
    bom_id: null,
    bom_revision: null,
    item_number: null,
    component_part_id: null,
    component_part_number: null,
    reason: 'not_in_company' as const,
    quantity_skipped: null,
    bom_level: null,
  },
];

function renderMRP() {
  return render(
    <MemoryRouter>
      <MRPPage />
    </MemoryRouter>
  );
}

async function openRun(runNumber: string) {
  fireEvent.click(await screen.findByRole('button', { name: `View MRP run ${runNumber}` }));
  return screen.findByTestId('mrp-skipped-lines');
}

describe('MRP skipped retired-component lines', () => {
  beforeEach(() => {
    jest.clearAllMocks();
    mockedApi.getMRPShortages.mockResolvedValue(emptyShortages);
    mockedApi.getMRPActions.mockResolvedValue([]);
  });

  it('hides the tile and the detail section when the field is absent', async () => {
    mockedApi.getMRPRuns.mockResolvedValue([baseRun]);
    renderMRP();
    fireEvent.click(await screen.findByRole('button', { name: 'View MRP run MRP-ZZ-012' }));
    expect(await screen.findByText('No actions in this run')).toBeInTheDocument();
    expect(screen.queryByText(/Skipped: retired components/)).not.toBeInTheDocument();
    expect(screen.queryByTestId('mrp-skipped-lines')).not.toBeInTheDocument();
    expect(mockedApi.getMRPRun).not.toHaveBeenCalled();
  });

  it('hides the tile when total_skipped_lines is 0', async () => {
    mockedApi.getMRPRuns.mockResolvedValue([{ ...baseRun, total_skipped_lines: 0 }]);
    renderMRP();
    expect(await screen.findByText('Total Shortages')).toBeInTheDocument();
    expect(screen.queryByText(/Skipped: retired components/)).not.toBeInTheDocument();
  });

  it('shows the tile with the run count', async () => {
    mockedApi.getMRPRuns.mockResolvedValue([{ ...baseRun, total_skipped_lines: 3 }]);
    renderMRP();
    const label = await screen.findByText('Skipped: retired components');
    const tile = label.closest('.card') as HTMLElement;
    expect(within(tile).getByText('3')).toBeInTheDocument();
    expect(within(tile).getByText('Run MRP-ZZ-012')).toBeInTheDocument();
  });

  it('lists the skipped lines with readable reasons and a dash for a null part number', async () => {
    mockedApi.getMRPRuns.mockResolvedValue([{ ...baseRun, total_skipped_lines: 3 }]);
    mockedApi.getMRPRun.mockResolvedValue({ ...baseRun, total_skipped_lines: 3, skipped_lines: skippedLines });
    renderMRP();
    const section = await openRun('MRP-ZZ-012');
    expect(within(section).getByText('Skipped: retired components (3)')).toBeInTheDocument();
    expect(
      within(section).getByText(/a work order is skipped whole when its own part is deleted, so none of its/)
    ).toBeInTheDocument();
    expect(await within(section).findByText('ZZ-900-TEST-A')).toBeInTheDocument();
    expect(mockedApi.getMRPRun).toHaveBeenCalledWith(12);

    const rows = within(section).getAllByRole('row').slice(1);
    expect(rows).toHaveLength(3);
    expect(within(rows[0]).getByText('Deleted part')).toBeInTheDocument();
    expect(within(rows[1]).getByText('ZZ-901-TEST-B')).toBeInTheDocument();
    expect(within(rows[1]).getByText('Inactive part')).toBeInTheDocument();
    expect(within(rows[2]).getByText('Not in this company')).toBeInTheDocument();
    expect(within(rows[2]).getAllByRole('cell')[0]).toHaveTextContent('—');
    // Full list: no cap note.
    expect(within(section).queryByText(/Showing the first/)).not.toBeInTheDocument();
    // No entry here is a whole-work-order skip.
    expect(within(section).queryByText('Work order not planned')).not.toBeInTheDocument();
  });

  it('labels a work_order_part entry as a whole work order left unplanned, not a component', async () => {
    const woPartEntry = {
      kind: 'work_order_part' as const,
      work_order_id: 55,
      work_order_number: 'WO-ZZ-0002',
      bom_id: 8,
      bom_revision: 'A',
      bom_item_id: null,
      item_number: null,
      component_part_id: 950,
      component_part_number: 'ZZ-950-TEST-WO',
      reason: 'deleted' as const,
      quantity_skipped: 6,
      bom_level: null,
    };
    const lines = [woPartEntry, { ...skippedLines[0], kind: 'bom_line' as const }];
    mockedApi.getMRPRuns.mockResolvedValue([{ ...baseRun, total_skipped_lines: 2 }]);
    mockedApi.getMRPRun.mockResolvedValue({ ...baseRun, total_skipped_lines: 2, skipped_lines: lines });
    renderMRP();
    const section = await openRun('MRP-ZZ-012');
    expect(await within(section).findByText('ZZ-950-TEST-WO')).toBeInTheDocument();

    const rows = within(section).getAllByRole('row').slice(1);
    expect(rows).toHaveLength(2);
    expect(rows[0]).toHaveAttribute('data-skip-kind', 'work_order_part');
    const woCell = within(rows[0]).getAllByRole('cell')[0];
    expect(woCell).toHaveTextContent('Work order not planned');
    expect(woCell).toHaveTextContent('WO part ZZ-950-TEST-WO: BOM not exploded');
    expect(within(rows[0]).getByText('WO-ZZ-0002')).toBeInTheDocument();
    expect(within(rows[0]).getByText('Deleted part')).toBeInTheDocument();

    expect(rows[1]).toHaveAttribute('data-skip-kind', 'bom_line');
    expect(within(rows[1]).getAllByRole('cell')[0]).toHaveTextContent(/^ZZ-900-TEST-A$/);
    expect(within(rows[1]).queryByText('Work order not planned')).not.toBeInTheDocument();
  });

  it('discloses the cap when the list is shorter than the total', async () => {
    mockedApi.getMRPRuns.mockResolvedValue([{ ...baseRun, total_skipped_lines: 250 }]);
    mockedApi.getMRPRun.mockResolvedValue({ ...baseRun, total_skipped_lines: 250, skipped_lines: skippedLines });
    renderMRP();
    const section = await openRun('MRP-ZZ-012');
    expect(await within(section).findByText('Showing the first 3 of 250.')).toBeInTheDocument();
  });

  it('says the list is unavailable when the detail read carries none', async () => {
    mockedApi.getMRPRuns.mockResolvedValue([{ ...baseRun, total_skipped_lines: 2 }]);
    mockedApi.getMRPRun.mockResolvedValue({ ...baseRun, total_skipped_lines: 2 });
    renderMRP();
    const section = await openRun('MRP-ZZ-012');
    expect(
      await within(section).findByText('The line-by-line list is not available for this run.')
    ).toBeInTheDocument();
  });
});

describe('mrpSkippedLines accessors', () => {
  it('treats absent, null, negative and non-finite totals as zero', () => {
    expect(getTotalSkippedLines(undefined)).toBe(0);
    expect(getTotalSkippedLines({})).toBe(0);
    expect(getTotalSkippedLines({ total_skipped_lines: null })).toBe(0);
    expect(getTotalSkippedLines({ total_skipped_lines: -1 })).toBe(0);
    expect(getTotalSkippedLines({ total_skipped_lines: Number.NaN })).toBe(0);
    expect(getTotalSkippedLines({ total_skipped_lines: 4 })).toBe(4);
  });

  it('recognizes a work_order_part entry; absent or other kinds are BOM lines', () => {
    expect(isWorkOrderPartSkip({ kind: 'work_order_part' })).toBe(true);
    expect(isWorkOrderPartSkip({ kind: 'bom_line' })).toBe(false);
    expect(isWorkOrderPartSkip({})).toBe(false);
    expect(isWorkOrderPartSkip(null)).toBe(false);
  });

  it('labels known reasons and passes unknown ones through', () => {
    expect(skipReasonLabel('deleted')).toBe('Deleted part');
    expect(skipReasonLabel('inactive')).toBe('Inactive part');
    expect(skipReasonLabel('not_in_company')).toBe('Not in this company');
    expect(skipReasonLabel('something_new')).toBe('something_new');
    expect(skipReasonLabel(null)).toBe('—');
  });
});
