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
 * operation cannot accept a new quantity. The server looks up the receipt
 * first, so this refusal means the original report did not commit.
 */
export function isTerminalProductionRefusal(err: unknown): boolean {
  const status = productionRefusalStatus(err);
  if (status === 404) return true;
  return status === 400 && kioskErrorMessage(err, '').includes(MUST_BE_IN_PROGRESS);
}

export function operationStatusLabel(status: string | null | undefined): string {
  if (!status) return 'unknown';
  return status.replace(/_/g, ' ');
}
