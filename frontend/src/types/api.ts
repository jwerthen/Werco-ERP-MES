/**
 * API Request and Response Types
 * These types define the shape of data sent to and received from the API
 */

import {
  User, UserRole, PartType,
  WorkCenter, WorkCenterType
} from './index';

// ============ Generic Types ============

export interface ApiError {
  detail: string;
  status?: number;
}

// ============ Auth Types ============

export interface LoginResponse {
  access_token: string;
  refresh_token: string;
  token_type: string;
  expires_in: number;
  user: User;
}

// ============ User Types ============

export interface UserCreate {
  email: string;
  password: string;
  first_name: string;
  last_name: string;
  employee_id?: string;
  department?: string;
  role?: UserRole;
  is_active?: boolean;
}

// ============ Part Types ============

export interface PartCreate {
  part_number: string;
  name: string;
  description?: string;
  revision?: string;
  part_type: PartType | string;
  unit_of_measure?: string;
  standard_cost?: number;
  is_critical?: boolean;
  requires_inspection?: boolean;
  customer_name?: string;
  /** Links the part to a live, same-company customer; the server then writes customer_name from it. */
  customer_id?: number;
  customer_part_number?: string;
  drawing_number?: string;
  // No `customer_supplied`: the server's PartCreate does not carry it and silently drops
  // the key, so a value sent on create would be lost. It is set through PartUpdate only.
}

export interface PartUpdate {
  name?: string;
  description?: string;
  /**
   * Must equal the stored revision: a different value is 409 — revisions change only
   * through POST /parts/{id}/revision (api.bumpPartRevision), which records a reason.
   */
  revision?: string;
  part_type?: PartType | string;
  unit_of_measure?: string;
  standard_cost?: number;
  is_critical?: boolean;
  requires_inspection?: boolean;
  /**
   * Customer-supplied part: MRP creates no demand for it. A real boolean or absent —
   * an explicit `null` is a 422. The edit forms send it only when the person changed
   * it, so an unrelated save can never overwrite a flag set elsewhere.
   */
  customer_supplied?: boolean;
  // No `is_active` / `status`: the server's PartUpdate does not carry them. Retiring or
  // re-activating a part is POST /parts/{id}/deactivate | /activate (PartActivationDialog).
  customer_name?: string;
  /**
   * Link to a live, same-company customer (404 otherwise). When set, the server writes
   * customer_name from the record, and a disagreeing customer_name in the same body is a 422.
   */
  customer_id?: number | null;
  customer_part_number?: string;
  drawing_number?: string;
  version?: number; // For optimistic locking
}

export interface PartListParams {
  search?: string;
  part_type?: PartType;
  item_group?: 'engineering' | 'materials' | 'all';
  active_only?: boolean;
  include_bom_components?: boolean;
  top_level_only?: boolean;
  limit?: number;
  skip?: number;
  offset?: number;
}

// ============ Work Center Types ============

export interface WorkCenterCreate {
  code: string;
  name: string;
  work_center_type: WorkCenterType;
  description?: string;
  hourly_rate?: number;
  capacity_hours_per_day?: number;
  efficiency_factor?: number;
  building?: string;
  area?: string;
}

export interface WorkCenterUpdate {
  code?: string;
  name?: string;
  work_center_type?: WorkCenterType;
  description?: string;
  hourly_rate?: number;
  capacity_hours_per_day?: number;
  efficiency_factor?: number;
  is_active?: boolean;
  building?: string;
  area?: string;
  version?: number; // For optimistic locking
}

// ============ Inventory Types ============

export interface InventoryItem {
  id: number;
  part_id: number;
  part_number: string;
  part_name: string;
  location_id?: number;
  location_name?: string;
  quantity_on_hand: number;
  quantity_allocated: number;
  quantity_available: number;
  lot_number?: string;
  serial_number?: string;
  unit_cost?: number;
  last_count_date?: string;
}

// ============ Quality Types ============

export interface NCR {
  id: number;
  ncr_number: string;
  work_order_id?: number;
  part_id: number;
  status: 'open' | 'under_review' | 'disposition' | 'closed';
  severity: 'minor' | 'major' | 'critical';
  description: string;
  root_cause?: string;
  corrective_action?: string;
  quantity_affected: number;
  created_at: string;
  closed_at?: string;
}

// ============ Purchasing Types ============

export interface PurchaseOrder {
  id: number;
  po_number: string;
  vendor_id: number;
  vendor_name: string;
  status: 'draft' | 'pending' | 'approved' | 'ordered' | 'partial' | 'received' | 'cancelled';
  order_date?: string;
  expected_date?: string;
  total_amount: number;
  lines: PurchaseOrderLine[];
  notes?: string;
  created_at: string;
  updated_at: string;
}

