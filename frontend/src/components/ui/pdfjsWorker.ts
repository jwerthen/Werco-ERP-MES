// Polyfills first. This file is the Vite worker entry (and the fake-worker
// import). The legacy worker is an ES module, same as the modern one: pdf.js 6
// does not ship a classic worker. Older Android WebViews that cannot construct
// `new Worker(url, { type: 'module' })` dynamic-import this URL instead, so
// WorkerMessageHandler has to stay exported. Map.getOrInsertComputed and the
// other Chrome 145 gaps are filled before that module evaluates.
import './pdfjsPolyfills';

export { WorkerMessageHandler } from 'pdfjs-dist/legacy/build/pdf.worker.min.mjs';
