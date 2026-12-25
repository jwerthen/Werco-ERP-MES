/**
 * Operator kiosk (A0.3) shared constants.
 *
 * Compliance notes:
 * - Every mutating call from the kiosk reports `source: "kiosk"` — the A0.1
 *   adoption-telemetry channel. Use KIOSK_SOURCE, never a string literal.
 * - Scrap ALWAYS requires an explicit reason. Lean Phase 1: when the company
 *   has ACTIVE scrap reason codes (GET /quality/scrap-reason-codes) the kiosk
 *   picker is built from those codes and sends `scrap_reason_code_id`
 *   (+ optional free-text detail as `scrap_reason`). SCRAP_REASONS below is
 *   the FALLBACK vocabulary for companies with zero active codes — the chosen
 *   label is stored verbatim in the TimeEntry.scrap_reason column (free
 *   string, 255 max) on clock-out and in-shift production reports.
 * - Hold reasons mirror the backend WorkOrderBlockerCategory enum
 *   (backend/app/models/work_order_blocker.py) so a kiosk hold files the same
 *   structured blocker a supervisor would. The backend only files a blocker
 *   when the hold carries a note OR a non-OTHER category, so the kiosk sends a
 *   stub note ("Other (reported at kiosk)") with the "Other" tile — every
 *   kiosk hold files a blocker.
 */

import {
  DispatchNotice,
  KioskJobInstructions,
  KioskLastReport,
  KioskMaterialTie,
  KioskQueueWorkCenter,
  LaserNestInfo,
  OperationHold,
  OperationShortCountFields,
  type WorkOrderBatchStatus,
} from '../../types';
import type { RosterPromptKind } from '../../types/laborAi';
import type { FloorChangeFlag } from '../../types/partChange';

// Re-exported so the kiosk components keep importing their tie shape from the
// kiosk barrel. The interface itself lives in ../../types because
// `ActiveJob` (GET /shop-floor/my-active-job) carries it too, and this module
// imports FROM types -- defining it here and referencing it there would be a
// cycle.
export type { KioskJobInstructions, KioskMaterialTie };

export const KIOSK_SOURCE = 'kiosk';

export interface KioskReason {
  value: string;
  label: string;
}

/**
 * Shop-standard FALLBACK scrap reasons, stored verbatim as
 * TimeEntry.scrap_reason. Used only when the company has no active scrap
 * reason codes (Lean Phase 1) — codes take precedence everywhere.
 */
export const SCRAP_REASONS: KioskReason[] = [
  { value: 'Setup / first article', label: 'Setup / First article' },
  { value: 'Out of tolerance', label: 'Out of tolerance' },
  { value: 'Surface finish', label: 'Surface finish' },
  { value: 'Material defect', label: 'Material defect' },
  { value: 'Tooling damage', label: 'Tooling damage' },
  { value: 'Machine fault', label: 'Machine fault' },
  { value: 'Program error', label: 'Program error' },
  { value: 'Handling damage', label: 'Handling damage' },
];

/**
 * Over-count CORRECTION reasons (self-service reduce-production). These are NOT
 * scrap — no scrap move happens — but the backend requires a non-blank reason on
 * every walk-back for the tamper-evident audit trail. The chosen label is stored
 * verbatim as the correction reason (255 max). Touch-friendly tiles keep the
 * digits-only keypad free for the quantity.
 */
export const CORRECTION_REASONS: KioskReason[] = [
  { value: 'Double-counted', label: 'Double-counted' },
  { value: 'Scanned twice', label: 'Scanned twice' },
  { value: 'Wrong quantity entered', label: 'Wrong qty entered' },
  { value: 'Mis-key / typo', label: 'Mis-key / typo' },
  { value: 'Counted wrong job', label: 'Wrong job' },
  { value: 'Other', label: 'Other' },
];

/** Hold reasons — values are WorkOrderBlockerCategory enum values. */
export const HOLD_REASONS: KioskReason[] = [
  { value: 'material_missing', label: 'Material missing' },
  { value: 'machine_down', label: 'Machine down' },
  { value: 'tooling_missing', label: 'Tooling missing' },
  { value: 'quality_hold', label: 'Quality hold' },
  { value: 'labor_unavailable', label: 'Labor unavailable' },
  { value: 'engineering_question', label: 'Engineering question' },
  { value: 'previous_operation', label: 'Previous operation' },
  { value: 'other', label: 'Other' },
];

/**
 * Unified HOLD / NEED HELP reasons on Operator Kiosk and Crew Station.
 * `need_supervisor` is a UI tile only — it files as `other` with a clear note,
 * because WorkOrderBlockerCategory has no supervisor member and this change
 * adds no migration.
 */
