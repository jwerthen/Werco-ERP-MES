import React from 'react';
import { render, screen, fireEvent, waitFor } from '@testing-library/react';
import LaserNestOperatorPanel from './LaserNestOperatorPanel';
import { LaserNestInfo } from '../../types';
import api from '../../services/api';

jest.mock('../ui/InlinePdfViewer', () => ({
  __esModule: true,
  default: ({ url }: { url: string }) => <div data-testid="inline-pdf-viewer" data-pdf-url={url} />,
}));

jest.mock('../../services/api', () => ({
  __esModule: true,
  default: { fetchLaserNestDocument: jest.fn() },
}));

const mockApi = api as jest.Mocked<typeof api>;

const baseNest: LaserNestInfo = {
  id: 42,
  nest_name: 'Nest Alpha',
  cnc_number: '7788',
  cnc_file_name: null,
  planned_runs: 6,
  completed_runs: 2,
  remaining_runs: 4,
  material: '304 SS',
  thickness: '0.125"',
  sheet_size: '48x96',
  has_document: false,
};

describe('LaserNestOperatorPanel', () => {
  beforeEach(() => jest.clearAllMocks());

  it('surfaces the CNC number and runs progress', () => {
    render(<LaserNestOperatorPanel nest={baseNest} />);
    expect(screen.getByText(/CNC# 7788/)).toBeInTheDocument();
    // Runs render across nodes ("2 / 6 runs"); assert via the panel's text content.
    const panel = screen.getByTestId('laser-nest-operator-panel');
    expect(panel).toHaveTextContent('2');
    expect(panel).toHaveTextContent('6');
    expect(panel).toHaveTextContent(/runs/i);
    expect(screen.getByText(/304 SS/)).toBeInTheDocument();
    // Dark surface + solid border. A /5 red wash is what Android paints opaque.
    expect(panel.className).toContain('bg-fd-sunken');
    expect(panel.className).toContain('border-fd-red');
    expect(panel.className).not.toContain('bg-fd-red/');
    expect(screen.getByText(/304 SS/).parentElement?.className).toContain('text-fd-body');
  });

  it('does not show a Preview button when there is no attached PDF', () => {
    render(<LaserNestOperatorPanel nest={baseNest} />);
    expect(screen.queryByRole('button', { name: /preview nest/i })).not.toBeInTheDocument();
  });

  it('expands the in-app PDF preview (object URL from a mocked blob) when Preview is tapped', async () => {
    mockApi.fetchLaserNestDocument.mockResolvedValue('blob:operator-nest');
    render(
      <LaserNestOperatorPanel
        nest={{ ...baseNest, has_document: true, document_id: 99, document_file_name: 'cut.pdf' }}
      />
    );

    fireEvent.click(screen.getByRole('button', { name: /preview nest/i }));

    await waitFor(() => expect(mockApi.fetchLaserNestDocument).toHaveBeenCalledWith(42));
    expect(await screen.findByTestId('inline-pdf-viewer')).toHaveAttribute('data-pdf-url', 'blob:operator-nest');
  });
});

// PR 6b, owner decision Q1: the floor shows the parts a nest cuts — the server sends confirmed
// lines only, never the raw PDF reference, and none at all when the viewer may not open the PDF.
describe('LaserNestOperatorPanel — parts lines', () => {
  it('lists each confirmed part with its find #, part number, name and quantities', () => {
    render(
      <LaserNestOperatorPanel
        nest={{
          ...baseNest,
          parts: [
            {
              find_number: '29-2',
              part_id: 71,
              part_number: 'ZZ-100-TEST-A-29-2',
              part_name: 'Outer wall',
              sheet_qty: 12,
              qty_per_run: 2,
              total_qty: 24,
            },
            { find_number: null, part_id: 72, part_number: 'ZZ-100-TEST-A-30', sheet_qty: 5, total_qty: 5 },
          ],
        }}
      />
    );
    const list = screen.getByRole('list', { name: /parts cut by this nest/i });
    const items = list.querySelectorAll('li');
    expect(items).toHaveLength(2);
    expect(items[0]).toHaveTextContent('#29-2');
    expect(items[0]).toHaveTextContent('ZZ-100-TEST-A-29-2');
    expect(items[0]).toHaveTextContent('Outer wall');
    expect(items[0]).toHaveTextContent('×2/sheet');
    expect(items[0]).toHaveTextContent('24 job total');
    // No per-run figure: the program's pieces across its runs.
    expect(items[1]).toHaveTextContent('×5');
  });

  it('renders nothing for an absent or empty list (an older server, or a PDF the viewer may not open)', () => {
    const { rerender } = render(<LaserNestOperatorPanel nest={baseNest} />);
    expect(screen.queryByTestId('laser-nest-operator-parts')).not.toBeInTheDocument();
    rerender(<LaserNestOperatorPanel nest={{ ...baseNest, parts: [] }} />);
    expect(screen.queryByTestId('laser-nest-operator-parts')).not.toBeInTheDocument();
  });
});
