/**
 * Unit change log workbook import (Unit Change Log PR 4d) — `POST /part-change-log/import/preview`
 * and `POST /part-change-log/import/commit`, Admin / Manager only, never an API token. Mirrors
 * `backend/app/schemas/part_change_import.py`.
 *
 * The preview writes nothing. It reads every visible sheet of the legacy workbook (one sheet per unit
 * drawing) and returns a `source_hash` for the file plus a `plan_hash` per sheet. The commit re-sends
 * the same file, customer and initials map with the sheets chosen and both hashes; a changed file,
 * map or database is a 409 and the dialog asks for a fresh preview. Preview and commit answer the
 * same shape; on a commit `committed` is true and `written` counts what it wrote (all zero on a
 * re-run of an already-imported sheet).
 */

import type { PartChangeKind, PartChangeStatus } from './partChange';

export interface ChangeLogImportIssue {
  sheet?: string | null;
  /** The 1-based workbook row, when the issue belongs to one. */
  row?: number | null;
  /** The workbook column letter (A–R), when the issue belongs to one cell. */
  column?: string | null;
  message: string;
}

/**
 * Preview flags: shown for a person to judge, never auto-fixed. Unknown kinds render with their raw
 * key, so a new server flag is never hidden.
 */
export type ChangeLogImportFlagKind =
  | 'splice_same_size'
  | 'sub_item_not_spliced'
  | 'cell_comment'
  | 'blank_status'
  | 'drawing_mismatch'
  | 'revision_mismatch'
  | 'float_item_number'
  | 'unit_customer_not_set';

export interface ChangeLogImportFlag {
  kind: ChangeLogImportFlagKind | string;
  row?: number | null;
  /** The cell reference, e.g. `B9`. */
  cell?: string | null;
  message: string;
}

/** A raw initials value the sheet writes, how often, and who it maps to (null = kept as written). */
export interface ChangeLogImportInitials {
  initials: string;
  count: number;
  user_id?: number | null;
  user_name?: string | null;
}

/** A BOM line the sheet's item block names: added by the import, or already on the unit's BOM. */
export interface ChangeLogImportLine {
  find_number: string;
  outcome: 'add' | 'on_bom' | string;
  name?: string | null;
  quantity?: number | null;
  part_number?: string | null;
  existing_part_id?: number | null;
  line_type?: string | null;
  sourcing?: string | null;
  splice_group?: string | null;
}

/** One change-text group (ENG = columns G–K, SUG = L–R) and what the import does with it. */
export interface ChangeLogImportEntry {
  row: number;
  /** Null = a whole-unit entry (item # UNIT). */
  find_number?: string | null;
  group: 'eng' | 'sug' | string;
  kind: PartChangeKind;
  status?: PartChangeStatus | null;
  outcome: 'new' | 'already_imported' | 'already_recorded' | string;
  description: string;
  /** ISO date from the sheet, never a time. */
  occurred_on?: string | null;
  author_initials?: string | null;
  author_user_id?: number | null;
  author_name?: string | null;
  verified_on?: string | null;
  verified_by_initials?: string | null;
  response_text?: string | null;
  response_on?: string | null;
  response_by_initials?: string | null;
  import_source_ref: string;
  existing_entry_id?: number | null;
  existing_entry_label?: string | null;
}

/** A "log it" reminder cell: text with no date and no initials. Skipped, never imported. */
export interface ChangeLogImportReminder {
  row: number;
  find_number?: string | null;
  column: string;
  text: string;
}

/** Per-sheet counts, keyed as the server sends them. */
export interface ChangeLogImportSheetCounts {
  lines_to_add?: number;
  lines_on_bom?: number;
  entries_new?: number;
  entries_already_imported?: number;
  entries_already_recorded?: number;
  skipped_reminders?: number;
  flags?: number;
  [key: string]: number | undefined;
}

export interface ChangeLogImportSheet {
  sheet_name: string;
  /** `error` = the sheet cannot be committed. */
  status: 'ok' | 'error' | string;
  /** Echo it back to commit this sheet; null on an error sheet. */
  plan_hash?: string | null;
  drawing_number?: string | null;
  revision?: string | null;
  unit_part_id?: number | null;
  unit_part_number?: string | null;
  /** False = the commit creates the unit part (an existing one is bound unchanged, never bumped). */
  unit_part_exists?: boolean;
  bom_id?: number | null;
  bom_status?: string | null;
  lines?: ChangeLogImportLine[];
  entries?: ChangeLogImportEntry[];
  skipped_reminders?: ChangeLogImportReminder[];
  flags?: ChangeLogImportFlag[];
  unmapped_initials?: ChangeLogImportInitials[];
  mapped_initials?: ChangeLogImportInitials[];
  errors?: ChangeLogImportIssue[];
  warnings?: ChangeLogImportIssue[];
  counts?: ChangeLogImportSheetCounts;
}

export interface ChangeLogImportWritten {
  parts?: number;
  bom_lines?: number;
  entries?: number;
  events?: number;
  [key: string]: number | undefined;
}

export interface ChangeLogImportResponse {
  filename?: string | null;
  source_hash: string;
  committed: boolean;
  sheets: ChangeLogImportSheet[];
  /** Hidden sheets, never read. */
  skipped_sheets?: string[];
  written?: ChangeLogImportWritten;
}

/** Raw initials → user id. An initial left out stays legacy text on the entry. */
export type ChangeLogInitialsMap = Record<string, number>;

export interface ChangeLogImportPreviewRequest {
  file: File;
  customer_id: number;
  initials_map: ChangeLogInitialsMap;
}

export interface ChangeLogImportCommitRequest extends ChangeLogImportPreviewRequest {
  sheet_names: string[];
  expected_source_hash: string;
  /** `{sheet name: plan_hash}` for every chosen sheet, from the preview. */
  expected_plan_hashes: Record<string, string>;
}
