export type FlowCockpitStaleAge = '7' | '14' | '30' | 'all';

export interface FlowCockpitKpis {
  stale_drafts: number;
  overdue: number;
  at_risk: number;
  blocked: number;
}

export interface FlowCockpitDraftRow {
  id: number;
  version: number;
  work_order_number: string;
  part_id: number | null;
  part_number: string | null;
  part_name: string | null;
  customer_name: string | null;
  customer_po: string | null;
  status: string;
  priority: number;
  quantity_ordered: number;
  due_date: string | null;
  created_at: string | null;
  age_days: number;
  operation_count: number;
}

export interface FlowCockpitLateRiskRow {
  id: number;
  work_order_number: string;
  part_number: string | null;
  part_name: string | null;
  customer_name: string | null;
  status: string;
  priority: number;
  due_date: string | null;
  promise_date: string | null;
  days_late: number;
  days_until_due: number | null;
  risk: 'overdue' | 'at_risk' | 'blocked';
  current_operation: string | null;
  current_operation_status: string | null;
  work_center_id: number | null;
  work_center_code: string | null;
  work_center_name: string | null;
  blocker_status: string | null;
  blocker_title: string | null;
  on_hold: boolean;
}

export interface FlowCockpitAssembly {
  id: number;
  part_number: string;
  name: string;
}

export interface FlowCockpitResponse {
  today: string;
  stale_age: FlowCockpitStaleAge;
  kpis: FlowCockpitKpis;
  stale_drafts: FlowCockpitDraftRow[];
  stale_drafts_total: number;
  stale_drafts_skip: number;
  stale_drafts_limit: number;
  late_risk: FlowCockpitLateRiskRow[];
  customers: string[];
  assemblies: FlowCockpitAssembly[];
}

export interface FlowCockpitParams {
  stale_age?: FlowCockpitStaleAge;
  search?: string;
  customer?: string;
  assembly_part_id?: number;
  skip?: number;
  limit?: number;
}

export interface WorkOrderBulkTriageResult {
  work_order_id: number;
  work_order_number: string | null;
  status: 'cancelled' | 'archived' | 'error';
  detail: string | null;
}

export interface WorkOrderBulkTriageResponse {
  results: WorkOrderBulkTriageResult[];
  succeeded_count: number;
  error_count: number;
}
