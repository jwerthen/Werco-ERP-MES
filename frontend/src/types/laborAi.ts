/**
 * Labor AI wire shapes — mirror the §7 REST contract of the Labor AI spec
 * (`backend/app/schemas/labor_ai.py`, `labor_review.py` additions and
 * `clock_prompt.py`).
 *
 * Labor AI is a deterministic statistical learner, not an LLM: every guess carries a
 * sample count and an uncertainty, and every `explanation` is templated text built from
 * the evidence (never a person's name). Datetimes arrive as UTC ISO strings with a
 * trailing `Z`; render them through `utils/centralTime`.
 *
 * Closed vocabularies are typed as unions for the values the client reads, but the
 * fields that only carry a value through to the screen stay assignable from an unknown
 * newer server value (`| string` where noted) so a backend that adds a reason never
 * breaks a render.
 */

// ---------------------------------------------------------------------------
// Vocabularies (services/labor_ai_types.py)
// ---------------------------------------------------------------------------

export type LaborAiVerdict = 'auto_approvable' | 'auto_closable' | 'needs_review' | 'no_opinion';

export const LABOR_AI_VERDICTS: readonly LaborAiVerdict[] = [
  'needs_review',
  'auto_approvable',
  'auto_closable',
  'no_opinion',
];

export type LaborAiReason =
  | 'within_learned_band'
  | 'plausible_by_rules'
  | 'below_learned_band'
  | 'above_learned_band'
  | 'outside_history'
  | 'overlap'
  | 'overlap_same_machine'
  | 'concurrent_batch'
  | 'long_entry'
  | 'long_zero_pieces'
  | 'backfill_source'
  /** Owner ruling B (2026-12-07): recorded after the work; approvable by rules, never learned from. */
  | 'backfill_detected'
  | 'past_shift_end'
  | 'idle_no_shift'
  | 'open_on_closed_work'
  | 'superseded_same_machine'
  | 'still_working_confirmed'
  | 'operator_stopped'
  | 'estimated_close'
  | 'closed_by_labor_ai'
  | 'approval_revoked_by_person'
  | 'reviewer_own_labor'
  | 'work_order_deleted'
  | 'crosses_shift_end'
  | 'no_quantity'
  | 'not_operator_closed'
  | 'too_long_for_rules'
  | 'insufficient_history'
  | 'low_confidence'
  | 'longer_than_usual'
  | 'conflicting_activity'
  | 'activity_after_shift_end'
  | 'automation_backlog';

export type LaborAiAnchor =
  | 'next_clock_in_same_wc'
  | 'operator_stopped'
  | 'next_clock_in_other_wc'
  | 'operation_completed_bound'
  | 'shift_end'
  | 'learned_duration'
  | 'last_activity'
  | 'idle_no_shift';

export type LaborAiSuggestionAction = 'close' | 'correct';

/** Who closed a clock (`time_entries.clock_out_source`); null = before migration 137. */
export type TimeEntryClockOutSource = 'operator' | 'operation_complete' | 'operation_hold' | 'supervisor' | 'labor_ai';

/** How an entry's approval came to be (`time_entries.approval_source`); null = never / pre-137. */
export type TimeEntryApprovalSource = 'person' | 'labor_ai' | 'revoked';

/** Learned-standard key kinds (`labor_time_standards.key_kind`). */
export type LaborStandardKeyKind =
  | 'laser_program'
  | 'laser_file'
  | 'laser_sheet_wc'
  | 'laser_wc'
  | 'part_op_wc'
  | 'part_op'
  | 'work_center';

export const LABOR_STANDARD_KEY_KINDS: readonly LaborStandardKeyKind[] = [
  'laser_program',
  'laser_file',
  'laser_sheet_wc',
  'laser_wc',
  'part_op_wc',
  'part_op',
  'work_center',
];

export type LaborStandardUnit = 'sheet' | 'unit' | 'entry';

/**
 * `key_group` on GET /labor-ai/standards (`LaborStandardGroupLiteral`): the Learned times
 * tab's groups. `nest` = a laser program or file at one laser; `laser_sheet` = a sheet size
 * or a whole laser; `part` = a part's operation; `work_center` = a work center's clock length.
 */
export type LaborStandardGroup = 'nest' | 'laser_sheet' | 'part' | 'work_center';

/** The key kinds each group covers — mirrors `LABOR_STANDARD_GROUP_KINDS` in `schemas/labor_ai.py`. */
export const LABOR_STANDARD_GROUP_KINDS: Readonly<Record<LaborStandardGroup, readonly LaborStandardKeyKind[]>> = {
  nest: ['laser_program', 'laser_file'],
  laser_sheet: ['laser_sheet_wc', 'laser_wc'],
  part: ['part_op_wc', 'part_op'],
  work_center: ['work_center'],
};

