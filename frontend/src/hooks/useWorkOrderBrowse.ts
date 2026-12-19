import { useCallback, useEffect, useRef, useState } from 'react';
import api from '../services/api';
import { WorkOrderSummary } from '../types';
import { WorkOrderBrowseParams, WorkOrderBrowseResponse } from '../types/workOrderBrowse';
import { workspaceIdentity } from './useWorkspaceRecords';

const PAGE_SIZE = 50;
const GROUPED_PAGE_SIZE = 100;
/** Shop-scale cap: grouped view loads complete customer/PO blocks up to this many rows. */
export const GROUPED_LOAD_CAP = 2000;
const empty: WorkOrderBrowseResponse = {
  items: [],
  total: 0,
  skip: 0,
  limit: PAGE_SIZE,
  has_next: false,
  stats: { overdue: 0, in_progress: 0, due_today: 0 },
  customers: [],
  customers_truncated: false,
  group_totals: {},
  type_counts: {},
};

/** Fetch only requested windows. A scope/generation guard prevents stale filters or sessions replacing rows.
 *  `loadAll` walks every matching window (grouped view) so a customer/PO group is never split by a page. */
export function useWorkOrderBrowse(params: WorkOrderBrowseParams, options?: { loadAll?: boolean }) {
  const loadAll = Boolean(options?.loadAll);
  const pageSize = loadAll ? GROUPED_PAGE_SIZE : PAGE_SIZE;
  const identity = workspaceIdentity();
  const scope = JSON.stringify([identity, params, loadAll]);
  const current = useRef(scope);
  current.current = scope;
  const sequence = useRef(0);
  // Facets survive a refetch so the customer list and the type-chip counts don't
  // blank (or read 0) for the length of every filter change.
  const facets = useRef<{ identity: string; customers: string[]; type_counts: Record<string, number> }>({
    identity,
    customers: [],
    type_counts: {},
  });
  const busy = useRef(false);
  const [state, setState] = useState({
    scope,
    response: { ...empty, limit: pageSize },
    loading: true,
    error: false,
    nextSkip: 0,
  });
  const latest = useRef(state);
  latest.current = state;
  const query = useRef(params);
  query.current = params;
  const fetchPage = useCallback(
    async (skip: number, append = false, windows = 1) => {
      const seq = ++sequence.current;
      busy.current = true;
      setState(previous => ({
        scope,
        response: previous.scope === scope ? previous.response : empty,
        loading: true,
        error: false,
        nextSkip: previous.scope === scope ? previous.nextSkip : 0,
      }));
      try {
        const selectedQuery = query.current;
        const responses: WorkOrderBrowseResponse[] = [];
        for (let start = 0; start < windows; start += 4) {
          if (sequence.current !== seq || current.current !== scope) return;
          responses.push(
            ...(await Promise.all(
              Array.from({ length: Math.min(4, windows - start) }, (_, index) =>
                api.browseWorkOrders({
                  ...selectedQuery,
                  skip: skip + (start + index) * pageSize,
                  limit: pageSize,
                })
              )
            ))
          );
        }
        const first = responses[0];
        const last = responses[responses.length - 1];
        const response = {
          ...first,
          items: responses.flatMap(row => row.items),
          has_next: last.has_next,
          group_totals: Object.assign({}, ...responses.map(row => row.group_totals)),
        };
        if (sequence.current !== seq || current.current !== scope || identity !== workspaceIdentity()) return;
        facets.current = { identity, customers: response.customers, type_counts: response.type_counts ?? {} };
        setState(previous => {
          const keep = append && previous.scope === scope && response.skip === skip;
          const items = keep ? [...previous.response.items, ...response.items] : response.items;
          const unique = Array.from(new Map(items.map(row => [row.id, row])).values());
          return {
            scope,
            loading: false,
            error: false,
            nextSkip: last.skip + last.items.length,
            response: {
              ...response,
              items: unique,
              skip: keep ? previous.response.skip : response.skip,
              group_totals: keep
                ? { ...previous.response.group_totals, ...response.group_totals }
                : response.group_totals,
            },
          };
        });
      } catch {
        if (sequence.current === seq && current.current === scope)
          setState(previous => ({ ...previous, loading: false, error: true }));
      } finally {
        if (sequence.current === seq) busy.current = false;
      }
    },
    [scope, identity, pageSize]
  );
  const reload = useCallback(async () => {
    if (loadAll) {
      const seq = ++sequence.current;
      busy.current = true;
      setState(previous => ({
        scope,
        response: previous.scope === scope ? previous.response : { ...empty, limit: pageSize },
        loading: true,
        error: false,
        nextSkip: previous.scope === scope ? previous.nextSkip : 0,
      }));
      try {
        const selectedQuery = query.current;
        const collected: WorkOrderBrowseResponse[] = [];
        const firstPage = await api.browseWorkOrders({ ...selectedQuery, skip: 0, limit: pageSize });
        collected.push(firstPage);
        let skip = firstPage.skip + firstPage.items.length;
        const total = Math.min(firstPage.total, GROUPED_LOAD_CAP);
        while (firstPage.has_next && skip < total && skip < GROUPED_LOAD_CAP) {
          if (sequence.current !== seq || current.current !== scope) return;
          const batchStarts: number[] = [];
          for (let i = 0; i < 4 && skip + i * pageSize < total; i += 1) {
            batchStarts.push(skip + i * pageSize);
          }
          const batch = await Promise.all(
            batchStarts.map(start => api.browseWorkOrders({ ...selectedQuery, skip: start, limit: pageSize }))
          );
          collected.push(...batch);
          const last = batch[batch.length - 1];
          skip = last.skip + last.items.length;
          if (!last.has_next) break;
        }
        if (sequence.current !== seq || current.current !== scope || identity !== workspaceIdentity()) return;
        const first = collected[0];
        const last = collected[collected.length - 1];
        const items = Array.from(new Map(collected.flatMap(row => row.items).map(row => [row.id, row])).values());
        facets.current = { identity, customers: first.customers, type_counts: first.type_counts ?? {} };
        setState({
          scope,
          loading: false,
          error: false,
          nextSkip: last.skip + last.items.length,
          response: {
            ...first,
            items,
            skip: 0,
            limit: pageSize,
            has_next: last.has_next,
            group_totals: Object.assign({}, ...collected.map(row => row.group_totals)),
          },
        });
      } catch {
        if (sequence.current === seq && current.current === scope)
          setState(previous => ({ ...previous, loading: false, error: true }));
      } finally {
        if (sequence.current === seq) busy.current = false;
      }
      return;
    }
    // Refetch only the windows already requested, replacing every loaded row so
    // removed/status-changed jobs do not survive in earlier mobile pages.
    const existing = latest.current.scope === scope ? latest.current.response : empty;
    return fetchPage(existing.skip, false, Math.max(1, Math.ceil(existing.items.length / PAGE_SIZE)));
  }, [scope, fetchPage, loadAll, pageSize, identity]);
  useEffect(
    () => () => {
      ++sequence.current;
      busy.current = false;
    },
    [scope]
  );
  const visible =
    state.scope === scope
      ? state
      : { scope, response: { ...empty, limit: pageSize }, loading: true, error: false, nextSkip: 0 };
  const setItems = useCallback(
    (change: React.SetStateAction<WorkOrderSummary[]>) => {
      setState(previous =>
        previous.scope !== scope
          ? previous
          : {
              ...previous,
              response: {
                ...previous.response,
                items: typeof change === 'function' ? change(previous.response.items) : change,
              },
            }
      );
    },
    [scope]
  );
  return {
    scope,
    ...visible.response,
    customers:
      visible.loading && facets.current.identity === identity ? facets.current.customers : visible.response.customers,
    type_counts:
      visible.loading && facets.current.identity === identity
        ? facets.current.type_counts
        : visible.response.type_counts,
    workOrders: visible.response.items,
    setWorkOrders: setItems,
    loading: visible.loading && visible.response.items.length === 0,
    refreshing: visible.loading,
    loadError: visible.error,
    loadWorkOrders: reload,
    page: Math.floor(visible.response.skip / pageSize) + 1,
    groupedTruncated: loadAll && visible.response.total > visible.response.items.length,
    setPage: (page: number) => {
      if (!busy.current && !loadAll) void fetchPage((page - 1) * pageSize);
    },
    loadMore: () => {
      if (!busy.current && !loadAll && visible.response.has_next) void fetchPage(visible.nextSkip, true);
    },
  };
}
