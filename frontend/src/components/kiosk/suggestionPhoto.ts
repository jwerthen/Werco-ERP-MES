/**
 * The optional evidence photo on a kiosk floor suggestion (Unit Change Log PR 5c).
 *
 * Two steps, the step-evidence contract: the photo is uploaded first (the in-fence
 * `/shop-floor/operations/{id}/change-suggestions/photo` route), then the suggestion names it as
 * `photo_document_id`. The server links only the SAME person's photo from the SAME job.
 *
 * A retry after a failed suggestion must not upload the picture again: a second upload is a second
 * document, and the suggestion's idempotency key re-sent with a different `photo_document_id` is a
 * different submission to the server. So the uploaded id is remembered for that exact file, author
 * and operation, and reused until the host clears it (success or cancel).
 */

export interface UploadedSuggestionPhoto {
  file: File;
  /** Who the upload was made as: the badge on the crew station, a constant on the single kiosk. */
  author: string;
  operationId: number;
  documentId: number;
}

export interface SuggestionPhotoCache {
  current: UploadedSuggestionPhoto | null;
}

/**
 * The `photo_document_id` to send: null without a photo, the remembered id when this same file was
 * already uploaded by this author on this operation, else a fresh upload (which is then remembered).
 * An upload refusal throws, so the host shows it and no suggestion is sent.
 */
export async function resolveSuggestionPhoto(
  cache: SuggestionPhotoCache,
  photo: File | null | undefined,
  author: string,
  operationId: number,
  upload: (file: File) => Promise<{ document_id: number }>
): Promise<number | null> {
  if (!photo) return null;
  const cached = cache.current;
  if (cached && cached.file === photo && cached.author === author && cached.operationId === operationId) {
    return cached.documentId;
  }
  const result = await upload(photo);
  cache.current = { file: photo, author, operationId, documentId: result.document_id };
  return result.document_id;
}