export const LABOR_STANDARD_GROUPS: readonly LaborStandardGroup[] = ['nest', 'laser_sheet', 'part', 'work_center'];

// ---------------------------------------------------------------------------
// Labor Review row block (GET /shop-floor/time-entries → items[].labor_ai)
// ---------------------------------------------------------------------------

/** The resolved learned standard behind an assessment (a summary, not the whole row). */
export interface LaborAiStandardRef {
  key_kind: LaborStandardKeyKind | string;
  label: string;
  unit: LaborStandardUnit | string;
  n_jobs: number;
  hours_per_unit: number | null;
  band_low_per_unit: number | null;
  band_high_per_unit: number | null;
}

/** `LaborAiAssessmentOut` — Labor AI's read of one time entry. */
export interface LaborAiAssessment {
  /** The raw verdict, before the automation settings are applied. */
  verdict: LaborAiVerdict;
  /**
   * The verdict every view, count and alert uses (`effective_verdict`): an
   * `auto_closable` entry is `needs_review` while auto-close is off.
   */
  effective_verdict: LaborAiVerdict;
  reasons: Array<LaborAiReason | string>;
  /** ≤ 500 chars, templated from the evidence; never a person's name. */
  explanation: string;
  confidence: number;
  /** UTC instant Labor AI would set as the clock-out, when it has one. */
  suggested_clock_out: string | null;
  suggestion_action: LaborAiSuggestionAction | null;
  /**
   * True when "Accept suggestion" may apply it in one click (open-entry closes and
   * same-machine handoffs). False → the suggestion only pre-fills the Edit dialog.
   */
  one_click: boolean;
  anchor: LaborAiAnchor | string | null;
  lower_bound: string | null;
  upper_bound: string | null;
  expected_hours: number | null;
  standard: LaborAiStandardRef | null;
  action_due_at: string | null;
  /** The automation for this verdict is on and Labor AI will act once it is due. */
  will_act_automatically: boolean;
  closed_by_labor_ai: boolean;
  approved_by_labor_ai: boolean;
}

/** `view` on GET /shop-floor/time-entries. Omitted = `all`. */
export type LaborReviewView = 'all' | 'needs_you' | 'ready';

/** `labor_ai` filter on GET /shop-floor/time-entries. */
export type LaborAiActivityFilter = 'closed' | 'approved';

// ---------------------------------------------------------------------------
// Settings (GET / PUT /labor-ai/settings)
// ---------------------------------------------------------------------------

export interface LaborAiBreakWindow {
  /** Minutes after company-local midnight, 0..1439. */
  start_minute: number;
  /** Length in minutes, 1..120. */
  minutes: number;
}

/** The eleven configurable settings (everything else is a code constant). */
export interface LaborAiSettingsFields {
  enabled: boolean;
  operator_prompts: boolean;
  supervisor_alerts: boolean;
  fill_estimates: boolean;
  auto_approve: boolean;
  auto_close: boolean;
  /** null = the default: no single-job work center (owner ruling 2026-12-07). */
  single_job_work_center_ids: number[] | null;
  auto_close_grace_minutes: number;
  still_working_hold_minutes: number;
  auto_approve_after_hours: number;
  learning_break_windows: LaborAiBreakWindow[] | null;
}

/** Bookkeeping Labor AI keeps for itself (`labor_ai_state`); never configuration. */
export interface LaborAiState {
  last_learned_at: string | null;
  /** The last learn's `LearnResult` counts (`keys`, `samples`, `keys_by_kind`, …); shape is informational. */
  last_learn_summary: Record<string, unknown> | null;
  last_sweep_at: string | null;
  /** The last sweep's `SweepResult` counts; shape is informational. */
  last_sweep_summary: Record<string, unknown> | null;
  /** True when `last_sweep_at` is null or more than one hour old. */
  sweep_stale: boolean;
}

export interface LaborAiWorkCenterRef {
  id: number;
  name: string;
}

export interface LaborAiSettingsResponse extends LaborAiSettingsFields {
  /** Manual CAS version; 0 = no row yet (defaults). Send it back on PUT. */
  version: number;
  auto_close_enabled_at: string | null;
  updated_by: number | null;
  updated_by_name: string | null;
  updated_at: string | null;
  /** The single-job work centers in force (the stored list; empty under the default). */
  effective_single_job_work_centers: LaborAiWorkCenterRef[];
  state: LaborAiState;
  /** The worker cron names an Admin adds to WORKER_CRON_JOBS. */
  cron_job_names: string[];
}