export interface PurchaseOrderLine {
  id?: number;
  part_id: number;
  part_number?: string;
  part_name?: string;
  quantity_ordered: number;
  quantity_received: number;
  unit_price: number;
  line_total: number;
  due_date?: string;
}


// ============ Quote Types ============

export interface Quote {
  id: number;
  quote_number: string;
  customer_id?: number;
  customer_name: string;
  status: 'draft' | 'sent' | 'accepted' | 'rejected' | 'expired';
  valid_until?: string;
  total_amount: number;
  notes?: string;
  created_at: string;
}


// ============ Routing Types ============

export interface Routing {
  id: number;
  part_id: number;
  part_number: string;
  revision: string;
  is_active: boolean;
  operations: RoutingOperation[];
}

export interface RoutingOperation {
  id?: number;
  sequence: number;
  operation_number?: string;
  name: string;
  description?: string;
  work_center_id: number;
  work_center?: WorkCenter;
  setup_time_hours: number;
  run_time_hours: number;
  run_time_per_piece: number;
  setup_instructions?: string;
  run_instructions?: string;
  requires_inspection?: boolean;
  inspection_type?: string;
}


// ============ Customer Types ============

/**
 * The customer READ shape. Mirrors `CustomerResponse` in
 * backend/app/api/endpoints/customers.py field for field — which is a strict
 * subset of the model: `country`, `notes`, `special_requirements` and the
 * ship-to block are accepted on create/update but are NOT serialized back, so
 * they must not be declared here.
 *
 * Corrected 2026-08 (typed-tests pass): this interface previously declared
 * `address`, `zip`, `country` and `notes` — none of which the endpoint has ever
 * sent — and omitted `address_line1`, `zip_code`, `payment_terms`,
 * `requires_coc` and `requires_fai`, which it always does. Reading
 * `customer.address` compiled and returned `undefined` at runtime. Nothing in
 * the app consumed this type (Customers.tsx declares its own, correct, local
 * interface), so the divergence was invisible.
 */
export interface Customer {
  id: number;
  name: string;
  code?: string;
  contact_name?: string;
  email?: string;
  phone?: string;
  address_line1?: string;
  city?: string;
  state?: string;
  zip_code?: string;
  payment_terms?: string;
  requires_coc: boolean;
  requires_fai: boolean;
  is_active: boolean;
  created_at: string;
}

export interface CustomerCreate {
  name: string;
  code?: string;
  contact_name?: string;
  email?: string;
  phone?: string;
  address?: string;
  address_line1?: string;
  address_line2?: string;
  city?: string;
  state?: string;
  zip?: string;
  zip_code?: string;
  country?: string;
  ship_to_name?: string;
  ship_address_line1?: string;
  ship_city?: string;
  ship_state?: string;
  ship_zip_code?: string;
  payment_terms?: string;
  requires_coc?: boolean;
  requires_fai?: boolean;
  special_requirements?: string;
  notes?: string;
}

export interface CustomerNameOption {
  id: number;
  name: string;
}

export interface CustomerLinkedPart {
  id: number;
  part_number: string;
  name: string;
  revision?: string;
  part_type: string;
  customer_part_number?: string;
  is_active: boolean;
}

export interface CustomerLinkedWorkOrder {
  id: number;
  work_order_number: string;
  status: string;
  due_date?: string;
  quantity_ordered: number;
  created_at?: string;
  part_id?: number;
  part_number?: string;
  part_name?: string;
  customer_name?: string;
  customer_po?: string;
}

export interface CustomerStatsResponse {
  customer_id: number;
  customer_name: string;
  part_count: number;
  work_order_counts: {
    total: number;
    by_status: Record<string, number>;
  };
  parts: CustomerLinkedPart[];
  assemblies: CustomerLinkedPart[];
  current_work_orders: CustomerLinkedWorkOrder[];
  past_work_orders: CustomerLinkedWorkOrder[];
  recent_work_orders: CustomerLinkedWorkOrder[];
}

// ============ Vendor Types ============

export interface Vendor {
  id: number;
  name: string;
  code?: string;
  contact_name?: string;
  email?: string;
  phone?: string;
  address?: string;
  is_active: boolean;
  notes?: string;
}



// ============ Search Types ============

export interface SearchResult {
  type: 'work_order' | 'part' | 'customer' | 'purchase_order' | 'quote';
  id: number;
  title: string;
  subtitle?: string;
  url: string;
}




