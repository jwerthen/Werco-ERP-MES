import { KioskApiError, uploadSuggestionPhoto } from './kioskStationClient';

function jsonResponse(body: unknown, status = 200): Response {
  return { ok: status >= 200 && status < 300, status, json: async () => body } as Response;
}

describe('kioskStationClient.uploadSuggestionPhoto (PR 5c)', () => {
  let fetchMock: jest.Mock;
  const originalFetch = global.fetch;
  const PHOTO = new File(['jpeg'], 'gusset.jpg', { type: 'image/jpeg', lastModified: 1 });

  beforeEach(() => {
    localStorage.clear();
    fetchMock = jest.fn();
    global.fetch = fetchMock as typeof fetch;
  });

  afterEach(() => {
    global.fetch = originalFetch;
    localStorage.clear();
  });

  it('POSTs multipart `file` to the in-fence photo route under the badge token, never the user session', async () => {
    localStorage.setItem('access_token', 'normal-user-token');
    const stored = {
      document_id: 88,
      document_number: 'DOC-TEST-0001',
      file_name: 'gusset.jpg',
      mime_type: 'image/jpeg',
      file_size: 4,
    };
    fetchMock.mockResolvedValueOnce(jsonResponse(stored, 201));

    expect(await uploadSuggestionPhoto('operator-token-a', 31, PHOTO)).toEqual(stored);

    expect(fetchMock).toHaveBeenCalledTimes(1);
    const [url, init] = fetchMock.mock.calls[0];
    expect(url).toMatch(/\/shop-floor\/operations\/31\/change-suggestions\/photo$/);
    expect(init.method).toBe('POST');
    expect(init.headers).toEqual({ Authorization: 'Bearer operator-token-a', 'X-Requested-With': 'XMLHttpRequest' });
    // No Content-Type: the browser must set the multipart boundary.
    expect(Object.keys(init.headers)).not.toContain('Content-Type');
    expect(init.body).toBeInstanceOf(FormData);
    expect((init.body as FormData).get('file')).toBeInstanceOf(File);
    expect(((init.body as FormData).get('file') as File).name).toBe('gusset.jpg');
  });

  it('a refusal throws KioskApiError carrying the server status and detail', async () => {
    fetchMock.mockResolvedValueOnce(jsonResponse({ detail: 'Attachment exceeds the 10 MB limit' }, 413));
    const err = await uploadSuggestionPhoto('operator-token-a', 31, PHOTO).catch(e => e);
    expect(err).toBeInstanceOf(KioskApiError);
    expect(err.status).toBe(413);
    expect(err.detail).toBe('Attachment exceeds the 10 MB limit');
  });
});
