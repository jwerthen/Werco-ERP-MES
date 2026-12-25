/**
 * Dedicated fetch helper for the crew-station kiosk (multi-operator terminal).
 *
 * DELIBERATELY ISOLATED from services/api.ts (a signinClient.ts twin) — this is
 * the ONLY module that touches station or operator tokens:
 *  - The STATION token is a scoped `type="kiosk"` credential (24h, PIN-minted
 *    via /shop-floor/kiosk-stations/station-login) accepted by the roster queue,
 *    workstation selection and badge-token mint. It must NEVER enter the global axios
 *    instance — that client's 401 interceptor force-redirects to /login, which
 *    is fatal on an unattended shop terminal. It lives in sessionStorage under
 *    its own key.
 *  - OPERATOR tokens are 5-minute `scope="kiosk"` access tokens minted per
 *    badge scan (no refresh token). They live IN MEMORY ONLY — passed
 *    explicitly to each labor mutation as an Authorization header and never
 *    persisted anywhere.
 *  - A 401 on a STATION-authed read means the station is revoked/expired: we
 *    clear the stored token so the page falls back to the PIN screen (never a
 *    /login redirect). A 401 from the badge mint is NOT treated as a dead
 *    station — the backend returns a uniform 401 for an unknown/invalid badge,
 *    so clearing there would lock the whole station on one mistyped badge; if
 *    the station token really is dead the next 10s queue poll 401s and locks.
 */

import type {
  FloorSuggestionPayload,
  FloorSuggestionPhotoResult,
  MySuggestionsResponse,
  PartChangeEntryDetail,
} from '../types/partChange';
import type {
  DispatchNotice,
  OperationDocumentsResponse,
  ResumeOperationResult,
  ShopFloorCompleteOperationRequest,
} from '../types';
import type {
  ClockPrompt,
  ClockPromptAnswerResponse,
  ClockPromptAnswerValue,
  ClockPromptSurface,
} from '../types/laborAi';
import type {
  KioskBadgeTokenResponse,
  KioskClosedTimeEntry,
  KioskCrewQueueResponse,
  KioskStationLoginResponse,
  KioskStationSummary,
  KioskWorkCenterListResponse,
} from '../types/kioskStation';
import type {
  OperationStepRecord,
  OperationStepRecordInput,
  OperationStepSupersedeInput,
  OperationStepsView,
  QualityHoldInput,
  QualityHoldResult,
  StepAttachmentResult,
} from '../types/processSheet';

const API_BASE_URL = process.env.REACT_APP_API_URL || 'http://localhost:8000/api/v1';
const STORAGE_KEY = 'kiosk_station_token';
// Station identity (id/label/work-center) cached beside the token so a page
// reload can resume the crew board without re-entering the PIN. Not a secret.
const STATION_INFO_KEY = 'kiosk_station_info';

/** A kiosk call the server actively refused (400/401/403/404/409). */
export class KioskApiError extends Error {
  status: number;
  /** Parsed `detail` from the JSON body (string, object, or null). */
  detail: unknown;

  constructor(status: number, detail: unknown, message: string) {
    super(message);
    // Restore the prototype chain so `instanceof KioskApiError` holds even
    // when the class is transpiled to ES5 (ts-jest) — the well-known
    // extends-Error caveat. The 401→PIN-screen routing depends on it.
    Object.setPrototypeOf(this, KioskApiError.prototype);
    this.name = 'KioskApiError';
    this.status = status;
    this.detail = detail;
  }
}

/** The current station token, if a PIN session is active. */
export function getStationToken(): string | null {
  try {
    return sessionStorage.getItem(STORAGE_KEY);
  } catch {
    return null;
  }
}

/** Persist the minted station token (called after a successful station-login). */
export function setStationToken(token: string): void {
  try {
    sessionStorage.setItem(STORAGE_KEY, token);
  } catch {
    // sessionStorage unavailable (rare tablet configs) — the session simply
    // won't persist across reloads; writes still work for this page life.
  }
}

/** Drop the station token — "Lock station" or a server rejection (revoked/expired). */
export function clearStationToken(): void {
  try {
    sessionStorage.removeItem(STORAGE_KEY);
    sessionStorage.removeItem(STATION_INFO_KEY);
  } catch {
    // nothing to clear
  }
}

