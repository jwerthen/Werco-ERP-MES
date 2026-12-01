// This entire module is imported only when a preview opens. A static asset
// import inside that lazy boundary lets Vite resolve the worker URL in both
// development (including symlinked dependencies) and production builds.
import { getDocument as pdfjsGetDocument, GlobalWorkerOptions, version } from 'pdfjs-dist';
import workerUrl from 'pdfjs-dist/build/pdf.worker.min.mjs?url';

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
