import { existsSync, readFileSync, readdirSync } from 'fs';
import path from 'path';
import { getDocument as pdfjsGetDocument, GlobalWorkerOptions } from 'pdfjs-dist/legacy/build/pdf.mjs';
import { getDocument, pdfResourceUrls } from './pdfRenderer';

jest.mock('pdfjs-dist/legacy/build/pdf.mjs', () => ({
  GlobalWorkerOptions: {},
  getDocument: jest.fn(),
  version: '1.2.3',
}));
jest.mock('pdfjs-dist/build/pdf.worker.min.mjs?url', () => ({ __esModule: true, default: 'pdf-worker-url' }), {
  virtual: true,
});

const packageDir = path.dirname(require.resolve('pdfjs-dist/package.json'));

describe('pdfRenderer decoder URLs', () => {
  it('points the worker at the Vite bundle, never a CDN', () => {
    expect(GlobalWorkerOptions.workerSrc).toBe('pdf-worker-url');
    const source = readFileSync(path.join(__dirname, 'pdfRenderer.ts'), 'utf8');
    const worker = readFileSync(path.join(__dirname, 'pdfjsWorker.ts'), 'utf8');
    expect(source).toContain("from './pdfjsWorker?worker&url'");
    expect(source).toContain("from 'pdfjs-dist/legacy/build/pdf.mjs'");
    expect(source).not.toMatch(/from 'pdfjs-dist';/);
    expect(source).not.toMatch(/cdnjs|unpkg|jsdelivr|mozilla\.github\.io/);
    expect(worker).toContain("import './pdfjsPolyfills'");
    expect(worker).toContain("from 'pdfjs-dist/legacy/build/pdf.worker.min.mjs'");
    expect(worker).not.toContain("from 'pdfjs-dist/build/pdf.worker.min.mjs'");
  });

  it('uses the legacy build because the modern build calls Map.getOrInsertComputed with no polyfill', () => {
    const modern = readFileSync(path.join(packageDir, 'build/pdf.mjs'), 'utf8');
    const legacy = readFileSync(path.join(packageDir, 'legacy/build/pdf.mjs'), 'utf8');
    const legacyWorker = readFileSync(path.join(packageDir, 'legacy/build/pdf.worker.min.mjs'), 'utf8');
    expect(modern).toContain('getOrInsertComputed');
    expect(modern).not.toContain('es.map.get-or-insert-computed');
    expect(legacy).toContain('es.map.get-or-insert-computed');
    expect(legacy).toContain('es.weak-map.get-or-insert-computed');
    expect(legacyWorker).toContain('WorkerMessageHandler');
    expect(existsSync(path.join(packageDir, 'build/pdf.worker.js'))).toBe(false);
  });

  it('points every resource option at the version-stamped /pdfjs path, each ending in a slash', () => {
    const urls = pdfResourceUrls('1.2.3');
    expect(urls).toEqual({
      wasmUrl: '/pdfjs/1.2.3/wasm/',
      iccUrl: '/pdfjs/1.2.3/iccs/',
      standardFontDataUrl: '/pdfjs/1.2.3/standard_fonts/',
      cMapUrl: '/pdfjs/1.2.3/cmaps/',
      cMapPacked: true,
    });
  });

  it('passes the decoder URLs on both url and in-memory data loads', () => {
    getDocument({ url: 'blob:nest' });
    expect(pdfjsGetDocument).toHaveBeenLastCalledWith(
      expect.objectContaining({ url: 'blob:nest', wasmUrl: '/pdfjs/1.2.3/wasm/' })
    );
    const data = new Uint8Array([1]);
    getDocument({ data });
    expect(pdfjsGetDocument).toHaveBeenLastCalledWith(expect.objectContaining({ data, wasmUrl: '/pdfjs/1.2.3/wasm/' }));
  });

  // vite.config.ts serves/emits these directories from the installed package. If a
  // pdf.js upgrade moves or renames them, scanned drawings would silently go blank
  // again; fail here instead.
  it('names directories the installed pdfjs-dist actually ships, including the CCITT/JBIG2 decoder', () => {
    const { version } = JSON.parse(readFileSync(path.join(packageDir, 'package.json'), 'utf8')) as { version: string };
    for (const url of Object.values(pdfResourceUrls(version)).filter((v): v is string => typeof v === 'string')) {
      const dir = url.split('/').filter(Boolean).pop() as string;
      expect(existsSync(path.join(packageDir, dir))).toBe(true);
    }
    expect(readdirSync(path.join(packageDir, 'wasm'))).toEqual(
      expect.arrayContaining(['jbig2.wasm', 'openjpeg.wasm', 'jbig2_nowasm_fallback.js'])
    );
  });
});
