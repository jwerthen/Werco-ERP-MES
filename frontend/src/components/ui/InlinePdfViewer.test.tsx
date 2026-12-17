import React from 'react';
import { fireEvent, render, screen, waitFor } from '@testing-library/react';
import { getDocument } from 'pdfjs-dist';
import InlinePdfViewer from './InlinePdfViewer';

jest.mock('pdfjs-dist', () => ({ GlobalWorkerOptions: {}, getDocument: jest.fn(), version: '6.2.108' }));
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
  const failed = { promise: Promise.reject(new Error('PDF request failed')), destroy: jest.fn().mockResolvedValue(undefined) };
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
