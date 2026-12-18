// This entire module is imported only when a preview opens. Polyfills run
// before pdfjs-dist evaluates (Iterator / URL.parse / Promise.withResolvers
// throw on older Android WebViews during that evaluation). The worker URL is
// our Vite bundle — pdfjsWorker.ts, which installs the same polyfills in the
// worker global — never a CDN. `?worker&url` emits that module next to the app
// so production and `vite` dev both serve it same-origin.
import './pdfjsPolyfills';
import { getDocument as pdfjsGetDocument, GlobalWorkerOptions, version } from 'pdfjs-dist';
import workerUrl from './pdfjsWorker?worker&url';

GlobalWorkerOptions.workerSrc = workerUrl;

/**
 * Where pdf.js fetches its runtime decoders and data. vite.config.ts
 * (`pdfjsResources`) serves and emits these directories from the installed
 * pdfjs-dist at `/pdfjs/<version>/`, so the path always matches the library.
 *
 * `wasmUrl` is the one that matters most: without it pdf.js cannot decode CCITT,
 * JBIG2 or JPEG 2000 images and draws those pages blank — every scanned laser
 * nest page is a CCITT image. Each value must end in `/`.
 */
export function pdfResourceUrls(pdfjsVersion: string = version) {
  const base = `/pdfjs/${pdfjsVersion}/`;
  return {
    wasmUrl: `${base}wasm/`,
    iccUrl: `${base}iccs/`,
    standardFontDataUrl: `${base}standard_fonts/`,
    cMapUrl: `${base}cmaps/`,
    cMapPacked: true,
  };
}

/**
 * pdf.js `getDocument` with the decoder URLs set. Every pdf.js caller in the app
 * goes through here (PdfPreview, the kiosk document viewer, Hank's drawing
 * reader) so none of them can render a scanned page blank again.
 */
export function getDocument(source: { url: string } | { data: Uint8Array }) {
  return pdfjsGetDocument({ ...pdfResourceUrls(), ...source });
}
