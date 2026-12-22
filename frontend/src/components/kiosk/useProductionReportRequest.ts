import { useRef, useState } from 'react';
import { productionRequestId } from '../../utils/productionRequestId';
import { isDefinitiveHttpRefusal } from './useOneTapPieces';
import { isTerminalProductionRefusal } from './productionRecovery';

export interface ProductionReportBody {
  request_id?: string;
  quantity_complete_delta?: number;
  quantity_scrapped_delta?: number;
  scrap_reason?: string;
  scrap_reason_code_id?: number;
  source: string;
  open_ncr?: boolean;
  ncr_description?: string;
}

export interface PendingProductionReport {
  operatorId: number;
  operationId: number;
  body: ProductionReportBody;
}

const fingerprint = (body: ProductionReportBody) =>
  JSON.stringify(
    Object.entries(body)
      .filter(([key, value]) => key !== 'request_id' && value !== undefined)
      .sort(([a], [b]) => a.localeCompare(b))
  );

const sameReport = (
  pending: PendingProductionReport,
  operatorId: number,
  operationId: number,
  body: ProductionReportBody
) =>
  pending.operatorId === operatorId &&
  pending.operationId === operationId &&
  fingerprint(pending.body) === fingerprint(body);

const isPending = (value: unknown): value is PendingProductionReport => {
  const report = value as PendingProductionReport | null;
  return Boolean(
    report &&
      Number.isInteger(report.operatorId) &&
      Number.isInteger(report.operationId) &&
      typeof report.body?.request_id === 'string'
  );
};

/**
 * Keeps the original request id until a known response resolves it.
 *
 * The kiosk no longer traps the operator behind a confirmation banner. A lost
 * answer is retried with the SAME `request_id` on the next submit by that
 * operator, so the server receipt still prevents a double count. A different
 * operator's later report is a new request; the original stays pending until
 * its own operator retries.
 */
export function useProductionReportRequest(storageKey?: string) {
  const read = (): PendingProductionReport[] => {
    try {
      const value = storageKey ? JSON.parse(sessionStorage.getItem(storageKey) || 'null') : null;
      const list = Array.isArray(value) ? value : value ? [value] : [];
      return list.filter(isPending);
    } catch {
      return [];
    }
  };
  const pending = useRef<PendingProductionReport[]>(read());
  const persist = (value: PendingProductionReport[]) => {
    pending.current = value;
    if (!storageKey) return;
    try {
      if (value.length === 1) sessionStorage.setItem(storageKey, JSON.stringify(value[0]));
      else if (value.length > 1) sessionStorage.setItem(storageKey, JSON.stringify(value));
      else sessionStorage.removeItem(storageKey);
    } catch {
      /* The next submit still retries from memory. */
    }
  };
  const sending = useRef(false);
  const [unconfirmed, setUnconfirmed] = useState<PendingProductionReport | null>(pending.current[0] ?? null);

  const sync = (value: PendingProductionReport[]) => {
    persist(value);
    setUnconfirmed(value[0] ?? null);
  };

  const findPending = (operatorId: number, operationId: number) =>
    pending.current.find((report) => report.operatorId === operatorId && report.operationId === operationId) ?? null;

  const remember = (report: PendingProductionReport) => {
    sync([
      report,
      ...pending.current.filter(
        (item) => !(item.operatorId === report.operatorId && item.operationId === report.operationId)
      ),
    ]);
  };

  const forget = (requestId: string | undefined) => {
    sync(pending.current.filter((item) => item.body.request_id !== requestId));
  };

  const rememberFailure = (error: unknown, hadPriorAttempt: boolean, report: PendingProductionReport) => {
    const reason = error as { status?: number; response?: { status?: number } };
    const status = reason.status ?? reason.response?.status;
    if (isTerminalProductionRefusal(error) || isDefinitiveHttpRefusal(status)) {
      // An initial explicit refusal wrote nothing. If an ambiguous attempt
      // preceded it, retain that attempt: a now-expired badge proves nothing
      // about whether its earlier report committed. A terminal "must be in
      // progress" after the receipt lookup proves THIS request id never wrote.
      if (!hadPriorAttempt || isTerminalProductionRefusal(error)) {
        forget(report.body.request_id);
      }
    } else {
      remember(report);
      setUnconfirmed(report);
    }
  };

  const postReport = async (
    report: PendingProductionReport,
    post: (data: ProductionReportBody) => Promise<unknown>,
    hadPriorAttempt: boolean
  ) => {
    remember(report);
    try {
      const response = await post(report.body);
      forget(report.body.request_id);
      return response;
    } catch (error) {
      rememberFailure(error, hadPriorAttempt, report);
      throw error;
    }
  };

  const submit = async (
    operatorId: number,
    operationId: number,
    body: ProductionReportBody,
    post: (data: ProductionReportBody) => Promise<unknown>
  ): Promise<unknown> => {
    if (sending.current) throw new Error('This report is already being checked.');
    sending.current = true;
    try {
      const old = findPending(operatorId, operationId);
      // Replay only on the same operator + operation: the caller's `post` is
      // bound to the screen's current operation, and a receipt is checked
      // against that URL. A pending report for another job stays stored until
      // that operator reports on that job again.
      if (old) {
        const replayed = await postReport(old, (data) => post({ ...data }), true);
        if (sameReport(old, operatorId, operationId, body)) {
          return replayed;
        }
      }
      const report = { operatorId, operationId, body: { ...body, request_id: productionRequestId() } };
      return await postReport(report, post, false);
    } finally {
      sending.current = false;
    }
  };

  const retry = (operatorId: number, post: (operationId: number, body: ProductionReportBody) => Promise<unknown>) => {
    const original = pending.current.find((report) => report.operatorId === operatorId) ?? null;
    if (!original) return Promise.reject(new Error('The original operator must check this report.'));
    return submit(operatorId, original.operationId, original.body, (body) => post(original.operationId, body));
  };
  /** Drop the local unconfirmed record. Never posts and never invents quantities. */
  const clear = () => {
    if (sending.current) return false;
    sync([]);
    return true;
  };
  const pendingForOperator = (operatorId: number) =>
    pending.current.find((report) => report.operatorId === operatorId) ?? null;
  return { submit, retry, clear, unconfirmed, pendingForOperator };
}
