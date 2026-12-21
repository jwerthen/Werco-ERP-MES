import { defineConfig, type Plugin } from 'vite';
import react from '@vitejs/plugin-react';
import { readFileSync, existsSync, readdirSync, statSync } from 'node:fs';
import { createRequire } from 'node:module';
import path from 'node:path';

const releaseFile = new URL('./public/release.txt', import.meta.url);
const artifactRelease = existsSync(releaseFile) ? readFileSync(releaseFile, 'utf8').trim() : '';

/**
 * pdf.js loads some decoders and data files at runtime, from URLs the caller passes to
 * getDocument (see src/components/ui/pdfRenderer.ts). Since pdf.js 5 that includes the
 * WebAssembly image decoders: without `wasmUrl`, every CCITT / JBIG2 / JPEG 2000 image
 * fails to decode and the page renders WHITE. That is exactly how a scanned laser nest
 * page arrives (one 1-bit CCITT fax image), so the nest "View PDF" showed a blank page.
 *
 * This plugin serves those directories straight from the installed pdfjs-dist package
 * (dev) and copies them into the build (production) under a version-stamped path, so the
 * files always match the library version and nothing binary is committed to the repo.
 * Only fetched on demand, when a PDF actually needs them.
 */
const PDFJS_RESOURCE_DIRS = ['wasm', 'standard_fonts', 'iccs', 'cmaps'] as const;

/**
 * Vite bundles the worker with `preserveEntrySignatures: false`, which drops
 * the `WorkerMessageHandler` export. A real module worker does not need it.
 * The fake-worker fallback (older WebViews where `new Worker({type:'module'})`
 * fails) dynamic-imports that URL and reads the export. Append it after the
 * worker's own `globalThis.pdfjsWorker` assignment.
 */
function pdfjsWorkerExport(): Plugin {
  const marker = 'export const WorkerMessageHandler = globalThis.pdfjsWorker.WorkerMessageHandler;';
  const alreadyExported = (code: string) =>
    code.includes(marker) ||
    /export\s*\{[^}]*\bWorkerMessageHandler\b/.test(code) ||
    /export\s+(?:const|let|var|function|class)\s+WorkerMessageHandler\b/.test(code);
  return {
    name: 'werco-pdfjs-worker-export',
    enforce: 'post',
    generateBundle(_options, bundle) {
      for (const item of Object.values(bundle)) {
        const name = item.fileName || '';
        if (!name.includes('pdfjsWorker-')) continue;
        if (item.type === 'chunk') {
          if (!alreadyExported(item.code)) item.code += `\n${marker}\n`;
        } else if (typeof item.source === 'string' && !alreadyExported(item.source)) {
          item.source += `\n${marker}\n`;
        }
      }
    },
  };
}

function pdfjsResources(): Plugin {
  const require = createRequire(import.meta.url);
  const packageDir = path.dirname(require.resolve('pdfjs-dist/package.json'));
  const { version } = JSON.parse(readFileSync(path.join(packageDir, 'package.json'), 'utf8')) as { version: string };
  const prefix = `/pdfjs/${version}/`;

  const files = () =>
    PDFJS_RESOURCE_DIRS.flatMap(dir =>
      readdirSync(path.join(packageDir, dir))
        .filter(name => statSync(path.join(packageDir, dir, name)).isFile())
        .map(name => `${dir}/${name}`)
    );

  return {
    name: 'werco-pdfjs-resources',
    configureServer(server) {
      const allowed = new Set(files());
      server.middlewares.use((req, res, next) => {
        const pathname = (req.url || '').split('?')[0];
        if (!pathname.startsWith(prefix)) return next();
        const relative = decodeURIComponent(pathname.slice(prefix.length));
        // Allowlist, not path joining: nothing outside the four directories is reachable.
        if (!allowed.has(relative)) {
          res.statusCode = 404;
          res.end();
          return;
        }
        const ext = path.extname(relative);
        res.setHeader(
          'Content-Type',
          ext === '.wasm' ? 'application/wasm' : ext === '.js' ? 'text/javascript' : 'application/octet-stream'
        );
        res.end(readFileSync(path.join(packageDir, relative)));
      });
    },
    generateBundle() {
      for (const relative of files()) {
        this.emitFile({
          type: 'asset',
          fileName: `${prefix.slice(1)}${relative}`,
          source: readFileSync(path.join(packageDir, relative)),
        });
      }
    },
  };
}

function markdownAsText(): Plugin {
  return {
    name: 'werco-markdown-as-text',
    transform(code, id) {
      if (!id.endsWith('.md')) return null;
      return { code: `export default ${JSON.stringify(code)};`, map: null };
    },
  };
}

export default defineConfig({
  plugins: [react(), markdownAsText(), pdfjsResources(), pdfjsWorkerExport()],
  // pdf.js constructs `new Worker(url, { type: 'module' })` and, if that fails,
  // dynamically imports the same URL. The default Vite worker format is an
  // IIFE, which a module worker cannot load. One ES module, same origin.
  worker: { format: 'es' },
  optimizeDeps: { exclude: ['pdfjs-dist'] },
  build: {
    outDir: 'build',
    rollupOptions: {
      output: {
        manualChunks: {
          react: ['react', 'react-dom', 'react-router-dom'],
          charts: ['recharts'],
          headless: ['@headlessui/react'],
          icons: ['@heroicons/react/24/outline', '@heroicons/react/24/solid'],
        },
      },
    },
  },
  define: {
    'process.env.REACT_APP_API_URL': JSON.stringify(process.env.REACT_APP_API_URL || ''),
    'process.env.REACT_APP_WS_URL': JSON.stringify(process.env.REACT_APP_WS_URL || ''),
    'process.env.REACT_APP_RELEASE': JSON.stringify(
      process.env.VERCEL_GIT_COMMIT_SHA || artifactRelease || 'development'
    ),
  },
});
