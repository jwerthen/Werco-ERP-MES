import { KioskApiError } from '../../services/kioskStationClient';
import { kioskErrorMessage } from './kioskConstants';

/** Verbatim production refusal when the operation is no longer IN_PROGRESS. */
export const MUST_BE_IN_PROGRESS = 'Operation must be in progress to add completed quantity';

export function productionRefusalStatus(err: unknown): number | undefined {
  if (err instanceof KioskApiError) return err.status;
  const shaped = err as { status?: number; response?: { status?: number } } | null;
  return shaped?.status ?? shaped?.response?.status;
}

/**
 * A check that used the original request id and was refused because the
 * operation cannot accept a new quantity. The server looks up that receipt
 * first, then returns this 400 only when the id never committed. A 404 is not
 * that proof: badge sign-on, a missing route, or a lookup that never ran can
 * 404 while the earlier report's outcome is still unknown.
 */
export function isTerminalProductionRefusal(err: unknown): boolean {
  return productionRefusalStatus(err) === 400 && kioskErrorMessage(err, '').includes(MUST_BE_IN_PROGRESS);
}

export function operationStatusLabel(status: string | null | undefined): string {
  if (!status) return 'unknown';
  return status.replace(/_/g, ' ');
}
