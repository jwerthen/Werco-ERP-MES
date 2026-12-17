import React, { useEffect, useState, useCallback } from 'react';
import api from '../services/api';
import { Modal } from '../components/ui/Modal';
import { FormField } from '../components/ui/FormField';
import { ConfirmDialog, EmptyState, ErrorState, useToast } from '../components/ui';
import { PageHeader } from '../components/ui/PageHeader';
import {
  PlusIcon,
  PencilIcon,
  TrashIcon,
  CheckIcon,
  XMarkIcon,
  Squares2X2Icon
} from '@heroicons/react/24/outline';

type EntityType = 'part' | 'work_order' | 'work_center' | 'customer' | 'supplier' | 'inventory' | 'bom';
type FieldType = 'text' | 'number' | 'decimal' | 'date' | 'datetime' | 'boolean' | 'select' | 'multiselect' | 'url' | 'email' | 'textarea';

interface FieldDefinition {
  id: number;
  field_key: string;
  display_name: string;
  description?: string;
  entity_type: EntityType;
  field_type: FieldType;
  is_required: boolean;
  is_active: boolean;
  sort_order: number;
  options?: string[];
  placeholder?: string;
  help_text?: string;
  show_in_list: boolean;
  show_in_filter: boolean;
  field_group?: string;
  created_at: string;
}

const entityTypes: { value: EntityType; label: string }[] = [
  { value: 'part', label: 'Parts' },
  { value: 'work_order', label: 'Work Orders' },
  { value: 'work_center', label: 'Work Centers' },
  { value: 'customer', label: 'Customers' },
  { value: 'supplier', label: 'Suppliers' },
  { value: 'inventory', label: 'Inventory' },
  { value: 'bom', label: 'Bill of Materials' },
];

const fieldTypes: { value: FieldType; label: string }[] = [
  { value: 'text', label: 'Text' },
  { value: 'textarea', label: 'Text Area' },
  { value: 'number', label: 'Number (Integer)' },
  { value: 'decimal', label: 'Decimal' },
  { value: 'date', label: 'Date' },
  { value: 'datetime', label: 'Date & Time' },
  { value: 'boolean', label: 'Yes/No' },
  { value: 'select', label: 'Dropdown (Single)' },
  { value: 'multiselect', label: 'Dropdown (Multiple)' },
  { value: 'url', label: 'URL' },
  { value: 'email', label: 'Email' },
];