/** The station identity cached at PIN login (survives reloads with the token). */
export function getStoredStation(): KioskStationSummary | null {
  try {
    const raw = sessionStorage.getItem(STATION_INFO_KEY);
    if (!raw) return null;
    const parsed = JSON.parse(raw) as KioskStationSummary;
    return typeof parsed?.id === 'number' && typeof parsed?.work_center_id === 'number' ? parsed : null;
  } catch {
    return null;
  }
}

export function setStoredStation(station: KioskStationSummary): void {
  try {
    sessionStorage.setItem(STATION_INFO_KEY, JSON.stringify(station));
  } catch {
    // best effort — the PIN screen simply reappears after a reload
  }
}

/**
 * Pull `detail` from a non-OK JSON response. Returns `{ detail, message }` where
 * `message` is a human string (string detail verbatim, else JSON-stringified,
 * else an HTTP fallback) — surfaced verbatim to the operator per the kiosk rule.
 */
async function readError(response: Response): Promise<{ detail: unknown; message: string }> {
  let detail: unknown = null;
  try {
    const body = await response.json();
    detail = (body as { detail?: unknown })?.detail ?? body;
  } catch {
    // non-JSON body — fall through to the HTTP fallback
  }
  if (typeof detail === 'string' && detail.trim()) {
    return { detail, message: detail };
  }
  if (detail && typeof detail === 'object') {
    const maybeMessage = (detail as { message?: unknown }).message;
    if (typeof maybeMessage === 'string' && maybeMessage.trim()) {
      return { detail, message: maybeMessage };
    }
    try {
      return { detail, message: JSON.stringify(detail) };
    } catch {
      // fall through
    }
  }
  return { detail, message: `Request failed (HTTP ${response.status}).` };
}

const JSON_HEADERS = {
  'Content-Type': 'application/json',
  // CSRF defense: a custom header cross-origin requests cannot set.
  'X-Requested-With': 'XMLHttpRequest',
};

function bearerHeaders(token: string | null): Record<string, string> {
  return token ? { ...JSON_HEADERS, Authorization: `Bearer ${token}` } : { ...JSON_HEADERS };
}

async function throwOnError(response: Response): Promise<never> {
  const { detail, message } = await readError(response);
  throw new KioskApiError(response.status, detail, message);
}

// ---------------------------------------------------------------------------
// Station tier
// ---------------------------------------------------------------------------

/**
 * POST /shop-floor/kiosk-stations/station-login — PUBLIC, rate-limited.
 * Verifies the shared PIN against the station and, on success, mints + stores
 * the 24h `type="kiosk"` station token. Throws KioskApiError on a bad
 * station/PIN (401) so the keypad can show the rejection.
 */
export async function stationLogin(stationId: number, pin: string): Promise<KioskStationLoginResponse> {
  const response = await fetch(`${API_BASE_URL}/shop-floor/kiosk-stations/station-login`, {
    method: 'POST',
    headers: JSON_HEADERS,
    body: JSON.stringify({ station_id: stationId, pin }),
  });
  if (!response.ok) await throwOnError(response);
  const data = (await response.json()) as KioskStationLoginResponse;
  setStationToken(data.access_token);
  if (data.station) setStoredStation(data.station);
  return data;
}

/** Station-only configuration calls stay isolated from the global user session. */
async function stationFetch<T>(path: string, method = 'GET', body?: unknown): Promise<T> {
  const token = getStationToken();
  const response = await fetch(`${API_BASE_URL}/shop-floor/kiosk-stations/${path}`, {
    method,
    headers: bearerHeaders(token),
    ...(body === undefined ? {} : { body: JSON.stringify(body) }),
  });
  if (!response.ok) {
    if (response.status === 401 && getStationToken() === token) clearStationToken();
    await throwOnError(response);
  }
  return (await response.json()) as T;
}

export async function getWorkCenters(): Promise<KioskWorkCenterListResponse> {
  // The caller caches station identity only after accepting this response's
  // request generation; a delayed read must never undo a newer selection.
  return stationFetch<KioskWorkCenterListResponse>('work-centers');
}

/** Persist only the server-confirmed assignment so reloads use the same queue. */
export async function selectWorkCenter(workCenterId: number): Promise<KioskStationSummary> {
  const station = await stationFetch<KioskStationSummary>('work-center', 'PUT', { work_center_id: workCenterId });
  setStoredStation(station);
  return station;
}

