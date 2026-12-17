import React, { useEffect, useId, useMemo, useState } from 'react';
import { useParams, useNavigate } from 'react-router-dom';
import api from '../services/api';
import { Part, PartType } from '../types';
import { PartUpdate } from '../types/api';
import { Breadcrumbs } from '../components/ui/Breadcrumbs';
import { PageHeader } from '../components/ui/PageHeader';
import { SkeletonForm } from '../components/ui/Skeleton';
import { ComboBox, FormField } from '../components/ui';
import type { CustomerNameOption } from '../types/api';
import { useToast } from '../components/ui/Toast';
import useUnsavedChanges from '../hooks/useUnsavedChanges';
import { ENGINEERING_PART_TYPE_OPTIONS, partTypeLabel } from '../utils/catalogGroups';

const EMPTY_FORM = {
  name: '',
  description: '',
  part_type: 'manufactured' as PartType,
  revision: '',
  standard_cost: 0,
  is_critical: false,
  requires_inspection: true,
  // The LOADED value, never a default: undefined until the part is read, and still
  // undefined when the part carries no boolean (an API that predates the column) --
  // then the checkbox is hidden and the key is never sent. See buildUpdatePayload.
  customer_supplied: undefined as boolean | undefined,
  customer_name: '',
  // The linked customer record; null = unlinked (customer_name may still hold legacy free text).
  customer_id: null as number | null,
  customer_part_number: '',
  drawing_number: '',
  version: 0,
};