export default function CustomFieldsPage() {
  const { showToast } = useToast();
  const [fields, setFields] = useState<FieldDefinition[]>([]);
  const [loading, setLoading] = useState(true);
  const [loadError, setLoadError] = useState(false);
  const [selectedEntityType, setSelectedEntityType] = useState<EntityType | ''>('');
  const [showCreateModal, setShowCreateModal] = useState(false);
  const [editingField, setEditingField] = useState<FieldDefinition | null>(null);
  const [deactivateTarget, setDeactivateTarget] = useState<FieldDefinition | null>(null);
  const [deactivatePending, setDeactivatePending] = useState(false);

  // Form state
  const [formData, setFormData] = useState({
    field_key: '',
    display_name: '',
    description: '',
    entity_type: 'part' as EntityType,
    field_type: 'text' as FieldType,
    is_required: false,
    sort_order: 0,
    options: '',
    placeholder: '',
    help_text: '',
    show_in_list: false,
    show_in_filter: false,
    field_group: ''
  });

  const loadFields = useCallback(async () => {
    setLoading(true);
    setLoadError(false);
    try {
      const data = await api.getCustomFieldDefinitions(selectedEntityType || undefined);
      setFields(data);
    } catch (err) {
      console.error('Failed to load fields:', err);
      setLoadError(true);
    } finally {
      setLoading(false);
    }
  }, [selectedEntityType]);

  useEffect(() => {
    loadFields();
  }, [loadFields]);

  const resetForm = () => {
    setFormData({
      field_key: '',
      display_name: '',
      description: '',
      entity_type: selectedEntityType || 'part',
      field_type: 'text',
      is_required: false,
      sort_order: 0,
      options: '',
      placeholder: '',
      help_text: '',
      show_in_list: false,
      show_in_filter: false,
      field_group: ''
    });
  };

  const openCreateModal = () => {
    resetForm();
    setEditingField(null);
    setShowCreateModal(true);
  };

  const openEditModal = (field: FieldDefinition) => {
    setEditingField(field);
    setFormData({
      field_key: field.field_key,
      display_name: field.display_name,
      description: field.description || '',
      entity_type: field.entity_type,
      field_type: field.field_type,
      is_required: field.is_required,
      sort_order: field.sort_order,
      options: field.options?.join('\n') || '',
      placeholder: field.placeholder || '',
      help_text: field.help_text || '',
      show_in_list: field.show_in_list,
      show_in_filter: field.show_in_filter,
      field_group: field.field_group || ''
    });
    setShowCreateModal(true);
  };

  const handleSubmit = async (e: React.FormEvent) => {
    e.preventDefault();
    
    const payload = {
      ...formData,
      options: formData.options ? formData.options.split('\n').filter(o => o.trim()) : null
    };

    try {
      if (editingField) {
        await api.updateCustomFieldDefinition(editingField.id, payload);
        showToast('success', 'Field updated');
      } else {
        await api.createCustomFieldDefinition(payload);
        showToast('success', 'Field created');
      }
      setShowCreateModal(false);
      loadFields();
    } catch (err: any) {
      showToast('error', err.response?.data?.detail || 'Failed to save field');
    }
  };

  const handleDelete = (field: FieldDefinition) => {
    setDeactivateTarget(field);
  };

  const handleConfirmDeactivate = async () => {
    if (!deactivateTarget || deactivatePending) return;
    setDeactivatePending(true);
    try {
      await api.deleteCustomFieldDefinition(deactivateTarget.id);
      showToast('success', 'Field deactivated');
      loadFields();
    } catch (err: any) {
      showToast('error', err.response?.data?.detail || 'Failed to delete field');
    } finally {
      setDeactivatePending(false);
      setDeactivateTarget(null);
    }
  };

  const groupedFields = fields.reduce((acc, field) => {
    const group = field.field_group || 'General';
    if (!acc[group]) acc[group] = [];
    acc[group].push(field);
    return acc;
  }, {} as Record<string, FieldDefinition[]>);

  if (loading) {
    return (
      <div className="space-y-4">
        <PageHeader title="Custom Fields" />
        <div className="flex items-center justify-center h-64">
          <div className="spinner h-8 w-8" role="status" aria-label="Loading custom fields" />
        </div>
      </div>
    );
  }

  return (
    <div className="space-y-4">
      <PageHeader
        title="Custom Fields"
        actions={
          <button onClick={openCreateModal} className="btn-primary flex items-center">
            <PlusIcon className="h-5 w-5 mr-2" />
            New Field
          </button>
        }
      />

      {/* Entity Type Filter */}
      <div className="card">
        <div className="flex flex-wrap gap-2">
          <button
            onClick={() => setSelectedEntityType('')}
            className={`px-3 py-1.5 rounded-full text-sm font-medium transition-colors ${
              selectedEntityType === ''
                ? 'bg-werco-primary text-white'
                : 'bg-slate-800/50 text-slate-300 hover:bg-gray-200'
            }`}
          >
            All Entities
          </button>
          {entityTypes.map((et) => (
            <button
              key={et.value}
              onClick={() => setSelectedEntityType(et.value)}
              className={`px-3 py-1.5 rounded-full text-sm font-medium transition-colors ${
                selectedEntityType === et.value
                  ? 'bg-werco-primary text-white'
                  : 'bg-slate-800/50 text-slate-300 hover:bg-gray-200'
              }`}
            >
              {et.label}
            </button>
          ))}
        </div>
      </div>

      {/* Fields List */}
      {loadError ? (
        <div className="card">
          <ErrorState
            message="Could not load custom field definitions."
            onRetry={loadFields}
          />
        </div>
      ) : Object.entries(groupedFields).length > 0 ? (
        Object.entries(groupedFields).map(([group, groupFields]) => (
          <div key={group} className="card">
            <h2 className="text-lg font-semibold mb-4">{group}</h2>
            <div className="overflow-x-auto">
              <table className="min-w-full divide-y divide-slate-700">
                <thead className="bg-slate-800">
                  <tr>
                    <th className="px-3 py-2 text-left text-xs font-medium text-slate-400 uppercase">Field</th>
                    <th className="px-3 py-2 text-left text-xs font-medium text-slate-400 uppercase">Entity</th>
                    <th className="px-3 py-2 text-left text-xs font-medium text-slate-400 uppercase">Type</th>
                    <th className="px-3 py-2 text-center text-xs font-medium text-slate-400 uppercase">Required</th>
                    <th className="px-3 py-2 text-center text-xs font-medium text-slate-400 uppercase">List</th>
                    <th className="px-3 py-2 text-center text-xs font-medium text-slate-400 uppercase">Filter</th>
                    <th className="px-3 py-2 text-right text-xs font-medium text-slate-400 uppercase">Actions</th>
                  </tr>
                </thead>
                <tbody className="bg-fd-panel divide-y divide-slate-700">
                  {groupFields.map((field) => (
                    <tr key={field.id} className={!field.is_active ? 'opacity-50' : ''}>
                      <td className="px-3 py-2">
                        <div className="font-medium">{field.display_name}</div>
                        <div className="text-sm text-slate-400">{field.field_key}</div>
                        {field.description && (
                          <div className="text-xs text-slate-400 mt-1">{field.description}</div>
                        )}
                      </td>
                      <td className="px-3 py-2">
                        <span className="inline-flex px-2 py-1 rounded bg-slate-800/50 text-slate-300 text-xs">
                          {entityTypes.find(e => e.value === field.entity_type)?.label}
                        </span>
                      </td>
                      <td className="px-3 py-2 text-sm">
                        {fieldTypes.find(f => f.value === field.field_type)?.label}
                        {field.options && field.options.length > 0 && (
                          <div className="text-xs text-slate-400">{field.options.length} options</div>
                        )}
                      </td>
                      <td className="px-3 py-2 text-center">
                        {field.is_required && <CheckIcon className="h-5 w-5 text-green-500 mx-auto" />}
                      </td>
                      <td className="px-3 py-2 text-center">
                        {field.show_in_list && <CheckIcon className="h-5 w-5 text-green-500 mx-auto" />}
                      </td>
                      <td className="px-3 py-2 text-center">
                        {field.show_in_filter && <CheckIcon className="h-5 w-5 text-green-500 mx-auto" />}
                      </td>
                      <td className="px-3 py-2 text-right">
                        <button
                          onClick={() => openEditModal(field)}
                          className="text-slate-400 hover:text-werco-primary mr-2"
                        >
                          <PencilIcon className="h-5 w-5" />
                        </button>
                        <button
                          onClick={() => handleDelete(field)}
                          className="text-slate-400 hover:text-red-500"
                        >
                          <TrashIcon className="h-5 w-5" />
                        </button>
                      </td>
                    </tr>
                  ))}
                </tbody>
              </table>
            </div>
          </div>
        ))
      ) : (
        <div className="card">
          <EmptyState
            icon={Squares2X2Icon}
            title="No custom fields defined yet"
            description="Custom fields let you capture extra data on parts, work orders, and more."
            action={{ label: 'Create Your First Custom Field', onClick: openCreateModal }}
          />
        </div>
      )}

      {/* Create/Edit Modal */}
      <Modal
        open={showCreateModal}
        onClose={() => setShowCreateModal(false)}
        size="2xl"
        closeOnBackdrop={false}
        padded={false}
      >
            <div className="p-6">
              <div className="flex justify-between items-center mb-6">
                <h2 className="text-xl font-semibold">
                  {editingField ? 'Edit Field' : 'New Custom Field'}
                </h2>
                <button onClick={() => setShowCreateModal(false)} className="text-slate-400 hover:text-slate-400">
                  <XMarkIcon className="h-6 w-6" />
                </button>
              </div>

              <form onSubmit={handleSubmit} className="space-y-4">
                <div className="grid grid-cols-2 gap-4">
                  <FormField label="Field Key (unique identifier)" required>
                    {(field) => (
                      <input
                        {...field}
                        type="text"
                        value={formData.field_key}
                        onChange={(e) => setFormData({ ...formData, field_key: e.target.value.toLowerCase().replace(/\s+/g, '_') })}
                        className="input"
                        placeholder="customer_po_number"
                        required
                        disabled={!!editingField}
                      />
                    )}
                  </FormField>
                  <FormField label="Display Name" required>
                    {(field) => (
                      <input
                        {...field}
                        type="text"
                        value={formData.display_name}
                        onChange={(e) => setFormData({ ...formData, display_name: e.target.value })}
                        className="input"
                        placeholder="Customer PO Number"
                        required
                      />
                    )}
                  </FormField>
                </div>

                <FormField label="Description">
                  {(field) => (
                    <input
                      {...field}
                      type="text"
                      value={formData.description}
                      onChange={(e) => setFormData({ ...formData, description: e.target.value })}
                      className="input"
                      placeholder="Optional description"
                    />
                  )}
                </FormField>

                <div className="grid grid-cols-2 gap-4">
                  <FormField label="Entity Type">
                    {(field) => (
                      <select
                        {...field}
                        value={formData.entity_type}
                        onChange={(e) => setFormData({ ...formData, entity_type: e.target.value as EntityType })}
                        className="input"
                        disabled={!!editingField}
                      >
                        {entityTypes.map((et) => (
                          <option key={et.value} value={et.value}>{et.label}</option>
                        ))}
                      </select>
                    )}
                  </FormField>
                  <FormField label="Field Type">
                    {(field) => (
                      <select
                        {...field}
                        value={formData.field_type}
                        onChange={(e) => setFormData({ ...formData, field_type: e.target.value as FieldType })}
                        className="input"
                      >
                        {fieldTypes.map((ft) => (
                          <option key={ft.value} value={ft.value}>{ft.label}</option>
                        ))}
                      </select>
                    )}
                  </FormField>
                </div>

                {(formData.field_type === 'select' || formData.field_type === 'multiselect') && (
                  <FormField label="Options (one per line)">
                    {(field) => (
                      <textarea
                        {...field}
                        value={formData.options}
                        onChange={(e) => setFormData({ ...formData, options: e.target.value })}
                        className="input"
                        rows={4}
                        placeholder="Option 1&#10;Option 2&#10;Option 3"
                      />
                    )}
                  </FormField>
                )}

                <div className="grid grid-cols-2 gap-4">
                  <FormField label="Placeholder">
                    {(field) => (
                      <input
                        {...field}
                        type="text"
                        value={formData.placeholder}
                        onChange={(e) => setFormData({ ...formData, placeholder: e.target.value })}
                        className="input"
                        placeholder="Enter value..."
                      />
                    )}
                  </FormField>
                  <FormField label="Field Group">
                    {(field) => (
                      <input
                        {...field}
                        type="text"
                        value={formData.field_group}
                        onChange={(e) => setFormData({ ...formData, field_group: e.target.value })}
                        className="input"
                        placeholder="General"
                      />
                    )}
                  </FormField>
                </div>

                <FormField label="Help Text">
                  {(field) => (
                    <input
                      {...field}
                      type="text"
                      value={formData.help_text}
                      onChange={(e) => setFormData({ ...formData, help_text: e.target.value })}
                      className="input"
                      placeholder="Additional instructions for users"
                    />
                  )}
                </FormField>

                <div className="grid grid-cols-2 gap-4">
                  <FormField label="Sort Order">
                    {(field) => (
                      <input
                        {...field}
                        type="number"
                        value={formData.sort_order}
                        onChange={(e) => setFormData({ ...formData, sort_order: parseInt(e.target.value) })}
                        className="input"
                      />
                    )}
                  </FormField>
                </div>

                <div className="flex flex-wrap gap-6">
                  <label className="flex items-center">
                    <input
                      type="checkbox"
                      checked={formData.is_required}
                      onChange={(e) => setFormData({ ...formData, is_required: e.target.checked })}
                      className="mr-2"
                      aria-label="Required"
                    />
                    <span className="text-sm">Required</span>
                  </label>
                  <label className="flex items-center">
                    <input
                      type="checkbox"
                      checked={formData.show_in_list}
                      onChange={(e) => setFormData({ ...formData, show_in_list: e.target.checked })}
                      className="mr-2"
                      aria-label="Show in List View"
                    />
                    <span className="text-sm">Show in List View</span>
                  </label>
                  <label className="flex items-center">
                    <input
                      type="checkbox"
                      checked={formData.show_in_filter}
                      onChange={(e) => setFormData({ ...formData, show_in_filter: e.target.checked })}
                      className="mr-2"
                      aria-label="Enable Filtering"
                    />
                    <span className="text-sm">Enable Filtering</span>
                  </label>
                </div>

                <div className="flex justify-end gap-3 pt-4">
                  <button type="button" onClick={() => setShowCreateModal(false)} className="btn-secondary">
                    Cancel
                  </button>
                  <button type="submit" className="btn-primary">
                    {editingField ? 'Update Field' : 'Create Field'}
                  </button>
                </div>
              </form>
            </div>
      </Modal>

      {/* Deactivate field confirm (reversible status change, not a hard delete) */}
      <ConfirmDialog
        open={deactivateTarget !== null}
        title="Deactivate Field"
        message={deactivateTarget ? `Deactivate field "${deactivateTarget.display_name}"?` : ''}
        confirmLabel="Deactivate"
        pending={deactivatePending}
        variant="warning"
        onConfirm={handleConfirmDeactivate}
        onCancel={() => {
          if (!deactivatePending) setDeactivateTarget(null);
        }}
      />
    </div>
  );
}
