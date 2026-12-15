/**
 * New Part modal for the Parts & Assemblies list. Extracted from `pages/PartsNew.tsx`
 * unchanged in behavior: customer typeahead that links a customer record (typing
 * free text clears the link), optional drawing PDF upload behind
 * `canUploadDocuments`, unsaved-changes protection, and navigation to the new part.
 */
import React, { useEffect, useMemo, useRef, useState } from 'react';
import { useNavigate } from 'react-router-dom';
import api from '../../services/api';
import { PartType } from '../../types';
import { CustomerNameOption } from '../../types/api';
import { ENGINEERING_PART_TYPE_OPTIONS } from '../../utils/catalogGroups';
import { Modal } from '../ui/Modal';
import { FormField } from '../ui/FormField';
import { useToast } from '../ui/Toast';
import useUnsavedChanges from '../../hooks/useUnsavedChanges';
import { ChevronDownIcon } from '@heroicons/react/24/outline';

const INITIAL_CREATE_FORM = {
  part_number: '',
  name: '',
  part_type: 'manufactured' as PartType,
  description: '',
  revision: 'A',
  standard_cost: 0,
  is_critical: false,
  requires_inspection: true,
  customer_name: '',
  // Set only by picking a customer from the list; typing free text clears it. The server
  // writes customer_name from the linked record, so the two never disagree on create.
  customer_id: null as number | null,
  customer_part_number: '',
  drawing_number: '',
};

interface NewPartModalProps {
  open: boolean;
  /** Called once the modal may close (after any discard confirmation). */
  onClose: () => void;
  /** The drawing PDF goes through POST /documents/upload; offer it only when that is allowed. */
  canPublish: boolean;
  /**
   * Prefills the Customer field (the one-customer screen's "New <customer> part"). When a
   * customer record has that name (trimmed, case-insensitive) it is linked by `customer_id`
   * exactly as picking it from the list would; otherwise the name is prefilled as free text.
   */
  initialCustomerName?: string;
}

