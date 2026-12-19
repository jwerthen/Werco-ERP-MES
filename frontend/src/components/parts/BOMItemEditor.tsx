import React, { useEffect, useRef, useState } from 'react';
import api from '../../services/api';
import useUnsavedChanges from '../../hooks/useUnsavedChanges';
import { FormField, Modal } from '../ui';
import { useToast } from '../ui/Toast';
import { BOM_SOURCING_LABELS, BOMSourcing, WorkCenter } from '../../types/engineering';
import { releasePayload } from '../../utils/bomRelease';
import { DeadComponentChip } from './DeadComponentChip';
import { BOMReleaseFields } from './BOMReleaseFields';
import { BOMWorkCenterField } from './BOMWorkCenterField';
import { deadComponentReason } from '../../utils/deadComponent';

export interface EditableBOMItem {
  id: number;
  quantity: number;
  line_type?: string;
  scrap_factor?: number;
  is_optional?: boolean;
  find_number?: string;
  sourcing?: BOMSourcing;
  splice_group?: string | null;
  /** Absent or null is unset. The editor does not suggest a mode for a line that already exists. */
  release_mode?: 'batch' | 'skip' | null;
  release_group?: string | null;
  work_center_id?: number | null;
  notes?: string;
  torque_spec?: string;
  installation_notes?: string;
  /** `is_deleted` / `is_active` (PR 12b) are optional; `null` is a line whose part is not in this company. */
  component_part?: { part_number: string; name: string; is_deleted?: boolean; is_active?: boolean } | null;
}