/**
 * GET /shop-floor/work-center-queue/{id} — auth: station token. Returns the
 * queue enriched with per-item rosters + `server_time` + station identity +
 * the tenant's ACTIVE `scrap_reason_codes` (Lean Phase 1 — delivered here
 * because the kiosk's scoped tokens cannot reach /quality/scrap-reason-codes).
 * A 401 clears the stored token (revoked/expired station → PIN screen).
 */
export async function getQueue(workCenterId: number): Promise<KioskCrewQueueResponse> {
  const token = getStationToken();
  const response = await fetch(`${API_BASE_URL}/shop-floor/work-center-queue/${workCenterId}`, {
    method: 'GET',
    headers: bearerHeaders(token),
  });
  if (!response.ok) {
    // An old poll finishing after a fresh PIN unlock cannot clear that session.
    if (response.status === 401 && getStationToken() === token) clearStationToken();
    await throwOnError(response);
  }
  return (await response.json()) as KioskCrewQueueResponse;
}

/**
 * POST /auth/kiosk-badge-token — auth: station token. Exchanges a badge scan
 * for a 5-minute `scope="kiosk"` operator access token (memory only). A 401
 * here is a bad badge (uniform server message) or the floor-PIN challenge
 * (`detail.code === "floor_pin_required"`) — it does NOT lock the station.
 *
 * `pin` is the floor PIN, sent only when answering that challenge (a badge-only
 * scan carries no `pin` key). The page calls this through `signOnWithBadge`
 * (services/badgeSignOn.ts), which runs the challenge.
 */
export async function mintBadgeToken(employeeId: string, pin?: string): Promise<KioskBadgeTokenResponse> {
  const response = await fetch(`${API_BASE_URL}/auth/kiosk-badge-token`, {
    method: 'POST',
    headers: bearerHeaders(getStationToken()),
    body: JSON.stringify(pin === undefined ? { employee_id: employeeId } : { employee_id: employeeId, pin }),
  });
  if (!response.ok) await throwOnError(response);
  return (await response.json()) as KioskBadgeTokenResponse;
}

// ---------------------------------------------------------------------------
// Operator tier — the EXISTING shop-floor endpoints, called with the freshly
// minted operator token as an explicit Authorization header. The operator IS
// current_user server-side, so audit attribution and gating work unchanged.
// Every mutation body must carry source:"kiosk" (A0.1 adoption telemetry).
// ---------------------------------------------------------------------------

async function operatorFetch<T>(
  operatorToken: string,
  method: string,
  path: string,
  body?: unknown,
  /**
   * `keepalive` lets the request outlive the document. Only the one-tap lane's
   * unload flush sets it: a tapped piece sitting inside its undo window when the
   * tab closes or the tablet sleeps is production the operator already committed
   * to, and a plain fetch is cancelled with the page.
   */
  init?: { keepalive?: boolean }
): Promise<T> {
  const response = await fetch(`${API_BASE_URL}${path}`, {
    method,
    headers: bearerHeaders(operatorToken),
    body: body === undefined ? undefined : JSON.stringify(body),
    ...(init?.keepalive ? { keepalive: true } : {}),
  });
  if (!response.ok) await throwOnError(response);
  return (await response.json()) as T;
}

/**
 * GET /shop-floor/my-active-job as the badge-identified operator. `surface` names the screen
 * polling (the crew station's badge sheet passes `crew`); omitted, the server derives it.
 */
export async function getMyActiveJob(
  operatorToken: string,
  surface?: ClockPromptSurface
): Promise<{
  active_jobs?: Array<{
    time_entry_id: number;
    operation_id?: number;
    work_order_number?: string;
    work_center_name?: string;
    operation_name?: string;
    operation_number?: string;
    work_center_id?: number;
    entry_type?: string;
    clock_in?: string;
    /** Labor AI (137): this entry's machine runs one job at a time. Optional pre-137. */
    single_job_work_center?: boolean;
  }>;
  /** UTC ISO server clock at response time. */
  server_time?: string;
  /**
   * Dispatch v2: newest dispatch notice per work center where THIS operator holds
   * an open LABOR entry, newest first. `[]` when none. Optional for pre-v2 payloads.
   */
  dispatch_notices?: DispatchNotice[];
  /** Labor AI (137): this operator's clock prompts, most urgent first. Optional pre-137. */
  clock_prompts?: ClockPrompt[];
}> {
  const query = surface ? `?surface=${encodeURIComponent(surface)}` : '';
  return operatorFetch(operatorToken, 'GET', `/shop-floor/my-active-job${query}`);
}

