import { useCallback, useEffect, useRef, useState } from 'react';
import api from '../../services/api';
import { apiErrorDetail } from '../../utils/apiError';
import { workspaceIdentity } from '../../hooks/useWorkspaceRecords';
import type { WorkOrderDueDateParams, WorkOrderDueDatesResponse } from '../../types/workOrderDueDates';

interface DueDatesState {
  key: string;
  data?: WorkOrderDueDatesResponse;
  loading: boolean;
  error: string | null;
}

/**
 * One due-dates read per (login, company, query). A newer query aborts the
 * older request, and a response that arrives for a superseded query never
 * replaces the current one. Data from a previous query is not shown under a
 * new one: switching month or basis shows the loading state, not stale rows.
 */
export function useDueDates(params: WorkOrderDueDateParams) {
  const key = JSON.stringify([workspaceIdentity(), params]);
  const [state, setState] = useState<DueDatesState>({ key, loading: true, error: null });
  const sequence = useRef(0);
  const controller = useRef<AbortController | null>(null);
  const paramsRef = useRef(params);
  paramsRef.current = params;

  const load = useCallback(async () => {
    controller.current?.abort();
    const request = new AbortController();
    controller.current = request;
    const seq = ++sequence.current;
    setState(previous => ({ ...(previous.key === key ? previous : {}), key, loading: true, error: null }));
    try {
      const data = await api.getWorkOrderDueDates(paramsRef.current, request.signal);
      if (sequence.current === seq) setState({ key, data, loading: false, error: null });
    } catch (error) {
      if (request.signal.aborted || sequence.current !== seq) return;
      setState(previous => ({
        ...previous,
        key,
        loading: false,
        error: apiErrorDetail(error, 'The due-date read failed. Check your connection and retry.'),
      }));
    }
  }, [key]);

  useEffect(() => {
    void load();
    return () => {
      sequence.current += 1;
      controller.current?.abort();
    };
  }, [load]);

  const visible = state.key === key ? state : { key, loading: true, error: null };
  return { data: visible.data, loading: visible.loading, error: visible.error, reload: load };
}