/** Updates only editable fields: component identity and historical line ID stay intact. */
export function BOMItemEditor({ item, onClose, onSaved }: {
  item: EditableBOMItem;
  onClose: () => void;
  onSaved: () => Promise<void>;
}) {
  const { showToast } = useToast();
  const [form, setForm] = useState({
    quantity: String(item.quantity), line_type: item.line_type || 'component',
    scrap_factor: String(item.scrap_factor || 0), is_optional: !!item.is_optional,
    find_number: item.find_number || '', notes: item.notes || '',
    sourcing: (item.sourcing || 'in_house') as BOMSourcing, splice_group: item.splice_group || '',
    release_mode: item.release_mode === 'batch' || item.release_mode === 'skip' ? item.release_mode : '',
    release_group: item.release_group || '',
    work_center_id: (item.work_center_id || '') as number | '',
    torque_spec: item.torque_spec || '', installation_notes: item.installation_notes || '',
  });
  const [workCenters, setWorkCenters] = useState<WorkCenter[]>([]);
  useEffect(() => {
    api.getWorkCenters?.()
      .then((data: WorkCenter[] | { items?: WorkCenter[] }) => {
        const rows = Array.isArray(data) ? data : data?.items || [];
        setWorkCenters(rows);
      })
      .catch(() => {});
  }, []);
  const initialForm = useRef(JSON.stringify(form));
  const { confirmDiscard, markSaved } = useUnsavedChanges(JSON.stringify(form) !== initialForm.current);
  const requestClose = () => { if (!busy.current && confirmDiscard()) onClose(); };
  const [pending, setPending] = useState(false);
  const busy = useRef(false);
  const [error, setError] = useState('');
  const save = async (event: React.FormEvent) => {
    event.preventDefault();
    if (busy.current) return;
    const quantity = Number(form.quantity);
    const scrap = Number(form.scrap_factor);
    if (!form.quantity.trim() || !Number.isFinite(quantity) || quantity <= 0 || !Number.isFinite(scrap) || scrap < 0 || scrap > 1) {
      setError('Enter a positive quantity and a scrap factor from 0 to 1 (0.05 = 5%).');
      return;
    }
    busy.current = true;
    setPending(true);
    setError('');
    try {
      // A blank splice group clears it (null), never an empty-string group the server would refuse.
      const spliceGroup = form.splice_group.trim();
      const release = releasePayload(form.release_mode, form.release_group);
      if (form.release_mode === 'batch' && !release.release_group) {
        setError('A batch line needs a release group, such as BRAKE, ROLL, or WELD-SUB.');
        return;
      }
      const { work_center_id, ...editable } = form;
      const storedWorkCenter = item.work_center_id || '';
      const saved = await api.updateBOMItem(item.id, {
        ...editable, quantity, scrap_factor: scrap, splice_group: spliceGroup ? spliceGroup : null,
        // Omit an unchanged center so an unrelated edit does not re-validate a
        // stored id the update path would refuse.
        ...(work_center_id === storedWorkCenter
          ? {}
          : { work_center_id: work_center_id === '' ? null : work_center_id }),
        ...release,
      });
      markSaved();
      if (saved.backflush_armed_warning) showToast('warning', saved.backflush_armed_warning);
      showToast('success', `Updated ${item.component_part?.part_number || 'BOM component'}`);
      try { await onSaved(); } catch { showToast('warning', 'Component saved. Refresh the BOM to see the latest values.'); }
      onClose();
    } catch (err: any) {
      setError(err.response?.data?.detail || 'Could not save this component. Your changes are still here.');
    } finally {
      busy.current = false;
      setPending(false);
    }
  };
  return <Modal open onClose={requestClose} ariaLabelledBy="bom-item-edit-title">
    <h2 id="bom-item-edit-title" className="text-lg font-semibold mb-2">Edit BOM component</h2>
    <p className="text-sm text-slate-400 mb-4">{item.component_part?.part_number} {item.component_part?.name}</p>
    {/* PR 12b: the line edit cannot change the component, so a dead one is flagged, not blocked. */}
    {deadComponentReason(item) && <div className="-mt-3 mb-4"><DeadComponentChip line={item} /></div>}
    <form onSubmit={save} className="space-y-3">
      {error && <p role="alert" className="text-red-300">{error}</p>}
      <div className="grid grid-cols-1 sm:grid-cols-2 gap-3">
        <FormField label="Quantity" required>{field => <input {...field} className="input" type="number" step="any" min="0" required value={form.quantity} onChange={e => setForm({ ...form, quantity: e.target.value })} />}</FormField>
        <FormField label="Category">{field => <select {...field} className="input" value={form.line_type} onChange={e => setForm({ ...form, line_type: e.target.value })}>{['component','hardware','consumable','reference'].map(value => <option key={value} value={value}>{value}</option>)}</select>}</FormField>
        <FormField label="Scrap factor" help="Fraction from 0 to 1; 0.05 means 5%.">{field => <input {...field} className="input" type="number" min="0" max="1" step="any" value={form.scrap_factor} onChange={e => setForm({ ...form, scrap_factor: e.target.value })} />}</FormField>
        <FormField label="Find number">{field => <input {...field} className="input" value={form.find_number} onChange={e => setForm({ ...form, find_number: e.target.value })} />}</FormField>
        <FormField label="Sourcing" help="Outsourced = bought finished (buy lines only). Customer-supplied must match the part's customer-supplied flag.">{field => <select {...field} className="input" value={form.sourcing} onChange={e => setForm({ ...form, sourcing: e.target.value as BOMSourcing })}>{(Object.keys(BOM_SOURCING_LABELS) as BOMSourcing[]).map(value => <option key={value} value={value}>{BOM_SOURCING_LABELS[value]}</option>)}</select>}</FormField>
        <FormField label="Splice group" help="Parent find # this piece belongs to (27 for find # 27-1). Leave blank if not a splice piece.">{field => <input {...field} className="input" maxLength={20} value={form.splice_group} onChange={e => setForm({ ...form, splice_group: e.target.value })} />}</FormField>
        <BOMReleaseFields
          mode={form.release_mode}
          group={form.release_group}
          onModeChange={mode => setForm({ ...form, release_mode: mode, release_group: mode === 'batch' ? form.release_group : '' })}
          onGroupChange={group => setForm({ ...form, release_group: group })}
        />
        <BOMWorkCenterField
          value={form.work_center_id}
          workCenters={workCenters}
          onChange={work_center_id => setForm({ ...form, work_center_id })}
        />
      </div>
      <label className="flex gap-2"><input type="checkbox" checked={form.is_optional} onChange={e => setForm({ ...form, is_optional: e.target.checked })} />Optional component</label>
      {(['notes','torque_spec','installation_notes'] as const).map(key => <FormField key={key} label={{ notes: 'Notes', torque_spec: 'Torque specification', installation_notes: 'Installation instructions' }[key]}>{field => <textarea {...field} className="input" rows={2} value={form[key]} onChange={e => setForm({ ...form, [key]: e.target.value })} />}</FormField>)}
      <div className="flex flex-wrap justify-end gap-2"><button type="button" className="btn-secondary" disabled={pending} onClick={requestClose}>Cancel</button><button className="btn-primary" type="submit" disabled={pending}>{pending ? 'Saving…' : 'Save component'}</button></div>
    </form>
  </Modal>;
}
