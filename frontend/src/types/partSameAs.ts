/**
 * Same-as groups (Unit Change Log PR 10a): parts a PERSON asserted are the identical physical item
 * on different units (owner decision Q1, 2026-12-11). Mirrors `backend/app/schemas/part_same_as.py`.
 *
 * The SPA and the API deploy separately, so every key a newer API adds is optional here and every
 * reader tolerates its absence.
 */

/** A live assembly whose live BOM lists the part (what where-used shows). */
export interface PartSameAsUnit {
  part_id: number;
  part_number: string;
}

export interface PartSameAsMember {
  member_id: number;
  part_id: number;
  part_number: string;
  revision?: string | null;
  name: string;
  part_type: string;
  customer_id?: number | null;
  customer_name?: string | null;
  /** A deactivated member stays in its group (owner decision Q12). */
  is_active: boolean;
  /** A soft-deleted member stays in its group and can still be unlinked. */
  is_deleted: boolean;
  units?: PartSameAsUnit[];
  /** Why this member was linked: required at link time, recorded on the audit trail. */
  reason: string;
  added_by: number;
  added_by_name?: string | null;
  /** UTC `Z`. */
  added_at: string;
}

export interface PartSameAsGroup {
  id: number;
  label?: string | null;
  note?: string | null;
  /** Send back as `expected_version` / `expected_group_version` (409 when it moved). */
  version: number;
  created_by: number;
  created_by_name?: string | null;
  created_at: string;
  updated_at: string;
  /** Ordered by part number; includes the part being read. */
  members: PartSameAsMember[];
}

/** `GET /parts/{id}/same-as` and both writes. `group` is null when the part is in no group. */
export interface PartSameAsRead {
  part_id: number;
  group: PartSameAsGroup | null;
}

/** A hint that matched. Hints only: nothing is proposed, scored or pre-selected. */
export type PartSameAsSignal = 'customer' | 'name' | 'find_number' | 'splice_group' | 'customer_part_number';

export const PART_SAME_AS_SIGNAL_LABELS: Record<PartSameAsSignal, string> = {
  customer: 'Same customer',
  name: 'Same name',
  find_number: 'Same find #',
  splice_group: 'Same splice group',
  customer_part_number: 'Same customer P/N',
};

export interface PartSameAsCandidate {
  part_id: number;
  part_number: string;
  revision?: string | null;
  name: string;
  customer_id?: number | null;
  customer_name?: string | null;
  units?: PartSameAsUnit[];
  signals?: PartSameAsSignal[];
  matching_find_numbers?: string[];
  /** Set when the candidate is already grouped (this part then is not): linking joins that group. */
  same_as_group_id?: number | null;
  same_as_group_version?: number | null;
}

export interface PartSameAsCandidateList {
  part_id: number;
  items: PartSameAsCandidate[];
  total: number;
  truncated: boolean;
  limit: number;
  /** Why this part itself cannot be linked (deleted, inactive, not manufactured); `items` is then empty. */
  blocked_reason?: string | null;
}

export interface PartSameAsLinkPayload {
  other_part_id: number;
  reason: string;
  /** The version of the one group involved, as last read. Leave out when neither part is grouped. */
  expected_group_version?: number;
}

export interface PartSameAsUnlinkPayload {
  reason: string;
  expected_version: number;
}
