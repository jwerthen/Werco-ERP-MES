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

export interface PartChangeNestLink {
  /** Set only while the nest is live on a live work order. */
  laser_nest_id?: number | null;
  nest_exists: boolean;
  /** `nest` (the entry's own nest id) or `revision` (through the revision's snapshot). */
  resolved_via: string;
  nest_label: string;
  cnc_number?: string | null;
  /** The nest's revision label now, when the row exists. */
  current_revision?: string | null;
  /** The linked revision's label. */
  revision_label?: string | null;
  /** The revision's work-order snapshot. */
  work_order_number?: string | null;
  template_id?: number | null;
}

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
  /**
   * Where the entry's laser nest is now (PR 6b). `laser_nest_id` is ON DELETE SET NULL (a re-import
   * deletes nests); the append-only `laser_nest_revision_id` outlives it, so the server finds the
   * nest again through the revision (`resolved_via: 'revision'`). Absent on an older server.
   */
  laser_nest_link?: PartChangeNestLink | null;
  document_id?: number | null;
  document_title?: string | null;
  /** PR 5c: the floor suggestion's evidence photo (a separate link from the CAD `document_id`). */
  photo_document_id?: number | null;
  /** Only when the caller may open the photo document. */
  photo_document_title?: string | null;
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
  /**
   * PR 10a: on an `include_same_as` read, the same-as member this row came from (the component when
   * it is a member, else the part). Null otherwise; absent from older API builds.
   */
  member_part_id?: number | null;
  member_part_number?: string | null;
  /** PR 10b: the entry this row is a carried copy of (a change carried to a same-as part). */
  carried_from_entry_id?: number | null;
  carried_from_label?: string | null;
  /**
   * PR 13: on a list read, how many times a `needs_reconfirmation` entry was verified on a job built
   * at its old revision since the revision change (the Reconfirm checklist's disclosure). Absent on
   * an older API and on other reads.
   */
  old_revision_verifications?: number | null;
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

/** PR 10b: the source a carried copy was made from, with its status ("source withdrawn"). */
export interface PartChangeCarriedFrom {
  entry_id: number;
  label: string;
  part_id: number;
  part_number?: string | null;
  component_part_id?: number | null;
  component_part_number?: string | null;
  status: PartChangeStatus;
}

/** PR 10b: one copy of this entry carried to a same-as part. */
export interface PartChangeCarriedTo {
  entry_id: number;
  label: string;
  component_part_id: number;
  component_part_number?: string | null;
  unit_part_id: number;
  unit_part_number?: string | null;
  status: PartChangeStatus;
}

export interface PartChangeEntryDetail extends PartChangeEntry {
  events: PartChangeEvent[];
  /** Empty when the entry has no nest. Older API builds omit it. */
  nest_work_orders?: PartChangeNestWorkOrder[];
  /** PR 10b. Older API builds omit them. */
  carried_from?: PartChangeCarriedFrom | null;
  carried_to?: PartChangeCarriedTo[];
  /**
   * PR 10b, owner Q12: on a carried copy, the source's author and writers -- none of them may verify
   * the copy. Server-computed; the client never re-derives it. Empty on an entry that is not a copy.
   */
  carried_from_writer_ids?: number[];
}

/**
 * `POST /parts/{part_id}/change-log` only (PR 11): the entry's detail plus the COMPONENT's open
 * all-units engineering changes its bump sent back for re-confirmation. Read from the record by the
 * server, so a request-key replay answers the same ids; empty without a bump. Optional so an API
 * that predates PR 11 reads as "nothing carried".
 */
