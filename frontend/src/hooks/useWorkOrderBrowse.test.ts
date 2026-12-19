import { act, renderHook, waitFor } from '@testing-library/react';
import api from '../services/api';
import { useWorkOrderBrowse } from './useWorkOrderBrowse';
import { WorkOrderBrowseResponse, WorkOrderTypeFilter } from '../types/workOrderBrowse';
import { WorkOrderSummary } from '../types';
jest.mock('../services/api', () => ({ __esModule: true, default: { browseWorkOrders: jest.fn() } }));
const request = api.browseWorkOrders as jest.Mock;
const response = (ids: number[], total = 123, skip = 0): WorkOrderBrowseResponse => ({
  items: ids.map(id => ({ id, work_order_number: `WO-${id}` }) as WorkOrderSummary),
  total,
  skip,
  limit: 50,
  has_next: skip + ids.length < total,
  stats: { overdue: 70, in_progress: 20, due_today: 4 },
  customers: ['Acme'],
  customers_truncated: false,
  group_totals: {},
  type_counts: { production: total, laser_cutting: 0 },
});
const ids = (start: number, end: number) => Array.from({ length: end - start }, (_, i) => start + i);
function deferred<T>() {
  let resolve!: (v: T) => void;
  const promise = new Promise<T>(done => {
    resolve = done;
  });
  return { promise, resolve };
}
beforeEach(() => {
  jest.resetAllMocks();
  sessionStorage.setItem('user', JSON.stringify({ id: 1, company_id: 1 }));
});
afterEach(() => sessionStorage.clear());

test('initial request bounded; mobile increment and refresh touch only requested windows', async () => {
  request.mockImplementation(({ skip }) => Promise.resolve(response(ids(skip, Math.min(123, skip + 50)), 123, skip)));
  const { result } = renderHook(() => useWorkOrderBrowse({ customer: 'Acme' }));
  await act(async () => {
    await result.current.loadWorkOrders();
  });
  expect(request).toHaveBeenCalledTimes(1);
  expect(request).toHaveBeenLastCalledWith({ customer: 'Acme', skip: 0, limit: 50 });
  expect(result.current.total).toBe(123);
  expect(result.current.workOrders).toHaveLength(50);
  act(() => result.current.loadMore());
  await waitFor(() => expect(result.current.workOrders).toHaveLength(100));
  expect(request).toHaveBeenLastCalledWith({ customer: 'Acme', skip: 50, limit: 50 });
  request.mockClear();
  await act(async () => {
    await result.current.loadWorkOrders();
  });
  expect(request).toHaveBeenCalledTimes(2);
  expect(result.current.workOrders).toHaveLength(100);
});

test('new filter instantly hides old rows, drops late responses and resets offset', async () => {
  const pending = deferred<WorkOrderBrowseResponse>();
  request
    .mockResolvedValueOnce(response([1]))
    .mockReturnValueOnce(pending.promise)
    .mockResolvedValueOnce(response([3], 1));
  const { result, rerender } = renderHook(({ customer }) => useWorkOrderBrowse({ customer }), {
    initialProps: { customer: 'Old' },
  });
  await act(async () => {
    await result.current.loadWorkOrders();
  });
  act(() => result.current.loadMore());
  rerender({ customer: 'New' });
  expect(result.current.workOrders).toEqual([]);
  await act(async () => {
    await result.current.loadWorkOrders();
  });
  await act(async () => {
    pending.resolve(response([2], 123, 50));
  });
  expect(result.current.workOrders.map(row => row.id)).toEqual([3]);
  expect(request).toHaveBeenLastCalledWith({ customer: 'New', skip: 0, limit: 50 });
});

