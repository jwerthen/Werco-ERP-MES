import { resolveSuggestionPhoto, type SuggestionPhotoCache } from './suggestionPhoto';

const PHOTO = new File(['jpeg'], 'gusset.jpg', { type: 'image/jpeg', lastModified: 1 });
const OTHER = new File(['jpeg2'], 'tab.jpg', { type: 'image/jpeg', lastModified: 2 });

describe('resolveSuggestionPhoto (PR 5c)', () => {
  let cache: SuggestionPhotoCache;
  let upload: jest.Mock<Promise<{ document_id: number }>, [File]>;

  beforeEach(() => {
    cache = { current: null };
    upload = jest.fn();
  });

  it('returns null and uploads nothing without a photo', async () => {
    expect(await resolveSuggestionPhoto(cache, null, 'session', 31, upload)).toBeNull();
    expect(await resolveSuggestionPhoto(cache, undefined, 'session', 31, upload)).toBeNull();
    expect(upload).not.toHaveBeenCalled();
    expect(cache.current).toBeNull();
  });

  it('uploads once and reuses the id for the same file, author and operation', async () => {
    upload.mockResolvedValueOnce({ document_id: 77 });
    expect(await resolveSuggestionPhoto(cache, PHOTO, 'session', 31, upload)).toBe(77);
    expect(await resolveSuggestionPhoto(cache, PHOTO, 'session', 31, upload)).toBe(77);
    expect(upload).toHaveBeenCalledTimes(1);
    expect(upload).toHaveBeenCalledWith(PHOTO);
  });

  it.each([
    ['a different file', OTHER, '9001', 31],
    ['a different author (badge)', PHOTO, '9002', 31],
    ['a different operation', PHOTO, '9001', 32],
  ])('uploads again for %s', async (_label, file, author, operationId) => {
    upload.mockResolvedValueOnce({ document_id: 88 }).mockResolvedValueOnce({ document_id: 89 });
    expect(await resolveSuggestionPhoto(cache, PHOTO, '9001', 31, upload)).toBe(88);
    expect(await resolveSuggestionPhoto(cache, file, author, operationId, upload)).toBe(89);
    expect(upload).toHaveBeenCalledTimes(2);
    expect(cache.current).toEqual({ file, author, operationId, documentId: 89 });
  });

  it('a refused upload throws and remembers nothing, so the next try uploads again', async () => {
    upload.mockRejectedValueOnce(new Error('413')).mockResolvedValueOnce({ document_id: 90 });
    await expect(resolveSuggestionPhoto(cache, PHOTO, 'session', 31, upload)).rejects.toThrow('413');
    expect(cache.current).toBeNull();
    expect(await resolveSuggestionPhoto(cache, PHOTO, 'session', 31, upload)).toBe(90);
    expect(upload).toHaveBeenCalledTimes(2);
  });
});