export interface PartBomChangeRecordResponse extends PartChangeEntryDetail {
  component_carried_forward_entry_ids?: number[];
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
  /**
   * PR 10a (owner decision Q9): also the entries recorded on an assembly that name this part as the
   * changed component; `revision` then matches such a row's component revision. Per-part read only.
   */
  include_component?: boolean;
  /** PR 10a: also every member of this part's same-as group (implies `include_component`). */
  include_same_as?: boolean;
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

/**
 * PR 10b: carry a recorded / verified all-units engineering change to other members of its same-as
 * group (`POST /part-change-log/{id}/carry`). Each target names the member and the unit (an
 * assembly whose ACTIVE BOM lists it) the copy is recorded on. Engineering gate, required reason,
 * `expected_version` CAS on the source; never an API token, a badge-only sign-in or a station.
 */
export interface PartChangeCarryTarget {
  component_part_id: number;
  unit_part_id: number;
}

export interface PartChangeCarryPayload {
  expected_version: number;
  reason: string;
  targets: PartChangeCarryTarget[];
}

/** `created` wrote a copy; the other three wrote nothing for that target. */
export type PartChangeCarryOutcomeKind = 'created' | 'already_carried' | 'skipped_inactive' | 'skipped_deleted';

export interface PartChangeCarryOutcome {
  component_part_id: number;
  component_part_number?: string | null;
  unit_part_id: number;
  unit_part_number?: string | null;
  outcome: PartChangeCarryOutcomeKind;
  /** The copy created, or (already_carried) the copy that already holds the slot. */
  entry_id?: number | null;
  label?: string | null;
  status?: PartChangeStatus | null;
  /** already_carried: the existing copy's unit, which may differ from the one asked for. */
  existing_unit_part_id?: number | null;
  existing_unit_part_number?: string | null;
  /** Source links that were not carried because they no longer pass (`eco_id`, `document_id`). */
  dropped_links?: string[];
  /** The unit's active BOM lists the part on several lines: the copy names no line / find #. */
  ambiguous_bom_line?: boolean;
  /** Created copies only: false when no open work order could verify the copy today (advisory). */
  verifiable_now?: boolean | null;
}

export interface PartChangeCarryResult {
  /** The source entry, unchanged by the carry (re-read, with its new `carried_to`). */
  source: PartChangeEntryDetail;
  outcomes: PartChangeCarryOutcome[];
}

/**
 * PR 7b: the answer to an engineering change carried to a new customer revision
 * (`needs_reconfirmation`). `still_needed` records a NEW entry at the part's current revision,
 * linked from this one through `superseded_by_entry_id` (its BOM line re-pointed by find #);
 * `obsolete` withdraws this entry with the reason. Both need a reason.
 */
export type PartChangeReconfirmDecision = 'still_needed' | 'obsolete';

export interface PartChangeReconfirmPayload {
  expected_version: number;
  decision: PartChangeReconfirmDecision;
  reason: string;
}

/**
 * The optional revision bump that rides on `POST /parts/{id}/change-log` (PR 4c). It moves the
 * BOM line's COMPONENT to a new revision — never the unit, whose revision is the customer's. The
 * server resolves the component from the line; the client never names it.
 */
export interface PartChangeComponentBump {
  /** 1-5 letters / digits; a label the component used before is 409. */
  new_revision: string;
  /** Required and separate from the entry's summary — it is the revision's own record. */
  reason: string;
  /** The component revision the user saw; anything else on the server is 409 (no blind bump). */
  expected_current_revision: string;
  /**
   * The where-used confirmation: every OTHER assembly (part id) that uses this component, as the
   * user saw and confirmed it. One missing is 409 naming it, so a new user of the component since
   * the dialog opened is never bumped unseen.
   */
  confirm_used_on_part_ids?: number[];
}

/**
 * Body of `POST /shop-floor/operations/{operation_id}/change-suggestions` (Unit Change Log PR 5a):
 * a FLOOR SUGGESTION raised at a kiosk against the job the operator is running.
 *
 * Only the person's words travel. The part, component, work order, unit #, laser nest and find #
 * are all derived by the server from the operation, and the author is the credential's user (the
 * single kiosk's session, or the badge scanned at submit on the crew station) — never a client value.
 * Production is untouched: the operation's status and any open clock-in stay as they are.
 */
export interface FloorSuggestionPayload {
  /** Optional short summary (the only text a floor card ever shows, with the CL label). */
  title?: string | null;
  /** What the operator is suggesting. Required. */
  description: string;
  /**
   * Idempotency key (8-80 of `A-Z a-z 0-9 _ -`), minted once per Suggest overlay and kept across
   * retries, so a re-tap after an ambiguous failure returns the entry already created (200).
   */
  request_key: string;
  /**
   * PR 5c: an optional photo, uploaded FIRST through
   * `POST /shop-floor/operations/{id}/change-suggestions/photo` by the same person on the same job.
   * A separate evidence link — never the entry's CAD `document_id` slot.
   */
  photo_document_id?: number | null;
}

/** `POST /shop-floor/operations/{id}/change-suggestions/photo` (PR 5c) — the stored evidence photo. */
export interface FloorSuggestionPhotoResult {
  document_id: number;
  document_number?: string;
  file_name?: string | null;
  file_size?: number;
  mime_type?: string | null;
}

/**
 * `POST /parts/{part_id}/change-log` — record an engineering change from one line of this unit's
 * BOM (released BOMs included), optionally bumping the component's revision in the same server
 * transaction. `kind` is fixed to `engineering_change` and `part_id` is the path, so neither is
 * sent. Without `bump` the result equals a plain `POST /part-change-log`.
 */
export interface PartChangeFromBomPayload {
  bom_item_id: number;
  title?: string | null;
  description: string;
  document_id?: number | null;
  work_order_id?: number | null;
  unit_number?: string | null;
  eco_id?: number | null;
  scope?: PartChangeScope;
  occurred_on?: string | null;
  request_key?: string | null;
  bump?: PartChangeComponentBump | null;
}

/**
 * One unverified engineering change flagged on a floor job (Unit Change Log PR 5b, D19) — the
 * "Changed — verify" badge. Computed on the server by `part_change_floor_view` from the entry's
 * state (status `recorded`; scope `all_units`, or `this_unit_only` on this unit — or, PR 13, a
 * `needs_reconfirmation` change on a job of the OLD revision), never on the client: a verification,
 * withdrawal or supersede clears it, and the first verification clears every later unit (owner
 * decision Q8) — for an old-revision flag, the first verification on an old-revision job clears it
 * on every old-revision job (PR 13 Q4).
 *
 * Rides the kiosk queue and held rows, `GET /shop-floor/my-active-job`, the operation documents
 * read (split by tab) and `GET /work-orders/{id}`. Deliberately carries the LABEL and TITLE only —
 * never the description (owner decision Q4): a crew-station queue read runs under the station
 * token, and the description is the record, read in the office. Every field but `entry_id` and
 * `label` is optional because the SPA and API deploy independently.
 */
export interface FloorChangeFlag {
  entry_id: number;
  /** The part whose log holds the entry — the parent assembly for a component change. */
  part_id?: number | null;
  /** `CL-0001`. */
  label: string;
  title?: string | null;
  scope?: PartChangeScope | null;
  find_number?: string | null;
  component_part_number?: string | null;
  /** The date the change happened (a date, not an instant). */
  recorded_on?: string | null;
  /** Which document tab it belongs on: a nest change on the nest, every other change on the drawing. */
  target?: 'drawing' | 'nest' | null;
  /** The entry's version when read; the verify dialog re-reads the entry and sends ITS version. */
  version?: number | null;
  /**
   * PR 13: `recorded` (today's badge) or `needs_reconfirmation` — a change carried by a revision
   * bump, flagged ONLY on a job released (or, legacy, created) before that bump, until it is
   * verified on one such job. Absent on an older API: render the `recorded` wording.
   */
  status?: 'recorded' | 'needs_reconfirmation' | null;
  /** PR 13: the part revision the entry was recorded at (`A`); may be null on legacy rows. */
  revision?: string | null;
}

/** `changes` on the operation documents read: unit/component changes on the drawing, nest changes on the nest. */
export interface OperationDocumentChanges {
  drawing?: FloorChangeFlag[] | null;
  nest?: FloorChangeFlag[] | null;
}

/**
 * One row of `GET /shop-floor/my-change-suggestions` (Unit Change Log PR 8): a floor suggestion
 * the signed-in person (the /kiosk session user, or the crew station's badge holder) authored.
 *
 * Deliberately NOT a `PartChangeEntry`, and must never extend it: the payload carries no
 * `description`, no photo and no author fields, and a shared `PartChangeEntry`-typed helper
 * (`changeEntryTitle` falls back to the description) is exactly how a later edit would put the
 * description back on a floor screen. Every field but `id` and `label` is optional because the
 * SPA and API deploy independently (the `FloorChangeFlag` precedent).
 */
export interface MySuggestionItem {
  id: number;
  /** `CL-0042`. */
  label: string;
  /** May be null; the floor fallback is "Suggestion on {part_number}", never the description. */
  title?: string | null;
  /** A suggestion status: open, under_review, approved, rejected or implemented. */
  status?: PartChangeStatus | string | null;
  part_number?: string | null;
  part_revision?: string | null;
  work_order_number?: string | null;
  unit_number?: string | null;
  /** UTC instant the suggestion was recorded. */
  created_at?: string | null;
  /**
   * The office's latest response, verbatim free text. Null (with `response_text_withheld` true) when
   * the reader is a crew-station badge token minted WITHOUT a floor PIN (owner decision Q1,
   * 2026-12-11); the UI then says a response exists and points at /kiosk or a desk.
   */
  response_text?: string | null;
  response_by_name?: string | null;
  /** The response DATE (date-only), from the snapshot. Shown when `responded_at` is null. */
  response_on?: string | null;
  /** UTC instant of the latest LIVE `responded` event; null for a workbook-only response. */
  responded_at?: string | null;
  /** Server-computed: a live response inside the last 72 hours. */
  has_new_response?: boolean | null;
  /** True when the server withheld the response text from this credential (see `response_text`). */
  response_text_withheld?: boolean | null;
  /** Server-computed: the office has answered, whether or not the text rides on this payload. */
  has_response?: boolean | null;
  /** UTC instant of the latest live response / status change, else `created_at` (the window's clock). */
  last_activity_at?: string | null;
}

/** `GET /shop-floor/my-change-suggestions`. Counts cover the whole window, not just `items`. */
export interface MySuggestionsResponse {
  items?: MySuggestionItem[] | null;
  /** open + under_review + approved — wider than the office tab's open-suggestion count. */
  open_count?: number | null;
  new_response_count?: number | null;
  server_time?: string | null;
}
