// Polyfills first. This file is the Vite worker entry (and the fake-worker
// import). pdf.js reads Iterator / URL.parse / Promise.withResolvers while the
// module is still evaluating, in the worker's own global, so they have to
// exist before the worker build runs.
import './pdfjsPolyfills';

export { WorkerMessageHandler } from 'pdfjs-dist/build/pdf.worker.min.mjs';
