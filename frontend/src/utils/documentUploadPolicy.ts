/**
 * What `POST /documents/upload` accepts, transcribed so the upload forms can refuse a file
 * BEFORE sending it rather than after a full upload of up to 50 MB.
 *
 * `backend/app/services/document_upload_policy.py` OWNS the rule (`DOCUMENT_UPLOAD_EXTENSIONS`,
 * 415) and `backend/app/core/config.py` the size cap (`DOCUMENT_UPLOAD_MAX_BYTES`, 413). The
 * server stays the enforcement; this is a convenience. `documentUploadPolicy.parity.test.ts`
 * reads the Python and fails on any drift — change the TypeScript to match it, never the
 * other way round.
 *
 * The cap here is the setting's DEFAULT. A deployment that changes `DOCUMENT_UPLOAD_MAX_BYTES`
 * must change this constant too, or the form refuses (larger cap) or the server refuses
 * (smaller cap) what the other side would take.
 */

export const DOCUMENT_UPLOAD_EXTENSIONS: ReadonlySet<string> = new Set([
  '.pdf',
  '.dxf',
  '.dwg',
  '.step',
  '.stp',
  '.igs',
  '.iges',
  '.x_t',
  '.x_b',
  '.sat',
  '.stl',
  '.sldprt',
  '.sldasm',
  '.slddrw',
  '.ipt',
  '.iam',
  '.idw',
  '.prt',
  '.asm',
  '.nc',
  '.tap',
  '.png',
  '.jpg',
  '.jpeg',
  '.gif',
  '.bmp',
  '.tif',
  '.tiff',
  '.heic',
  '.webp',
  '.xlsx',
  '.xls',
  '.xlsm',
  '.csv',
  '.docx',
  '.doc',
  '.docm',
  '.pptx',
  '.txt',
  '.rtf',
  '.msg',
  '.eml',
  '.zip',
  '.7z',
  '.xml',
  '.json',
]);

/** The file input's `accept` attribute: the same extensions, comma-joined. */
export const DOCUMENT_UPLOAD_ACCEPT = Array.from(DOCUMENT_UPLOAD_EXTENSIONS).join(',');

/** Mirrors the default of `DOCUMENT_UPLOAD_MAX_BYTES` (50 MiB). */
export const DOCUMENT_UPLOAD_MAX_BYTES = 50 * 1024 * 1024;

/** Same texts the server sends for 415 / 413, so the user reads one message either way. */
export const UNSUPPORTED_DOCUMENT_TYPE_MESSAGE =
  "This file type can't be uploaded to the document library. Upload a drawing, CAD or CAM file, " +
  'image, spreadsheet, office document, mail message or archive.';
export const DOCUMENT_TOO_LARGE_MESSAGE = `File too large. Documents can be at most ${Math.round(
  DOCUMENT_UPLOAD_MAX_BYTES / (1024 * 1024)
)} MB.`;

/** The name's last suffix, lower-cased with its dot, or null — the Python `document_file_extension`. */
export function documentFileExtension(fileName: string | null | undefined): string | null {
  if (!fileName) return null;
  const base = (fileName.replace(/\\/g, '/').split('/').pop() ?? '').trim();
  const dot = base.lastIndexOf('.');
  if (dot <= 0 || dot === base.length - 1) return null;
  return base.slice(dot).toLowerCase();
}

/** Why the server would refuse this file, or null when it passes both rules. */
export function documentUploadProblem(file: Pick<File, 'name' | 'size'>): string | null {
  const extension = documentFileExtension(file.name);
  if (extension === null || !DOCUMENT_UPLOAD_EXTENSIONS.has(extension)) return UNSUPPORTED_DOCUMENT_TYPE_MESSAGE;
  if (file.size > DOCUMENT_UPLOAD_MAX_BYTES) return DOCUMENT_TOO_LARGE_MESSAGE;
  return null;
}
