import React, { useEffect, useState, useCallback, useMemo } from 'react';
import { useParams, useLocation } from 'react-router-dom';
import api from '../services/api';
import { Part, WorkOrder } from '../types';
import QRCode from 'qrcode';
import { formatCentralDate, formatCentralDateTime, getCentralTodayISODate } from '../utils/centralTime';
import { operationTargetQuantity } from '../utils/operationQuantity';
import { operationNumberText } from '../utils/operationLabel';
import { formatNestUnits } from '../utils/nestUnits';
import { useAuth } from '../context/AuthContext';
import { ErrorState } from '../components/ui';

interface MaterialRequirement {
  bom_item_id: number;
  item_number: number;
  part_id: number;
  part_number: string;
  part_name: string;
  part_type: string;
  quantity_per_assembly: number;
  quantity_required: number;
  scrap_factor: number;
  scrap_allowance: number;
  total_required: number;
  unit_of_measure: string;
  item_type: string;
  is_optional: boolean;
  notes: string | null;
}

interface MaterialRequirementsResponse {
  work_order_id: number;
  work_order_number: string;
  quantity_ordered: number;
  has_bom: boolean;
  bom_id?: number;
  bom_revision?: string;
  materials: MaterialRequirement[];
}

export default function PrintTraveler() {
  const { id } = useParams();
  const location = useLocation();
  const { user } = useAuth();
  const [workOrder, setWorkOrder] = useState<WorkOrder | null>(null);
  const [part, setPart] = useState<Part | null>(null);
  const [materialReqs, setMaterialReqs] = useState<MaterialRequirementsResponse | null>(null);
  const [qrDataUrl, setQrDataUrl] = useState<string>('');
  // A0.4 scan plumbing: one URL QR per routing step (?scan=OP:{id} deep link).
  const [opQrDataUrls, setOpQrDataUrls] = useState<Record<number, string>>({});
  const [autoPrintStarted, setAutoPrintStarted] = useState(false);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState('');

  const shouldAutoPrint = useMemo(() => {
    const params = new URLSearchParams(location.search);
    return params.get('autoprint') === '1' || params.get('print') === '1';
  }, [location.search]);

  const loadWorkOrder = useCallback(async () => {
    try {
      setError('');
      const response = await api.getWorkOrder(parseInt(id!));
      setWorkOrder(response);

      try {
        // Standalone laser nest WOs carry no part — skip the part fetch.
        const [partRes, matReqsRes] = await Promise.all([
          response.part_id != null ? api.getPart(response.part_id) : Promise.resolve(null),
          api.getMaterialRequirements(response.id),
        ]);
        setPart(partRes);
        setMaterialReqs(matReqsRes);
      } catch {
        // Material requirements or part data may not exist for all WOs
      }
    } catch (err) {
      console.error('Failed to load work order:', err);
      setError('Unable to load traveler. Please verify the work order ID and try again.');
    } finally {
      setLoading(false);
    }
  }, [id]);

  useEffect(() => {
    loadWorkOrder();
  }, [loadWorkOrder]);

  useEffect(() => {
    if (!workOrder || loading || !shouldAutoPrint || autoPrintStarted) return;
    if (!qrDataUrl) {
      const fallback = setTimeout(() => {
        if (!autoPrintStarted) {
          setAutoPrintStarted(true);
          window.print();
        }
      }, 1500);
      return () => clearTimeout(fallback);
    }
    const timer = setTimeout(() => {
      setAutoPrintStarted(true);
      window.print();
    }, 300);
    return () => clearTimeout(timer);
  }, [workOrder, loading, shouldAutoPrint, qrDataUrl, autoPrintStarted]);

  useEffect(() => {
    const generateQr = async () => {
      if (!workOrder) return;
      const baseUrl = window.location.origin;
      // ONE header QR: the job-page URL. Works on phones; the backend scan
      // resolver parses these URLs for wedge scanner guns too.
      const workOrderUrl = `${baseUrl}/work-orders/${workOrder.id}`;
      try {
        // width 320 / margin 2: URL payloads are denser than bare codes; extra
        // pixels and quiet zone buy print headroom (free on screen).
        const dataUrl = await QRCode.toDataURL(workOrderUrl, { width: 320, margin: 2 });
        setQrDataUrl(dataUrl);
      } catch (err) {
        console.error('Failed to generate QR code:', err);
      }
      // A0.4: one URL QR per routing step. The URL opens the shop floor
      // focused on that operation (?scan=OP:{id}); scanner guns resolve the
      // same URL via /scanner/resolve-action. Default error correction (M)
      // stays — these are denser than the old plain OP:{id} payloads at the
      // same printed size; do not lower it.
      try {
        const entries = await Promise.all(
          (workOrder.operations ?? []).map(async (op) => {
            const opUrl = `${baseUrl}/shop-floor/operations?scan=${encodeURIComponent('OP:' + op.id)}`;
            // Same headroom rationale as the header QR, more critical at 0.65in.
            const dataUrl = await QRCode.toDataURL(opUrl, { width: 320, margin: 2 });
            return [op.id, dataUrl] as const;
          })
        );
        setOpQrDataUrls(Object.fromEntries(entries));
      } catch (err) {
        console.error('Failed to generate operation QR codes:', err);
      }
    };
    generateQr();
  }, [workOrder]);

  if (loading) {
    return <div className="p-8">Loading...</div>;
  }

  if (!workOrder || error) {
    return (
      <div className="p-8 max-w-3xl mx-auto">
        <ErrorState
          title="Couldn't load traveler"
          message={error || 'Work order not found.'}
          onRetry={() => {
            setLoading(true);
            loadWorkOrder();
          }}
        />
        <div className="mt-6">
          <button onClick={() => window.close()} className="btn-secondary">
            Close
          </button>
        </div>
      </div>
    );
  }

  const operations = workOrder.operations ?? [];
  const formatHours = (value?: number | string | null) => {
    const parsed = typeof value === 'string' ? Number(value) : value;
    return Number.isFinite(parsed) ? Number(parsed).toFixed(2) : '0.00';
  };
  const printDate = formatCentralDate(getCentralTodayISODate(), {
    month: '2-digit',
    day: '2-digit',
    year: 'numeric',
  });
  // A0.4 print control: full timestamp + who printed, for the traveler footer.
  // Shop-local Central so every printed traveler reads the same wall-clock time.
  const printedAt = formatCentralDateTime(new Date());
  const printedBy = user ? `${user.first_name} ${user.last_name}`.trim() : '-';
  const dueDate = workOrder.due_date
    ? formatCentralDate(workOrder.due_date, { month: '2-digit', day: '2-digit', year: 'numeric' })
    : '-';

  return (
    <div className="p-8 max-w-5xl mx-auto print:p-4">
      <style>{`
        @media print {
          body { -webkit-print-color-adjust: exact; }
          .no-print { display: none; }
          .print-tight { margin-top: 0 !important; }
          .print-text-xs { font-size: 10px; }
          /* A0.4: scan codes must stay >= 0.6in at print scale to scan reliably. */
          .qr-scan-op { width: 0.65in !important; height: 0.65in !important; }
          .qr-scan-header { width: 0.8in !important; height: 0.8in !important; }
          /* A QR split across a page boundary does not scan: keep each routing row whole. */
          tbody tr { break-inside: avoid; }
        }
      `}</style>

      {/* Header */}
      <div className="flex justify-between items-start border-b-2 border-black pb-4 mb-4">
        <div>
          <h1 className="text-2xl font-bold">WORK ORDER TRAVELER</h1>
          <p className="text-lg font-mono">{workOrder.work_order_number}</p>
          <p className="text-sm text-gray-600">Issued: {printDate}</p>
        </div>
        <div className="text-right">
          <img src="/Werco_Logo-PNG.png" alt="Werco" className="h-12 mb-2" />
          <p className="text-sm">AS9100D / ISO 9001 Certified</p>
          <div className="mt-2 flex justify-end">
            {qrDataUrl && (
              <div className="text-center">
                <img src={qrDataUrl} alt="Work Order QR" className="h-20 w-20 print-qrcode qr-scan-header" />
                <div className="text-[9px] text-gray-600">Scan for job</div>
                <div className="text-[9px] text-gray-600 font-mono">{workOrder.work_order_number}</div>
              </div>
            )}
          </div>
        </div>
      </div>

      {/* Work Order Summary */}
      <div className="grid grid-cols-2 gap-4 mb-6">
        <div className="border p-3">
          <table className="w-full text-sm">
            <tbody>
              <tr>
                <td className="font-medium pr-4">Part Number:</td>
                <td className="font-mono">
                  {part?.part_number ||
                    formatNestUnits(workOrder.nest_units)?.label ||
                    workOrder.part_number ||
                    workOrder.part_id ||
                    '—'}
                </td>
              </tr>
              <tr>
                <td className="font-medium pr-4">Part Name:</td>
                <td>{part?.name || formatNestUnits(workOrder.nest_units)?.description || workOrder.part_name || '-'}</td>
              </tr>
              <tr>
                <td className="font-medium pr-4">Revision:</td>
                <td>{part?.revision || '-'}</td>
              </tr>
              <tr>
                <td className="font-medium pr-4">Drawing #:</td>
                <td>{part?.drawing_number || '-'}</td>
              </tr>
              <tr>
                <td className="font-medium pr-4">Customer Part #:</td>
                <td>{part?.customer_part_number || '-'}</td>
              </tr>
              <tr>
                <td className="font-medium pr-4">Unit of Measure:</td>
                <td>{part?.unit_of_measure || '-'}</td>
              </tr>
            </tbody>
          </table>
        </div>
        <div className="border p-3">
          <table className="w-full text-sm">
            <tbody>
              <tr>
                <td className="font-medium pr-4">Customer:</td>
                <td>{workOrder.customer_name || '-'}</td>
              </tr>
              <tr>
                <td className="font-medium pr-4">Customer PO:</td>
                <td>{workOrder.customer_po || '-'}</td>
              </tr>
              {workOrder.unit_number ? (
                <tr>
                  <td className="font-medium pr-4">Unit #:</td>
                  <td className="font-bold">{workOrder.unit_number}</td>
                </tr>
              ) : null}
              <tr>
                <td className="font-medium pr-4">Quantity Ordered:</td>
                <td className="font-bold">{workOrder.quantity_ordered}</td>
              </tr>
              <tr>
                <td className="font-medium pr-4">Quantity Complete:</td>
                <td>{workOrder.quantity_complete}</td>
              </tr>
              <tr>
                <td className="font-medium pr-4">Due Date:</td>
                <td className="font-bold">{dueDate}</td>
              </tr>
              <tr>
                <td className="font-medium pr-4">Priority:</td>
                <td>{workOrder.priority}</td>
              </tr>
            </tbody>
          </table>
        </div>
      </div>

      {/* Special Instructions */}
      {workOrder.special_instructions && (
        <div className="border-2 border-red-500 p-3 mb-6 bg-red-50">
          <h3 className="font-bold text-red-700 mb-1">SPECIAL INSTRUCTIONS</h3>
          <p>{workOrder.special_instructions}</p>
        </div>
      )}

      {/* Routing / Operations */}
      <h3 className="font-bold text-lg mb-2">ROUTING & OPERATOR SIGN-OFF</h3>
      <table className="w-full border-collapse border text-xs mb-6 print-text-xs">
        <thead>
          <tr className="bg-gray-200">
            <th className="border p-2 text-center">Scan</th>
            {/* "Op #", not "Seq". The cell below prints `operation_number` --
                the office's own identifier, which the create form mints from the
                sequence but does NOT re-derive when the planner edits the Seq
                field afterwards, and which shop-floor predecessor gating does not
                read. Printing that under a "Seq" header put a number on a shop
                document under a name that is not what it means. */}
            <th className="border p-2 text-left">Op #</th>
            <th className="border p-2 text-left">Operation / Instructions</th>
            <th className="border p-2 text-left">Work Center</th>
            <th className="border p-2 text-left">Component / Qty Req</th>
            <th className="border p-2 text-center">Setup</th>
            <th className="border p-2 text-center">Run</th>
            <th className="border p-2 text-center">Operator / Date / Qty</th>
          </tr>
        </thead>
        <tbody>
          {operations.map((op) => (
            <tr key={op.id}>
              <td className="border p-1 text-center align-top">
                {opQrDataUrls[op.id] && (
                  <>
                    <img
                      src={opQrDataUrls[op.id]}
                      alt={`Scan code OP:${op.id}`}
                      className="h-16 w-16 mx-auto qr-scan-op"
                    />
                    <div className="text-[8px] text-gray-600 font-mono">OP:{op.id}</div>
                  </>
                )}
              </td>
              {/* Bare identifier: the header carries the noun, so a stored legacy
                  "Op 10" would print the word twice. Sourced from `operation_number`
                  rather than `sequence` on purpose -- a customer-mandated "10A" is
                  the number the shop and the customer both reference, and printing
                  the sequence instead would silently drop the "A". The numeric
                  fallback is unchanged: `operationNumberText` returns '' for a
                  blank, which keeps the `||` chain behaving exactly as before. */}
              <td className="border p-2 font-mono">{operationNumberText(op.operation_number) || op.sequence}</td>
              <td className="border p-2">
                <div className={`font-medium ${op.status === 'skipped' ? 'line-through' : ''}`}>{op.name}</div>
                {op.description && <div className="text-gray-600">{op.description}</div>}
                {op.setup_instructions && <div className="text-gray-600">Setup: {op.setup_instructions}</div>}
                {op.run_instructions && <div className="text-gray-600">Run: {op.run_instructions}</div>}
              </td>
              <td className="border p-2">{op.work_center_name || op.work_center_id}</td>
              <td className="border p-2">
                {op.component_part_number && (
                  <div>
                    <div className="font-medium">{op.component_part_number}</div>
                    <div className="text-gray-600">{op.component_part_name || '-'}</div>
                  </div>
                )}
                <div className="text-gray-600">Qty: {operationTargetQuantity(op, workOrder.quantity_ordered)}</div>
              </td>
              <td className="border p-2 text-center">{formatHours(op.setup_time_hours)}</td>
              <td className="border p-2 text-center">{formatHours(op.run_time_hours)}</td>
              <td className="border p-2 text-xs">
                {op.status === 'skipped' ? (
                  // A skipped step stays on the traveler (owner decision 2026-11-25) but
                  // takes no sign-off: it was taken off the route, with a recorded reason.
                  <div>
                    <div className="font-bold">SKIPPED — do not run</div>
                    {op.skip_reason && <div className="text-gray-600">{op.skip_reason}</div>}
                    {/* Who and when, so the paper record carries the whole decision. */}
                    {(op.skipped_by_name || op.skipped_by != null || op.skipped_at) && (
                      <div className="text-gray-600">
                        {[
                          op.skipped_by_name || (op.skipped_by != null ? `User #${op.skipped_by}` : null),
                          op.skipped_at ? formatCentralDateTime(op.skipped_at) : null,
                        ]
                          .filter(Boolean)
                          .join(' · ')}
                      </div>
                    )}
                  </div>
                ) : (
                  <>
                    <div>Operator: __________________</div>
                    <div>Date: _____________________</div>
                    <div>Qty Done: ________</div>
                    <div>Qty Scrap: ______</div>
                  </>
                )}
              </td>
            </tr>
          ))}
        </tbody>
      </table>

      {/* Material Requirements */}
      {materialReqs && materialReqs.has_bom && materialReqs.materials.length > 0 && (
        <div className="mb-6">
          <h3 className="font-bold text-lg mb-2">MATERIAL REQUIREMENTS / KITTING</h3>
          <table className="w-full border-collapse border text-xs print-text-xs">
            <thead>
              <tr className="bg-gray-200">
                <th className="border p-2 text-left">Item</th>
                <th className="border p-2 text-left">Part Number</th>
                <th className="border p-2 text-left">Description</th>
                <th className="border p-2 text-right">Qty/Asm</th>
                <th className="border p-2 text-right">Qty Required</th>
                <th className="border p-2 text-right">Scrap</th>
                <th className="border p-2 text-right">Total Needed</th>
                <th className="border p-2 text-left">UOM</th>
                <th className="border p-2 text-left">Optional</th>
              </tr>
            </thead>
            <tbody>
              {materialReqs.materials.map((mat) => (
                <tr key={mat.bom_item_id} className={mat.is_optional ? 'bg-yellow-50' : ''}>
                  <td className="border p-2">{mat.item_number}</td>
                  <td className="border p-2 font-medium">{mat.part_number}</td>
                  <td className="border p-2">{mat.part_name}</td>
                  <td className="border p-2 text-right">{mat.quantity_per_assembly}</td>
                  <td className="border p-2 text-right font-medium">{mat.quantity_required}</td>
                  <td className="border p-2 text-right">{mat.scrap_allowance > 0 ? `+${mat.scrap_allowance}` : '-'}</td>
                  <td className="border p-2 text-right font-bold">{mat.total_required}</td>
                  <td className="border p-2">{mat.unit_of_measure}</td>
                  <td className="border p-2">{mat.is_optional ? 'Yes' : 'No'}</td>
                </tr>
              ))}
            </tbody>
          </table>
          <div className="text-xs text-gray-600 mt-2">Optional items are highlighted. Verify material heat/lot and certifications before release.</div>
        </div>
      )}

      {materialReqs && !materialReqs.has_bom && workOrder.part_id != null && (
        <div className="border p-3 mb-6 text-sm text-gray-600">
          No BOM defined for this part. Verify required materials manually.
        </div>
      )}

      {/* Notes */}
      {workOrder.notes && (
        <div className="border p-3 mb-6">
          <h3 className="font-bold mb-1">Notes</h3>
          <p className="text-sm">{workOrder.notes}</p>
        </div>
      )}

      {/* Quality / Inspection */}
      <div className="border p-3 mb-6">
        <h3 className="font-bold mb-2">QUALITY CHECKPOINTS</h3>
        <div className="grid grid-cols-2 gap-4 text-sm">
          <div>
            <div>First Article Inspection: ____ Pass ____ Fail</div>
            <div>In-Process Inspection: ____ Pass ____ Fail</div>
            <div>Final Inspection: ____ Pass ____ Fail</div>
          </div>
          <div>
            <div>Inspector: ______________________</div>
            <div>Date: __________________________</div>
            <div>Notes: _________________________</div>
          </div>
        </div>
      </div>

      {/* Signoff */}
      <div className="grid grid-cols-3 gap-4 mt-8 print-tight">
        <div className="border-t-2 border-black pt-2 text-center">
          <p className="font-medium">QC Inspection Sign-Off</p>
        </div>
        <div className="border-t-2 border-black pt-2 text-center">
          <p className="font-medium">Final Approval</p>
        </div>
        <div className="border-t-2 border-black pt-2 text-center">
          <p className="font-medium">Date</p>
        </div>
      </div>

      {/* A0.4 print control footer. Routing revision is not stored on work order
          data (operations are copied from the routing without a revision snapshot),
          so the part revision is the controlled reference shown here. The
          "UNCONTROLLED WHEN PRINTED" stance is the standard AS9100D default,
          pending the quality manager's controlled-copy decision (configurable copy). */}
      <div className="border-t border-black mt-6 pt-2 text-[10px] text-gray-700 flex flex-wrap justify-between gap-x-6 gap-y-1">
        <span className="font-bold">UNCONTROLLED WHEN PRINTED</span>
        <span>Part Rev: {part?.revision || '-'}</span>
        <span>Routing Rev: not recorded on work order (see released routing)</span>
        <span>Printed: {printedAt}</span>
        <span>Printed by: {printedBy}</span>
        <span className="font-mono">{workOrder.work_order_number}</span>
      </div>

      {/* Print Button */}
      <div className="no-print mt-8 text-center">
        <button onClick={() => window.print()} className="btn-primary">
          Print Traveler
        </button>
        <button onClick={() => window.close()} className="btn-secondary ml-4">
          Close
        </button>
      </div>
    </div>
  );
}
