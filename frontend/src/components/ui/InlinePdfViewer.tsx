import React, { useEffect, useLayoutEffect, useRef, useState } from 'react';
import { MinusIcon, PlusIcon } from '@heroicons/react/24/outline';
import type { PDFDocumentLoadingTask, PDFDocumentProxy } from 'pdfjs-dist';

let rendererPromise: Promise<typeof import('./pdfRenderer')> | null = null;

function loadRenderer() {
  if (!rendererPromise) {
    rendererPromise = import('./pdfRenderer');
    void rendererPromise.catch(() => {
      rendererPromise = null;
    });
  }
  return rendererPromise;
}

export interface InlinePdfViewerProps {
  /** Authorized blob or same-origin URL. The caller owns and revokes it. */
  url: string;
  title: string;
  fileName?: string;
  className?: string;
}

const ZOOM_MIN = 50;
const ZOOM_MAX = 300;
const ZOOM_STEP = 25;

/**
 * One 25% grid step from the page on screen, clamped to 50–300. A fit width
 * already outside that range stays put when the step would move the other way:
 * zooming out of 40% must not jump up to 50%, and zooming in past 300% must
 * not jump down.
 */
export function nextZoomPercent(currentPct: number, direction: 1 | -1): number | null {
  const target =
    direction > 0
      ? Math.floor(currentPct / ZOOM_STEP) * ZOOM_STEP + ZOOM_STEP
      : Math.ceil(currentPct / ZOOM_STEP) * ZOOM_STEP - ZOOM_STEP;
  const clamped = Math.min(ZOOM_MAX, Math.max(ZOOM_MIN, target));
  if (direction > 0 && clamped <= currentPct) return null;
  if (direction < 0 && clamped >= currentPct) return null;
  return clamped;
}

const controlClass =
  'inline-flex h-12 min-w-12 shrink-0 items-center justify-center rounded-[3px] border border-fd-line bg-fd-raised px-3 font-mono text-xs font-semibold uppercase tracking-[0.08em] text-fd-body transition-transform duration-150 ease-out active:scale-[0.98] disabled:opacity-40';

function isBenignRenderError(err: unknown) {
  const name = (err as { name?: string })?.name;
  const message = (err as { message?: string })?.message ?? '';
  return name === 'RenderingCancelledException' || name === 'AbortException' || /rendering cancelled/i.test(message);
}

export interface PageScrollBox {
  top: number;
  height: number;
}

/**
 * 1-based page the scroller is showing. A page lined up with the top of the
 * viewport wins, including when short pages leave the scroller at the end.
 * Otherwise a page counts once its top has passed that line, and the last
 * page counts at the end when its top cannot reach the line. Null when
 * layout has not been measured, so a zero-size test document does not jump.
 */
export function pageInView(
  scroll: { scrollTop: number; clientHeight: number; scrollHeight: number; top: number },
  pages: PageScrollBox[]
): number | null {
  if (scroll.clientHeight <= 0 || pages.length === 0) return null;
  if (pages.every(page => page.height === 0 && page.top === 0)) return null;
  const overflows = scroll.scrollHeight > scroll.clientHeight + 1;
  const atEnd = overflows && scroll.scrollTop + scroll.clientHeight >= scroll.scrollHeight - 1;
  let passed = 1;
  let pinned = 0;
  for (let index = 0; index < pages.length; index += 1) {
    const top = pages[index].top - scroll.top;
    if (top <= 8) passed = index + 1;
    if (top >= -8 && top <= 8) pinned = index + 1;
  }
  if (pinned > 0) return pinned;
  if (atEnd) return pages.length;
  return passed;
}

/**
 * In-app PDF renderer for shop-floor panel PCs. Draws every page to canvas
 * through the shared pdf.js loader (same-origin worker, no browser PDF plugin).
 * Scroll the stack, or use previous / next. Fit width and zoom sit on 48px targets.
 * A failed render offers open and download of the same authorized URL.
 */
export default function InlinePdfViewer({
  url,
  title,
  fileName = 'document.pdf',
  className = '',
}: InlinePdfViewerProps) {
  const [attempt, setAttempt] = useState(0);
  return (
    <InlinePdfDocument
      key={`${url}:${attempt}`}
      url={url}
      title={title}
      fileName={fileName}
      className={className}
      onRetry={() => setAttempt(value => value + 1)}
    />
  );
}

