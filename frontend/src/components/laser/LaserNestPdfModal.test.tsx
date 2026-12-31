import React from 'react';
import { fireEvent, render, screen, waitFor } from '@testing-library/react';
import LaserNestPdfModal from './LaserNestPdfModal';
import api from '../../services/api';

jest.mock('../ui/InlinePdfViewer', () => ({
  __esModule: true,
  default: ({ url, title }: { url: string; title: string }) => (
    <div data-testid="inline-pdf-viewer" data-pdf-url={url} aria-label={title} />
  ),
}));

jest.mock('../../services/api', () => ({
  __esModule: true,
  default: { fetchLaserNestDocument: jest.fn() },
}));

const mockApi = api as jest.Mocked<typeof api>;

describe('LaserNestPdfModal', () => {
  beforeEach(() => {
    jest.clearAllMocks();
  });

  it('loads nothing while closed', () => {
    render(<LaserNestPdfModal laserNestId={null} title="CNC# 06779" onClose={jest.fn()} />);
    expect(screen.queryByRole('dialog')).not.toBeInTheDocument();
    expect(mockApi.fetchLaserNestDocument).not.toHaveBeenCalled();
  });

  it('fetches only the opened nest and shows the inline viewer', async () => {
    mockApi.fetchLaserNestDocument.mockResolvedValue('blob:nest-06779');
    render(<LaserNestPdfModal laserNestId={11} title="CNC# 06779" fileName="06779.pdf" onClose={jest.fn()} />);

    expect(await screen.findByRole('dialog', { name: 'Preview CNC# 06779' })).toBeInTheDocument();
    await waitFor(() => expect(mockApi.fetchLaserNestDocument).toHaveBeenCalledWith(11));
    expect(mockApi.fetchLaserNestDocument).toHaveBeenCalledTimes(1);
    expect(await screen.findByTestId('inline-pdf-viewer')).toHaveAttribute('data-pdf-url', 'blob:nest-06779');
    await waitFor(() => expect(screen.getByTestId('inline-pdf-viewer')).toBeInTheDocument());
  });

  it('says the nest PDF is not available on a 404 instead of an empty viewer', async () => {
    mockApi.fetchLaserNestDocument.mockRejectedValue({ response: { status: 404 } });
    render(<LaserNestPdfModal laserNestId={3} title="CNC# 08001" onClose={jest.fn()} />);

    expect(await screen.findByText('Nest PDF not available.')).toBeInTheDocument();
    expect(screen.queryByTestId('inline-pdf-viewer')).not.toBeInTheDocument();
  });

  it('closes from the close control', async () => {
    mockApi.fetchLaserNestDocument.mockResolvedValue('blob:nest');
    const onClose = jest.fn();
    render(<LaserNestPdfModal laserNestId={11} title="CNC# 06779" onClose={onClose} />);
    expect(await screen.findByTestId('inline-pdf-viewer')).toBeInTheDocument();
    fireEvent.click(screen.getByRole('button', { name: 'Close preview' }));
    expect(onClose).toHaveBeenCalledTimes(1);
  });
});
