import React, { useEffect, useState } from 'react';
import { Link } from 'react-router-dom';
import api from '../../services/api';
import { Modal } from '../ui/Modal';
import { Button, ErrorState, FormField } from '../ui';
import { PageHeader } from '../ui/PageHeader';
import usePermissions from '../../hooks/usePermissions';
import useUnsavedChanges from '../../hooks/useUnsavedChanges';
import EntityPicker from './EntityPicker';
import SupplierFollowup from './SupplierFollowup';
import { SupplierApprovalWarnings } from '../suppliers/SupplierApprovalWarnings';
import { QualityClauseChecklist } from '../purchasing/QualityClauseChecklist';
import { FrozenFlowdownSummary } from '../purchasing/FrozenFlowdownSummary';
import type { POQualityClause } from '../../types/poFlowdown';
import { defaultQualityClauseCodes, sameQualityClauseCodes } from '../../utils/qualityFlowdown';
import { formatCentralDateTime } from '../../utils/centralTime';

type ReceiptRow = {
  receipt_id: number;
  receipt_number: string;
  quantity_received: number;
  lot_number: string;
  status: string;
  received_at: string;
};

type ReceivingLine = {
  line_id: number;
  receipts?: ReceiptRow[];
};

export default function PurchaseOrderDetail({
  id,
  onClose,
  onSaved,
  onLoaded,
  layout = 'modal',
}: {
  id: number;
  onClose: () => void;
  onSaved: () => void;
  onLoaded: (record: any) => void;
  layout?: 'modal' | 'page';
}) {
  const [record, setRecord] = useState<any>(null);
  const [form, setForm] = useState<any>(null);
  const [original, setOriginal] = useState('');
  const [loading, setLoading] = useState(true);
  const [saving, setSaving] = useState(false);
  const [error, setError] = useState('');
  const [supplierDirty, setSupplierDirty] = useState(false);
  const [supplierSaving, setSupplierSaving] = useState(false);
  const [attempt, setAttempt] = useState(0);
  const { can } = usePermissions();
  const editable = record?.status === 'draft' && can('purchasing:create');
  // Quality flow-down clauses (AS9100D 8.4.3). The active catalog is read with the PO; a
  // failed read (an API that predates the flow-down) only hides the editor — a save then
  // leaves the PO's stored choice untouched, because the key is sent only when changed.
  const [clauses, setClauses] = useState<POQualityClause[] | null>(null);
  const [clausesError, setClausesError] = useState(false);
  const [receivingLines, setReceivingLines] = useState<ReceivingLine[] | null>(null);
  const [receivingError, setReceivingError] = useState(false);
  const [receivingAttempt, setReceivingAttempt] = useState(0);
  // `null` = untouched: show what the PO stores, or the catalog defaults when it stores none.
  const [clauseSelection, setClauseSelection] = useState<string[] | null>(null);
  const storedClauseCodes: string[] | null = Array.isArray(record?.quality_clause_codes)
    ? record.quality_clause_codes
    : null;
  // `flowdown_frozen` is the server's word; the status test covers an API that predates it.
  const flowdownFrozen: boolean = record ? (record.flowdown_frozen ?? record.status !== 'draft') : false;
  const initialClauseCodes: string[] | null =
    storedClauseCodes ?? (clauses ? defaultQualityClauseCodes(clauses) : null);
  const clauseCodesChanged =
    clauseSelection !== null &&
    initialClauseCodes !== null &&
    !sameQualityClauseCodes(clauseSelection, initialClauseCodes);
  const { confirmDiscard, markSaved } = useUnsavedChanges(
    supplierDirty || clauseCodesChanged || (!!form && JSON.stringify(form) !== original)
  );
  useEffect(() => {
    let active = true;
    setClauses(null);
    setClausesError(false);
    Promise.resolve()
      .then(() => api.getPOQualityClauses())
      .then(rows => {
        if (active) setClauses(Array.isArray(rows) ? rows : []);
      })
      .catch(() => {
        if (active) setClausesError(true);
      });
    return () => {
      active = false;
    };
  }, [id, attempt]);
  useEffect(() => {
    let active = true;
    setLoading(true);
    setRecord(null);
    setForm(null);
    setClauseSelection(null);
    setError('');
    api
      .getPurchaseOrder(id)
      .then(data => {
        if (!active) return;
        setRecord(data);
        onLoaded(data);
        const next = {
          required_date: data.required_date || '',
          expected_date: data.expected_date || '',
          ship_to: data.ship_to || '',
          shipping_method: data.shipping_method || '',
          notes: data.notes || '',
          lines: data.lines.map((line: any) => ({
            id: line.id,
            part_id: line.part_id,
            quantity_ordered: Number(line.quantity_ordered),
            unit_price: Number(line.unit_price),
            required_date: line.required_date || '',
            notes: line.notes || '',
          })),
        };
        setForm(next);
        setOriginal(JSON.stringify(next));
      })
      .catch(err => {
        if (active) setError(err.response?.data?.detail || 'Unable to load purchase order');
      })
      .finally(() => {
        if (active) setLoading(false);
      });
    return () => {
      active = false;
    };
  }, [id, attempt]);
  useEffect(() => {
    if (layout !== 'page') {
      setReceivingLines(null);
      setReceivingError(false);
      return;
    }
    let active = true;
    setReceivingLines(null);
    setReceivingError(false);
    api
      .getPOForReceiving(id)
      .then(data => {
        if (!active) return;
        if (!Array.isArray(data?.lines)) {
          setReceivingError(true);
          return;
        }
        setReceivingLines(data.lines);
      })
      .catch(() => {
        if (active) setReceivingError(true);
      });
    return () => {
      active = false;
    };
  }, [id, attempt, layout, receivingAttempt]);
  const close = () => {
    if (!saving && !supplierSaving && confirmDiscard()) onClose();
  };
  const save = async (e: React.FormEvent) => {
    e.preventDefault();
    if (saving || !editable) return;
    if (
      !form.lines.length ||
      form.lines.some(
        (line: any) =>
          !line.part_id ||
          !Number.isFinite(Number(line.quantity_ordered)) ||
          Number(line.quantity_ordered) <= 0 ||
          !Number.isFinite(Number(line.unit_price)) ||
          Number(line.unit_price) < 0
      )
    ) {
      setError('Add at least one part with a positive quantity and a nonnegative price.');
      return;
    }
    setSaving(true);
    setError('');
    try {
      await api.updatePurchaseOrder(id, {
        ...form,
        // Only a CHANGED clause choice is sent: an untouched one leaves the stored value
        // (including "catalog defaults") exactly as it was.
        ...(clauseCodesChanged && clauseSelection !== null ? { quality_clause_codes: clauseSelection } : {}),
        version: record.version || 0,
        expected_updated_at: record.updated_at,
      });
      markSaved();
      onSaved();
      onClose();
    } catch (err: any) {
      const detail = err.response?.data?.detail;
      setError(
        typeof detail === 'string'
          ? detail
          : Array.isArray(detail)
            ? detail.map((item: any) => item.msg).join('; ')
            : 'Unable to save purchase order'
      );
    } finally {
      setSaving(false);
    }
  };
  const lineChange = (index: number, key: string, value: any) =>
    setForm((prev: any) => ({
      ...prev,
      lines: prev.lines.map((line: any, i: number) => (i === index ? { ...line, [key]: value } : line)),
    }));
  const receiptsByLine = new Map<number, ReceiptRow[]>(
    (receivingLines || []).map(line => [line.line_id, line.receipts || []])
  );
  const receiptHistoryReady = receivingLines !== null && !receivingError;
  const receivedLinesTable =
    layout === 'page' && record ? (
      <section aria-labelledby="po-received-lines" className="space-y-3">
        <h2 id="po-received-lines" className="text-lg font-semibold">
          Received lines
        </h2>
        {receivingError ? (
          <ErrorState
            title="Couldn't load receipt history"
            message="Receipt numbers, lots, and times are unavailable until this load succeeds."
            onRetry={() => setReceivingAttempt(n => n + 1)}
          />
        ) : null}
        <div className="overflow-x-auto rounded border border-fd-line">
          <table className="min-w-full text-sm">
            <thead className="bg-fd-sunken text-left text-slate-400">
              <tr>
                <th className="px-3 py-2 font-medium">Line</th>
                <th className="px-3 py-2 font-medium">Part</th>
                <th className="px-3 py-2 font-medium text-right">Ordered</th>
                <th className="px-3 py-2 font-medium text-right">Received</th>
                <th className="px-3 py-2 font-medium text-right">Remaining</th>
                <th className="px-3 py-2 font-medium">Receipts</th>
              </tr>
            </thead>
            <tbody>
              {record.lines.map((line: any, index: number) => {
                const ordered = Number(line.quantity_ordered) || 0;
                const received = Number(line.quantity_received) || 0;
                const receipts = receiptsByLine.get(line.id) || [];
                return (
                  <tr key={line.id} className="border-t border-fd-line align-top">
                    <td className="px-3 py-2 tabular-nums">{line.line_number || index + 1}</td>
                    <td className="px-3 py-2">
                      {line.part?.part_number} — {line.part?.name}
                    </td>
                    <td className="px-3 py-2 text-right tabular-nums">{ordered}</td>
                    <td className="px-3 py-2 text-right tabular-nums">{received}</td>
                    <td className="px-3 py-2 text-right tabular-nums">{Math.max(0, ordered - received)}</td>
                    <td className="px-3 py-2">
                      {!receiptHistoryReady ? (
                        <span className="text-slate-500">
                          {receivingError ? 'Unavailable' : 'Loading receipts…'}
                        </span>
                      ) : receipts.length === 0 ? (
                        <span className="text-slate-500">{received > 0 ? 'Received' : 'None yet'}</span>
                      ) : (
                        <ul className="space-y-1">
                          {receipts.map(receipt => (
                            <li key={receipt.receipt_id}>
                              {receipt.receipt_number} · {receipt.quantity_received}
                              {receipt.lot_number ? ` · lot ${receipt.lot_number}` : ''}
                              {receipt.received_at ? ` · ${formatCentralDateTime(receipt.received_at)}` : ''}
                            </li>
                          ))}
                        </ul>
                      )}
                    </td>
                  </tr>
                );
              })}
            </tbody>
          </table>
        </div>
      </section>
    ) : null;
  const body = (
    <>
      {layout === 'page' ? (
        <PageHeader
          title={record?.po_number || 'Purchase order'}
          description={
            record
              ? `${record.vendor?.code || ''} · ${record.vendor?.name || ''} · ${String(record.status).replace(/_/g, ' ')} · ${record.lines.length} lines`
              : undefined
          }
        />
      ) : (
        <h2 className="text-lg font-semibold mb-3">{record?.po_number || 'Purchase order'}</h2>
      )}
      {loading ? (
        <p role="status">Loading purchase order…</p>
      ) : !record ? (
        <ErrorState message={error} onRetry={() => setAttempt(n => n + 1)} />
      ) : (
        <form className="space-y-4" onSubmit={save}>
          {layout !== 'page' && (
            <div className="flex justify-between gap-4">
              <div>
                <p className="font-medium">
                  {record.vendor?.code} · {record.vendor?.name}
                </p>
                <p className="text-slate-400 capitalize">
                  {record.status.replace(/_/g, ' ')} · {record.lines.length} lines
                </p>
              </div>
              <Button
                variant="secondary"
                onClick={() => window.open(`/print/purchase-order/${id}?autoprint=1`, '_blank')}
              >
                Print purchase order
              </Button>
            </div>
          )}
          {layout === 'page' && (
            <div className="flex justify-end">
              <Button
                variant="secondary"
                onClick={() => window.open(`/print/purchase-order/${id}?autoprint=1`, '_blank')}
              >
                Print purchase order
              </Button>
            </div>
          )}
          {receivedLinesTable}
          {/* Approved Supplier List findings the server computed for this vendor's CURRENT entry
              and these lines (never stored on the PO; re-read with it). A Disqualified vendor is
              the red stop on sending / approving this order, the rest are advisory. */}
          <SupplierApprovalWarnings warnings={record.supplier_approval_warnings} existingOrder />
          {['sent', 'partial'].includes(record.status) && (
            <SupplierFollowup
              key={record.id}
              record={record}
              canEdit={can('purchasing:create')}
              onDirtyChange={setSupplierDirty}
              onBusyChange={setSupplierSaving}
              onReload={() => setAttempt(n => n + 1)}
              onSaved={next => {
                setRecord(next);
                onLoaded(next);
              }}
            />
          )}
          <fieldset disabled={!editable || saving} className="space-y-4">
            <div className="grid grid-cols-2 gap-3">
              {['required_date', 'expected_date', 'ship_to', 'shipping_method'].map(key => (
                <FormField key={key} label={key.replace(/_/g, ' ')}>
                  {field => (
                    <input
                      {...field}
                      className="input"
                      type={key.endsWith('_date') ? 'date' : 'text'}
                      value={form[key]}
                      onChange={e => setForm((prev: any) => ({ ...prev, [key]: e.target.value }))}
                    />
                  )}
                </FormField>
              ))}
            </div>
            <FormField label="Notes">
              {field => (
                <textarea
                  {...field}
                  className="input"
                  value={form.notes}
                  onChange={e => setForm((prev: any) => ({ ...prev, notes: e.target.value }))}
                />
              )}
            </FormField>
            {flowdownFrozen ? (
              // Issued: show what was FROZEN onto the PO (what the supplier was sent), never the
              // stored codes — the freeze drops a retired clause and a disabled profile prints no
              // block, so the stored codes can name a clause the supplier never saw.
              <FrozenFlowdownSummary snapshot={record.flowdown_snapshot} />
            ) : (
              <QualityClauseChecklist
                clauses={clauses}
                loadError={clausesError}
                loadErrorText="Quality clauses could not be loaded. Saving leaves this purchase order's clause selection unchanged."
                selected={clauseSelection ?? initialClauseCodes ?? []}
                onChange={setClauseSelection}
                readOnly={!editable}
                note={
                  storedClauseCodes === null
                    ? 'No clauses chosen yet: this draft prints the catalog defaults (checked below) until you change them.'
                    : undefined
                }
              />
            )}
            <h3 className="font-semibold">Line items</h3>
            {form.lines.map((line: any, index: number) => (
              <div key={line.id || `new-${index}`} className="border border-fd-line rounded p-3 space-y-3">
                <FormField label={`Line ${index + 1} · Part`}>
                  {field =>
                    editable ? (
                      <EntityPicker
                        {...field}
                        kind="part"
                        value={line.part_id}
                        onChange={value => lineChange(index, 'part_id', Number(value))}
                      />
                    ) : (
                      <p>
                        {record.lines[index]?.part?.part_number} — {record.lines[index]?.part?.name}
                      </p>
                    )
                  }
                </FormField>
                <div className="grid grid-cols-2 sm:grid-cols-4 gap-3">
                  <FormField label="Ordered">
                    {field => (
                      <input
                        {...field}
                        type="number"
                        className="input"
                        min="0.0001"
                        step="any"
                        value={line.quantity_ordered}
                        onChange={e => lineChange(index, 'quantity_ordered', e.target.value)}
                      />
                    )}
                  </FormField>
                  <FormField label="Unit price">
                    {field => (
                      <input
                        {...field}
                        type="number"
                        min="0"
                        step="0.01"
                        className="input"
                        value={line.unit_price}
                        onChange={e => lineChange(index, 'unit_price', e.target.value)}
                      />
                    )}
                  </FormField>
                  <FormField label="Required date">
                    {field => (
                      <input
                        {...field}
                        type="date"
                        className="input"
                        value={line.required_date}
                        onChange={e => lineChange(index, 'required_date', e.target.value)}
                      />
                    )}
                  </FormField>
                  <div>
                    <p className="text-sm text-slate-400">Received / remaining</p>
                    <p>
                      {record.lines.find((old: any) => old.id === line.id)?.quantity_received || 0} /{' '}
                      {Math.max(
                        0,
                        Number(line.quantity_ordered) -
                          Number(record.lines.find((old: any) => old.id === line.id)?.quantity_received || 0)
                      )}
                    </p>
                  </div>
                </div>
                <FormField label="Line notes">
                  {field => (
                    <input
                      {...field}
                      className="input"
                      value={line.notes}
                      onChange={e => lineChange(index, 'notes', e.target.value)}
                    />
                  )}
                </FormField>
                {editable && (
                  <button
                    type="button"
                    className="text-red-300 underline"
                    onClick={() =>
                      setForm((prev: any) => ({
                        ...prev,
                        lines: prev.lines.filter((_: any, i: number) => i !== index),
                      }))
                    }
                  >
                    Remove line {index + 1}
                  </button>
                )}
              </div>
            ))}
            {editable && (
              <Button
                variant="secondary"
                onClick={() =>
                  setForm((prev: any) => ({
                    ...prev,
                    lines: [
                      ...prev.lines,
                      { part_id: 0, quantity_ordered: 1, unit_price: 0, required_date: '', notes: '' },
                    ],
                  }))
                }
              >
                Add line
              </Button>
            )}
          </fieldset>
          <p className="text-right font-semibold">
            Line subtotal:{' '}
            {form.lines
              .reduce((sum: number, line: any) => sum + Number(line.quantity_ordered) * Number(line.unit_price), 0)
              .toFixed(2)}
          </p>
          {record.status !== 'draft' && (
            <Link className="text-werco-primary underline" to={`/warehouse?tab=receiving&po=${id}`}>
              Open receiving and receipt history
            </Link>
          )}
          {error && (
            <p role="alert" className="text-red-300">
              {error}{' '}
              <button
                type="button"
                className="underline"
                onClick={() => {
                  if (confirmDiscard()) setAttempt(n => n + 1);
                }}
              >
                Reload current record
              </button>
            </p>
          )}
          <div className="flex justify-end gap-3">
            <Button variant="secondary" onClick={close} disabled={saving || supplierSaving}>
              {layout === 'page' ? 'Back to purchase orders' : 'Close'}
            </Button>
            {editable && (
              <Button type="submit" disabled={saving}>
                {saving ? 'Saving…' : 'Save draft'}
              </Button>
            )}
          </div>
        </form>
      )}
    </>
  );
  if (layout === 'page') {
    return <div className="space-y-4">{body}</div>;
  }
  return (
    <Modal open ariaLabel="Purchase order details" onClose={close} size="2xl" closeOnBackdrop={false}>
      {body}
    </Modal>
  );
}