export const HOLD_NEED_HELP_REASONS: KioskReason[] = [
  { value: 'material_missing', label: 'Material Missing' },
  { value: 'machine_down', label: 'Machine Down' },
  { value: 'tooling_missing', label: 'Tooling Missing' },
  { value: 'quality_hold', label: 'Quality Hold' },
  { value: 'labor_unavailable', label: 'Labor Unavailable' },
  { value: 'engineering_question', label: 'Engineering Question' },
  { value: 'previous_operation', label: 'Previous Operation' },
  { value: 'other', label: 'Other' },
  { value: 'need_supervisor', label: 'Need Supervisor / Lead' },
];

const PAGE_LEAD_DEFAULT_REASONS = new Set([
  'material_missing',
  'machine_down',
  'tooling_missing',
  'quality_hold',
  'need_supervisor',
]);

export function defaultPageLeadAndJon(reason: string): boolean {
  return PAGE_LEAD_DEFAULT_REASONS.has(reason);
}

export function blockerCategoryForNeedHelp(reason: string): string {
  return reason === 'need_supervisor' ? 'other' : reason;
}

/** Note sent with a kiosk hold / page so every confirm files a blocker. */
export function noteForNeedHelp(reason: string, note: string): string {
  const trimmed = note.trim();
  if (trimmed) return trimmed;
  if (reason === 'need_supervisor') return 'Need Supervisor / Lead';
  if (reason === 'other') return 'Other (reported at kiosk)';
  return '';
}

/** Legacy Andon button kept on the raise payload so older clients stay valid. */
export function andonButtonForNeedHelp(
  reason: string
): 'material' | 'tooling_machine' | 'quality_drawing' | 'supervisor' {
  if (reason === 'material_missing') return 'material';
  if (reason === 'quality_hold' || reason === 'engineering_question') return 'quality_drawing';
  if (reason === 'machine_down' || reason === 'tooling_missing') return 'tooling_machine';
  return 'supervisor';
}

/**
 * Work-center queue row as returned by GET /shop-floor/work-center-queue/{id}.
 *
 * Extends `KioskJobInstructions` (types/index.ts): the five written-guidance
 * fields (`work_order_notes`, `work_order_special_instructions`,
 * `operation_description`, `operation_setup_instructions`,
 * `operation_run_instructions`) ride this row and the my-active-job dict under
 * the SAME names, which is what lets one <KioskJobNotes> render all three
 * single-operation kiosk surfaces. All optional — pre-feature payloads and
 * pre-existing fixtures still typecheck.
 */
