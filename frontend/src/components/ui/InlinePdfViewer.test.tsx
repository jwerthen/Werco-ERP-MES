import React from 'react';
import { fireEvent, render, screen, waitFor } from '@testing-library/react';
import { getDocument } from 'pdfjs-dist/legacy/build/pdf.mjs';
import InlinePdfViewer, { nextZoomPercent, pageInView } from './InlinePdfViewer';

jest.mock('pdfjs-dist/legacy/build/pdf.mjs', () => ({
  GlobalWorkerOptions: {},
  getDocument: jest.fn(),
  version: '6.2.108',
}));
jest.mock('pdfjs-dist/build/pdf.worker.min.mjs?url', () => ({ __esModule: true, default: 'pdf-worker-url' }), {
  virtual: true,
});

const mockGetDocument = getDocument as jest.Mock;
let containerWidth = 632;

function deferred<T>() {
  let resolve!: (value: T) => void;
  let reject!: (reason: Error) => void;
  const promise = new Promise<T>((resolvePromise, rejectPromise) => {
    resolve = resolvePromise;
    reject = rejectPromise;
  });
  return { promise, resolve, reject };
}

function makePdf(pageCount = 2) {
  const renderPage = jest.fn(() => ({ cancel: jest.fn(), promise: Promise.resolve() }));
  const page = {
    getViewport: jest.fn(({ scale }: { scale: number }) => ({ width: 600 * scale, height: 800 * scale })),
    render: renderPage,
  };
  const pdf = { numPages: pageCount, getPage: jest.fn().mockResolvedValue(page) };
  const destroy = jest.fn().mockResolvedValue(undefined);
  return { pdf, page, renderPage, destroy, task: { promise: Promise.resolve(pdf), destroy } };
}

beforeEach(() => {
  jest.clearAllMocks();
  containerWidth = 632;
  Object.defineProperty(HTMLElement.prototype, 'clientWidth', { configurable: true, get: () => containerWidth });
  jest.spyOn(HTMLCanvasElement.prototype, 'getContext').mockReturnValue({} as CanvasRenderingContext2D);
  Object.defineProperty(window, 'devicePixelRatio', { configurable: true, value: 1 });
  global.ResizeObserver = class {
    observe = jest.fn();
    unobserve = jest.fn();
    disconnect = jest.fn();
  } as unknown as typeof ResizeObserver;
});

afterEach(() => jest.restoreAllMocks());

async function ready() {
  await waitFor(() => expect(screen.getByRole('button', { name: 'Next page' })).toBeEnabled());
}

it('shows a loading state, then draws every page of the authorized PDF', async () => {
  const pending = deferred<ReturnType<typeof makePdf>['pdf']>();
  const data = makePdf();
  mockGetDocument.mockReturnValue({ promise: pending.promise, destroy: data.destroy });
  render(<InlinePdfViewer url="blob:nest" title="Nest 06843" fileName="nest-06843.pdf" />);
  expect(screen.getByText('Loading PDF…')).toBeInTheDocument();
  pending.resolve(data.pdf);
  await ready();
  expect(screen.getByRole('img', { name: 'Nest 06843 page 1 of 2' })).toBeInTheDocument();
  expect(screen.getByRole('img', { name: 'Nest 06843 page 2 of 2' })).toBeInTheDocument();
  expect(screen.queryByText(/cannot display the PDF inline/i)).not.toBeInTheDocument();
  expect(document.querySelector('object, embed, iframe')).not.toBeInTheDocument();
  expect(data.pdf.getPage).toHaveBeenCalledWith(1);
  expect(data.pdf.getPage).toHaveBeenCalledWith(2);
  const first = screen.getByRole('img', { name: 'Nest 06843 page 1 of 2' }) as HTMLCanvasElement;
  expect(first.style.width).toBe('600px');
  expect(first.parentElement).toHaveClass('w-max', 'min-w-full');
});