/**
 * POST /shop-floor/clock-prompts/{time_entry_id}/answer as the badge-identified operator —
 * "still working" or "I already stopped" on their OWN open clock. The path sits outside
 * the kiosk-denied `/shop-floor/time-entries` subtree on purpose. It never sets a
 * clock-out time: the operator's answer is evidence, not a backdated stop.
 */
export async function answerClockPrompt(
  operatorToken: string,
  timeEntryId: number,
  answer: ClockPromptAnswerValue
): Promise<ClockPromptAnswerResponse> {
  return operatorFetch(operatorToken, 'POST', `/shop-floor/clock-prompts/${timeEntryId}/answer`, { answer });
}

/** POST /shop-floor/clock-in — JOIN a job as the badge-identified operator. */
export async function clockIn(
  operatorToken: string,
  data: { work_order_id: number; operation_id: number; work_center_id: number; entry_type: string; source: string }
): Promise<unknown> {
  return operatorFetch(operatorToken, 'POST', '/shop-floor/clock-in', data);
}

/** POST /shop-floor/clock-out/{time_entry_id} — LEAVE (close own entry). */
export async function clockOut(
  operatorToken: string,
  timeEntryId: number,
  data: {
    quantity_produced: number;
    quantity_scrapped?: number;
    scrap_reason?: string;
    scrap_reason_code_id?: number;
    source: string;
  }
): Promise<unknown> {
  return operatorFetch(operatorToken, 'POST', `/shop-floor/clock-out/${timeEntryId}`, data);
}

/** GET /shop-floor/operations/{id} — current status for a queued confirmation. */
export async function getOperation(
  operatorToken: string,
  operationId: number
): Promise<{ operation?: { id?: number; status?: string; name?: string } }> {
  return operatorFetch(operatorToken, 'GET', `/shop-floor/operations/${operationId}`);
}

/** POST /shop-floor/operations/{id}/production — additive quantity report. */
export async function reportProduction(
  operatorToken: string,
  operationId: number,
  data: {
    request_id?: string;
    quantity_complete_delta?: number;
    quantity_scrapped_delta?: number;
    scrap_reason?: string;
    scrap_reason_code_id?: number;
    source: string;
  },
  init?: { keepalive?: boolean }
): Promise<unknown> {
  return operatorFetch(operatorToken, 'POST', `/shop-floor/operations/${operationId}/production`, data, init);
}

/**
 * POST /shop-floor/operations/{id}/reduce-production — over-count correction.
 * Walks back good-count quantity the badge-identified operator OVER-reported on
 * their OWN open clock-in, BEFORE the operation is complete. NOT a scrap move.
 * The server bounds the delta to that operator's recorded evidence and refuses
 * once the op/WO is complete (409) — the crew flow stays non-optimistic.
 */
export async function reduceProduction(
  operatorToken: string,
  operationId: number,
  data: {
    quantity_delta: number;
    reason: string;
    source: string;
  }
): Promise<unknown> {
  return operatorFetch(operatorToken, 'POST', `/shop-floor/operations/${operationId}/reduce-production`, data);
}

/**
 * POST /shop-floor/operations/{id}/complete — a CLOSE verb (owner ruling 1): it books
 * the good the crew already recorded and auto-closes ALL operators' open entries; the
 * response's `closed_time_entries` names who was clocked out. A short count is refused
 * 409 with nothing written unless scrap declared here (with a reason) covers it, and a
 * SHORT close while anyone else is clocked in needs `acknowledge_open_entries`.
 */
export type CompleteOperationBody = ShopFloorCompleteOperationRequest & { source: string };

export async function completeOperation(
  operatorToken: string,
  operationId: number,
  data: CompleteOperationBody
): Promise<{ closed_time_entries?: KioskClosedTimeEntry[] }> {
  return operatorFetch(operatorToken, 'POST', `/shop-floor/operations/${operationId}/complete`, data);
}