export interface KioskQueueItem extends KioskJobInstructions, OperationShortCountFields {
  operation_id: number;
  work_order_id: number;
  work_order_number: string;
  /** Unit # this work order builds — null/absent on work orders that do not track one. */
  unit_number?: string | null;
  /** Live sibling status for a batch-release member. Null when this job is not in a group. */
  batch?: WorkOrderBatchStatus | null;
  part_number: string | null;
  part_name: string | null;
  operation_number: string | number | null;
  operation_name: string | null;
  /**
   * The COMPONENT this operation builds, when it is not the work order's own part.
   *
   * On a BOM-exploded assembly job, `part_number` above is the ASSEMBLY's — not
   * what the operator is holding. The component's number ALSO appears inside
   * `operation_name` as a baked-in prefix ("ABC-1 - Deburr"), but that is a
   * SNAPSHOT taken when the work order was raised. A part can be renumbered, and
   * that deliberately does not rewrite operation names (they are part of the
   * released quality plan), so the prefix can go stale while this stays live.
   *
   * Optional so pre-feature payloads still typecheck; null on the ordinary case,
   * since most operations carry no component.
   */
  component_part_number?: string | null;
  component_part_name?: string | null;
  work_center_id: number;
  status: string;
  quantity_ordered: number;
  quantity_complete: number | null;
  // OPERATION-level scrap total. The backend has always sent this
  // (shop_floor.py) — the interface simply never declared it. Optional so
  // pre-feature payloads still typecheck.
  quantity_scrapped?: number | null;
  // The operation's per-item target (a laser nest's pieces, a pooled batch item's
  // count). When set it IS `quantity_ordered` above — the server derives the
  // operation target from it (`operation_target_quantity`) — and it names the
  // "Full nest n" quick add. Sent by shop_floor.py's queue builder all along;
  // optional here so pre-feature payloads still typecheck.
  component_quantity?: number | null;
  priority: number | null;
  due_date: string | null;
  // Laser cutting: the active nest for this operation (CNC#, runs, optional PDF)
  // so operators can confirm the right nest before cutting.
  laser_nest?: LaserNestInfo | null;
  // Process Sheets chip (PR 3): REQUIRED snapshot-step counts, server-derived.
  // 0/0 means the operation has no gating steps — the chip is hidden.
  steps_total?: number | null;
  steps_recorded?: number | null;
  // Manager-dictated run order (Dispatch Board), 1..N per work center; null when
  // unranked. ADVISORY: the server already returns the queue in this order and any
  // job may still be started, so the kiosk only DISPLAYS it (no client-side sort).
  run_order?: number | null;
  // Part.revision — the REV chip (Kiosk Foundry Redesign, backend B1).
  part_revision?: string | null;
  // Last production-evidence telemetry for this operation (backend B4).
  last_report?: KioskLastReport | null;
  // Material ties on this operation. Absent/null/empty on an UNTIED operation —
  // render nothing at all (no placeholder, no "not tied" nag): an untied work
  // order must look byte-identical to its pre-feature self.
  material_ties?: KioskMaterialTie[] | null;
  // Who is clocked in to this operation right now (one row per open LABOR entry).
  // The server has always sent it on every queue and held row, to both principals;
  // the crew station types it required (`KioskCrewQueueItem`). The single-operator
  // kiosk reads it for one decision: a SHORT close is refused while anyone OTHER than
  // the closer is still clocked in (owner ruling 1), so the COMPLETE overlay must
  // know before the operator taps. Optional so pre-feature fixtures still typecheck.
  roster?: KioskRosterEntry[];
  // The WORK ORDER's status, and the server's verbatim refusal text when that
  // status blocks every start: not released yet (draft), held by a supervisor
  // (on hold), or terminal. Both ride queue AND held rows (one row builder).
  // A work-order hold does NOT move a row onto `held` — a READY operation of an
  // on-hold job stays on `queue` with the reason set, so the card can say why it
  // will not start instead of vanishing. A null reason is "no work-order
  // refusal", never "startable". Optional so pre-feature payloads still typecheck.
  work_order_status?: string | null;
  start_blocked_reason?: string | null;
  /** Server clock-in gate texts, verbatim. Display only. */
  clock_in_blockers?: string[] | null;
  /** Server floor-complete gate texts, verbatim. Display only. */
  complete_blockers?: string[] | null;
  gauge_blocked_reason?: string | null;
  steps_incomplete_reason?: string | null;
  has_qualification_exception?: boolean;
  qualification_exceptions?: Array<{ code?: string; message?: string; severity?: string }> | null;
  // --- `held` rows only (never `queue`) -------------------------------------
  // Stated explicitly by the server on held rows, with no `true` twin on queue
  // rows on purpose: whether a QUEUED operation may actually start is decided by
  // the server gates at the moment of the action (predecessors, work center,
  // open entries), so a poll asserting `startable: true` would make a claim this
  // read cannot honor. "Held work cannot be started" is a claim it can.
  startable?: false;
  // WHY it is held, WHO placed it and WHEN. Every field inside is nullable, and
  // `hold.blocker` is null for a BARE hold — exactly the accidental case. Read
  // the reason from `hold.blocker` and the attribution from `hold.held_by_name`
  // / `hold.held_at`: they are INDEPENDENT, never gate one on the other.
  hold?: OperationHold | null;
  /**
   * Unverified engineering changes on this job (Unit Change Log PR 5b, D19) — the
   * "Changed — verify" chip. Server-composed label + title only, never the description
   * (owner decision Q4), on queue AND held rows, to both principals. Absent/empty
   * renders nothing.
   */
  engineering_changes?: FloorChangeFlag[] | null;
}

/**
 * GET /shop-floor/work-center-queue/{id} envelope for the single-operator
 * kiosk (JWT-authed api client). The crew-station twin is
 * `KioskCrewQueueResponse` (types/kioskStation.ts). All non-queue fields are
 * optional so pre-redesign backend payloads still typecheck.
 */
export interface KioskWorkCenterQueueResponse {
  queue: KioskQueueItem[];
  /**
   * ON_HOLD operations at this work center, on their OWN list.
   *
   * Additive and separate BY DESIGN: `queue` stays byte-identical to what it has
   * always carried, so no client iterating it can render a held operation as a
   * startable job card by accident. **The list boundary is the safety property,
   * not a flag inside the rows** — so never merge these into `queue`.
   * Most-recently-held first.
   */
  held?: KioskQueueItem[];
  /**
   * True when the server's cap (`MAX_HELD_OPERATIONS`, 25) dropped older holds.
   * Say so rather than silently showing a subset.
   */
  held_truncated?: boolean;
  /** UTC ISO server clock at response time — timer skew anchor. */
  server_time?: string;
  /** The queue's work center (backend B3) — feeds the kiosk top bar. */
  work_center?: KioskQueueWorkCenter | null;
  /**
   * Dispatch v2: this work center's newest dispatch notice from the last 12
   * hours, or null — the source of the floor "RUN NEXT" banner. Optional so a
   * pre-v2 backend payload still typechecks.
   */
  dispatch_notice?: DispatchNotice | null;
}

