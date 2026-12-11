/**
 * Part change log (Unit Change Log PR 4a) — `part_change_entries` + their immutable
 * `part_change_events`, served by `/parts/{id}/change-log` and `/part-change-log/*`.
 *
 * Two kinds share one table, each with its own status vocabulary (a DB CHECK holds the pairing):
 * - an ENGINEERING CHANGE is a deviation Werco recorded against the customer drawing, verified
 *   later on a real unit by a Supervisor / Quality / Admin / Manager who did not write it;
 * - a FLOOR SUGGESTION is a change someone on the floor asked for, decided by engineering, and
 *   closed as `implemented` only by pointing at the engineering change that carried it out.
 *
 * Every write is server-gated (role / Engineering grant / not-the-author / version CAS), so the UI
 * is non-optimistic: it re-reads the server's entry after each verb.
 */

export type PartChangeKind = 'engineering_change' | 'floor_suggestion';

export type EngineeringChangeStatus = 'recorded' | 'verified' | 'superseded' | 'withdrawn' | 'needs_reconfirmation';

export type FloorSuggestionStatus = 'open' | 'under_review' | 'approved' | 'rejected' | 'implemented';

export type PartChangeStatus = EngineeringChangeStatus | FloorSuggestionStatus;

/** D10: a change that applies to every future unit, or only to the one unit # named. */
export type PartChangeScope = 'all_units' | 'this_unit_only';

/** `kiosk` = recorded at a floor station (PR 5); `import` = loaded from the legacy workbook. */
export type PartChangeSource = 'app' | 'import' | 'kiosk';

export type PartChangeEventKind =
  | 'recorded'
  | 'edited'
  | 'status_changed'
  | 'responded'
  | 'verified'
  | 'reconfirmed'
  | 'imported'
  | 'withdrawn';

/** The decision a respond call may carry on a floor suggestion; omit it for a reply only. */
export type PartChangeDecision = 'under_review' | 'approved' | 'rejected';

export interface PartChangeEntry {
  id: number;
  /** `CL-0001` — derived from the id, never allocated. */
  label: string;
  part_id: number;
  part_number?: string | null;
  /** Snapshot of `parts.revision` when the entry was recorded ("0" style, never "Rev. 0"). */
  part_revision: string;
  kind: PartChangeKind;
  status: PartChangeStatus;
  /** Optional short summary; `description` is the record. */
  title?: string | null;
  description: string;

  /** Snapshot of the BOM line's find # — it outlives the line (BOM lines are physically deleted). */
  find_number?: string | null;
  component_part_id?: number | null;
  component_part_number?: string | null;
  /** Snapshot of the component part's revision when it was resolved ("0" style, never "Rev. 0"). */
  component_revision?: string | null;
  /** The component's `part_revisions` row at that moment, when one existed. */
  component_part_revision_id?: number | null;
  bom_item_id?: number | null;

  laser_nest_id?: number | null;
  laser_nest_revision_id?: number | null;
  document_id?: number | null;
  document_title?: string | null;
  work_order_id?: number | null;
  work_order_number?: string | null;
  unit_number?: string | null;
  eco_id?: number | null;
  eco_number?: string | null;
  implemented_by_entry_id?: number | null;
  superseded_by_entry_id?: number | null;

  scope: PartChangeScope;

  author_id?: number | null;
  author_name?: string | null;
  /** Initials carried over from the workbook when no user could be named (D14). */
  legacy_initials?: string | null;
  /** The date the change happened (a date, not an instant). */
  occurred_on: string;

  verified_by?: number | null;
  verified_by_name?: string | null;
  verified_at?: string | null;
  verified_work_order_id?: number | null;
  verified_work_order_number?: string | null;
  verified_unit_number?: string | null;

  response_text?: string | null;
  response_by?: number | null;
  response_by_name?: string | null;
  response_on?: string | null;

  source: PartChangeSource;
  created_by?: number | null;
  created_at: string;
  updated_at: string;
  version: number;
}

export interface PartChangeEvent {
  id: number;
  entry_id: number;
  kind: PartChangeEventKind;
  from_status?: PartChangeStatus | null;
  to_status?: PartChangeStatus | null;
  body?: string | null;
  decision?: string | null;
  work_order_id?: number | null;
  work_order_number?: string | null;
  unit_number?: string | null;
  actor_id?: number | null;
  actor_name?: string | null;
  legacy_initials?: string | null;
  occurred_on?: string | null;
  changes?: Record<string, unknown> | null;
  created_at: string;
}

/** `GET /part-change-log/{id}` — the entry plus its events, oldest first. */
/** A live laser work order carrying the entry's nest (server-computed; verify may name one). */
export interface PartChangeNestWorkOrder {
  id: number;
  work_order_number: string;
  unit_number?: string | null;
  status?: string | null;
}

export interface PartChangeEntryDetail extends PartChangeEntry {
  events: PartChangeEvent[];
  /** Empty when the entry has no nest. Older API builds omit it. */
  nest_work_orders?: PartChangeNestWorkOrder[];
}

export interface PartChangeListResponse {
  items: PartChangeEntry[];
  total: number;
  /** Counts per status across the part (or company) — what the Overview and the tab badge read. */
  status_counts: Partial<Record<PartChangeStatus, number>>;
}

export interface PartChangeListParams {
  revision?: string;
  find_number?: string;
  component_part_id?: number;
  kind?: PartChangeKind;
  /** Any of these statuses (sent as a repeated `status` query param). */
  status?: PartChangeStatus[];
  work_order_id?: number;
  unit_number?: string;
  open_only?: boolean;
  skip?: number;
  limit?: number;
}

/** `POST /part-change-log`. The server gates by `kind` (engineering change vs suggestion). */
export interface PartChangeCreatePayload {
  part_id: number;
  kind: PartChangeKind;
  title?: string | null;
  description: string;
  /** The BOM line; the server snapshots its find # and component. */
  bom_item_id?: number | null;
  find_number?: string | null;
  component_part_id?: number | null;
  document_id?: number | null;
  work_order_id?: number | null;
  unit_number?: string | null;
  eco_id?: number | null;
  scope?: PartChangeScope;
  occurred_on?: string | null;
  /**
   * Idempotency key (8-80 of `A-Z a-z 0-9 _ -`). Re-sending the same key returns the entry it
   * already created (200) instead of a second one; a key someone else used is 409. Generate one per
   * dialog open and keep it across retries.
   */
  request_key?: string | null;
}

export interface PartChangeRespondPayload {
  expected_version: number;
  response_text: string;
  /** Moves the suggestion to this status; omit for a reply only. */
  decision?: PartChangeDecision | null;
}

export interface PartChangeVerifyPayload {
  expected_version: number;
  work_order_id: number;
  /** Must equal the work order's unit #. */
  unit_number?: string | null;
  note?: string | null;
}

export interface PartChangeImplementedPayload {
  expected_version: number;
  implemented_by_entry_id: number;
  note?: string | null;
}

export interface PartChangeWithdrawPayload {
  expected_version: number;
  reason: string;
}

export interface PartChangeSupersedePayload {
  expected_version: number;
  reason: string;
  /** The engineering change that replaces it (optional). */
  superseded_by_entry_id?: number | null;
}
