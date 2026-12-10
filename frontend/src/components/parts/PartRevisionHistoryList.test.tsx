/**
 * PartRevisionHistoryList — linked records are shown BY ID ONLY ("Drawing #<id>", "ECO #<id>"),
 * and the list itself reads nothing: no document title is ever fetched to decorate a link.
 */
import React from 'react';
import { render, screen, fireEvent } from '@testing-library/react';
import api from '../../services/api';
import { PartRevisionHistoryList } from './PartRevisionHistoryList';
import type { PartRevisionHistoryEntry } from '../../types';

jest.mock('../../services/api', () => ({
  __esModule: true,
  default: { getDocument: jest.fn(), getDocuments: jest.fn(), getECO: jest.fn() },
}));

const mockedApi = api as jest.Mocked<typeof api>;

const entries: PartRevisionHistoryEntry[] = [
  {
    id: 2,
    part_id: 7,
    revision: 'C',
    previous_revision: 'B',
    reason: 'Customer drawing change notice',
    effective_at: '2026-04-02T15:00:00Z',
    source_document_id: 55,
    eco_id: 12,
    created_by_name: 'Pat Example',
  },
  {
    id: 1,
    part_id: 7,
    revision: 'B',
    previous_revision: 'A',
    reason: 'Hole pattern moved',
    effective_at: '2026-02-01T15:00:00Z',
  },
];

describe('PartRevisionHistoryList', () => {
  it('links the source drawing by id and opens it through the callback', () => {
    const onOpenDocument = jest.fn();
    render(<PartRevisionHistoryList history={entries} error={false} onOpenDocument={onOpenDocument} />);
    fireEvent.click(screen.getByRole('button', { name: 'Drawing #55' }));
    expect(onOpenDocument).toHaveBeenCalledWith(55);
    expect(screen.getByText('ECO #12')).toBeInTheDocument();
    expect(screen.queryByRole('link', { name: /eco/i })).not.toBeInTheDocument();
    expect(mockedApi.getDocument).not.toHaveBeenCalled();
    expect(mockedApi.getDocuments).not.toHaveBeenCalled();
    expect(mockedApi.getECO).not.toHaveBeenCalled();
  });

  it('renders the drawing id as plain text without an open callback', () => {
    render(<PartRevisionHistoryList history={entries} error={false} />);
    expect(screen.getByText('Drawing #55')).toBeInTheDocument();
    expect(screen.queryByRole('button', { name: 'Drawing #55' })).not.toBeInTheDocument();
  });

  it('shows loading, empty and error states', () => {
    const { rerender } = render(<PartRevisionHistoryList history={null} error={false} />);
    expect(screen.getByText('Loading…')).toBeInTheDocument();
    rerender(<PartRevisionHistoryList history={[]} error={false} />);
    expect(screen.getByText('No revision changes recorded yet.')).toBeInTheDocument();
    rerender(<PartRevisionHistoryList history={null} error />);
    expect(screen.getByText('Revision history could not be loaded.')).toBeInTheDocument();
  });
});