export function NewPartModal({ open, onClose, canPublish, initialCustomerName }: NewPartModalProps) {
  const navigate = useNavigate();
  const { showToast } = useToast();
  const showCreateModal = open;
  const [customerOptions, setCustomerOptions] = useState<CustomerNameOption[]>([]);
  const [showCustomerDropdown, setShowCustomerDropdown] = useState(false);
  const [highlightedCustomerIndex, setHighlightedCustomerIndex] = useState(-1);
  const [createDrawingPdf, setCreateDrawingPdf] = useState<File | null>(null);
  const [createDrawingInputKey, setCreateDrawingInputKey] = useState(0);
  const [creatingPart, setCreatingPart] = useState(false);
  // The form a fresh opening starts from: blank, or seeded with the initial customer.
  const baselineForm = useMemo(() => {
    const name = (initialCustomerName || '').trim();
    if (!name) return INITIAL_CREATE_FORM;
    const match = customerOptions.find(customer => customer.name.trim().toLowerCase() === name.toLowerCase());
    return { ...INITIAL_CREATE_FORM, customer_name: match ? match.name : name, customer_id: match ? match.id : null };
  }, [initialCustomerName, customerOptions]);
  // Create form
  const [createForm, setCreateForm] = useState(baselineForm);
  // Re-seed while the form still holds the previous seed (nothing typed yet), so a customer
  // list that arrives after the prefill still links it, and a new initial customer applies.
  const appliedBaseline = useRef(baselineForm);
  useEffect(() => {
    const previous = JSON.stringify(appliedBaseline.current);
    appliedBaseline.current = baselineForm;
    setCreateForm(prev => (JSON.stringify(prev) === previous ? baselineForm : prev));
  }, [baselineForm]);

  const isCreateFormDirty = useMemo(
    () => showCreateModal && (JSON.stringify(createForm) !== JSON.stringify(baselineForm) || createDrawingPdf !== null),
    [showCreateModal, createForm, baselineForm, createDrawingPdf]
  );
  const { confirmDiscard, markSaved } = useUnsavedChanges(isCreateFormDirty);
  useEffect(() => {
    let mounted = true;

    api
      .getCustomerNames()
      .then(customers => {
        if (!mounted) return;
        setCustomerOptions([...customers].sort((a, b) => a.name.localeCompare(b.name)));
      })
      .catch(() => {
        if (mounted) setCustomerOptions([]);
      });

    return () => {
      mounted = false;
    };
  }, []);
  const normalizedCustomerSearch = createForm.customer_name.trim().toLowerCase();
  const matchingCustomers = useMemo(() => {
    if (!normalizedCustomerSearch) return customerOptions;

    return customerOptions.filter(customer => customer.name.toLowerCase().includes(normalizedCustomerSearch));
  }, [customerOptions, normalizedCustomerSearch]);
  const filteredCustomers = useMemo(() => {
    const ranked = [...matchingCustomers].sort((a, b) => {
      const aName = a.name.toLowerCase();
      const bName = b.name.toLowerCase();
      const aStarts = normalizedCustomerSearch ? aName.startsWith(normalizedCustomerSearch) : false;
      const bStarts = normalizedCustomerSearch ? bName.startsWith(normalizedCustomerSearch) : false;

      if (aStarts !== bStarts) return aStarts ? -1 : 1;
      return a.name.localeCompare(b.name);
    });

    return ranked.slice(0, 8);
  }, [matchingCustomers, normalizedCustomerSearch]);
  useEffect(() => {
    setHighlightedCustomerIndex(-1);
  }, [createForm.customer_name, showCustomerDropdown]);

  const selectCustomer = (customer: CustomerNameOption) => {
    setCreateForm(prev => ({ ...prev, customer_name: customer.name, customer_id: customer.id }));
    setShowCustomerDropdown(false);
    setHighlightedCustomerIndex(-1);
  };

  const handleCustomerKeyDown = (event: React.KeyboardEvent<HTMLInputElement>) => {
    if (event.key === 'ArrowDown') {
      event.preventDefault();
      if (!showCustomerDropdown) {
        setShowCustomerDropdown(true);
        return;
      }
      if (filteredCustomers.length === 0) return;
      setHighlightedCustomerIndex(prev => {
        const next = prev + 1;
        return next >= filteredCustomers.length ? 0 : next;
      });
      return;
    }

    if (event.key === 'ArrowUp') {
      event.preventDefault();
      if (!showCustomerDropdown) {
        setShowCustomerDropdown(true);
        return;
      }
      if (filteredCustomers.length === 0) return;
      setHighlightedCustomerIndex(prev => {
        const next = prev - 1;
        return next < 0 ? filteredCustomers.length - 1 : next;
      });
      return;
    }

    if (event.key === 'Enter' && showCustomerDropdown && highlightedCustomerIndex >= 0) {
      event.preventDefault();
      const customer = filteredCustomers[highlightedCustomerIndex];
      if (customer) selectCustomer(customer);
      return;
    }

    if (event.key === 'Escape') {
      setShowCustomerDropdown(false);
      setHighlightedCustomerIndex(-1);
    }
  };

  const closeCreateModal = () => {
    if (creatingPart) return;
    if (!confirmDiscard()) return;
    onClose();
    // The next opening starts from a blank form.
    setCreateForm(baselineForm);
    setCreateDrawingPdf(null);
    setCreateDrawingInputKey(key => key + 1);
  };

  const handleCreate = async (e: React.FormEvent) => {
    e.preventDefault();
    if (canPublish && createDrawingPdf) {
      const isPdf = createDrawingPdf.type === 'application/pdf' || createDrawingPdf.name.toLowerCase().endsWith('.pdf');
      if (!isPdf) {
        showToast('error', 'Please choose a PDF drawing file');
        return;
      }
    }

    setCreatingPart(true);
    try {
      const { customer_id, ...createFields } = createForm;
      const newPart = await api.createPart(customer_id ? { ...createFields, customer_id } : createFields);

      if (canPublish && createDrawingPdf) {
        try {
          const formData = new FormData();
          formData.append('file', createDrawingPdf);
          formData.append('title', createDrawingPdf.name.replace(/\.pdf$/i, '') || `${newPart.part_number} Drawing`);
          formData.append('document_type', 'drawing');
          formData.append('revision', newPart.revision || createForm.revision || 'A');
          formData.append('part_id', String(newPart.id));
          await api.uploadDocument(formData);
          showToast('success', `Part ${newPart.part_number} created with drawing PDF`);
        } catch (uploadErr: any) {
          showToast(
            'error',
            uploadErr.response?.data?.detail || `Part ${newPart.part_number} was created, but the PDF upload failed`
          );
        }
      } else {
        showToast('success', `Part ${newPart.part_number} created`);
      }

      onClose();
      setCreateForm(baselineForm);
      setCreateDrawingPdf(null);
      setCreateDrawingInputKey(key => key + 1);
      markSaved();
      navigate(`/parts/${newPart.id}`);
    } catch (err: any) {
      showToast('error', err.response?.data?.detail || 'Failed to create part');
    } finally {
      setCreatingPart(false);
    }
  };

  return (
    <Modal open={showCreateModal} onClose={closeCreateModal} size="lg">
      <h3 className="text-lg font-semibold mb-4">New Part</h3>
      <form onSubmit={handleCreate} className="space-y-4">
        <div className="grid grid-cols-2 gap-4">
          <FormField label="Part Number" required>
            {field => (
              <input
                {...field}
                type="text"
                value={createForm.part_number}
                onChange={e => setCreateForm(p => ({ ...p, part_number: e.target.value }))}
                className="input"
                required
                autoFocus
              />
            )}
          </FormField>
          <FormField label="Revision" required>
            {field => (
              <input
                {...field}
                type="text"
                value={createForm.revision}
                onChange={e => setCreateForm(p => ({ ...p, revision: e.target.value }))}
                className="input"
                required
              />
            )}
          </FormField>
        </div>

        <FormField label="Name" required>
          {field => (
            <input
              {...field}
              type="text"
              value={createForm.name}
              onChange={e => setCreateForm(p => ({ ...p, name: e.target.value }))}
              className="input"
              required
            />
          )}
        </FormField>

        <div className="grid grid-cols-2 gap-4">
          <FormField label="Type">
            {field => (
              <select
                {...field}
                value={createForm.part_type}
                onChange={e => setCreateForm(p => ({ ...p, part_type: e.target.value as PartType }))}
                className="input"
              >
                {ENGINEERING_PART_TYPE_OPTIONS.map(option => (
                  <option key={option.value} value={option.value}>
                    {option.label}
                  </option>
                ))}
              </select>
            )}
          </FormField>
          <FormField label="Standard Cost ($)">
            {field => (
              <input
                {...field}
                type="number"
                min="0"
                step="0.01"
                value={createForm.standard_cost}
                onChange={e => setCreateForm(p => ({ ...p, standard_cost: parseFloat(e.target.value) || 0 }))}
                className="input"
              />
            )}
          </FormField>
        </div>

        <FormField label="Description">
          {field => (
            <textarea
              {...field}
              value={createForm.description}
              onChange={e => setCreateForm(p => ({ ...p, description: e.target.value }))}
              className="input"
              rows={2}
            />
          )}
        </FormField>

        <div className="grid grid-cols-2 gap-4">
          <FormField label="Customer" className="relative">
            {field => (
              <>
                <div className="relative">
                  <input
                    {...field}
                    type="text"
                    value={createForm.customer_name}
                    onChange={e => {
                      setCreateForm(p => ({ ...p, customer_name: e.target.value, customer_id: null }));
                      setShowCustomerDropdown(true);
                    }}
                    onFocus={() => setShowCustomerDropdown(true)}
                    onBlur={() => setTimeout(() => setShowCustomerDropdown(false), 200)}
                    onKeyDown={handleCustomerKeyDown}
                    className="input pr-8"
                    placeholder="Select or type customer"
                    role="combobox"
                    aria-expanded={showCustomerDropdown}
                    aria-controls="new-part-customer-results"
                    aria-autocomplete="list"
                  />
                  <ChevronDownIcon
                    className="h-5 w-5 absolute right-2 top-1/2 -translate-y-1/2 text-slate-500 cursor-pointer"
                    onClick={() => setShowCustomerDropdown(!showCustomerDropdown)}
                  />
                </div>
                {showCustomerDropdown && (
                  <div
                    id="new-part-customer-results"
                    className="absolute z-20 w-full mt-1 bg-fd-panel border border-slate-700 rounded-md shadow-lg max-h-48 overflow-y-auto"
                    role="listbox"
                  >
                    {filteredCustomers.length > 0 ? (
                      <>
                        {filteredCustomers.map((customer, index) => (
                          <button
                            key={customer.id}
                            type="button"
                            className={`w-full text-left px-3 py-2 text-sm ${
                              highlightedCustomerIndex === index ? 'bg-cyan-500/10 text-cyan-100' : 'hover:bg-slate-800'
                            }`}
                            onMouseEnter={() => setHighlightedCustomerIndex(index)}
                            onMouseDown={event => {
                              event.preventDefault();
                              selectCustomer(customer);
                            }}
                            role="option"
                            aria-selected={createForm.customer_id === customer.id}
                          >
                            {customer.name}
                          </button>
                        ))}
                        {matchingCustomers.length > filteredCustomers.length && (
                          <div className="px-3 py-2 text-xs text-slate-400 border-t border-slate-700/30">
                            Showing {filteredCustomers.length} of {matchingCustomers.length}. Keep typing to narrow
                            results.
                          </div>
                        )}
                      </>
                    ) : (
                      <div className="px-3 py-2 text-sm text-slate-400">
                        {customerOptions.length === 0 ? 'No customers loaded' : 'No matching customers'}
                      </div>
                    )}
                  </div>
                )}
                {createForm.customer_name.trim() && (
                  <p className="mt-1 text-xs text-slate-500">
                    {createForm.customer_id
                      ? 'Linked to customer record'
                      : 'Free text, not linked: pick from the list to link'}
                  </p>
                )}
              </>
            )}
          </FormField>
          <FormField label="Drawing #">
            {field => (
              <input
                {...field}
                type="text"
                value={createForm.drawing_number}
                onChange={e => setCreateForm(p => ({ ...p, drawing_number: e.target.value }))}
                className="input"
                placeholder="Optional"
              />
            )}
          </FormField>
        </div>

        {canPublish && (
          <FormField label="Drawing PDF">
            {field => (
              <>
                <input
                  {...field}
                  key={createDrawingInputKey}
                  type="file"
                  accept=".pdf,application/pdf"
                  onChange={e => setCreateDrawingPdf(e.target.files?.[0] || null)}
                  className="block w-full text-sm text-slate-300 file:mr-3 file:rounded file:border-0 file:bg-slate-700 file:px-3 file:py-2 file:text-sm file:font-semibold file:text-slate-100 hover:file:bg-slate-600"
                />
                {createDrawingPdf && <p className="mt-1 text-xs text-slate-400">{createDrawingPdf.name}</p>}
              </>
            )}
          </FormField>
        )}

        <FormField label="Flags">
          <div className="flex gap-4">
            <label className="flex items-center gap-2">
              <input
                type="checkbox"
                checked={createForm.is_critical}
                onChange={e => setCreateForm(p => ({ ...p, is_critical: e.target.checked }))}
                className="rounded border-slate-600 text-werco-navy-600"
                aria-label="Critical Characteristic"
              />
              <span className="text-sm">Critical Characteristic</span>
            </label>
            <label className="flex items-center gap-2">
              <input
                type="checkbox"
                checked={createForm.requires_inspection}
                onChange={e => setCreateForm(p => ({ ...p, requires_inspection: e.target.checked }))}
                className="rounded border-slate-600 text-werco-navy-600"
                aria-label="Requires Inspection"
              />
              <span className="text-sm">Requires Inspection</span>
            </label>
          </div>
        </FormField>

        <div className="flex justify-end gap-3 pt-2">
          <button type="button" onClick={closeCreateModal} className="btn-secondary" disabled={creatingPart}>
            Cancel
          </button>
          <button type="submit" className="btn-primary" disabled={creatingPart}>
            {creatingPart ? 'Creating...' : 'Create Part'}
          </button>
        </div>
      </form>
    </Modal>
  );
}

export default NewPartModal;
