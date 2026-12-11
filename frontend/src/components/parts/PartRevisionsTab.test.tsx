/**
 * PartRevisionsTab — reads `GET /parts/{id}/revisions` for its part, re-reads when the page bumps
 * `reloadKey` (a revision was just recorded), and says so when the read fails.
 */
import React from 'react';
import { render, screen, waitFor } from '@testing-library/react';
import api from '../../services/api';
import { PartRevisionsTab } from './PartRevisionsTab';
import type { PartRevisionHistoryEntry } from '../../types';

jest.mock('../../services/api', () => ({
  __esModule: true,
  default: { getPartRevisions: jest.fn() },
}));

const mockedApi = api as jest.Mocked<typeof api>;

const revC: PartRevisionHistoryEntry = {
  id: 2,
  part_id: 7,
  revision: 'C',
  previous_revision: 'B',
  reason: 'Hole pattern moved',
  effective_at: '2026-04-02T15:00:00Z',
};

beforeEach(() => {
  jest.clearAllMocks();
});

describe('PartRevisionsTab', () => {
  it('reads the part history and re-reads it when reloadKey changes', async () => {
    mockedApi.getPartRevisions.mockResolvedValueOnce([]).mockResolvedValueOnce([revC]);
    const { rerender } = render(<PartRevisionsTab partId={7} reloadKey={0} />);
    expect(await screen.findByText('No revision changes recorded yet.')).toBeInTheDocument();
    expect(mockedApi.getPartRevisions).toHaveBeenCalledWith(7);

    rerender(<PartRevisionsTab partId={7} reloadKey={1} />);
    expect(await screen.findByText('Rev C')).toBeInTheDocument();
    expect(mockedApi.getPartRevisions).toHaveBeenCalledTimes(2);
  });

  it('does not re-read on an unrelated re-render', async () => {
    mockedApi.getPartRevisions.mockResolvedValue([revC]);
    const { rerender } = render(<PartRevisionsTab partId={7} reloadKey={0} />);
    await screen.findByText('Rev C');
    rerender(<PartRevisionsTab partId={7} reloadKey={0} onOpenDocument={jest.fn()} />);
    await waitFor(() => expect(mockedApi.getPartRevisions).toHaveBeenCalledTimes(1));
  });

  it('shows the error text when the read fails', async () => {
    mockedApi.getPartRevisions.mockRejectedValue(new Error('boom'));
    render(<PartRevisionsTab partId={7} />);
    expect(await screen.findByText('Revision history could not be loaded.')).toBeInTheDocument();
  });

  it('ignores a slow response for a part it has moved away from', async () => {
    let resolveFirst: (rows: PartRevisionHistoryEntry[]) => void = () => undefined;
    mockedApi.getPartRevisions
      .mockImplementationOnce(() => new Promise(resolve => (resolveFirst = resolve)))
      .mockResolvedValueOnce([{ ...revC, id: 9, part_id: 8, revision: 'F' }]);
    const { rerender } = render(<PartRevisionsTab partId={7} />);
    rerender(<PartRevisionsTab partId={8} />);
    expect(await screen.findByText('Rev F')).toBeInTheDocument();
    resolveFirst([revC]);
    await waitFor(() => expect(screen.queryByText('Rev C')).not.toBeInTheDocument());
    expect(screen.getByText('Rev F')).toBeInTheDocument();
  });
});
