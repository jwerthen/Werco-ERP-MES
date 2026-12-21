import React, { useCallback, useEffect, useId, useMemo, useRef, useState } from 'react';
import { Link, useSearchParams } from 'react-router-dom';
import api from '../services/api';
import { Part, PartType } from '../types';
import { MATERIAL_SUPPLY_PART_TYPE_OPTIONS } from '../utils/catalogGroups';
import { partTypeColors } from '../types/engineering';
import { StatusBadge } from '../components/ui/StatusBadge';
import { PageHeader } from '../components/ui/PageHeader';
import { useToast } from '../components/ui/Toast';
import { Modal } from '../components/ui/Modal';
import {
  Button,
  ConfirmDialog,
  DataTable,
  DataTableColumn,
  FormField,
  MobileDataCard,
} from '../components/ui';
import RenumberPartDialog from '../components/parts/RenumberPartDialog';
import PartActivationDialog from '../components/parts/PartActivationDialog';
import CombineInventoryDialog from '../components/inventory/CombineInventoryDialog';
import { useAuth } from '../context/AuthContext';
import { hasPermission } from '../utils/permissions';
import useUnsavedChanges from '../hooks/useUnsavedChanges';
import { useDebouncedValue } from '../hooks/useDebouncedValue';
import {
  ArrowUpTrayIcon,
  ChartBarIcon,
  CubeIcon,
  MagnifyingGlassIcon,
  PencilIcon,
  PlusIcon,
  TrashIcon,
  XMarkIcon,
} from '@heroicons/react/24/outline';

type MaterialForm = {
  part_number: string;
  name: string;
  part_type: PartType;
  unit_of_measure: string;
  description: string;
  standard_cost: number;
  requires_inspection: boolean;
  /**
   * EDIT-ONLY, and `undefined` whenever it is unknown. Never on BLANK_FORM: the
   * server's PartCreate drops the key, so a create-mode checkbox would silently do
   * nothing. On edit it is the LOADED value, never a default — undefined when the
   * row carries no boolean (an API that predates the column), and then the checkbox
   * is hidden and the key is never sent.
   */
  customer_supplied?: boolean;
  version?: number;
};

const BLANK_FORM: MaterialForm = {
  part_number: '',
  name: '',
  part_type: 'raw_material',
  unit_of_measure: 'each',
  description: '',
  standard_cost: 0,
  requires_inspection: true,
};

const UOM_OPTIONS = [
  { value: 'each', label: 'Each' },
  { value: 'sheets', label: 'Sheets' },
  { value: 'feet', label: 'Feet' },
  { value: 'inches', label: 'Inches' },
  { value: 'pounds', label: 'Pounds' },
  { value: 'kilograms', label: 'Kilograms' },
  { value: 'gallons', label: 'Gallons' },
  { value: 'liters', label: 'Liters' },
];

const typeLabel = (partType: string) => (
  MATERIAL_SUPPLY_PART_TYPE_OPTIONS.find(option => option.value === partType)?.label || partType.replace('_', ' ')
);

const CUSTOMER_SUPPLIED_HELP = 'The customer furnishes this item, so MRP will not plan purchases or work orders for it.';

/** Read-only marker on a list row. Rendered only for a real `true`, never for an unknown value. */
function CustomerSuppliedChip() {
  return (
    <span
      className="ml-2 inline-block whitespace-nowrap rounded-sm border border-fd-cyan/50 bg-fd-cyan/10 px-1.5 py-0.5 align-middle font-mono text-[10px] uppercase tracking-wider text-fd-cyan"
      title={CUSTOMER_SUPPLIED_HELP}
    >
      Customer-supplied
    </span>
  );
}

