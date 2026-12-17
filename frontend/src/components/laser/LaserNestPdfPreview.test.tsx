import React from 'react';
import { render, screen, waitFor } from '@testing-library/react';
import LaserNestPdfPreview from './LaserNestPdfPreview';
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

describe('LaserNestPdfPreview', () => {
  beforeEach(() => {
    jest.clearAllMocks();
  });

  it('fetches the nest PDF and renders it in the in-app viewer with the blob object URL', async () => {
    mockApi.fetchLaserNestDocument.mockResolvedValue('blob:mock-nest-url');

    render(<LaserNestPdfPreview laserNestId={9} fileName="nest-9.pdf" />);

    expect(screen.getByTestId('laser-nest-pdf-loading')).toBeInTheDocument();

    await waitFor(() => expect(mockApi.fetchLaserNestDocument).toHaveBeenCalledWith(9));

    const viewer = await screen.findByTestId('inline-pdf-viewer');
    expect(viewer).toHaveAttribute('data-pdf-url', 'blob:mock-nest-url');
    expect(viewer).toHaveAttribute('aria-label', 'nest-9.pdf');
    expect(document.querySelector('object, embed, iframe')).not.toBeInTheDocument();
  });

  it('revokes the object URL on unmount', async () => {
    mockApi.fetchLaserNestDocument.mockResolvedValue('blob:revoke-me');
    const revokeSpy = jest.spyOn(window.URL, 'revokeObjectURL');

    const { unmount } = render(<LaserNestPdfPreview laserNestId={1} />);
    await waitFor(() => expect(mockApi.fetchLaserNestDocument).toHaveBeenCalled());

    unmount();
    expect(revokeSpy).toHaveBeenCalledWith('blob:revoke-me');
    revokeSpy.mockRestore();
  });

  it('shows an error state when the fetch fails', async () => {
    mockApi.fetchLaserNestDocument.mockRejectedValue(new Error('403'));
    render(<LaserNestPdfPreview laserNestId={2} />);
    expect(await screen.findByText(/could not load the nest pdf/i)).toBeInTheDocument();
  });

  // A 404 is how the server answers a nest PDF the person may not view (a restricted or
  // export-controlled document) as well as a missing one: "not available", not an error.
  it('reads a 404 as not available rather than a failure', async () => {
    mockApi.fetchLaserNestDocument.mockRejectedValue({ response: { status: 404 } });
    render(<LaserNestPdfPreview laserNestId={3} />);
    expect(await screen.findByText('Nest PDF not available.')).toBeInTheDocument();
    expect(screen.queryByRole('alert')).not.toBeInTheDocument();
    expect(screen.queryByText(/could not load the nest pdf/i)).not.toBeInTheDocument();
  });

  // Kiosk transport injection (Kiosk Foundry Redesign): a provided fetchBlob
  // fully replaces the global-axios default so fenced kiosk surfaces never
  // drive the /login-redirecting client.
  it('uses an injected fetchBlob instead of the api client when provided', async () => {
    const fetchBlob = jest.fn().mockResolvedValue('blob:kiosk-transport');

    render(<LaserNestPdfPreview laserNestId={7} fileName="nest-7.pdf" fetchBlob={fetchBlob} />);

    expect(await screen.findByTestId('inline-pdf-viewer')).toHaveAttribute('data-pdf-url', 'blob:kiosk-transport');
    expect(fetchBlob).toHaveBeenCalledTimes(1);
    expect(mockApi.fetchLaserNestDocument).not.toHaveBeenCalled();
  });

  it('shows the error state when the injected fetchBlob rejects (never navigates)', async () => {
    const fetchBlob = jest.fn().mockRejectedValue(new Error('badge session expired'));
    render(<LaserNestPdfPreview laserNestId={8} fetchBlob={fetchBlob} />);
    expect(await screen.findByText(/could not load the nest pdf/i)).toBeInTheDocument();
    expect(mockApi.fetchLaserNestDocument).not.toHaveBeenCalled();
  });
});
