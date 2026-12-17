/**
 * Vite asset imports for the pdf.js worker. The project doesn't pull in the
 * full `vite/client` type surface, so these declare the suffixed specifiers
 * we use: Vite resolves each to the emitted asset URL string at build time.
 */
declare module 'pdfjs-dist/build/pdf.worker.min.mjs?url' {
  const src: string;
  export default src;
}

/** Vite bundles this module as an ES worker and gives us its emitted URL. */
declare module '*?worker&url' {
  const src: string;
  export default src;
}

declare module 'pdfjs-dist/build/pdf.worker.min.mjs' {
  export const WorkerMessageHandler: {
    setup(handler: unknown, port: unknown): void;
  };
}