/** PUT body: every field optional except `version`. */
export type LaborAiSettingsUpdate = Partial<LaborAiSettingsFields> & { version: number };

// ---------------------------------------------------------------------------
// Preview / run / summary / standards
// ---------------------------------------------------------------------------

export interface LaborAiCloseAccuracy {
  n_edited_or_independent: number;
  median_abs_minutes: number;
  p90_abs_minutes: number;
}

/** GET /labor-ai/preview (Admin, Manager): what Labor AI would do right now. Pure read. */
export interface LaborAiPreview {
  would_close_now: number;
  /** Of `would_close_now`, the closes backed by hard evidence (a handoff or the operator's answer). */
  would_close_hard: number;
  would_approve_now: number;
  /** Open clocks already due before automation was turned on; they stay with people. */
  backlog_open_due: number;
  needs_review: number;
  shadow_last_7_days: { close: number; approve: number };
  /** null below 20 compared rows. */
  close_accuracy: LaborAiCloseAccuracy | null;
  acceptance_rate: number | null;
}

/** A `LearnResult` / `FillResult` / `SweepResult` summary: counts keyed by name. */
export type LaborAiCounts = Record<string, unknown>;

/** POST /labor-ai/run (Admin): learn → nightly fill → sweep, alerts skipped. */
export interface LaborAiRunResponse {
  learned: LaborAiCounts | null;
  fill: LaborAiCounts | null;
  sweep: LaborAiCounts | null;
  disabled: boolean;
}

export interface LaborAiSummaryLast7Days {
  auto_closed: number;
  auto_approved: number;
  reverted: number;
  overridden: number;
  shadow_would_close: number;
  shadow_would_approve: number;
  accepted: number;
  edited: number;
}

/** GET /labor-ai/summary (labor-review roles). */
export interface LaborAiSummary {
  enabled: boolean;
  auto_approve: boolean;
  auto_close: boolean;
  state: LaborAiState;
  needs_review_open: number;
  needs_review_closed: number;
  ready_to_approve: number;
  last_7_days: LaborAiSummaryLast7Days;
  standards: {
    total: number;
    laser_programs: number;
    part_operations: number;
    newest_sample_at: string | null;
  };
}

/** One learned standard row (GET /labor-ai/standards). */
export interface LaborTimeStandard {
  id: number;
  key_kind: LaborStandardKeyKind | string;
  key_text: string;
  label: string;
  unit: LaborStandardUnit | string;
  basis: string;
  work_center_id: number | null;
  work_center_name?: string | null;
  part_id: number | null;
  operation_key: string | null;
  cnc_number: string | null;
  /** Laser keys: the canonical sheet descriptors the key was learned on (null elsewhere). */
  material: string | null;
  thickness: string | null;
  sheet_size: string | null;
  n_jobs: number;
  n_entries: number;
  n_setup_jobs: number;
  inconsistent: boolean;
  hours_per_unit: number | null;
  band_low_per_unit: number | null;
  band_high_per_unit: number | null;
  /** Median units (sheets / pieces) per job in the samples. */
  units_median: number | null;
  setup_hours_median: number | null;
  setup_p10: number | null;
  setup_p90: number | null;
  entry_hours_median: number | null;
  entry_hours_p90: number | null;
  /** Display only: 2Φ(ln 1.5 / σ_pred) − 1. No gate uses it. */
  confidence: number;
  /** The broader key this one falls back to (e.g. a sheet key's machine key); null at the top. */
  parent_key_text: string | null;
  first_sample_at: string | null;
  /** When the newest job this was learned from finished. */
  last_sample_at: string | null;
  computed_at: string;
  learner_version: string;
  // Pooled totals over every job the standard keeps (owner ruling A, 2026-12-07): the math
  // behind a laser nest's per-sheet time, shown beside the robust centre `hours_per_unit`.
  // Null when the row carries no samples to total.
  /** Total run hours over the jobs learned from. */
  hours_total: number | null;
  /** Total units (sheets for a laser key) over those jobs. */
  units_total: number | null;
  /** Jobs the totals cover. */
  totals_jobs: number | null;
  /** `hours_total / units_total` — the pooled per-unit (per-sheet) time. */
  pooled_hours_per_unit: number | null;
}