it('pages, zooms, and fits width from 48px controls', async () => {
  const data = makePdf();
  mockGetDocument.mockReturnValue(data.task);
  render(<InlinePdfViewer url="blob:nest" title="Nest 06843" />);
  await ready();
  for (const name of ['Previous page', 'Next page', 'Zoom out', 'Zoom in', 'Fit width']) {
    expect(screen.getByRole('button', { name })).toHaveClass('h-12');
  }
  expect(screen.getByRole('button', { name: 'Previous page' })).toBeDisabled();
  fireEvent.click(screen.getByRole('button', { name: 'Next page' }));
  expect(screen.getByText(/page/i)).toHaveTextContent('Page 2 of 2');
  expect(screen.getByRole('button', { name: 'Next page' })).toBeDisabled();
  fireEvent.click(screen.getByRole('button', { name: 'Previous page' }));
  expect(screen.getByText(/page/i)).toHaveTextContent('Page 1 of 2');

  fireEvent.click(screen.getByRole('button', { name: 'Zoom in' }));
  await waitFor(() =>
    expect((screen.getByRole('img', { name: 'Nest 06843 page 1 of 2' }) as HTMLCanvasElement).style.width).toBe('750px')
  );
  fireEvent.click(screen.getByRole('button', { name: 'Fit width' }));
  await waitFor(() =>
    expect((screen.getByRole('img', { name: 'Nest 06843 page 1 of 2' }) as HTMLCanvasElement).style.width).toBe('600px')
  );
  expect(screen.getByRole('button', { name: 'Fit width' })).toHaveAttribute('aria-pressed', 'true');
});

it('offers open and download when rendering fails, and retries the same URL', async () => {
  const failed = {
    promise: Promise.reject(new Error('PDF request failed')),
    destroy: jest.fn().mockResolvedValue(undefined),
  };
  const good = makePdf(1);
  mockGetDocument.mockReturnValueOnce(failed).mockReturnValueOnce(good.task);
  render(<InlinePdfViewer url="blob:nest" title="Nest 06843" fileName="nest-06843.pdf" />);
  const alert = await screen.findByRole('alert');
  expect(alert).toHaveTextContent('Could not display this PDF');
  expect(screen.queryByText(/cannot display the PDF inline/i)).not.toBeInTheDocument();
  expect(screen.getByRole('link', { name: 'Open PDF' })).toHaveAttribute('href', 'blob:nest');
  expect(screen.getByRole('link', { name: 'Download PDF' })).toHaveAttribute('href', 'blob:nest');
  expect(screen.getByRole('link', { name: 'Download PDF' })).toHaveAttribute('download', 'nest-06843.pdf');
  expect(screen.getByRole('link', { name: 'Open PDF' })).toHaveClass('h-12');
  fireEvent.click(screen.getByRole('button', { name: 'Retry' }));
  await waitFor(() => expect(screen.getByRole('img', { name: 'Nest 06843 page 1 of 1' })).toBeInTheDocument());
  expect(mockGetDocument).toHaveBeenCalledTimes(2);
});

it('finishes a zoom after cancelling the in-flight render instead of showing the fallback', async () => {
  let rejectFirst: (err: Error) => void = () => undefined;
  const page = {
    getViewport: jest.fn(({ scale }: { scale: number }) => ({ width: 600 * scale, height: 800 * scale })),
    render: jest.fn(() => {
      if (page.render.mock.calls.length === 1) {
        const promise = new Promise<void>((_resolve, reject) => {
          rejectFirst = reject;
        });
        return {
          promise,
          cancel: jest.fn(() => {
            rejectFirst(Object.assign(new Error('Rendering cancelled'), { name: 'RenderingCancelledException' }));
          }),
        };
      }
      return { promise: Promise.resolve(), cancel: jest.fn() };
    }),
  };
  const pdf = { numPages: 1, getPage: jest.fn().mockResolvedValue(page) };
  mockGetDocument.mockReturnValue({ promise: Promise.resolve(pdf), destroy: jest.fn().mockResolvedValue(undefined) });
  render(<InlinePdfViewer url="blob:nest" title="Nest 06843" />);
  await waitFor(() => expect(page.render).toHaveBeenCalledTimes(1));
  fireEvent.click(screen.getByRole('button', { name: 'Zoom in' }));
  await waitFor(() => expect(screen.getByText('125%')).toBeInTheDocument());
  expect(screen.queryByRole('alert')).not.toBeInTheDocument();
  expect(screen.queryByText(/cannot display the PDF inline/i)).not.toBeInTheDocument();
});