export interface QMSEvidenceResponse {
  id: number;
  clause_id: number;
  evidence_type: string;
  title: string;
  description?: string;
  document_id?: number;
  module_reference?: string;
  record_type?: string;
  record_id?: number;
  is_verified: boolean;
  verified_by?: number;
  verified_date?: string;
  verification_notes?: string;
  is_auto_linked: boolean;
  auto_link_query?: string;
  last_refreshed?: string;
  live_count?: number;
  created_by?: number;
  created_at: string;
  updated_at?: string;
}

export interface QMSClauseResponse {
  id: number;
  standard_id: number;
  clause_number: string;
  title: string;
  description?: string;
  parent_clause_id?: number;
  sort_order: number;
  compliance_status: string;
  compliance_notes?: string;
  last_assessed_date?: string;
  last_assessed_by?: number;
  next_review_date?: string;
  evidence_links: QMSEvidenceResponse[];
  sub_clauses: QMSClauseResponse[];
  created_at: string;
  updated_at?: string;
}

export interface QMSStandardResponse {
  id: number;
  name: string;
  version?: string;
  description?: string;
  standard_body?: string;
  document_id?: number;
  is_active: boolean;
  created_by?: number;
  created_at: string;
  updated_at?: string;
  clauses: QMSClauseResponse[];
}

export interface QMSStandardListResponse {
  id: number;
  name: string;
  version?: string;
  description?: string;
  standard_body?: string;
  is_active: boolean;
  total_clauses: number;
  compliant_clauses: number;
  partial_clauses: number;
  non_compliant_clauses: number;
  not_assessed_clauses: number;
  created_at: string;
}

export interface QMSAuditReadinessSummary {
  total_standards: number;
  total_clauses: number;
  compliant: number;
  partial: number;
  non_compliant: number;
  not_assessed: number;
  not_applicable: number;
  compliance_percentage: number;
  total_evidence_links: number;
  verified_evidence: number;
  unverified_evidence: number;
  clauses_needing_review: number;
}

// ============ Auto-Evidence Discovery Types ============

export interface AutoEvidenceExample {
  record_id: number;
  record_identifier: string;
  record_type: string;
  summary: string;
  status: string;
  date: string;
  module_link: string;
}

export interface AutoEvidenceResult {
  evidence_type: string;
  title: string;
  description: string;
  module_reference: string;
  total_count: number;
  recent_count: number;
  /**
   * `no_data`: the query ran and found no records. `not_computed`: the query
   * FAILED, so the row is a placeholder and its zero counts are not
   * measurements — never show them as "0 records".
   */
  health_status: 'healthy' | 'warning' | 'critical' | 'no_data' | 'not_computed';
  health_detail: string;
  examples: AutoEvidenceExample[];
  suggested_compliance: string;
}

export interface ClauseAutoEvidenceResponse {
  clause_id: number;
  clause_number: string;
  discovered_evidence: AutoEvidenceResult[];
  overall_suggested_compliance: string;
}

export interface AutoLinkSummary {
  standard_id: number;
  standard_name: string;
  total_clauses: number;
  clauses_with_evidence: number;
  clauses_without_evidence: number;
  total_evidence_created: number;
  total_evidence_updated: number;
  /**
   * Evidence rules whose query failed this run. Nothing was saved for them: an
   * existing auto-linked evidence row keeps the counts and `last_refreshed` of
   * the last run that computed it, and its clause is never summarized compliant.
   */
  total_evidence_failed: number;
  /**
   * Auto-linked evidence links soft-deleted this run because their rule no
   * longer matches their clause (one audit DELETE row each).
   *
   * Optional because the SPA and the API deploy separately: an API from before
   * the field existed omits it, and it retired nothing. Absent is not zero, so
   * the result dialog shows the count only when the API sent one.
   */
  total_evidence_retired?: number;
  /**
   * Auto-linked links whose rule no longer matches their clause but that a
   * person reviewed (verified, or attached a document or notes). Auto-link kept
   * them; someone should check whether each still belongs. Optional for the
   * same reason as `total_evidence_retired`.
   */
  evidence_kept_reviewed?: AutoLinkKeptEvidence[];
  compliance_summary: Record<string, number>;
}

/** A stale auto-linked evidence link auto-link kept because a person reviewed it. */
export interface AutoLinkKeptEvidence {
  evidence_id: number;
  clause_id: number;
  clause_number: string;
  /** The mapping rule that once linked it. */
  rule_id: string | null;
  /** `verified`, or `annotated` (a document or notes are attached). */
  reason: string;
}
