/**
 * NestRevisionHistory — a laser nest's change record.
 *
 * Each entry shows when (Central time) and who, Rev X -> Rev Y, the reason label, the
 * notes, every changed field old -> new, and the old / new PDF: a PDF the viewer can
 * open is a View button (the shared document preview), a withheld one is plain
 * "not available", and a side that had no PDF reads "None". A work-order nest's
 * history is fetched; a template nest's is passed in and not fetched.
 */

import React from 'react';
import { render, screen, waitFor, within } from '@testing-library/react';
import userEvent from '@testing-library/user-event';

import NestRevisionHistory from './NestRevisionHistory';
import api from '../../services/api';
import { formatCentralDateTime } from '../../utils/centralTime';
import type { LaserNestRevision } from '../../types';

jest.mock('../../services/api', () => ({
  __esModule: true,
  default: {
    getLaserNestRevisions: jest.fn(),
    downloadDocument: jest.fn(),
  },
}));

jest.mock('../ui/PdfPreview', () => ({
  __esModule: true,
  default: ({ title }: { title: string }) => <div data-testid="pdf-preview">{title}</div>,
}));

const mockApi = api as jest.Mocked<typeof api>;

const revision = (overrides: Partial<LaserNestRevision> = {}): LaserNestRevision => ({
  id: 900,
  subject_type: 'work_order_nest',
  laser_nest_id: 501,
  work_order_id: 42,
  work_order_number: 'WO-0042',
  template_id: null,
  template_nest_key: null,
  nest_label: '4471',
  previous_revision_label: 'A',
  revision_label: 'B',
  reason_code: 'material_change',
  change_notes: 'Switched to stainless per the customer.',
  changed_fields: {
    material: { old: 'A36', new: '304 SS' },
    planned_runs: { old: 10, new: 8 },
    document: {
      old: { id: 11, file_name: 'nest-4471.pdf', revision: 'A' },
      new: { id: null, file_name: null, revision: 'B' },
    },
  },
  old_document_id: 11,
  old_document_file_name: 'nest-4471.pdf',
  new_document_id: null,
  new_document_file_name: null,
  applied_from_revision_id: null,
  runs_completed_at_replacement: 4,
  planned_runs_at_replacement: 10,
  operation_status_at_replacement: 'in_progress',
  runs_started_acknowledged: true,
  created_by: 3,
  created_by_name: 'Test Planner',
  created_at: '2026-12-08T18:05:00Z',
  ...overrides,
});

beforeEach(() => {
  jest.clearAllMocks();
  window.URL.createObjectURL = jest.fn(() => 'blob:mock');
  window.URL.revokeObjectURL = jest.fn();
});