function makePdfPages(widths: number[]) {
  const pages = widths.map(width => ({
    getViewport: jest.fn(({ scale }: { scale: number }) => ({ width: width * scale, height: 800 * scale })),
    render: jest.fn(() => ({ cancel: jest.fn(), promise: Promise.resolve() })),
  }));
  const pdf = {
    numPages: pages.length,
    getPage: jest.fn((number: number) => Promise.resolve(pages[number - 1])),
  };
  return {
    pdf,
    pages,
    task: { promise: Promise.resolve(pdf), destroy: jest.fn().mockResolvedValue(undefined) },
  };
}

describe('nextZoomPercent', () => {
  it('steps one grid mark inside 50–300 and refuses a step that would reverse', () => {
    expect(nextZoomPercent(100, 1)).toBe(125);
    expect(nextZoomPercent(100, -1)).toBe(75);
    expect(nextZoomPercent(112, 1)).toBe(125);
    expect(nextZoomPercent(112, -1)).toBe(100);
    expect(nextZoomPercent(30, 1)).toBe(50);
    expect(nextZoomPercent(30, -1)).toBeNull();
    expect(nextZoomPercent(400, -1)).toBe(300);
    expect(nextZoomPercent(400, 1)).toBeNull();
    expect(nextZoomPercent(50, -1)).toBeNull();
    expect(nextZoomPercent(300, 1)).toBeNull();
  });
});

it('shows the fit percentage of the page on screen and zooms from that page', async () => {
  const data = makePdfPages([600, 1200]);
  mockGetDocument.mockReturnValue(data.task);
  render(<InlinePdfViewer url="blob:nest" title="Nest 06843" />);
  await ready();
  expect(screen.getByText('100%')).toBeInTheDocument();
  fireEvent.click(screen.getByRole('button', { name: 'Next page' }));
  expect(screen.getByText('50%')).toBeInTheDocument();
  fireEvent.click(screen.getByRole('button', { name: 'Zoom in' }));
  await waitFor(() =>
    expect((screen.getByRole('img', { name: 'Nest 06843 page 2 of 2' }) as HTMLCanvasElement).style.width).toBe('900px')
  );
  expect(screen.getByText('75%')).toBeInTheDocument();
});

it('does not raise a too-small fit when zooming out, or shrink a too-large fit when zooming in', async () => {
  const narrow = makePdfPages([2000]);
  mockGetDocument.mockReturnValueOnce(narrow.task);
  const { unmount } = render(<InlinePdfViewer url="blob:narrow" title="Narrow sheet" />);
  await waitFor(() => expect(screen.getByText('30%')).toBeInTheDocument());
  const narrowCanvas = screen.getByRole('img', { name: 'Narrow sheet page 1 of 1' }) as HTMLCanvasElement;
  expect(narrowCanvas.style.width).toBe('600px');
  expect(screen.getByText('30%')).toBeInTheDocument();
  fireEvent.click(screen.getByRole('button', { name: 'Zoom out' }));
  expect(screen.getByText('30%')).toBeInTheDocument();
  expect(narrowCanvas.style.width).toBe('600px');
  fireEvent.click(screen.getByRole('button', { name: 'Zoom in' }));
  await waitFor(() => expect(narrowCanvas.style.width).toBe('1000px'));
  expect(screen.getByText('50%')).toBeInTheDocument();
  unmount();

  const wide = makePdfPages([150]);
  mockGetDocument.mockReturnValueOnce(wide.task);
  render(<InlinePdfViewer url="blob:wide" title="Wide sheet" />);
  await waitFor(() => expect(screen.getByText('400%')).toBeInTheDocument());
  const wideCanvas = screen.getByRole('img', { name: 'Wide sheet page 1 of 1' }) as HTMLCanvasElement;
  expect(wideCanvas.style.width).toBe('600px');
  expect(screen.getByText('400%')).toBeInTheDocument();
  fireEvent.click(screen.getByRole('button', { name: 'Zoom in' }));
  expect(screen.getByText('400%')).toBeInTheDocument();
  expect(wideCanvas.style.width).toBe('600px');
  fireEvent.click(screen.getByRole('button', { name: 'Zoom out' }));
  await waitFor(() => expect(wideCanvas.style.width).toBe('450px'));
  expect(screen.getByText('300%')).toBeInTheDocument();
});

