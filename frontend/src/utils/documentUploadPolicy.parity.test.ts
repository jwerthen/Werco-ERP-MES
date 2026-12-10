/**
 * PARITY: the document-upload rule exists in two languages.
 *
 * `backend/app/services/document_upload_policy.py` OWNS the extension allow-list and the 415
 * text, and `backend/app/core/config.py` the default size cap. `utils/documentUploadPolicy.ts`
 * transcribes them so the upload forms refuse before sending. This test READS the Python and
 * holds the transcription to it. When it fails, change the TypeScript, never the Python.
 */
import * as fs from 'fs';
import * as path from 'path';
import {
  DOCUMENT_TOO_LARGE_MESSAGE,
  DOCUMENT_UPLOAD_ACCEPT,
  DOCUMENT_UPLOAD_EXTENSIONS,
  DOCUMENT_UPLOAD_MAX_BYTES,
  UNSUPPORTED_DOCUMENT_TYPE_MESSAGE,
  documentFileExtension,
  documentUploadProblem,
} from './documentUploadPolicy';

const BACKEND = path.join(__dirname, '../../../backend/app');
const POLICY = fs.readFileSync(path.join(BACKEND, 'services/document_upload_policy.py'), 'utf8');
const CONFIG = fs.readFileSync(path.join(BACKEND, 'core/config.py'), 'utf8');

function pythonExtensions(): string[] {
  const start = POLICY.indexOf('DOCUMENT_UPLOAD_EXTENSIONS = frozenset(');
  expect(start).toBeGreaterThanOrEqual(0);
  const body = POLICY.slice(start, POLICY.indexOf('\n)', start));
  return Array.from(body.matchAll(/"(\.[^"]+)"/g), match => match[1]);
}

describe('documentUploadPolicy parity with the backend', () => {
  it('accepts exactly the extensions the server accepts', () => {
    const python = pythonExtensions();
    expect(python.length).toBeGreaterThan(10);
    expect(Array.from(DOCUMENT_UPLOAD_EXTENSIONS).sort()).toEqual(Array.from(new Set(python)).sort());
    expect(DOCUMENT_UPLOAD_ACCEPT.split(',').sort()).toEqual(Array.from(new Set(python)).sort());
  });

  it('caps at the setting default', () => {
    const match = CONFIG.match(/DOCUMENT_UPLOAD_MAX_BYTES: int = (\d+) \* (\d+) \* (\d+)/);
    expect(match).not.toBeNull();
    const [, a, b, c] = match as RegExpMatchArray;
    expect(DOCUMENT_UPLOAD_MAX_BYTES).toBe(Number(a) * Number(b) * Number(c));
  });

  it('shows the 415 text the server sends', () => {
    const start = POLICY.indexOf('UNSUPPORTED_DOCUMENT_TYPE_DETAIL = (');
    const body = POLICY.slice(start, POLICY.indexOf('\n)', start));
    const text = Array.from(body.matchAll(/"([^"]*)"/g), match => match[1]).join('');
    expect(UNSUPPORTED_DOCUMENT_TYPE_MESSAGE).toBe(text);
  });
});

describe('documentUploadProblem', () => {
  it('judges the last suffix, case-insensitively', () => {
    expect(documentFileExtension('ACME-100 Rev B.PDF')).toBe('.pdf');
    expect(documentFileExtension('bundle.tar.gz')).toBe('.gz');
    expect(documentFileExtension('C:\\drawings\\ACME-100.dxf')).toBe('.dxf');
    expect(documentFileExtension('README')).toBeNull();
    expect(documentFileExtension('.bashrc')).toBeNull();
    expect(documentFileExtension('trailing.')).toBeNull();
  });

  it('refuses a disallowed type, a missing extension and an oversize file', () => {
    expect(documentUploadProblem({ name: 'ACME-100.pdf', size: 1024 })).toBeNull();
    expect(documentUploadProblem({ name: 'ACME-100.pdf', size: DOCUMENT_UPLOAD_MAX_BYTES })).toBeNull();
    expect(documentUploadProblem({ name: 'setup.exe', size: 10 })).toBe(UNSUPPORTED_DOCUMENT_TYPE_MESSAGE);
    expect(documentUploadProblem({ name: 'README', size: 10 })).toBe(UNSUPPORTED_DOCUMENT_TYPE_MESSAGE);
    expect(documentUploadProblem({ name: 'big.step', size: DOCUMENT_UPLOAD_MAX_BYTES + 1 })).toBe(
      DOCUMENT_TOO_LARGE_MESSAGE
    );
    expect(DOCUMENT_TOO_LARGE_MESSAGE).toBe('File too large. Documents can be at most 50 MB.');
  });
});
