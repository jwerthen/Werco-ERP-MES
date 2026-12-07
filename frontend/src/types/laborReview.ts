import type {
  LaborAiActivityFilter,
  LaborAiAssessment,
  LaborAiVerdict,
  LaborReviewView,
  TimeEntryApprovalSource,
  TimeEntryClockOutSource,
} from './laborAi';

/**
 * Labor Review wire shapes — mirror `backend/app/schemas/labor_review.py`.
 *
 * `GET /shop-floor/time-entries` (Admin / Manager / Supervisor / Quality) and
 * `POST /shop-floor/time-entries/{id}/set-clock-out` (Admin / Manager / Supervisor).
 * Datetimes arrive as UTC ISO strings with a trailing `Z`; `production_day` is a
 * date-only `YYYY-MM-DD`.
 */
/** The closed vocabulary of review flags the server computes per entry. */
export type LaborReviewFlag =
  | 'open_past_shift_end'
  | 'long_entry'
  | 'overlap'
  | 'open_on_closed_work'
  | 'long_zero_pieces'
  | 'backfill';

export const LABOR_REVIEW_FLAGS: readonly LaborReviewFlag[] = [
  'open_past_shift_end',
  'long_entry',
  'overlap',
  'open_on_closed_work',
  'long_zero_pieces',
  'backfill',
];

export type LaborReviewStatus = 'open' | 'closed';

/**
 * Why an entry was detected as recorded after the work (owner ruling B, 2026-12-07):
 * `laser_instant` (a laser nest closed in under 2 min and under 1 min per sheet),
 * `far_below_learned` (under 10% of the learned low edge per unit), `quick_chain`
 * (3+ quick entries by the same person on different operations, clock-ins within 10 min).
 */
export type LaborBackfillSignal = 'laser_instant' | 'far_below_learned' | 'quick_chain';

export interface LaborReviewEntry {
  id: number;
  version: number;
  user_id: number;
  employee_name: string | null;
  employee_id: string | null;
  work_order_id: number | null;
  work_order_number: string | null;
  work_order_status: string | null;
  operation_id: number | null;
  /** Bare identifier ("10"); render through formatOperationLabel. */
  operation_number: string | null;
  operation_name: string | null;
  operation_status: string | null;
  work_center_id: number | null;
  work_center_name: string | null;
  /** Usually a TimeEntryType value; a plain string on the wire so an unknown value still reads. */
  entry_type: string | null;
  source: string | null;
  clock_in: string;
  clock_out: string | null;
  /** Stored hours; null while the entry is open. */
  duration_hours: number | null;
  /** Closed: the stored duration. Open: clock-in to now. */
  elapsed_hours: number;
  is_open: boolean;
  quantity_produced: number;
  quantity_scrapped: number;
  approved: string | null;
  approved_by: number | null;
  approved_by_name: string | null;
  production_day: string;
  shift_name: string | null;
  /** End of the shift the entry STARTED in, when a production calendar is configured. */
  shift_end: string | null;
  flags: LaborReviewFlag[];
  can_approve: boolean;
  can_unapprove: boolean;
  can_set_clock_out: boolean;
  /**
   * Labor AI (migration 137) — all additive and optional so a pre-137 server still reads.
   * `clock_out_source` / `approval_source` are null before 137 (typed open: a newer value
   * still reads). `approved_by_name` is "Labor AI" for a Labor AI approval.
   */
  clock_out_source?: TimeEntryClockOutSource | string | null;
  approval_source?: TimeEntryApprovalSource | string | null;
  still_working_confirmed_at?: string | null;
  operator_stopped_confirmed_at?: string | null;
  /** Labor AI's read of this entry; null when approved, disabled, or Labor AI has no opinion block. */
  labor_ai?: LaborAiAssessment | null;
  /**
   * Owner ruling B (2026-12-07), derived on every read and never stored: the entry was
   * recorded after the work (sheets or pieces booked in a near-zero clock). It is approvable
   * by the basic checks, never used for learning, and never in "Needs you" on that account.
   * Distinct from the `backfill` FLAG, which marks a `source` back-entry / import.
   */
  backfill_detected: boolean;
  /** Why it was detected; null when `backfill_detected` is false. */
  backfill_signal: LaborBackfillSignal | null;
}

export interface LaborReviewListResponse {
  items: LaborReviewEntry[];
  total: number;
  page: number;
  page_size: number;
  has_next: boolean;
  /** The first production day actually read; null = no lower bound (status=open, no dates). */
  start_date: string | null;
  end_date: string | null;
  /** Entries carrying each flag across every page of the filtered result. */
  flag_counts: Partial<Record<LaborReviewFlag, number>>;
  long_entry_hours: number;
  long_zero_pieces_hours: number;
  /** Labor AI — effective-verdict counts across the filtered result, before view/verdict narrowing. */
  ai_counts?: Partial<Record<LaborAiVerdict, number>>;
  labor_ai_enabled?: boolean;
  labor_ai_auto_approve?: boolean;
  labor_ai_auto_close?: boolean;
  /** The background sweep has not run in the last hour (or never). */
  labor_ai_sweep_stale?: boolean;
}

export interface LaborReviewListParams {
  start_date?: string;
  end_date?: string;
  user_id?: number;
  work_center_id?: number;
  work_order_id?: number;
  status?: LaborReviewStatus;
  approved?: boolean;
  flag?: LaborReviewFlag;
  flagged_only?: boolean;
  /** Labor AI: `needs_you` (effective needs_review) / `ready` (effective auto_approvable) / `all`. */
  view?: LaborReviewView;
  /** Labor AI: narrow to one effective verdict. */
  ai_verdict?: LaborAiVerdict;
  /** Labor AI: entries it closed / approved. */
  labor_ai?: LaborAiActivityFilter;
  page?: number;
  page_size?: number;
}

export interface SetClockOutRequest {
  /** UTC ISO instant (send `centralWallClockToUtcISO(...)`). */
  clock_out: string;
  reason: string;
  /** The entry's version as last read; a stale one is refused 409. */
  version: number;
  /**
   * True when the person used Labor AI's "Accept suggestion". It only labels the
   * Labor AI ledger row; the time and reason are what the server records.
   */
  accepted_labor_ai_suggestion?: boolean;
}

export type HoursSkippedReason =
  | 'no_work_order'
  | 'terminal_work_order'
  | 'no_change'
  | 'operation_hours_manual'
  | 'operation_hours_none'
  | 'operation_hours_below_evidence';

export interface HoursRederivation {
  applied: boolean;
  /** Usually a HoursSkippedReason; typed open so a newer server value still reads. */
  skipped_reason: string | null;
  hours_delta: number;
  operation_bucket: 'setup' | 'run' | null;
  operation_hours_before: number | null;
  operation_hours_after: number | null;
  work_order_hours_before: number | null;
  work_order_hours_after: number | null;
  job_cost_recomputed: boolean;
  actual_cost_recomputed: boolean;
}

export interface SetClockOutResponse {
  entry: LaborReviewEntry;
  changed: boolean;
  previous_clock_out: string | null;
  previous_duration_hours: number | null;
  hours: HoursRederivation | null;
}

/**
 * The fields Labor Review reads from the approve / unapprove response
 * (`TimeEntryResponse` in `backend/app/schemas/time_entry.py`, a superset).
 */
export interface TimeEntryApprovalResult {
  id: number;
  user_id: number;
  clock_in: string;
  clock_out: string | null;
  duration_hours: number | null;
  approved: string | null;
  approved_by: number | null;
}