describe('pageInView', () => {
  const scroll = { scrollTop: 0, clientHeight: 800, scrollHeight: 2400, top: 0 };

  it('keeps the page whose top has reached the viewport, including one chosen by Next', () => {
    expect(
      pageInView(scroll, [
        { top: 0, height: 900 },
        { top: 916, height: 900 },
      ])
    ).toBe(1);
    expect(
      pageInView(scroll, [
        { top: -900, height: 900 },
        { top: 0, height: 900 },
      ])
    ).toBe(2);
  });

  it('selects the last page when the scroller is at the end', () => {
    expect(
      pageInView({ scrollTop: 500, clientHeight: 800, scrollHeight: 1300, top: 0 }, [
        { top: -500, height: 900 },
        { top: 416, height: 400 },
      ])
    ).toBe(2);
  });

  it('keeps a page lined up at the top when the scroller is also at the end', () => {
    expect(
      pageInView({ scrollTop: 400, clientHeight: 800, scrollHeight: 1200, top: 0 }, [
        { top: -400, height: 500 },
        { top: 0, height: 400 },
        { top: 416, height: 400 },
      ])
    ).toBe(2);
  });

  it('returns null until the pages have been laid out', () => {
    expect(pageInView({ scrollTop: 0, clientHeight: 0, scrollHeight: 0, top: 0 }, [{ top: 0, height: 0 }])).toBeNull();
    expect(pageInView(scroll, [{ top: 0, height: 0 }])).toBeNull();
  });
});

it('pages inside the PDF scroller and leaves ancestor scrollers alone', async () => {
  const data = makePdf();
  mockGetDocument.mockReturnValue(data.task);
  const previousScrollIntoView = HTMLElement.prototype.scrollIntoView;
  const scrollIntoView = jest.fn();
  HTMLElement.prototype.scrollIntoView = scrollIntoView;
  render(
    <div data-testid="ancestor" style={{ overflow: 'auto' }}>
      <InlinePdfViewer url="blob:nest" title="Nest 06843" />
    </div>
  );
  await ready();
  const ancestor = screen.getByTestId('ancestor');
  const scroller = screen.getByTestId('inline-pdf-scroll');
  Object.defineProperty(ancestor, 'scrollTop', { configurable: true, writable: true, value: 0 });
  Object.defineProperty(scroller, 'scrollTop', { configurable: true, writable: true, value: 0 });
  scroller.getBoundingClientRect = () => ({ top: 40, height: 800 }) as DOMRect;
  const canvases = scroller.querySelectorAll('canvas');
  canvases[0].getBoundingClientRect = () => ({ top: 40, height: 900 }) as DOMRect;
  canvases[1].getBoundingClientRect = () => ({ top: 960, height: 900 }) as DOMRect;
  fireEvent.click(screen.getByRole('button', { name: 'Next page' }));
  expect(scrollIntoView).not.toHaveBeenCalled();
  expect(scroller.scrollTop).toBe(920);
  expect(ancestor.scrollTop).toBe(0);
  expect(screen.getByText(/page/i)).toHaveTextContent('Page 2 of 2');
  HTMLElement.prototype.scrollIntoView = previousScrollIntoView;
});

it('follows the page on screen after a redraw without waiting for another scroll', async () => {
  const data = makePdf();
  mockGetDocument.mockReturnValue(data.task);
  render(<InlinePdfViewer url="blob:nest" title="Nest 06843" />);
  await ready();
  const scroller = screen.getByTestId('inline-pdf-scroll');
  Object.defineProperty(scroller, 'clientHeight', { configurable: true, value: 800 });
  Object.defineProperty(scroller, 'scrollHeight', { configurable: true, value: 2400 });
  Object.defineProperty(scroller, 'scrollTop', { configurable: true, value: 900 });
  scroller.getBoundingClientRect = () => ({ top: 100, height: 800 }) as DOMRect;
  const canvases = scroller.querySelectorAll('canvas');
  canvases[0].getBoundingClientRect = () => ({ top: -800, height: 900 }) as DOMRect;
  canvases[1].getBoundingClientRect = () => ({ top: 100, height: 900 }) as DOMRect;
  fireEvent.click(screen.getByRole('button', { name: 'Zoom in' }));
  await waitFor(() => expect(screen.getByText(/page/i)).toHaveTextContent('Page 2 of 2'));
});