function InlinePdfDocument({
  url,
  title,
  fileName,
  className,
  onRetry,
}: Required<Pick<InlinePdfViewerProps, 'url' | 'title' | 'fileName' | 'className'>> & { onRetry: () => void }) {
  const [document, setDocument] = useState<PDFDocumentProxy | null>(null);
  const [status, setStatus] = useState<'loading' | 'rendering' | 'ready' | 'error'>('loading');
  const [page, setPage] = useState(1);
  const [zoom, setZoom] = useState<number | 'fit'>('fit');
  const [pagePcts, setPagePcts] = useState<number[]>([]);
  const [width, setWidth] = useState(0);
  const [layoutEpoch, setLayoutEpoch] = useState(0);
  const scrollRef = useRef<HTMLDivElement>(null);
  const canvasRefs = useRef<Array<HTMLCanvasElement | null>>([]);
  const renderQueue = useRef<Promise<unknown>>(Promise.resolve());
  const pageChangeFromControl = useRef(false);
  const suppressScrollSync = useRef(false);

  useLayoutEffect(() => {
    const scroll = scrollRef.current;
    if (!scroll) return undefined;
    const measure = () => setWidth(Math.max(0, Math.floor(scroll.clientWidth)));
    measure();
    const observer = typeof ResizeObserver === 'undefined' ? null : new ResizeObserver(measure);
    observer?.observe(scroll);
    window.addEventListener('resize', measure);
    return () => {
      observer?.disconnect();
      window.removeEventListener('resize', measure);
    };
  }, []);

  useEffect(() => {
    let cancelled = false;
    let loadingTask: PDFDocumentLoadingTask | undefined;
    setDocument(null);
    setPage(1);
    setZoom('fit');
    setStatus('loading');
    void (async () => {
      try {
        const renderer = await loadRenderer();
        if (cancelled) return;
        loadingTask = renderer.getDocument({ url });
        const pdf = await loadingTask.promise;
        if (cancelled) return;
        if (!pdf.numPages) throw new Error('PDF has no pages');
        setDocument(pdf);
        setStatus('rendering');
      } catch {
        if (!cancelled) setStatus('error');
      }
    })();
    return () => {
      cancelled = true;
      if (loadingTask && typeof loadingTask.destroy === 'function') {
        void Promise.resolve(loadingTask.destroy()).catch(() => undefined);
      }
    };
  }, [url]);

  useEffect(() => {
    const pdf = document;
    if (!pdf || !width) return undefined;
    let cancelled = false;
    const tasks: Array<{ cancel: () => void }> = [];
    // pdf.js keeps a canvas busy until a cancelled render rejects. Wait for
    // that rejection before drawing the same canvas again, or the next render
    // throws and a zoom looks like a failed PDF.
    const job = renderQueue.current
      .catch(() => undefined)
      .then(async () => {
        if (cancelled) return;
        setStatus('rendering');
        try {
          const scales: number[] = [];
          for (let number = 1; number <= pdf.numPages; number += 1) {
            const pdfPage = await pdf.getPage(number);
            if (cancelled) return;
            const canvas = canvasRefs.current[number - 1];
            if (!canvas) throw new Error('Canvas is unavailable');
            const natural = pdfPage.getViewport({ scale: 1 });
            const scale = zoom === 'fit' ? Math.max(0.1, (width - 32) / natural.width) : zoom / 100;
            const density = Math.min(window.devicePixelRatio || 1, 2);
            const viewport = pdfPage.getViewport({ scale });
            canvas.width = Math.ceil(viewport.width * density);
            canvas.height = Math.ceil(viewport.height * density);
            canvas.style.width = `${Math.floor(viewport.width)}px`;
            canvas.style.height = `${Math.floor(viewport.height)}px`;
            const context = canvas.getContext('2d');
            if (!context) throw new Error('Canvas is unavailable');
            const task = pdfPage.render({
              canvas,
              canvasContext: context,
              viewport,
              transform: density === 1 ? undefined : [density, 0, 0, density, 0, 0],
            });
            tasks.push(task);
            await task.promise;
            if (cancelled) return;
            scales.push(Math.round(scale * 100));
          }
          if (!cancelled) {
            setPagePcts(scales);
            setStatus('ready');
            setLayoutEpoch(value => value + 1);
          }
        } catch (err) {
          if (!cancelled && !isBenignRenderError(err)) setStatus('error');
        }
      });
    renderQueue.current = job;
    return () => {
      cancelled = true;
      for (const task of tasks) task.cancel();
    };
  }, [document, width, zoom]);

  useLayoutEffect(() => {
    if (!pageChangeFromControl.current) return;
    pageChangeFromControl.current = false;
    const scroll = scrollRef.current;
    const canvas = canvasRefs.current[page - 1];
    if (!scroll || !canvas) return;
    // Move only this scroller. scrollIntoView would also scroll overflow-hidden
    // ancestors in the kiosk and clip the toolbar. Ignore the scroll event this
    // assignment fires so the indicator stays on the page just chosen.
    suppressScrollSync.current = true;
    const top = canvas.getBoundingClientRect().top - scroll.getBoundingClientRect().top + scroll.scrollTop;
    scroll.scrollTop = Math.max(0, top);
    requestAnimationFrame(() => {
      suppressScrollSync.current = false;
    });
  }, [page]);

  useEffect(() => {
    const scroll = scrollRef.current;
    if (!scroll || status !== 'ready') return undefined;
    const syncVisiblePage = () => {
      if (suppressScrollSync.current) return;
      const pages = canvasRefs.current
        .filter((canvas): canvas is HTMLCanvasElement => canvas != null)
        .map(canvas => {
          const box = canvas.getBoundingClientRect();
          return { top: box.top, height: box.height };
        });
      const visible = pageInView(
        {
          scrollTop: scroll.scrollTop,
          clientHeight: scroll.clientHeight,
          scrollHeight: scroll.scrollHeight,
          top: scroll.getBoundingClientRect().top,
        },
        pages
      );
      if (visible == null) return;
      setPage(current => (current === visible ? current : visible));
    };
    syncVisiblePage();
    scroll.addEventListener('scroll', syncVisiblePage, { passive: true });
    return () => scroll.removeEventListener('scroll', syncVisiblePage);
  }, [status, document, layoutEpoch]);

  const choosePage = (next: number) => {
    if (next === page) return;
    pageChangeFromControl.current = true;
    setPage(next);
  };

  const stepZoom = (direction: 1 | -1) => {
    // 100 only before the first page has been measured, so a zoom during that
    // paint still cancels the in-flight render. After that the step starts
    // from the page on screen.
    const current = zoom === 'fit' ? (pagePcts[page - 1] ?? 100) : zoom;
    const next = nextZoomPercent(current, direction);
    if (next == null) return;
    setZoom(next);
  };

  const displayPct = zoom === 'fit' ? (pagePcts[page - 1] ?? null) : zoom;

  const numPages = document?.numPages ?? 0;
  const failed = status === 'error';

  return (
    <div data-testid="inline-pdf-viewer" className={`flex min-h-0 flex-col ${className}`}>
      {!failed && numPages > 0 && (
        <div className="flex shrink-0 flex-wrap items-center gap-2 border-b border-fd-line bg-fd-panel px-3 py-2">
          <button
            type="button"
            className={controlClass}
            aria-label="Previous page"
            disabled={page <= 1 || status === 'rendering'}
            onClick={() => choosePage(Math.max(1, page - 1))}
          >
            Prev
          </button>
          <span className="font-mono text-xs uppercase text-fd-mute" aria-live="polite">
            Page <span className="tabular-nums text-fd-ink">{page}</span> of {numPages}
          </span>
          <button
            type="button"
            className={controlClass}
            aria-label="Next page"
            disabled={page >= numPages || status === 'rendering'}
            onClick={() => choosePage(Math.min(numPages, page + 1))}
          >
            Next
          </button>
          <button type="button" className={controlClass} aria-label="Zoom out" onClick={() => stepZoom(-1)}>
            <MinusIcon className="h-5 w-5" aria-hidden="true" />
          </button>
          <span className="flex h-12 min-w-12 items-center justify-center font-mono text-xs tabular-nums text-fd-ink">
            {displayPct != null ? `${displayPct}%` : '—'}
          </span>
          <button type="button" className={controlClass} aria-label="Zoom in" onClick={() => stepZoom(1)}>
            <PlusIcon className="h-5 w-5" aria-hidden="true" />
          </button>
          <button
            type="button"
            className={`${controlClass} ${zoom === 'fit' ? 'border-fd-blue/40 text-fd-blue' : ''}`}
            aria-label="Fit width"
            aria-pressed={zoom === 'fit'}
            onClick={() => setZoom('fit')}
          >
            Fit width
          </button>
        </div>
      )}
      <div
        ref={scrollRef}
        data-testid="inline-pdf-scroll"
        className="relative min-h-0 flex-1 overflow-auto"
        aria-busy={status === 'loading' || status === 'rendering'}
      >
        {failed ? (
          <div role="alert" className="flex min-h-[240px] flex-col items-center justify-center gap-3 p-6 text-center">
            <p className="text-lg text-fd-body">Could not display this PDF. Open or download it instead.</p>
            <div className="flex flex-wrap items-center justify-center gap-2">
              <a href={url} target="_blank" rel="noopener noreferrer" className={controlClass}>
                Open PDF
              </a>
              <a href={url} download={fileName} className={controlClass}>
                Download PDF
              </a>
              <button type="button" onClick={onRetry} className={controlClass}>
                Retry
              </button>
            </div>
          </div>
        ) : (
          <>
            {status === 'loading' && (
              <div
                role="status"
                className="flex min-h-[240px] items-center justify-center p-6 font-mono text-sm uppercase tracking-[0.14em] text-fd-mute"
              >
                Loading PDF…
              </div>
            )}
            {status === 'rendering' && (
              <div role="status" className="px-6 pt-4 font-mono text-sm uppercase tracking-[0.14em] text-fd-mute">
                Rendering page…
              </div>
            )}
            {numPages > 0 && (
              <div className="flex w-max min-w-full flex-col items-center gap-4 p-4 pb-10">
                {Array.from({ length: numPages }, (_, index) => {
                  const number = index + 1;
                  return (
                    <canvas
                      key={number}
                      ref={node => {
                        canvasRefs.current[index] = node;
                      }}
                      role="img"
                      aria-label={`${title} page ${number} of ${numPages}`}
                      className="bg-white shadow-[0_12px_40px_rgba(0,0,0,0.45)]"
                    />
                  );
                })}
              </div>
            )}
          </>
        )}
      </div>
    </div>
  );
}