export default function PartEdit() {
  const { id } = useParams<{ id: string }>();
  const navigate = useNavigate();
  const { showToast } = useToast();
  const partId = Number(id);

  const [part, setPart] = useState<Part | null>(null);
  const [loading, setLoading] = useState(true);
  const [saving, setSaving] = useState(false);
  const [form, setForm] = useState(EMPTY_FORM);
  // Snapshot of the values the form opened with, so an untouched edit form is not "dirty".
  const [initialForm, setInitialForm] = useState(EMPTY_FORM);
  const customerSuppliedHelpId = useId();
  const revisionHelpId = useId();
  const customerInputId = useId();
  const [customerOptions, setCustomerOptions] = useState<CustomerNameOption[]>([]);

  useEffect(() => {
    // Live, same-company, non-deleted customers only — the picker can't offer one the server would 404.
    api.getCustomerNames()
      .then(rows => setCustomerOptions([...rows].sort((a, b) => a.name.localeCompare(b.name))))
      .catch(() => setCustomerOptions([]));
  }, []);

  useEffect(() => {
    api.getPart(partId)
      .then(data => {
        setPart(data);
        const loaded = {
          name: data.name,
          description: data.description || '',
          part_type: data.part_type,
          revision: data.revision,
          standard_cost: data.standard_cost,
          is_critical: data.is_critical,
          requires_inspection: data.requires_inspection,
          customer_supplied: typeof data.customer_supplied === 'boolean' ? data.customer_supplied : undefined,
          customer_name: data.customer_name || '',
          customer_id: data.customer_id ?? null,
          customer_part_number: data.customer_part_number || '',
          drawing_number: data.drawing_number || '',
          version: data.version,
        };
        setForm(loaded);
        setInitialForm(loaded);
        setLoading(false);
      })
      .catch(() => {
        showToast('error', 'Part not found');
        navigate('/parts');
      });
  }, [partId, navigate, showToast]);

  const isFormDirty = useMemo(
    () => !loading && JSON.stringify(form) !== JSON.stringify(initialForm),
    [loading, form, initialForm]
  );

  /**
   * The Type options, with the part's LOADED class pinned in when this form
   * would not otherwise offer it.
   *
   * A `<select>` whose value matches no option renders blank, so a `purchased`
   * or `raw_material` row reached through the BOM drill-through showed an empty
   * Type field — which reads as "this part has no type" and invites a planner
   * to pick one, silently reclassifying a part they only came to rename. The
   * pin makes the field state the truth, and re-selecting it after a change is
   * what returns the save to the omit-when-unchanged path above.
   */
  const partTypeOptions = useMemo(() => {
    const offered = ENGINEERING_PART_TYPE_OPTIONS;
    if (loading || offered.some(option => option.value === initialForm.part_type)) return offered;
    return [{ value: initialForm.part_type, label: partTypeLabel(initialForm.part_type) }, ...offered];
  }, [loading, initialForm.part_type]);
  /**
   * The customer picker's options, with the part's LOADED link pinned in when the list (live
   * customers only) no longer carries it — a customer removed after the part was linked. Without
   * the pin the ComboBox would render blank and hide the "Not linked" note too, reading as no
   * customer at all. The pinned entry shows the stored snapshot name.
   */
  const linkedCustomerOptions = useMemo(() => {
    const offered = customerOptions.map(c => ({ value: String(c.id), label: c.name }));
    const linkedId = initialForm.customer_id;
    if (loading || linkedId == null || offered.some(option => option.value === String(linkedId))) return offered;
    const label = `${initialForm.customer_name || `Customer #${linkedId}`} (removed)`;
    return [{ value: String(linkedId), label }, ...offered];
  }, [loading, customerOptions, initialForm.customer_id, initialForm.customer_name]);
  const { confirmDiscard, markSaved } = useUnsavedChanges(isFormDirty);

  const handleCancel = () => {
    if (!confirmDiscard()) return;
    navigate(`/parts/${part?.id}`);
  };

  /**
   * Every field EXCEPT an unchanged `part_type`.
   *
   * `PUT /parts/{id}` resolves any part in the company — deliberately, because
   * the BOM tab drills through to a component's part page and BOM components
   * are routinely `purchased` / `raw_material` — but it still refuses **400**
   * ("Engineering parts must be manufactured or assembly") for any `part_type`
   * it is actually SENT that is outside the engineering pair. This form's Type
   * select offers that pair only, so posting the whole form on every save made
   * the material-row door unusable: a `purchased` component reached from the
   * BOM tab 400'd on a save that touched nothing but the description.
   *
   * An unchanged field has no business in a PUT in the first place, and
   * omitting it fixes both halves at once. The class the form never offered is
   * left exactly as it was — the endpoint's `exclude_unset` dump never sees the
   * key, so neither the 400 rule nor the material→produced conversion gate is
   * reached. A DELIBERATE reclassification still sends it, and still meets both
   * (400 if the target is not manufactured/assembly, 409 while unfinished work orders
   * tie this part as material).
   *
   * `customer_supplied` follows the same omit-when-unchanged rule, for a different
   * reason: it is sent only when the planner changed it, and only as a real boolean
   * (`null` is a 422). Re-sending the loaded value on every save would let a page
   * opened before somebody set the flag elsewhere (the API, the Materials screen)
   * clear it on a save that touched nothing but the description -- and MRP would
   * quietly start planning purchases for a part the customer furnishes.
   */
  const buildUpdatePayload = (): PartUpdate => {
    // `revision` is never sent (read-only here): revisions move only through PartDetail's New
    // revision action, the server ignores an unchanged one and 409s a changed one, and a legacy
    // stored label that fails PartUpdate's pattern would otherwise 422 every save.
    // `customer_id` is sent only when the link changed (omit-when-unchanged, like customer_supplied).
    // eslint-disable-next-line @typescript-eslint/no-unused-vars
    const { part_type, customer_supplied, customer_id, revision, ...rest } = form;
    const payload: PartUpdate = part_type === initialForm.part_type ? rest : { ...rest, part_type };
    if (customer_id !== initialForm.customer_id) {
      payload.customer_id = customer_id;
    }
    if (typeof customer_supplied === 'boolean' && customer_supplied !== initialForm.customer_supplied) {
      payload.customer_supplied = customer_supplied;
    }
    return payload;
  };

  const handleSubmit = async (e: React.FormEvent) => {
    e.preventDefault();
    setSaving(true);
    try {
      await api.updatePart(partId, buildUpdatePayload());
      showToast('success', 'Part updated');
      markSaved();
      navigate(`/parts/${partId}`);
    } catch (err: any) {
      showToast('error', err.response?.data?.detail || 'Failed to update part');
    } finally {
      setSaving(false);
    }
  };

  if (loading || !part) {
    return (
      <div className="mx-auto max-w-3xl space-y-4">
        <p role="status" className="sr-only">Loading part</p>
        <div className="card card-compact">
          <SkeletonForm fields={6} />
        </div>
      </div>
    );
  }

  return (
    <div className="max-w-3xl mx-auto space-y-4">
      <Breadcrumbs crumbs={[
        { label: 'Parts', href: '/parts' },
        { label: part.part_number, href: `/parts/${part.id}` },
        { label: 'Edit' },
      ]} />

      <PageHeader
        title={<span className="font-mono tabular-nums">Edit {part.part_number}</span>}
        description="Update the part record. Revision changes stay on the part page."
      />

      <form onSubmit={handleSubmit} className="space-y-4">
        {/* Basic Information */}
        <div className="card">
          <h2 className="mb-4 text-base font-semibold text-fd-ink">Basic Information</h2>
          <div className="grid grid-cols-1 sm:grid-cols-2 gap-4">
            <FormField label="Part Number">
              {(field) => (
                <input
                  {...field}
                  type="text"
                  value={part.part_number}
                  disabled
                  className="input bg-slate-800 text-slate-400"
                />
              )}
            </FormField>
            <FormField label="Revision">
              {(field) => (
                <>
                  <input
                    {...field}
                    type="text"
                    value={form.revision}
                    readOnly
                    aria-describedby={revisionHelpId}
                    className="input bg-slate-800 text-slate-400"
                  />
                  <p id={revisionHelpId} className="mt-1 text-xs text-slate-500">
                    Change the revision with New revision on the part page; it records a reason and history.
                  </p>
                </>
              )}
            </FormField>
            <FormField label="Name" required className="sm:col-span-2">
              {(field) => (
                <input
                  {...field}
                  type="text"
                  autoFocus
                  value={form.name}
                  onChange={e => setForm(p => ({ ...p, name: e.target.value }))}
                  className="input"
                  required
                />
              )}
            </FormField>
            <FormField label="Description" className="sm:col-span-2">
              {(field) => (
                <textarea
                  {...field}
                  value={form.description}
                  onChange={e => setForm(p => ({ ...p, description: e.target.value }))}
                  className="input"
                  rows={3}
                />
              )}
            </FormField>
            <FormField label="Type">
              {(field) => (
                <select
                  {...field}
                  value={form.part_type}
                  onChange={e => setForm(p => ({ ...p, part_type: e.target.value as PartType }))}
                  className="input"
                >
                  {partTypeOptions.map(option => (
                    <option key={option.value} value={option.value}>{option.label}</option>
                  ))}
                </select>
              )}
            </FormField>
            <FormField label="Standard Cost ($)">
              {(field) => (
                <input
                  {...field}
                  type="number"
                  min="0"
                  step="0.01"
                  value={form.standard_cost}
                  onChange={e => setForm(p => ({ ...p, standard_cost: parseFloat(e.target.value) || 0 }))}
                  className="input"
                />
              )}
            </FormField>
          </div>
        </div>

        {/* Customer */}
        <div className="card">
          <h2 className="mb-4 text-base font-semibold text-fd-ink">Customer Information</h2>
          <div className="grid grid-cols-1 sm:grid-cols-3 gap-4">
            <div>
              <label htmlFor={customerInputId} className="label">Customer</label>
              <ComboBox
                id={customerInputId}
                options={linkedCustomerOptions}
                value={form.customer_id ? String(form.customer_id) : ''}
                emptyOptionLabel="Not linked"
                placeholder="Select customer"
                className="input"
                onChange={value => {
                  const picked = customerOptions.find(c => String(c.id) === value);
                  if (!picked && value && value === String(initialForm.customer_id)) {
                    // Re-selecting the pinned (removed) link puts the loaded link back unchanged.
                    setForm(p => ({ ...p, customer_id: initialForm.customer_id, customer_name: initialForm.customer_name }));
                    return;
                  }
                  setForm(p => picked
                    // The server writes customer_name from the record; mirror it so the body agrees.
                    ? { ...p, customer_id: picked.id, customer_name: picked.name }
                    // Unlinking keeps the existing display name as free text.
                    : { ...p, customer_id: null });
                }}
              />
              {!form.customer_id && form.customer_name && (
                <p className="mt-1 text-xs text-slate-500">Not linked (free text: {form.customer_name})</p>
              )}
            </div>
            <FormField label="Customer Part #">
              {(field) => (
                <input
                  {...field}
                  type="text"
                  value={form.customer_part_number}
                  onChange={e => setForm(p => ({ ...p, customer_part_number: e.target.value }))}
                  className="input"
                />
              )}
            </FormField>
            <FormField label="Drawing #">
              {(field) => (
                <input
                  {...field}
                  type="text"
                  value={form.drawing_number}
                  onChange={e => setForm(p => ({ ...p, drawing_number: e.target.value }))}
                  className="input"
                />
              )}
            </FormField>
          </div>
        </div>

        {/* Quality */}
        <div className="card">
          <h2 className="mb-4 text-base font-semibold text-fd-ink">Quality (AS9100D)</h2>
          <div className="flex flex-wrap items-start gap-x-6 gap-y-3">
            <label className="flex items-center gap-2">
              <input
                type="checkbox"
                aria-label="Critical Characteristic"
                checked={form.is_critical}
                onChange={e => setForm(p => ({ ...p, is_critical: e.target.checked }))}
                className="rounded border-slate-600 text-werco-navy-600"
              />
              <span className="text-sm">Critical Characteristic</span>
            </label>
            <label className="flex items-center gap-2">
              <input
                type="checkbox"
                aria-label="Requires Inspection"
                checked={form.requires_inspection}
                onChange={e => setForm(p => ({ ...p, requires_inspection: e.target.checked }))}
                className="rounded border-slate-600 text-werco-navy-600"
              />
              <span className="text-sm">Requires Inspection</span>
            </label>
            {typeof initialForm.customer_supplied === 'boolean' && (
              <div className="max-w-xs">
                <label className="flex items-center gap-2">
                  <input
                    type="checkbox"
                    checked={form.customer_supplied === true}
                    onChange={e => setForm(p => ({ ...p, customer_supplied: e.target.checked }))}
                    className="rounded border-slate-600 text-werco-navy-600"
                    aria-describedby={customerSuppliedHelpId}
                  />
                  <span className="text-sm">Customer-supplied</span>
                </label>
                <p id={customerSuppliedHelpId} className="mt-1 ml-6 text-xs text-slate-500">
                  The customer furnishes this part, so MRP will not plan purchases or work orders for it.
                </p>
              </div>
            )}
          </div>
        </div>

        {/* Actions */}
        <div className="flex items-center justify-between pt-2">
          <button
            type="button"
            onClick={handleCancel}
            className="btn-secondary"
          >
            Cancel
          </button>
          <button type="submit" className="btn-primary" disabled={saving}>
            {saving ? 'Saving...' : 'Save Changes'}
          </button>
        </div>
      </form>
    </div>
  );
}
