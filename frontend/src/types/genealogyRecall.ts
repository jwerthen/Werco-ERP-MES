export type RecallQueryType = 'lot' | 'heat' | 'serial';
export type RecallDirection = 'both' | 'forward' | 'backward';

export interface GenealogyEdge {
  direction: 'forward' | 'backward';
  depth: number;
  source_lot: string | null;
  component_part_id: number | null;
  component_part_number: string | null;
  work_order_id: number;
  work_order_number: string;
  parent_part_id: number | null;
  parent_part_number: string | null;
  produced_lot: string | null;
  net_qty: number;
  unplanned_alternate: boolean;
}

export interface RecallAffectedWorkOrder {
  work_order_id: number;
  work_order_number: string;
  part_number: string | null;
  part_name: string | null;
  customer_name: string | null;
  lot_number: string | null;
  status: string;
  quantity_ordered: number;
  quantity_complete: number;
  has_ncr: boolean;
}

export interface RecallQuarantineStock {
  inventory_item_id: number;
  part_number: string | null;
  part_name: string | null;
  lot_number: string | null;
  heat_lot: string | null;
  serial_number: string | null;
  location: string | null;
  status: string;
  quantity_on_hand: number;
}

export interface RecallShipment {
  shipment_id: number;
  shipment_number: string;
  status: string;
  customer_name: string | null;
  work_order_number: string | null;
  lot_number: string | null;
  coc_number: string | null;
  quantity_shipped: number;
  ship_date: string | null;
  carrier: string | null;
  tracking_number: string | null;
}

export interface RecallUpstreamSource {
  receipt_number: string;
  lot_number: string | null;
  heat_number: string | null;
  cert_number: string | null;
  certificate_document_id: number | null;
  part_number: string | null;
  po_number: string | null;
  supplier_name: string | null;
  quantity_received: number;
  received_at: string | null;
}

export interface RecallNcr {
  ncr_id: number;
  ncr_number: string;
  status: string;
  lot_number: string | null;
  work_order_id: number | null;
  disposition: string | null;
  title: string | null;
}

export interface MockRecallReport {
  query: {
    query_type: RecallQueryType;
    query_value: string;
    direction: RecallDirection;
    max_depth: number;
    seed_lots: string[];
    seed_serials: string[];
  };
  summary: {
    affected_lot_count: number;
    affected_work_order_count: number;
    affected_shipment_count: number;
    affected_customer_count: number;
    upstream_receipt_count: number;
    unplanned_alternate_count: number;
    ncr_count: number;
    ncr_coverage_pct: number;
    total_received_qty: number;
    on_hand_quarantine_qty: number;
    net_consumed_qty: number;
    shipped_qty: number;
    containment_ratio_pct: number;
    max_depth_reached: number;
    cycle_detected: boolean;
    elapsed_ms: number;
  };
  affected_lots: string[];
  affected_customers: string[];
  genealogy_edges: GenealogyEdge[];
  unplanned_alternates: GenealogyEdge[];
  affected_work_orders: RecallAffectedWorkOrder[];
  quarantine_stock: RecallQuarantineStock[];
  shipments: RecallShipment[];
  upstream_sources: RecallUpstreamSource[];
  ncrs: RecallNcr[];
}

export interface BomEffectivityWindow {
  bom_id: number;
  revision: string;
  status: string;
  is_active: boolean;
  bom_type: string;
  effective_date: string | null;
  obsolete_date: string | null;
  component_count: number;
}

export interface BomEffectivityResolution {
  part_id: number;
  part_number: string;
  part_name: string;
  as_of_date: string;
  resolved: BomEffectivityWindow | null;
  overlap_conflict: boolean;
  matching_bom_count: number;
  matching_boms: BomEffectivityWindow[];
  total_bom_revisions: number;
}

export interface BomEffectivityIssue {
  severity: 'error' | 'warning';
  code: string;
  bom_ids: number[];
  revisions: string[];
  message: string;
}

export interface BomEffectivityAudit {
  part_id: number;
  part_number: string;
  part_name: string;
  is_clean: boolean;
  has_blocking_errors: boolean;
  error_count: number;
  warning_count: number;
  revisions: BomEffectivityWindow[];
  issues: BomEffectivityIssue[];
}