export interface LaborStandardsListParams {
  key_kind?: LaborStandardKeyKind;
  /** Only this group of kinds; an unknown value is a 422. */
  key_group?: LaborStandardGroup;
  work_center_id?: number;
  /** ≤ 100 chars. */
  q?: string;
  min_jobs?: number;
  page?: number;
  /** ≤ 200. */
  page_size?: number;
}

export interface LaborStandardsListResponse {
  items: LaborTimeStandard[];
  total: number;
  page: number;
  page_size: number;
  has_next: boolean;
}

// ---------------------------------------------------------------------------
// Bulk approve (POST /shop-floor/time-entries/bulk-approve)
// ---------------------------------------------------------------------------

export interface BulkApproveItem {
  id: number;
  version: number;
}

export interface BulkApproveRequest {
  /** 1..200 unique ids. */
  items: BulkApproveItem[];
}

export type BulkApproveOutcome = 'approved' | 'already_approved' | 'refused';

export interface BulkApproveResult {
  id: number;
  outcome: BulkApproveOutcome;
  status_code: number;
  detail: string | null;
  /** The entry as it stands after the attempt; null when it could not be read. */
  entry: Record<string, unknown> | null;
}

export interface BulkApproveResponse {
  results: BulkApproveResult[];
  approved: number;
  refused: number;
}

// ---------------------------------------------------------------------------
// Clock prompts (GET /shop-floor/my-active-job → clock_prompts; answer route)
// ---------------------------------------------------------------------------

export type ClockPromptKind =
  | 'open_on_closed_work'
  | 'superseded_same_machine'
  | 'past_shift_end'
  | 'longer_than_usual'
  | 'not_clocked_in';

/** Most urgent first — the order the server sends and the banner renders. */
export const CLOCK_PROMPT_KIND_ORDER: readonly ClockPromptKind[] = [
  'open_on_closed_work',
  'superseded_same_machine',
  'past_shift_end',
  'longer_than_usual',
  'not_clocked_in',
];

export type ClockPromptSeverity = 'warning' | 'info';

export interface ClockPromptSupersededBy {
  time_entry_id: number;
  operation_name: string | null;
  clock_in: string;
}

/** `ClockPrompt` (schemas/clock_prompt.py). */
export interface ClockPrompt {
  kind: ClockPromptKind;
  severity: ClockPromptSeverity;
  /** null for `not_clocked_in`. */
  time_entry_id: number | null;
  operation_id: number | null;
  clock_in: string | null;
  work_order_number: string | null;
  unit_number: string | null;
  /** Bare identifier ("10"); render through formatOperationLabel. */
  operation_number: string | null;
  operation_name: string | null;
  work_center_id: number | null;
  work_center_name: string | null;
  elapsed_minutes: number | null;
  /** End of the shift the entry started in; null without shifts. */
  shift_end: string | null;
  /** `longer_than_usual` only. */
  expected_minutes: number | null;
  superseded_by: ClockPromptSupersededBy | null;
  /**
   * The entry has been open well past its shift (or was superseded): a clock-out now
   * would stamp the wrong time, so the screen offers [I already stopped], never [Clock out].
   */
  stale: boolean;
  still_working_confirmed_at: string | null;
  operator_stopped_confirmed_at: string | null;
  /** Only when auto-close is on and Labor AI will close it at this instant. */
  auto_close_at: string | null;
  /**
   * False for `open_on_closed_work` and `not_clocked_in`. The banner reads it as "a
   * [Still working] answer means something here": `open_on_closed_work` still offers
   * [I already stopped] (the spec's banner table), and `not_clocked_in` offers nothing.
   */
  can_answer: boolean;
}

export type ClockPromptAnswerValue = 'still_working' | 'stopped';

/**
 * `surface` on GET /shop-floor/my-active-job: which floor screen is polling. `desk` = Time
 * Clock / Check In (the only screens that receive `not_clocked_in`), `kiosk` = the operator
 * kiosk, `crew` = the crew station's badge sheet. Omitted, the server derives it.
 */
export type ClockPromptSurface = 'desk' | 'kiosk' | 'crew';

/** POST /shop-floor/clock-prompts/{time_entry_id}/answer response. */
export interface ClockPromptAnswerResponse {
  time_entry_id: number;
  answer: ClockPromptAnswerValue;
  answered_at: string;
  /** When prompts for this entry may come back (the still-working hold); null = not before the server decides. */
  prompts_resume_at: string | null;
}

/** Roster rows' closed vocabulary (no text): `GET /shop-floor/work-center-queue/{id}`. */
export type RosterPromptKind = 'past_shift_end' | 'longer_than_usual' | 'superseded_same_machine';