/**
 * GET /shop-floor/operations/{id}/documents — drawing / nest / critical-dims
 * discovery for the kiosk doc viewer (read-only). Operator (badge) token.
 */
export async function getOperationDocuments(
  operatorToken: string,
  operationId: number
): Promise<OperationDocumentsResponse> {
  return operatorFetch(operatorToken, 'GET', `/shop-floor/operations/${operationId}/documents`);
}

/**
 * GET /shop-floor/documents/{id}/inline — fetch a shop-floor-served document
 * PDF as a blob and return a same-origin object URL (caller revokes when
 * done). Operator (badge) token. Throws KioskApiError on refusal and NEVER
 * navigates — the crew terminal must never bounce to /login.
 */
export async function fetchDocumentBlob(operatorToken: string, documentId: number): Promise<string> {
  const response = await fetch(`${API_BASE_URL}/shop-floor/documents/${documentId}/inline`, {
    method: 'GET',
    headers: bearerHeaders(operatorToken),
  });
  if (!response.ok) await throwOnError(response);
  const blob = await response.blob();
  return URL.createObjectURL(blob);
}

/** POST /shop-floor/andon/raise — one-tap Andon; badge token, shop-floor fence. */
export async function raiseAndonCall(
  operatorToken: string,
  data: {
    operation_id: number;
    button?: 'material' | 'tooling_machine' | 'quality_drawing' | 'supervisor';
    category?: string;
    note?: string;
    raised_via: 'crew';
    source: string;
  }
): Promise<unknown> {
  return operatorFetch(operatorToken, 'POST', '/shop-floor/andon/raise', data);
}

/** PUT /shop-floor/operations/{id}/hold — files the structured blocker. */
export async function holdOperation(
  operatorToken: string,
  operationId: number,
  data: { category: string; severity: string; note?: string; source: string }
): Promise<unknown> {
  return operatorFetch(operatorToken, 'PUT', `/shop-floor/operations/${operationId}/hold`, data);
}

/**
 * GET /shop-floor/my-change-suggestions — the BADGE HOLDER's own floor suggestions and the
 * office's responses (Unit Change Log PR 8). Always the freshly minted operator token, never the
 * station token: the station has no person, and the server answers 401 to it. For a badge minted
 * without a floor PIN the server omits the response text (owner decision Q1).
 */
export async function getMyChangeSuggestions(operatorToken: string): Promise<MySuggestionsResponse> {
  return operatorFetch(operatorToken, 'GET', '/shop-floor/my-change-suggestions');
}

/**
 * POST /shop-floor/operations/{id}/change-suggestions — a floor suggestion on the
 * running job (Unit Change Log PR 5a). Operator (badge) token minted at submit, so
 * the badge holder is the author and the audit actor; the station token cannot
 * write. Production is untouched (no status flip, no clock-out — unlike HOLD).
 * A refusal throws KioskApiError carrying the server detail verbatim.
 */
export async function suggestPartChange(
  operatorToken: string,
  operationId: number,
  data: FloorSuggestionPayload
): Promise<PartChangeEntryDetail> {
  return operatorFetch<PartChangeEntryDetail>(
    operatorToken,
    'POST',
    `/shop-floor/operations/${operationId}/change-suggestions`,
    data
  );
}

/**
 * POST /shop-floor/operations/{id}/change-suggestions/photo — the optional evidence
 * photo for a floor suggestion (Unit Change Log PR 5c), multipart `file`. Uploaded
 * with the SAME badge token as the suggestion that names it (the server links only
 * the same person's photo from the same job), then sent as `photo_document_id`.
 * No Content-Type header — the browser sets the multipart boundary.
 */
export async function uploadSuggestionPhoto(
  operatorToken: string,
  operationId: number,
  file: File
): Promise<FloorSuggestionPhotoResult> {
  const formData = new FormData();
  formData.append('file', file);
  const response = await fetch(`${API_BASE_URL}/shop-floor/operations/${operationId}/change-suggestions/photo`, {
    method: 'POST',
    headers: {
      Authorization: `Bearer ${operatorToken}`,
      'X-Requested-With': 'XMLHttpRequest',
    },
    body: formData,
  });
  if (!response.ok) await throwOnError(response);
  return (await response.json()) as FloorSuggestionPhotoResult;
}