test('failed next page preserves rows and retry offset; duplicate load clicks issue one request', async () => {
  request
    .mockResolvedValueOnce(response(ids(0, 50)))
    .mockRejectedValueOnce(new Error('offline'))
    .mockResolvedValueOnce(response(ids(50, 100), 123, 50));
  const { result } = renderHook(() => useWorkOrderBrowse({}));
  await act(async () => {
    await result.current.loadWorkOrders();
  });
  act(() => {
    result.current.loadMore();
    result.current.loadMore();
  });
  await waitFor(() => expect(result.current.loadError).toBe(true));
  expect(result.current.workOrders).toHaveLength(50);
  expect(request).toHaveBeenCalledTimes(2);
  act(() => result.current.loadMore());
  await waitFor(() => expect(result.current.workOrders).toHaveLength(100));
  expect(request).toHaveBeenLastCalledWith({ skip: 50, limit: 50 });
});

test('late reads after account change cannot reveal previous company rows', async () => {
  const pending = deferred<WorkOrderBrowseResponse>();
  request.mockReturnValue(pending.promise);
  const { result, rerender } = renderHook(() => useWorkOrderBrowse({}));
  act(() => {
    void result.current.loadWorkOrders();
  });
  sessionStorage.setItem('user', JSON.stringify({ id: 2, company_id: 2 }));
  rerender();
  await act(async () => pending.resolve(response([99])));
  expect(result.current.workOrders).toEqual([]);
});

test('type counts survive a filter change until the new response lands, then take its values', async () => {
  const pending = deferred<WorkOrderBrowseResponse>();
  request
    .mockResolvedValueOnce({ ...response([1], 5), type_counts: { production: 3, laser_cutting: 2 } })
    .mockReturnValueOnce(pending.promise);
  const { result, rerender } = renderHook(
    ({ work_order_type }: { work_order_type?: WorkOrderTypeFilter }) => useWorkOrderBrowse({ work_order_type }),
    { initialProps: {} }
  );
  await act(async () => {
    await result.current.loadWorkOrders();
  });
  expect(result.current.type_counts).toEqual({ production: 3, laser_cutting: 2 });
  rerender({ work_order_type: 'laser_cutting' });
  // Rows from the old filter are hidden at once, but the chip counts are not blanked.
  expect(result.current.workOrders).toEqual([]);
  expect(result.current.type_counts).toEqual({ production: 3, laser_cutting: 2 });
  act(() => {
    void result.current.loadWorkOrders();
  });
  expect(result.current.refreshing).toBe(true);
  expect(result.current.type_counts).toEqual({ production: 3, laser_cutting: 2 });
  expect(request).toHaveBeenLastCalledWith({ work_order_type: 'laser_cutting', skip: 0, limit: 50 });
  await act(async () => pending.resolve({ ...response([2], 2), type_counts: { production: 4, laser_cutting: 2 } }));
  expect(result.current.refreshing).toBe(false);
  expect(result.current.type_counts).toEqual({ production: 4, laser_cutting: 2 });
  expect(result.current.workOrders.map(row => row.id)).toEqual([2]);
});

test('grouped load walks every matching window so a group is not split by a page', async () => {
  request.mockImplementation(({ skip, limit }) =>
    Promise.resolve(response(ids(skip, Math.min(123, skip + (limit || 100))), 123, skip))
  );
  const { result } = renderHook(() => useWorkOrderBrowse({ group: 'customer_po' }, { loadAll: true }));
  await act(async () => {
    await result.current.loadWorkOrders();
  });
  expect(result.current.workOrders).toHaveLength(123);
  expect(result.current.has_next).toBe(false);
  expect(request.mock.calls.map(call => call[0].skip)).toEqual([0, 100]);
});

test('type counts from the previous account are not carried across an account change', async () => {
  request.mockResolvedValueOnce({ ...response([1]), type_counts: { production: 7, laser_cutting: 3 } });
  const { result, rerender } = renderHook(() => useWorkOrderBrowse({}));
  await act(async () => {
    await result.current.loadWorkOrders();
  });
  expect(result.current.type_counts).toEqual({ production: 7, laser_cutting: 3 });
  sessionStorage.setItem('user', JSON.stringify({ id: 2, company_id: 2 }));
  rerender();
  expect(result.current.type_counts).toEqual({});
});