describe('NestRevisionHistory', () => {
  it('lists a work-order nest’s replacements with every recorded detail', async () => {
    mockApi.getLaserNestRevisions.mockResolvedValue({ revisions: [revision()], total: 1, limit: 1, offset: 0 });
    render(<NestRevisionHistory title="CNC# 4471" laserNestId={501} onClose={jest.fn()} />);

    const entry = await screen.findByTestId('nest-revision-900');
    expect(mockApi.getLaserNestRevisions).toHaveBeenCalledWith(501);
    expect(within(entry).getByText('Rev A → Rev B')).toBeInTheDocument();
    expect(within(entry).getByText('Material change')).toBeInTheDocument();
    expect(within(entry).getByText(formatCentralDateTime('2026-12-08T18:05:00Z'))).toBeInTheDocument();
    expect(within(entry).getByText('by Test Planner')).toBeInTheDocument();
    expect(within(entry).getByText('Switched to stainless per the customer.')).toBeInTheDocument();
    expect(within(entry).getByText('On work order WO-0042')).toBeInTheDocument();

    const materialRow = within(entry).getByRole('row', { name: /material/i });
    expect(within(materialRow).getByText('A36')).toBeInTheDocument();
    expect(within(materialRow).getByText('304 SS')).toBeInTheDocument();
    const runsRow = within(entry).getByRole('row', { name: /planned runs/i });
    expect(within(runsRow).getByText('10')).toBeInTheDocument();
    expect(within(runsRow).getByText('8')).toBeInTheDocument();

    // Old PDF openable; new PDF withheld from this viewer.
    const pdfRow = within(entry).getByRole('row', { name: /nest pdf/i });
    expect(within(pdfRow).getByRole('button', { name: /view old pdf nest-4471\.pdf/i })).toBeInTheDocument();
    expect(within(pdfRow).getByText('not available')).toBeInTheDocument();

    expect(
      within(entry).getByText(/4 of 10 runs recorded when replaced \(operation in progress\) — acknowledged/)
    ).toBeInTheDocument();
  });

  it('opens the old PDF through the shared document preview', async () => {
    const user = userEvent.setup();
    mockApi.getLaserNestRevisions.mockResolvedValue({ revisions: [revision()], total: 1, limit: 1, offset: 0 });
    mockApi.downloadDocument.mockResolvedValue(new Blob(['%PDF']));
    render(<NestRevisionHistory title="CNC# 4471" laserNestId={501} onClose={jest.fn()} />);

    await user.click(await screen.findByRole('button', { name: /view old pdf/i }));
    await waitFor(() => expect(mockApi.downloadDocument).toHaveBeenCalledWith(11));
    expect(await screen.findByTestId('pdf-preview')).toHaveTextContent('4471 — Rev A');
  });

  it('reads "None" for a side that had no PDF', async () => {
    mockApi.getLaserNestRevisions.mockResolvedValue({
      revisions: [
        revision({
          changed_fields: { document: { old: null, new: { id: 12, file_name: 'nest-new.pdf', revision: 'A' } } },
          old_document_id: null,
          old_document_file_name: null,
          new_document_id: 12,
          new_document_file_name: 'nest-new.pdf',
        }),
      ],
      total: 1,
      limit: 1,
      offset: 0,
    });
    render(<NestRevisionHistory title="CNC# 4471" laserNestId={501} onClose={jest.fn()} />);

    const pdfRow = await screen.findByRole('row', { name: /nest pdf/i });
    expect(within(pdfRow).getByText('None')).toBeInTheDocument();
    expect(within(pdfRow).getByRole('button', { name: /view new pdf nest-new\.pdf/i })).toBeInTheDocument();
    expect(screen.getByText('No nest fields changed — new PDF only.')).toBeInTheDocument();
  });

  it('says the previous PDF no longer exists when its document row is gone', async () => {
    mockApi.getLaserNestRevisions.mockResolvedValue({
      revisions: [
        revision({
          changed_fields: {
            document: {
              old: { id: 11, file_name: null, revision: null, missing: true },
              new: { id: 12, file_name: 'nest-new.pdf', revision: 'A' },
            },
          },
          old_document_id: null,
          old_document_file_name: null,
          new_document_id: 12,
          new_document_file_name: 'nest-new.pdf',
        }),
      ],
      total: 1,
      limit: 1,
      offset: 0,
    });
    render(<NestRevisionHistory title="CNC# 4471" laserNestId={501} onClose={jest.fn()} />);

    const pdfRow = await screen.findByRole('row', { name: /nest pdf/i });
    expect(within(pdfRow).getByText('previous PDF no longer exists')).toBeInTheDocument();
    expect(within(pdfRow).queryByText('None')).not.toBeInTheDocument();
  });

  it('explains a nest that arrived already revised, with no history on this job', async () => {
    mockApi.getLaserNestRevisions.mockResolvedValue({ revisions: [], total: 0, limit: 0, offset: 0 });
    render(<NestRevisionHistory title="CNC# 4471" laserNestId={501} currentRevision="C" onClose={jest.fn()} />);

    expect(await screen.findByText('Rev C — revised before this job was created')).toBeInTheDocument();
    expect(screen.getByText(/no changes have been recorded on this job/i)).toBeInTheDocument();
    expect(screen.queryByText('No replacements recorded')).not.toBeInTheDocument();
  });

  it('renders a template nest’s history from the list it was given, without fetching', () => {
    render(
      <NestRevisionHistory
        title="CNC# 4471"
        revisions={[
          revision({ id: 901, subject_type: 'template_nest', work_order_number: null, reason_code: 'part_change' }),
        ]}
        onClose={jest.fn()}
      />
    );
    expect(mockApi.getLaserNestRevisions).not.toHaveBeenCalled();
    const entry = screen.getByTestId('nest-revision-901');
    expect(within(entry).getByText('Parts added/removed')).toBeInTheDocument();
    expect(within(entry).getByText('Changed in the template’s stored plan')).toBeInTheDocument();
  });

  it('shows an error with Retry when the history cannot be read', async () => {
    const user = userEvent.setup();
    mockApi.getLaserNestRevisions
      .mockRejectedValueOnce({ response: { status: 404, data: { detail: 'Laser nest not found' } } })
      .mockResolvedValueOnce({ revisions: [], total: 0, limit: 0, offset: 0 });
    render(<NestRevisionHistory title="CNC# 4471" laserNestId={501} onClose={jest.fn()} />);

    expect(await screen.findByText('Laser nest not found')).toBeInTheDocument();
    await user.click(screen.getByRole('button', { name: /retry/i }));
    expect(await screen.findByText('No replacements recorded')).toBeInTheDocument();
  });
});