export default function MaterialsPage() {
  const { showToast } = useToast();
  const importInputRef = useRef<HTMLInputElement | null>(null);

  const [materials, setMaterials] = useState<Part[]>([]);
  const [loading, setLoading] = useState(true);
  const [loadError, setLoadError] = useState(false);
  // Free-text search stays local state; only the debounced VALUE gates the fetch
  // (debouncing the whole load callback made type-filter changes eat the delay).
  const [search, setSearch] = useState('');
  const debouncedSearch = useDebouncedValue(search.trim(), 250);

  // Structured filters live in the URL (the ProcessSheets idiom) so a filtered
  // view survives reload and can be shared. Absent params = defaults (clean URL).
  const [searchParams, setSearchParams] = useSearchParams();
  const typeFilter = searchParams.get('type') ?? '';
  const statusFilter = searchParams.get('status') ?? '';
  // '' (default) = active only, 'inactive' = retired only, 'all' = both.
  //
  // This is a SERVER-side view, not another client filter, and that is the whole
  // point of it. `GET /materials/` defaults `active_only=true`, so before this
  // existed an inactive material was never in the response at all -- which made the
  // "Obsolete" status option below unreachable, because the deactivate verb writes
  // `is_active=false` and `status='obsolete'` TOGETHER.
  //
  // Why it had to ship WITH the Combine feature: `POST /parts/{id}/deactivate` and
  // the combine's `deactivate_source` both retire a part deliberately, and
  // `POST /parts/{id}/restore` now returns a deleted part to its PRE-DELETE activity
  // rather than forcing it active (invariant 3 -- "a restore returns the RECORD, not
  // the permission"). A restrictive restore obliges shipping the screen that undoes
  // it: without this view a retired SKU is invisible in every list, and the only way
  // to switch it back on is calling the API by hand. The Vendors page's
  // Active/Inactive/Deleted switch is the same obligation, met the same way.
  const activityFilter = searchParams.get('activity') ?? '';

  const setFilterParam = (key: string, value: string) => {
    const next = new URLSearchParams(searchParams);
    if (value) {
      next.set(key, value);
    } else {
      next.delete(key);
    }
    setSearchParams(next);
  };
  const setTypeFilter = (value: string) => setFilterParam('type', value);
  const setStatusFilter = (value: string) => setFilterParam('status', value);
  const setActivityFilter = (value: string) => setFilterParam('activity', value);
  // Clear must drop every param in ONE update — sequential setFilterParam calls
  // would each copy the same stale searchParams and lose all but the last deletion.
  const clearFilters = () => {
    setSearch('');
    const next = new URLSearchParams(searchParams);
    next.delete('type');
    next.delete('status');
    next.delete('activity');
    setSearchParams(next);
  };

  const [showModal, setShowModal] = useState(false);
  const [editingMaterial, setEditingMaterial] = useState<Part | null>(null);
  const [saving, setSaving] = useState(false);
  const [deleteTarget, setDeleteTarget] = useState<Part | null>(null);
  const [deletePending, setDeletePending] = useState(false);
  const { user } = useAuth();
  const canViewPriceHistory = hasPermission(user?.role, 'purchasing:view') || !!user?.is_superuser;
  // Deliberately NARROWER than parts:edit (which reaches supervisor). Mirrors
  // require_role([ADMIN, MANAGER]) on POST /parts/{id}/renumber, so a hidden
  // control and a refused call agree.
  const canRenumber = hasPermission(user?.role, 'parts:renumber') || !!user?.is_superuser;
  // Folding two SKUs together. Its own key, deliberately narrower than
  // `inventory:adjust` (which reaches supervisor) — see utils/permissions.ts.
  const canCombine = hasPermission(user?.role, 'inventory:combine') || !!user?.is_superuser;
  // Activate / deactivate has NO permission key, and borrowing one that means
  // something else is how a hidden button and a refused call drift apart. The
  // endpoints are require_role([ADMIN, MANAGER]) — which also admits
  // platform_admin and superusers — so the roles are named directly here, the
  // same idiom Inventory.tsx uses for Receive.
  const canActivate =
    (!!user && ['platform_admin', 'admin', 'manager'].includes(user.role)) || !!user?.is_superuser;
  const [renumberTarget, setRenumberTarget] = useState<Part | null>(null);
  const [combineSource, setCombineSource] = useState<Part | null>(null);
  /**
   * An UNFILTERED catalog for the combine pickers.
   *
   * `materials` is the page's filtered view — a type filter, a status filter and
   * a search box all narrow it. Handing that to the target picker is a silent
   * dead end: the whole premise of a combine is that the two numbers look
   * nothing alike (`.0625-60X144-304SS` vs `SH-A240-304-0.0625-60X144-2B`), so
   * the number you are folding ONTO is exactly the one a filter is likeliest to
   * be hiding, and a picker that simply does not offer it gives the operator no
   * way to tell that from "it does not exist". Loaded lazily, only when the
   * dialog is opened, and never re-fetched while it stays open.
   *
   * RE-FETCHED ON EVERY OPEN, and that is the fix for a real bug: this used to
   * read `if (combineSource === null || combineCatalog !== null) return`, which
   * fetched once and then cached for the lifetime of the page. A combine is
   * PRECISELY the action that invalidates this list — it drains the source to
   * zero and can flip it inactive — so the second open of the dialog offered a
   * catalog describing the shop as it was before the first combine, with the
   * just-retired number still sitting there as a plausible pick. The previous
   * catalog is deliberately NOT cleared on close: the dialog falls back to the
   * page's filtered list when this is null, so blanking it would downgrade the
   * pickers for the moment the re-read is in flight. Stale-then-correct beats
   * narrow-then-correct here.
   */
  const [combineCatalog, setCombineCatalog] = useState<Part[] | null>(null);
  const [activationTarget, setActivationTarget] = useState<Part | null>(null);
  const [form, setForm] = useState<MaterialForm>(BLANK_FORM);
  const [initialForm, setInitialForm] = useState<MaterialForm>(BLANK_FORM);
  const [nearDuplicates, setNearDuplicates] = useState<Array<{ part_id: number; part_number: string; name: string; score: number }>>([]);
  const [fuzzyMatches, setFuzzyMatches] = useState<Array<{ part_id: number; part_number: string; name: string; score: number }>>([]);
  const [builderOpen, setBuilderOpen] = useState(false);
  const [builder, setBuilder] = useState({
    stock_form: 'sheet',
    alloy: '',
    thickness: '',
    width: '',
    length: '',
    size: '',
    finish: '',
  });
  const [buildingSku, setBuildingSku] = useState(false);
  const debouncedPartNumber = useDebouncedValue(form.part_number.trim(), 250);
  const debouncedName = useDebouncedValue(form.name.trim(), 250);
  const customerSuppliedHelpId = useId();
  // Edit mode only, and only when the row carried a real boolean. Create never shows
  // it (PartCreate drops the key), and an unknown value is not shown as "off".
  const showCustomerSupplied = editingMaterial !== null && typeof initialForm.customer_supplied === 'boolean';

  const isFormDirty = useMemo(
    () => showModal && JSON.stringify(form) !== JSON.stringify(initialForm),
    [showModal, form, initialForm]
  );
  const { confirmDiscard } = useUnsavedChanges(isFormDirty);

  // Stale-response guard: typeFilter changes fire immediately while a debounced
  // search load may still be in flight, so only the LATEST request may commit.
  const loadRequestRef = useRef(0);

  const loadMaterials = useCallback(async () => {
    const requestId = loadRequestRef.current + 1;
    loadRequestRef.current = requestId;
    try {
      setLoading(true);
      setLoadError(false);
      const params: any = {};
      if (typeFilter) params.part_type = typeFilter;
      if (debouncedSearch) params.search = debouncedSearch;
      // Only widened when asked. The endpoint's own default is active_only=true, so
      // the untouched page behaves exactly as it always did.
      if (activityFilter) params.active_only = false;
      const data = await api.getMaterials(params);
      if (requestId !== loadRequestRef.current) return;
      setMaterials(data);
    } catch {
      if (requestId !== loadRequestRef.current) return;
      setLoadError(true);
      showToast('error', 'Failed to load materials and supplies');
    } finally {
      if (requestId !== loadRequestRef.current) return;
      setLoading(false);
    }
  }, [activityFilter, debouncedSearch, showToast, typeFilter]);

  // Keyed on the filter INPUTS, not the callback identity: a type-filter change
  // reloads immediately (no debounce), and nothing else — e.g. a showToast
  // identity change — can re-fire the load.
  useEffect(() => {
    loadMaterials();
  }, [activityFilter, debouncedSearch, typeFilter]);

  useEffect(() => {
    if (!debouncedSearch) {
      setFuzzyMatches([]);
      return;
    }
    let cancelled = false;
    api.matchMaterialSku?.(debouncedSearch)
      ?.then(result => {
        if (!cancelled) setFuzzyMatches(result.matches || []);
      })
      .catch(() => {
        if (!cancelled) setFuzzyMatches([]);
      });
    return () => {
      cancelled = true;
    };
  }, [debouncedSearch]);

  useEffect(() => {
    if (!showModal || !debouncedPartNumber) {
      setNearDuplicates([]);
      return;
    }
    let cancelled = false;
    api.getMaterialNearDuplicates?.({
      part_number: debouncedPartNumber,
      name: debouncedName,
      exclude_id: editingMaterial?.id,
    })
      ?.then(result => {
        if (!cancelled) setNearDuplicates(result.matches || []);
      })
      .catch(() => {
        if (!cancelled) setNearDuplicates([]);
      });
    return () => {
      cancelled = true;
    };
  }, [debouncedName, debouncedPartNumber, editingMaterial?.id, showModal]);

  const applySkuBuilder = async () => {
    setBuildingSku(true);
    try {
      const built = await api.buildMaterialSku(builder);
      setForm(prev => ({
        ...prev,
        part_number: built.part_number,
        name: built.name,
        part_type: built.part_type as PartType,
        unit_of_measure: built.unit_of_measure,
        description: built.description,
      }));
      setNearDuplicates(built.near_duplicates || []);
    } catch (err: any) {
      showToast('error', err.response?.data?.detail || 'Could not build a SKU from those fields');
    } finally {
      setBuildingSku(false);
    }
  };

  // Keyed on the dialog OPENING only. `combineCatalog` is deliberately not a
  // dependency: including it would re-run this effect on its own `setState` and
  // loop. `combineSource` is a state value, so it is identity-stable while the
  // dialog stays open — one read per open, not one per render.
  useEffect(() => {
    if (combineSource === null) return;
    let cancelled = false;
    api
      // `active_only: false` on purpose. A SOURCE is very often a SKU somebody has
      // already retired — that is what a recut leaves behind — and an active-only
      // catalog would make exactly those un-foldable. The dialog shows each side's
      // status, and the server refuses whatever it should refuse.
      .getMaterials({ active_only: false })
      .then(rows => {
        if (!cancelled) setCombineCatalog(rows);
      })
      .catch(() => {
        // Whatever was last read is left in place on purpose: the dialog falls
        // back to the page's filtered list when this is null, so a failed
        // catalog read degrades the pickers rather than emptying them, and the
        // next open retries.
      });
    return () => {
      cancelled = true;
    };
  }, [combineSource]);

  const visibleMaterials = useMemo(() => {
    // 'inactive' narrows the widened response back down to the retired rows; 'all'
    // keeps both. The server has already applied the widening, so this only ever
    // subtracts from what came back.
    let rows = activityFilter === 'inactive' ? materials.filter(material => !material.is_active) : materials;
    if (statusFilter) rows = rows.filter(material => material.status === statusFilter);
    return rows;
  }, [activityFilter, materials, statusFilter]);

  const stats = useMemo(() => ({
    total: materials.length,
    active: materials.filter(material => material.status === 'active').length,
    raw: materials.filter(material => material.part_type === 'raw_material').length,
    hardware: materials.filter(material => material.part_type === 'hardware').length,
  }), [materials]);

  const openCreate = () => {
    setEditingMaterial(null);
    setForm(BLANK_FORM);
    setInitialForm(BLANK_FORM);
    setShowModal(true);
  };

  const openEdit = (material: Part) => {
    setEditingMaterial(material);
    const next: MaterialForm = {
      part_number: material.part_number,
      name: material.name,
      part_type: material.part_type,
      unit_of_measure: material.unit_of_measure || 'each',
      description: material.description || '',
      standard_cost: Number(material.standard_cost || 0),
      requires_inspection: material.requires_inspection,
      customer_supplied: typeof material.customer_supplied === 'boolean' ? material.customer_supplied : undefined,
      version: material.version || 0,
    };
    setForm(next);
    setInitialForm(next);
    setShowModal(true);
  };

  const closeModal = () => {
    if (saving) return;
    setShowModal(false);
    setEditingMaterial(null);
    setForm(BLANK_FORM);
    setInitialForm(BLANK_FORM);
  };

  // Cancel/Close gate: prompt before discarding unsaved edits. The successful
  // submit path calls closeModal() directly (never this), so saving never prompts.
  const requestCloseModal = () => {
    if (saving) return;
    if (!confirmDiscard()) return;
    closeModal();
  };

  const handleSubmit = async (event: React.FormEvent) => {
    event.preventDefault();
    // Pulled out of the create spread below: the server's PartCreate would drop it
    // anyway, and the create payload should not even appear to carry it.
    const { customer_supplied: customerSupplied, ...createFields } = form;
    setSaving(true);
    try {
      if (editingMaterial) {
        // Send ONLY the fields this modal actually edits.
        //
        // `revision` and `is_critical` are deliberately ABSENT. They are CREATE
        // defaults, and `PartUpdate` is a blind setattr over `exclude_unset`, so
        // shipping them on an edit reset every material's revision to 'A' and cleared
        // its critical-characteristic flag — on a plain name or description save.
        // Neither field renders anywhere on this screen, so the loss was invisible
        // before and after, and both are AS9100D traceability data (invariant 5).
        // Non-'A' revisions and set critical flags reach material rows legitimately
        // via the CSV importer, POST /parts/{id}/revision, and PartEdit.
        //
        // `part_number` is absent for a different reason: the Item Number input is
        // disabled while editing, so sending it is meaningless today (the backend
        // drops it) — and leaving it out keeps this payload from silently becoming a
        // rename channel the day `part_number` becomes settable on PartUpdate.
        // Listed explicitly rather than spread-minus-omit: on a blind-setattr endpoint
        // an allowlist is the safe direction, so a field added to the form later has to
        // be named here before it can reach the update.
        //
        // `customer_supplied` is sent ONLY when the operator changed it from the value
        // the form opened with, and only as a real boolean (`null` is a 422). The list
        // row this form was opened from can be stale -- the flag may have been set
        // through the API or PartEdit since -- so re-sending the loaded value on a
        // plain name save would quietly turn MRP planning back on for a part the
        // customer furnishes. Unchanged means absent, and absent means "leave it".
        const customerSuppliedChanged =
          typeof customerSupplied === 'boolean' && customerSupplied !== initialForm.customer_supplied;
        const updated = await api.updateMaterial(editingMaterial.id, {
          version: form.version ?? 0,
          name: form.name,
          part_type: form.part_type,
          unit_of_measure: form.unit_of_measure,
          description: form.description,
          standard_cost: form.standard_cost,
          requires_inspection: form.requires_inspection,
          ...(customerSuppliedChanged ? { customer_supplied: customerSupplied } : {}),
        });
        setMaterials(prev => prev.map(material => material.id === updated.id ? updated : material));
        showToast('success', `Updated ${updated.part_number}`);
      } else {
        const created = await api.createMaterial({ ...createFields, revision: 'A', is_critical: false });
        setMaterials(prev => [created, ...prev].sort((a, b) => a.part_number.localeCompare(b.part_number)));
        showToast('success', `Created ${created.part_number}`);
      }
      closeModal();
    } catch (err: any) {
      showToast('error', err.response?.data?.detail || 'Failed to save material');
    } finally {
      setSaving(false);
    }
  };

  const handleDelete = (material: Part) => {
    setDeleteTarget(material);
  };

  const handleConfirmDelete = async () => {
    if (!deleteTarget || deletePending) return;
    setDeletePending(true);
    try {
      await api.deleteMaterial(deleteTarget.id);
      setMaterials(prev => prev.filter(item => item.id !== deleteTarget.id));
      showToast('success', `Deleted ${deleteTarget.part_number}`);
    } catch (err: any) {
      showToast('error', err.response?.data?.detail || 'Failed to delete material');
    } finally {
      setDeletePending(false);
      setDeleteTarget(null);
    }
  };

  const handleImport = async (event: React.ChangeEvent<HTMLInputElement>) => {
    const file = event.target.files?.[0];
    if (!file) return;
    try {
      const result = await api.importMaterialsCsv(file);
      await loadMaterials();
      const imported = result.imported_count || 0;
      const skipped = result.skipped_count || 0;
      showToast('success', `Imported ${imported} item${imported === 1 ? '' : 's'}${skipped ? `, skipped ${skipped}` : ''}`);
    } catch (err: any) {
      showToast('error', err.response?.data?.detail || 'Failed to import materials CSV');
    } finally {
      event.target.value = '';
    }
  };

  const columns = useMemo<Array<DataTableColumn<Part>>>(() => [
    {
      key: 'part_number',
      header: 'Item #',
      sortable: true,
      accessor: material => material.part_number,
      render: material => <span className="font-medium text-werco-navy-600">{material.part_number}</span>,
    },
    {
      key: 'name',
      header: 'Name',
      sortable: true,
      accessor: material => material.name,
      csv: material => material.description ? `${material.name} — ${material.description}` : material.name,
      render: material => (
        <div>
          <div className="text-sm text-fd-ink">
            {material.name}
            {material.customer_supplied === true && <CustomerSuppliedChip />}
          </div>
          {material.description && <div className="text-xs text-slate-500 line-clamp-1">{material.description}</div>}
        </div>
      ),
    },
    {
      key: 'part_type',
      header: 'Type',
      sortable: true,
      accessor: material => typeLabel(material.part_type),
      render: material => (
        <span className={`inline-flex px-2 py-0.5 rounded text-xs font-medium ${partTypeColors[material.part_type]}`}>
          {typeLabel(material.part_type)}
        </span>
      ),
    },
    {
      key: 'unit_of_measure',
      header: 'UOM',
      sortable: true,
      className: 'text-slate-300',
      accessor: material => material.unit_of_measure ?? '',
    },
    {
      key: 'standard_cost',
      header: 'Cost',
      sortable: true,
      align: 'right',
      accessor: material => Number(material.standard_cost || 0),
      csv: material => Number(material.standard_cost || 0).toFixed(2),
      render: material => `$${Number(material.standard_cost || 0).toFixed(2)}`,
    },
    {
      key: 'requires_inspection',
      header: 'Inspection',
      sortable: true,
      align: 'center',
      className: 'text-slate-300',
      accessor: material => (material.requires_inspection ? 'Required' : 'Not required'),
    },
    {
      key: 'status',
      header: 'Status',
      sortable: true,
      align: 'center',
      accessor: material => material.status,
      render: material => <StatusBadge status={material.status} />,
    },
    {
      key: 'actions',
      header: '',
      align: 'right',
      render: material => (
        <div className="flex items-center justify-end gap-2">
          {canViewPriceHistory && (
            <Link
              to={`/purchasing/price-history?part=${material.id}`}
              onClick={event => event.stopPropagation()}
              className="rounded-lg p-1.5 text-slate-500 hover:bg-slate-800 hover:text-slate-200"
              title={`Price history for ${material.part_number}`}
              aria-label={`Price history for ${material.part_number}`}
            >
              <ChartBarIcon className="h-4 w-4" />
            </Link>
          )}
          <button
            type="button"
            onClick={event => { event.stopPropagation(); openEdit(material); }}
            className="rounded-lg p-1.5 text-slate-500 hover:bg-slate-800 hover:text-slate-200"
            title={`Edit ${material.part_number}`}
            aria-label={`Edit ${material.part_number}`}
          >
            <PencilIcon className="h-4 w-4" />
          </button>
          <button
            type="button"
            onClick={event => { event.stopPropagation(); handleDelete(material); }}
            className="rounded-lg p-1.5 text-slate-500 hover:bg-red-500/10 hover:text-red-400"
            title={`Delete ${material.part_number}`}
            aria-label={`Delete ${material.part_number}`}
          >
            <TrashIcon className="h-4 w-4" />
          </button>
        </div>
      ),
    },
  ], [canViewPriceHistory]);

  const renderMobileCard = useCallback((material: Part) => (
    <MobileDataCard
      title={material.part_number}
      subtitle={material.name}
      badge={<StatusBadge status={material.status} />}
      onClick={() => openEdit(material)}
      fields={[
        {
          label: 'Type',
          value: (
            <span className={`inline-flex px-2 py-0.5 rounded text-xs font-medium ${partTypeColors[material.part_type]}`}>
              {typeLabel(material.part_type)}
            </span>
          ),
        },
        { label: 'UOM', value: material.unit_of_measure || '—' },
        { label: 'Cost', value: `$${Number(material.standard_cost || 0).toFixed(2)}` },
        { label: 'Inspection', value: material.requires_inspection ? 'Required' : 'Not required' },
        ...(material.customer_supplied === true ? [{ label: 'Customer-supplied', value: 'Yes' }] : []),
        ...(material.description ? [{ label: 'Description', value: material.description, fullWidth: true }] : []),
      ]}
      actions={(
        <>
          {canViewPriceHistory && (
            <Link
              to={`/purchasing/price-history?part=${material.id}`}
              onClick={event => event.stopPropagation()}
              className="rounded-lg p-1.5 text-slate-500 hover:bg-slate-800 hover:text-slate-200"
              aria-label={`Price history for ${material.part_number}`}
            >
              <ChartBarIcon className="h-4 w-4" />
            </Link>
          )}
          <button
            type="button"
            onClick={event => { event.stopPropagation(); openEdit(material); }}
            className="rounded-lg p-1.5 text-slate-500 hover:bg-slate-800 hover:text-slate-200"
            aria-label={`Edit ${material.part_number}`}
          >
            <PencilIcon className="h-4 w-4" />
          </button>
          <button
            type="button"
            onClick={event => { event.stopPropagation(); handleDelete(material); }}
            className="rounded-lg p-1.5 text-slate-500 hover:bg-red-500/10 hover:text-red-400"
            aria-label={`Delete ${material.part_number}`}
          >
            <TrashIcon className="h-4 w-4" />
          </button>
        </>
      )}
    />
  ), [canViewPriceHistory]);

  const hasFilters = Boolean(search || typeFilter || statusFilter || activityFilter);

  return (
    <div className="space-y-4">
      <PageHeader
        title="Materials & Supplies"
        description={`${stats.total} items · ${stats.active} active · ${stats.raw} raw material · ${stats.hardware} hardware`}
        actions={
          <>
            {canViewPriceHistory && (
              <Link to="/purchasing/price-history" className="btn-secondary flex items-center gap-2">
                <ChartBarIcon className="h-4 w-4" />
                Price history
              </Link>
            )}
            <input ref={importInputRef} type="file" accept=".csv" className="hidden" onChange={handleImport} aria-label="Import materials from CSV file" />
            <button type="button" onClick={() => importInputRef.current?.click()} className="btn-secondary flex items-center gap-2">
              <ArrowUpTrayIcon className="h-4 w-4" />
              Import CSV
            </button>
            <button type="button" onClick={openCreate} className="btn-primary flex items-center gap-2">
              <PlusIcon className="h-4 w-4" />
              New Item
            </button>
          </>
        }
      />

      <div className="flex flex-col lg:flex-row gap-3 lg:items-center">
        <div className="relative flex-1 max-w-md">
          <MagnifyingGlassIcon className="h-4 w-4 absolute left-3 top-1/2 -translate-y-1/2 text-slate-500" />
          <input
            type="text"
            placeholder="Search material number, name, description..."
            value={search}
            onChange={event => setSearch(event.target.value)}
            className="input pl-9 py-2 text-sm"
            aria-label="Search materials"
          />
        </div>
        <div className="flex flex-wrap gap-2">
          <select value={typeFilter} onChange={event => setTypeFilter(event.target.value)} className="input py-2 text-sm w-44" aria-label="Filter by type">
            <option value="">All Supply Types</option>
            {MATERIAL_SUPPLY_PART_TYPE_OPTIONS.map(option => (
              <option key={option.value} value={option.value}>{option.label}</option>
            ))}
          </select>
          <select value={statusFilter} onChange={event => setStatusFilter(event.target.value)} className="input py-2 text-sm w-32" aria-label="Filter by status">
            <option value="">All Status</option>
            <option value="active">Active</option>
            <option value="obsolete">Obsolete</option>
            <option value="pending_approval">Pending</option>
          </select>
          <select value={activityFilter} onChange={event => setActivityFilter(event.target.value)} className="input py-2 text-sm w-36" aria-label="Filter by in-use or retired">
            <option value="">In Use</option>
            <option value="inactive">Retired</option>
            <option value="all">In Use + Retired</option>
          </select>
          {(search || typeFilter || statusFilter || activityFilter) && (
            <button
              type="button"
              onClick={clearFilters}
              className="btn-secondary flex items-center gap-2 text-sm"
            >
              <XMarkIcon className="h-4 w-4" />
              Clear
            </button>
          )}
        </div>
      </div>
      {fuzzyMatches.length > 0 && (
        <div className="text-xs text-slate-400" data-testid="materials-fuzzy-matches">
          Close SKU matches:{' '}
          {fuzzyMatches.slice(0, 5).map(match => (
            <span key={match.part_id} className="mr-2 font-mono text-fd-ink">
              {match.part_number}
            </span>
          ))}
        </div>
      )}

      <DataTable
        columns={columns}
        data={visibleMaterials}
        rowKey={material => material.id}
        onRowClick={openEdit}
        loading={loading}
        error={loadError}
        onRetry={loadMaterials}
        defaultSort={{ key: 'part_number', dir: 'asc' }}
        pageSize={25}
        csvExport={{ filename: `werco-materials-${new Date().toISOString().slice(0, 10)}` }}
        mobileCards={renderMobileCard}
        empty={{
          icon: CubeIcon,
          title: hasFilters ? 'No matching materials or supplies' : 'No materials or supplies yet',
          description: hasFilters
            ? 'No materials or supplies match your current filters.'
            : 'Add your first item or import a CSV to get started.',
          action: hasFilters
            ? { label: 'Clear filters', onClick: clearFilters }
            : { label: 'New Item', onClick: openCreate },
        }}
      />

      <Modal open={showModal} onClose={requestCloseModal} size="lg">
            <div className="flex items-center justify-between mb-4">
              <h3 className="text-lg font-semibold">{editingMaterial ? 'Edit Supply Item' : 'New Supply Item'}</h3>
              <button type="button" onClick={requestCloseModal} className="text-fd-mute hover:text-fd-ink" aria-label="Close">
                <XMarkIcon className="h-5 w-5" />
              </button>
            </div>
            <form onSubmit={handleSubmit} className="space-y-4">
              {!editingMaterial && (
                <div className="rounded-sm border border-fd-line px-3 py-2">
                  <button
                    type="button"
                    className="text-sm text-fd-link hover:underline"
                    onClick={() => setBuilderOpen(open => !open)}
                    data-testid="materials-sku-builder-toggle"
                  >
                    {builderOpen ? 'Hide SKU builder' : 'Build a SKU from stock fields'}
                  </button>
                  {builderOpen && (
                    <div className="mt-3 grid grid-cols-1 gap-3 sm:grid-cols-3" data-testid="materials-sku-builder">
                      <FormField label="Stock form">
                        {field => (
                          <select
                            {...field}
                            className="input"
                            value={builder.stock_form}
                            onChange={event => setBuilder(prev => ({ ...prev, stock_form: event.target.value }))}
                          >
                            <option value="sheet">Sheet</option>
                            <option value="plate">Plate</option>
                            <option value="bar">Bar</option>
                            <option value="hardware">Hardware</option>
                            <option value="consumable">Consumable</option>
                          </select>
                        )}
                      </FormField>
                      <FormField label="Alloy">
                        {field => (
                          <input {...field} className="input" value={builder.alloy} onChange={event => setBuilder(prev => ({ ...prev, alloy: event.target.value }))} />
                        )}
                      </FormField>
                      <FormField label="Thickness">
                        {field => (
                          <input {...field} className="input" value={builder.thickness} onChange={event => setBuilder(prev => ({ ...prev, thickness: event.target.value }))} />
                        )}
                      </FormField>
                      <FormField label="Width">
                        {field => (
                          <input {...field} className="input" value={builder.width} onChange={event => setBuilder(prev => ({ ...prev, width: event.target.value }))} />
                        )}
                      </FormField>
                      <FormField label="Length">
                        {field => (
                          <input {...field} className="input" value={builder.length} onChange={event => setBuilder(prev => ({ ...prev, length: event.target.value }))} />
                        )}
                      </FormField>
                      <FormField label="Size / catalog code">
                        {field => (
                          <input {...field} className="input" value={builder.size} onChange={event => setBuilder(prev => ({ ...prev, size: event.target.value }))} />
                        )}
                      </FormField>
                      <FormField label="Finish">
                        {field => (
                          <input {...field} className="input" value={builder.finish} onChange={event => setBuilder(prev => ({ ...prev, finish: event.target.value }))} />
                        )}
                      </FormField>
                      <div className="flex items-end">
                        <Button type="button" variant="secondary" onClick={applySkuBuilder} disabled={buildingSku}>
                          {buildingSku ? 'Building…' : 'Fill item fields'}
                        </Button>
                      </div>
                    </div>
                  )}
                </div>
              )}
              {nearDuplicates.length > 0 && (
                <div
                  role="status"
                  data-testid="materials-near-duplicate-warning"
                  className="rounded-sm border border-amber-500/50 bg-amber-500/10 px-3 py-2 text-sm text-amber-200"
                >
                  Near-duplicate SKUs already in this catalog:{' '}
                  {nearDuplicates.map(match => `${match.part_number} (${match.name})`).join(', ')}.
                  Creating this item is still allowed if it is a different article.
                </div>
              )}
              <div className="grid grid-cols-1 sm:grid-cols-2 gap-4">
                <FormField label="Item Number" required>
                  {field => (
                    <div className="flex items-center gap-2">
                      <input
                        {...field}
                        type="text"
                        value={form.part_number}
                        onChange={event => setForm(prev => ({ ...prev, part_number: event.target.value }))}
                        className="input flex-1"
                        disabled={Boolean(editingMaterial)}
                        required
                        autoFocus
                      />
                      {/* The input STAYS disabled. Enabling it would put the number onto
                          this modal's PartUpdate payload, which the backend applies with a
                          blind setattr — a rename would then have no reason, no audit
                          identity, no collision check and no drain of the operation links
                          that stand in for it. Renumbering is its own audited verb. */}
                      {editingMaterial && canRenumber && (
                        <Button
                          type="button"
                          variant="secondary"
                          size="sm"
                          onClick={() => setRenumberTarget(editingMaterial)}
                        >
                          Renumber…
                        </Button>
                      )}
                    </div>
                  )}
                </FormField>
                <FormField label="Type">
                  {field => (
                    <select
                      {...field}
                      value={form.part_type}
                      onChange={event => setForm(prev => ({ ...prev, part_type: event.target.value as PartType }))}
                      className="input"
                    >
                      {MATERIAL_SUPPLY_PART_TYPE_OPTIONS.map(option => (
                        <option key={option.value} value={option.value}>{option.label}</option>
                      ))}
                    </select>
                  )}
                </FormField>
              </div>

              {/* Record actions — the audited verbs that change WHAT THIS ITEM IS
                  rather than what it says about itself, kept together beside
                  Renumber for that reason. None of them ride this form's save:
                  each is its own reasoned, audited endpoint, and this form's
                  PUT is a blind setattr that must never become a channel for
                  any of them. */}
              {editingMaterial && (canCombine || canActivate) && (
                <div className="flex flex-wrap items-center gap-2 rounded-sm border border-fd-line px-3 py-2">
                  <span className="mr-auto text-xs text-slate-500">
                    Two numbers for one material? Fold them together. Empty leftover number? Switch it off
                    without deleting it.
                  </span>
                  {canCombine && (
                    <Button
                      type="button"
                      variant="secondary"
                      size="sm"
                      onClick={() => setCombineSource(editingMaterial)}
                    >
                      Combine SKUs…
                    </Button>
                  )}
                  {canActivate && (
                    <Button
                      type="button"
                      variant="secondary"
                      size="sm"
                      onClick={() => setActivationTarget(editingMaterial)}
                    >
                      {editingMaterial.is_active ? 'Mark Inactive…' : 'Mark Active…'}
                    </Button>
                  )}
                </div>
              )}

              <FormField label="Name" required>
                {field => (
                  <input
                    {...field}
                    type="text"
                    value={form.name}
                    onChange={event => setForm(prev => ({ ...prev, name: event.target.value }))}
                    className="input"
                    required
                  />
                )}
              </FormField>

              <div className="grid grid-cols-1 sm:grid-cols-2 gap-4">
                <FormField label="Unit of Measure">
                  {field => (
                    <select
                      {...field}
                      value={form.unit_of_measure}
                      onChange={event => setForm(prev => ({ ...prev, unit_of_measure: event.target.value }))}
                      className="input"
                    >
                      {UOM_OPTIONS.map(option => (
                        <option key={option.value} value={option.value}>{option.label}</option>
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
                      value={form.standard_cost}
                      onChange={event => setForm(prev => ({ ...prev, standard_cost: parseFloat(event.target.value) || 0 }))}
                      className="input"
                    />
                  )}
                </FormField>
              </div>

              <FormField label="Description">
                {field => (
                  <textarea
                    {...field}
                    value={form.description}
                    onChange={event => setForm(prev => ({ ...prev, description: event.target.value }))}
                    className="input"
                    rows={3}
                  />
                )}
              </FormField>

              <label className="flex items-center gap-2 text-sm">
                <input
                  type="checkbox"
                  checked={form.requires_inspection}
                  onChange={event => setForm(prev => ({ ...prev, requires_inspection: event.target.checked }))}
                  className="rounded border-slate-600 text-werco-navy-600"
                  aria-label="Requires receiving inspection"
                />
                Requires receiving inspection
              </label>

              {showCustomerSupplied && (
                <div>
                  <label className="flex items-center gap-2 text-sm">
                    <input
                      type="checkbox"
                      checked={form.customer_supplied === true}
                      onChange={event => setForm(prev => ({ ...prev, customer_supplied: event.target.checked }))}
                      className="rounded border-slate-600 text-werco-navy-600"
                      aria-describedby={customerSuppliedHelpId}
                    />
                    Customer-supplied
                  </label>
                  <p id={customerSuppliedHelpId} className="mt-1 ml-6 text-xs text-slate-500">
                    {CUSTOMER_SUPPLIED_HELP}
                  </p>
                </div>
              )}

              <div className="flex justify-end gap-3 pt-2">
                <button type="button" onClick={requestCloseModal} className="btn-secondary" disabled={saving}>
                  Cancel
                </button>
                <button type="submit" className="btn-primary" disabled={saving}>
                  {saving ? 'Saving...' : editingMaterial ? 'Save Changes' : 'Create Item'}
                </button>
              </div>
            </form>
      </Modal>

      {/* Delete material confirm */}
      <ConfirmDialog
        open={deleteTarget !== null}
        title="Delete Material"
        message={
          deleteTarget
            ? `Delete ${deleteTarget.part_number}? This will remove it from the active materials list.`
            : ''
        }
        confirmLabel="Delete"
        pending={deletePending}
        variant="danger"
        onConfirm={handleConfirmDelete}
        onCancel={() => {
          if (!deletePending) setDeleteTarget(null);
        }}
      />

      {/* Combining two SKUs moves STOCK, not catalog fields, so there is nothing
          on this page's rows to patch from the result — except when
          `deactivate_source` fired, which flips the source's is_active/status.
          Re-reading the list is the honest way to reflect that: the result
          reports THAT the source was deactivated, not what `status` it landed
          on, and guessing the string here is how a screen starts disagreeing
          with the record. NON-OPTIMISTIC throughout. */}
      {canCombine && (
        <CombineInventoryDialog
          open={combineSource !== null}
          parts={combineCatalog ?? materials}
          initialSourcePartId={combineSource?.id ?? null}
          onClose={() => setCombineSource(null)}
          onCombined={() => {
            setCombineSource(null);
            loadMaterials();
          }}
        />
      )}

      {/* Inactive is NOT deleted, and these are the only non-delete writers of
          parts.is_active. The row is patched from the SERVER's is_active/status
          pair — never a locally flipped copy — so the two can't drift apart on
          screen, since the server always writes them together. */}
      {canActivate && (
        <PartActivationDialog
          open={activationTarget !== null}
          part={activationTarget}
          onClose={() => setActivationTarget(null)}
          onChanged={result => {
            setActivationTarget(null);
            setMaterials(prev =>
              prev.map(material =>
                material.id === result.part_id
                  ? { ...material, is_active: result.is_active, status: result.status }
                  : material
              )
            );
            setEditingMaterial(prev =>
              prev && prev.id === result.part_id
                ? { ...prev, is_active: result.is_active, status: result.status }
                : prev
            );
          }}
        />
      )}

      {/* Renumbering is its own audited verb, not a field on this form — see the
          comment on the disabled Item Number input. NON-OPTIMISTIC: the row is
          replaced from the SERVER's response, never patched locally. */}
      {canRenumber && (
        <RenumberPartDialog
          open={renumberTarget !== null}
          part={renumberTarget}
          onClose={() => setRenumberTarget(null)}
          onRenumbered={result => {
            setRenumberTarget(null);
            setMaterials(prev =>
              prev.map(material =>
                material.id === result.part_id
                  ? { ...material, part_number: result.part_number }
                  : material
              )
            );
            // Keep the open edit form honest about what it is editing: its
            // part_number field still holds the number the operator opened it with.
            setForm(prev => ({ ...prev, part_number: result.part_number }));
            setInitialForm(prev => ({ ...prev, part_number: result.part_number }));
            setEditingMaterial(prev =>
              prev && prev.id === result.part_id ? { ...prev, part_number: result.part_number } : prev
            );
          }}
        />
      )}
    </div>
  );
}
