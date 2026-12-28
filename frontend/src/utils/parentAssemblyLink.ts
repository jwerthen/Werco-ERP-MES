import type { ComboBoxOption } from '../components/ui/ComboBox';

export interface ParentAssemblyWorkOrderLike {
  id: number;
  work_order_number: string;
  part_number?: string | null;
  part_name?: string | null;
  customer_name?: string | null;
  customer_po?: string | null;
  status?: string | null;
}

function statusLabel(status?: string | null): string {
  if (!status) return '';
  return status
    .replace(/_/g, ' ')
    .replace(/\b\w/g, char => char.toUpperCase());
}

/** Label a parent-assembly candidate so the picker can search WO, part, customer, and PO. */
export function parentAssemblyWorkOrderOption(workOrder: ParentAssemblyWorkOrderLike): ComboBoxOption {
  const assembly = [workOrder.part_number, workOrder.part_name].filter(Boolean).join(' · ');
  const meta = [workOrder.customer_name, statusLabel(workOrder.status)].filter(Boolean).join(', ');
  const head = assembly ? `${workOrder.work_order_number} — ${assembly}` : workOrder.work_order_number;
  return {
    value: String(workOrder.id),
    label: meta ? `${head} (${meta})` : head,
    hint: workOrder.customer_po || undefined,
  };
}