/**
 * "Op 10" — re-exported so the kiosk surfaces keep importing their operation
 * label from the kiosk barrel (the same reason `KioskMaterialTie` is re-exported
 * above). The implementation lives in `utils/operationLabel` because the
 * "Op Op 10" defect was never kiosk-specific: the shop-floor queue, the dispatch
 * board, the dashboard and the material-tie panels read the same free-text
 * column, and ShopFloor reads it from the SAME endpoint this queue does.
 *
 * `operationNumberText` comes with it: the kiosk cards need the BARE identifier
 * for their `aria-label` fallbacks, where the visible text already carries the
 * label and interpolating the raw column announced "operation Op 10" for a
 * legacy row beside "operation 10" for a new one.
 *
 * NON-KIOSK code must import from `utils/operationLabel` directly — never reach
 * into `components/kiosk/` for it.
 */
export { formatOperationLabel, operationNumberText } from '../../utils/operationLabel';

/** "Steps 2/6" — the process-steps chip label (call only when steps_total > 0). */
export function formatStepsChip(item: Pick<KioskQueueItem, 'steps_total' | 'steps_recorded'>): string {
  return `Steps ${Number(item.steps_recorded || 0)}/${Number(item.steps_total || 0)}`;
}

/** One operator's open TimeEntry on a queued operation (crew-station roster). */
export interface KioskRosterEntry {
  time_entry_id: number;
  user_id: number;
  /** Server emits null when the entry's user record is missing. */
  operator_name: string | null;
  employee_id: string | null;
  entry_type: string;
  /** UTC ISO clock-in — feed through formatElapsed with the skew-corrected now. */
  clock_in: string;
  /**
   * Labor AI (migration 137): a closed-vocabulary hint about this clock — past the
   * shift, longer than usual, or superseded by a later clock-in at the same machine.
   * Label only (no text rides the station token). Optional for pre-137 payloads.
   */
  prompt_kind?: RosterPromptKind | null;
}

/** Display fallback for a roster/closed entry whose user record is missing. */
export const UNKNOWN_OPERATOR_LABEL = 'Operator';

/**
 * Crew-station queue row: the standard queue item plus the live roster of
 * operators clocked into the operation. `quantity_scrapped` (inherited from
 * `KioskQueueItem`, which both payloads carry) feeds the operation-level tally
 * ("37 of 50 · 2 scrap") that guards double counting; `material_ties` is
 * inherited the same way.
 */
export interface KioskCrewQueueItem extends KioskQueueItem {
  roster: KioskRosterEntry[];
}

/** "37 of 50 · 2 scrap" — the operation-level crew tally line. */
export function formatCrewTally(
  item: Pick<KioskCrewQueueItem, 'quantity_complete' | 'quantity_ordered' | 'quantity_scrapped'>
): string {
  const done = Number(item.quantity_complete || 0);
  const ordered = Number(item.quantity_ordered || 0);
  const scrap = Number(item.quantity_scrapped || 0);
  return scrap > 0 ? `${done} of ${ordered} · ${scrap} scrap` : `${done} of ${ordered}`;
}

/** hh:mm:ss elapsed since a UTC clock-in, for the live per-person timers. */
export function formatElapsed(clockInIso: string, nowMs: number): string {
  const startMs = Date.parse(clockInIso);
  if (!Number.isFinite(startMs)) return '--:--:--';
  const totalSeconds = Math.max(0, Math.floor((nowMs - startMs) / 1000));
  const h = Math.floor(totalSeconds / 3600);
  const m = Math.floor((totalSeconds % 3600) / 60);
  const s = totalSeconds % 60;
  return [h, m, s].map(n => String(n).padStart(2, '0')).join(':');
}

/** h:mm elapsed (e.g. "2:10") — the compact form the COMPLETE confirm dialog uses. */
export function formatElapsedShort(clockInIso: string, nowMs: number): string {
  const startMs = Date.parse(clockInIso);
  if (!Number.isFinite(startMs)) return '-:--';
  const totalMinutes = Math.max(0, Math.floor((nowMs - startMs) / 60_000));
  const h = Math.floor(totalMinutes / 60);
  const m = totalMinutes % 60;
  return `${h}:${String(m).padStart(2, '0')}`;
}

/**
 * Surface a backend error VERBATIM (sequence/predecessor gating, holds, locks).
 * Suppressing or rewording these is a compliance bug — the operator must see
 * exactly why the system refused.
 */
export function kioskErrorMessage(err: unknown, fallback: string): string {
  const detail = (err as { response?: { data?: { detail?: unknown } } })?.response?.data?.detail;
  if (typeof detail === 'string' && detail.trim()) return detail;
  if (detail != null) {
    try {
      return JSON.stringify(detail);
    } catch {
      // fall through to message/fallback
    }
  }
  const message = (err as { message?: unknown })?.message;
  if (typeof message === 'string' && message.trim()) return message;
  return fallback;
}