/**
 * PUT /shop-floor/operations/{id}/resume — the twin of holdOperation above, so
 * a hold placed at this station can be lifted here too. Until this existed the
 * crew station could stop a job but not restart it, and an accidental hold
 * needed a desktop to undo.
 *
 * Takes no body. Operator (badge) token, like every other mutation here: the
 * station token is honored only by the queue read + badge mint, so the
 * badge-identified operator — never the station — is the audit actor. Refuses
 * 400 "Operation is not on hold" as a KioskApiError carrying the detail
 * verbatim, which is what a stale board racing a supervisor looks like.
 *
 * Returns the blockers the resume did NOT resolve; resume and blocker
 * resolution are decoupled on purpose. Surface them, never swallow them.
 */
export async function resumeOperation(
  operatorToken: string,
  operationId: number
): Promise<ResumeOperationResult> {
  return operatorFetch(operatorToken, 'PUT', `/shop-floor/operations/${operationId}/resume`);
}

// ---------------------------------------------------------------------------
// Process Sheets capture (PR 3/4) — snapshot steps + append-only step records.
// All paths live under /shop-floor on purpose: the badge-minted operator
// token is path-fenced there, so reads AND writes use the OPERATOR token (the
// station token is honored only by the queue read + badge mint). Crew-station
// calls never send `source` — a kiosk-scoped badge token is authoritative and
// the server records "kiosk" regardless of any hint.
// ---------------------------------------------------------------------------

/** GET /shop-floor/operations/{id}/steps — snapshot steps + live records + completeness. */
export async function getOperationSteps(operatorToken: string, operationId: number): Promise<OperationStepsView> {
  return operatorFetch(operatorToken, 'GET', `/shop-floor/operations/${operationId}/steps`);
}

/** POST .../steps/{step_id}/records — capture ONE type-shaped value (409 OUT_OF_TOLERANCE = no row). */
export async function recordOperationStep(
  operatorToken: string,
  operationId: number,
  stepId: number,
  data: OperationStepRecordInput
): Promise<OperationStepRecord> {
  return operatorFetch(operatorToken, 'POST', `/shop-floor/operations/${operationId}/steps/${stepId}/records`, data);
}

/** POST .../records/{record_id}/supersede — correction path (reason required; already-corrected 409s). */
export async function supersedeOperationStepRecord(
  operatorToken: string,
  operationId: number,
  stepId: number,
  recordId: number,
  data: OperationStepSupersedeInput
): Promise<OperationStepRecord> {
  return operatorFetch(
    operatorToken,
    'POST',
    `/shop-floor/operations/${operationId}/steps/${stepId}/records/${recordId}/supersede`,
    data
  );
}

/**
 * POST .../steps/{step_id}/quality-hold — the one-tap OOT escape hatch (PR 4).
 * Atomically files an IN_PROCESS NCR + QUALITY_HOLD blocker, flips the
 * operation ON_HOLD, and closes open time entries. The refused measurement
 * lands on the NCR — it is never stored as a step record.
 */
export async function raiseStepQualityHold(
  operatorToken: string,
  operationId: number,
  stepId: number,
  data: QualityHoldInput
): Promise<QualityHoldResult> {
  return operatorFetch(
    operatorToken,
    'POST',
    `/shop-floor/operations/${operationId}/steps/${stepId}/quality-hold`,
    data
  );
}

/**
 * POST .../steps/{step_id}/attachment — PHOTO/FILE evidence upload (multipart).
 * This is the ONLY evidence path the kiosk may use: /documents/upload is
 * outside the operator-token fence (403). Upload first, then create the record
 * with the returned document_id as attachment_document_id. No Content-Type
 * header here — the browser sets the multipart boundary itself.
 */
export async function uploadOperationStepAttachment(
  operatorToken: string,
  operationId: number,
  stepId: number,
  file: File
): Promise<StepAttachmentResult> {
  const formData = new FormData();
  formData.append('file', file);
  const response = await fetch(
    `${API_BASE_URL}/shop-floor/operations/${operationId}/steps/${stepId}/attachment`,
    {
      method: 'POST',
      headers: {
        Authorization: `Bearer ${operatorToken}`,
        'X-Requested-With': 'XMLHttpRequest',
      },
      body: formData,
    }
  );
  if (!response.ok) await throwOnError(response);
  return (await response.json()) as StepAttachmentResult;
}
