export interface MaterialReadiness {
  status: 'ready' | 'unknown' | 'not_defined';
  ready_date: string | null;
  basis: string;
  warnings: string[];
  lines: {
    part_id: number | null;
    part_number: string;
    unit_of_measure: string | null;
    required_quantity: number;
    covered_quantity: number;
    shortage_quantity: number;
    reason: string | null;
    sources: {
      kind: 'stock' | 'purchase_order';
      id: number;
      line_id?: number;
      label: string;
      quantity: number;
      available_date: string;
      expires_on?: string | null;
    }[];
  }[];
}

export interface DeliveryPrediction {
  predicted_completion: string | null;
  basis: string;
  warnings: string[];
  materials: MaterialReadiness | null;
  operations: {
    operation_id: number;
    operation_name: string;
    work_center_name: string;
    predicted_start: string | null;
    predicted_end: string | null;
    estimated_hours: number;
  }[];
}

export type TimelineCategory = 'job' | 'production' | 'labor' | 'material' | 'quality' | 'blocker' | 'audit';
/** One timeline row, generic over its category vocabulary (work order, part history, ...). */
export interface TimelineEntry<C extends string = string> {
  id: string;
  occurred_at: string;
  category: C;
  evidence: 'business_record' | 'audit' | 'telemetry';
  title: string;
  detail: string | null;
  actor_id: number | null;
  actor_name: string | null;
  source_label: string;
  source_url: string;
  /** The operation this item belongs to; null for the job's own items. */
  operation_id?: number | null;
}
export interface TimelineResponse<C extends string = string> {
  items: TimelineEntry<C>[];
  next_cursor: string | null;
  coverage: string;
}
/** Filters and paging every timeline endpoint accepts. */
export interface TimelineQuery<C extends string = string> {
  category?: C;
  actor_id?: number;
  start_at?: string;
  end_at?: string;
  cursor?: string;
  limit?: number;
}
export type JobTimelineEntry = TimelineEntry<TimelineCategory>;
export type JobTimelineResponse = TimelineResponse<TimelineCategory>;

/**
 * Part History (GET /parts/{id}/history). Audit evidence, plus change-log events (`change_log`,
 * `business_record`); FIELD NAMES only: `detail`
 * is "Updated a, b" over allowlisted labels, never a value, reason or document number.
 */
export type PartHistoryCategory = 'part' | 'revision' | 'bom' | 'routing' | 'document' | 'change_log';
export type PartHistoryEntry = TimelineEntry<PartHistoryCategory>;
export type PartHistoryResponse = TimelineResponse<PartHistoryCategory>;
