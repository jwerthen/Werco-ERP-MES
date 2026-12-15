import React, { useCallback, useEffect, useMemo, useRef, useState } from 'react';
import { useNavigate } from 'react-router-dom';
import {
  ArrowDownTrayIcon,
  ArrowUpTrayIcon,
  ClipboardDocumentListIcon,
  FunnelIcon,
  MagnifyingGlassIcon,
  PlusIcon,
  TableCellsIcon,
  TrashIcon,
  XMarkIcon,
} from '@heroicons/react/24/outline';
import api from '../services/api';
import { Part } from '../types';
import { neutralizeCsvFormula } from '../utils/csv';
import { Button, ConfirmDialog, InputDialog, OverflowMenu, OverflowMenuItem } from '../components/ui';
import { useToast } from '../components/ui/Toast';
import { SkeletonTable } from '../components/ui/Skeleton';
import { useDebouncedValue } from '../hooks/useDebouncedValue';
import { useTableWorkspace } from '../hooks/useTableWorkspace';
import { useAuth } from '../context/AuthContext';
import { canUploadDocuments } from '../utils/recordWriteAccess';
import { hasPermission, Permission } from '../utils/permissions';
import { canAccessPath } from '../utils/routeAccess';
import { BOMImportWizard } from '../components/parts/BOMImportWizard';
import { NewPartModal } from '../components/parts/NewPartModal';
import { PartsFilterRail } from '../components/parts/PartsFilterRail';
import { BOMItemSummary, PartsTreeTable } from '../components/parts/PartsTreeTable';
import {
  buildPartsCsv,
  clearPartsFilters,
  computeFacetCounts,
  countComponentParts,
  DEFAULT_PARTS_FILTERS,
  DevicePartFilter,
  filterParts,
  groupPartsByCustomer,
  hasActivePartsFilters,
  parsePartsFilters,
  PART_FLAG_OPTIONS,
  PART_STATUS_OPTIONS,
  PART_TYPE_FACET_OPTIONS,
  PartsListFilters,
  serializePartsFilters,
} from '../components/parts/partsListModel';

const SAVED_FILTERS_KEY = 'werco.parts.savedFilters.v1';

interface BOMSummary {
  part_id: number;
  items?: BOMItemSummary[];
}

const plural = (count: number, word: string) => `${count} ${word}${count === 1 ? '' : 's'}`;
const labelOf = (options: { value: string; label: string }[], value: string) =>
  options.find(option => option.value === value)?.label || value;

function downloadCsv(rows: Part[], filename: string) {
  const blob = new Blob([buildPartsCsv(rows)], { type: 'text/csv;charset=utf-8' });
  const url = URL.createObjectURL(blob);
  const link = document.createElement('a');
  link.href = url;
  link.download = filename;
  link.click();
  URL.revokeObjectURL(url);
}

export default function PartsPage() {
  const navigate = useNavigate();
  const { showToast } = useToast();
  const { user } = useAuth();
  const can = useCallback(
    (permission: Permission) => !!user?.is_superuser || hasPermission(user?.role, permission),
    [user?.role, user?.is_superuser]
  );
  // POST /parts, the BOM import preview/commit and the parts CSV import are all
  // require_role([ADMIN, MANAGER, SUPERVISOR]) -- exactly the trio `parts:create`
  // maps to -- and DELETE /parts/{id} is ADMIN only (`parts:delete`). A hidden
  // control and a refused call have to agree.
  const canCreateParts = can('parts:create');
  const canDeleteParts = can('parts:delete');
  const canOpenImportCenter = canAccessPath('/import-center', can);
  // The drawing PDF goes through POST /documents/upload, which the Engineering grant also opens.
  const canPublish = canUploadDocuments(user);

  const [parts, setParts] = useState<Part[]>([]);
  const [loading, setLoading] = useState(true);
  const [hasLoaded, setHasLoaded] = useState(false);
  const [loadError, setLoadError] = useState(false);
  const listRequest = useRef(0);
  useEffect(
    () => () => {
      ++listRequest.current;
    },
    []
  );
  const [bomData, setBomData] = useState<Record<number, BOMItemSummary[]>>({});
  const [componentPartIds, setComponentPartIds] = useState<Set<number>>(new Set());

  const [filters, setFilters] = useState<PartsListFilters>(DEFAULT_PARTS_FILTERS);
  const debouncedSearch = useDebouncedValue(filters.search.trim(), 250);
  const [filtersOpen, setFiltersOpen] = useState(false);
  const [expandedParts, setExpandedParts] = useState<Set<number>>(new Set());
  const [selectedPartIds, setSelectedPartIds] = useState<Set<number>>(new Set());
  const [deviceFilters, setDeviceFilters] = useState<DevicePartFilter[]>([]);
  const [saveFilterDialogOpen, setSaveFilterDialogOpen] = useState(false);
  const [bulkDeleteConfirmOpen, setBulkDeleteConfirmOpen] = useState(false);
  const [bulkDeletePending, setBulkDeletePending] = useState(false);
  const [showImport, setShowImport] = useState(false);
  const [showCreateModal, setShowCreateModal] = useState(false);

  // The whole engineering catalog is loaded once (api.getParts pages /parts/ to
  // completion) and every filter -- search, type, status, flags, top level vs every
  // part -- is applied client-side, so facet counts can be computed and a filter
  // change costs no request. Component parts come back too, so an expanded BOM row
  // can show the component's customer and status.
  const loadParts = useCallback(async () => {
    const request = ++listRequest.current;
    try {
      setLoading(true);
      setLoadError(false);
      const [partsResult, bomsResult] = await Promise.allSettled([
        api.getParts({ include_bom_components: true }),
        api.getBOMs({ active_only: true, limit: 5000 }),
      ]);
      if (listRequest.current !== request) return;
      if (partsResult.status === 'rejected') throw partsResult.reason;
      setParts(partsResult.value);
      if (bomsResult.status === 'fulfilled') {
        const componentIds = new Set<number>();
        const bomMap: Record<number, BOMItemSummary[]> = {};
        (bomsResult.value as BOMSummary[]).forEach(bom => {
          const items = bom.items || [];
          bomMap[bom.part_id] = items;
          items.forEach(item => componentIds.add(item.component_part_id));
        });
        setBomData(bomMap);
        setComponentPartIds(componentIds);
      } else {
        setBomData({});
        setComponentPartIds(new Set());
      }
    } catch {
      if (listRequest.current === request) {
        setLoadError(true);
        showToast('error', 'Failed to load parts');
      }
    } finally {
      if (listRequest.current === request) {
        setLoading(false);
        setHasLoaded(true);
      }
    }
  }, [showToast]);

  useEffect(() => {
    loadParts();
  }, [loadParts]);

  useEffect(() => {
    try {
      const stored = window.localStorage.getItem(SAVED_FILTERS_KEY);
      if (stored) setDeviceFilters(JSON.parse(stored));
    } catch {
      setDeviceFilters([]);
    }
  }, []);

  const resetRowState = () => {
    setSelectedPartIds(new Set());
    setExpandedParts(new Set());
  };

  const workspace = useTableWorkspace<Part>(
    'parts',
    'catalog',
    [{ key: 'part_number', header: 'Part' }],
    serializePartsFilters(filters),
    saved => {
      setFilters(parsePartsFilters(saved));
      resetRowState();
    }
  );

  const effectiveFilters = useMemo(() => ({ ...filters, search: debouncedSearch }), [filters, debouncedSearch]);
  const visibleParts = useMemo(
    () => filterParts(parts, effectiveFilters, componentPartIds),
    [parts, effectiveFilters, componentPartIds]
  );
  const facetCounts = useMemo(
    () => computeFacetCounts(parts, effectiveFilters, componentPartIds),
    [parts, effectiveFilters, componentPartIds]
  );
  const componentCount = useMemo(() => countComponentParts(parts, componentPartIds), [parts, componentPartIds]);
  const partsById = useMemo(() => new Map(parts.map(part => [part.id, part])), [parts]);
  const getPartById = useCallback((partId: number) => partsById.get(partId), [partsById]);

  const selectedParts = useMemo(() => parts.filter(part => selectedPartIds.has(part.id)), [parts, selectedPartIds]);
  // Rows actually on screen: a collapsed customer section's parts match the filters but are
  // hidden, so select-all (and with it bulk delete) must not reach them.
  const [collapsedGroups, setCollapsedGroups] = useState<Set<string>>(new Set());
  const displayedParts = useMemo(
    () =>
      filters.groupBy !== 'customer' || collapsedGroups.size === 0
        ? visibleParts
        : groupPartsByCustomer(visibleParts)
            .filter(group => !collapsedGroups.has(group.key))
            .flatMap(group => group.parts),
    [filters.groupBy, collapsedGroups, visibleParts]
  );
  const toggleGroup = (key: string) =>
    setCollapsedGroups(prev => {
      const next = new Set(prev);
      if (next.has(key)) next.delete(key);
      else next.add(key);
      return next;
    });
  const visibleSelectedCount = useMemo(
    () => displayedParts.filter(part => selectedPartIds.has(part.id)).length,
    [displayedParts, selectedPartIds]
  );
  const allVisibleSelected = displayedParts.length > 0 && visibleSelectedCount === displayedParts.length;

  useEffect(() => {
    setSelectedPartIds(prev => {
      const next = new Set(Array.from(prev).filter(id => partsById.has(id)));
      return next.size === prev.size ? prev : next;
    });
  }, [partsById]);

  const toggleInSet = (setter: React.Dispatch<React.SetStateAction<Set<number>>>) => (id: number) =>
    setter(prev => {
      const next = new Set(prev);
      if (next.has(id)) next.delete(id);
      else next.add(id);
      return next;
    });

  const toggleAllVisible = () =>
    setSelectedPartIds(prev => {
      const next = new Set(prev);
      displayedParts.forEach(part => (allVisibleSelected ? next.delete(part.id) : next.add(part.id)));
      return next;
    });

  // --- Device-saved filters -------------------------------------------------
  const persistDeviceFilters = (next: DevicePartFilter[]) => {
    setDeviceFilters(next);
    window.localStorage.setItem(SAVED_FILTERS_KEY, JSON.stringify(next));
  };

  const handleSaveFilter = (name: string) => {
    const entry: DevicePartFilter = {
      id: `${Date.now()}`,
      name,
      createdAt: new Date().toISOString(),
      ...serializePartsFilters(filters),
    };
    persistDeviceFilters([entry, ...deviceFilters].slice(0, 12));
    setSaveFilterDialogOpen(false);
    showToast('success', `Saved filter "${entry.name}"`);
  };

  const applyDeviceFilter = (entry: DevicePartFilter) => {
    setFilters(parsePartsFilters(entry));
    resetRowState();
    showToast('success', `Applied "${entry.name}"`);
  };

  // --- Export / copy / delete -----------------------------------------------
  const today = () => new Date().toISOString().slice(0, 10);

  const exportVisibleParts = () => {
    if (visibleParts.length === 0) return;
    downloadCsv(visibleParts, `werco-parts-${today()}.csv`);
    showToast('success', `Exported ${plural(visibleParts.length, 'part')}`);
  };

  const exportSelectedParts = () => {
    if (selectedParts.length === 0) return;
    downloadCsv(selectedParts, `werco-selected-parts-${today()}.csv`);
    showToast('success', `Exported ${plural(selectedParts.length, 'part')}`);
  };

  const copySelectedParts = async () => {
    if (selectedParts.length === 0) return;
    // Tab-separated for pasting straight into a spreadsheet — which is exactly why each
    // field is neutralized: a part name of `=HYPERLINK(...)` would otherwise paste as a
    // live formula, the same injection class as the CSV export. No RFC 4180 quoting
    // here: this is TSV for the clipboard, not a CSV file.
    const cell = (value: unknown) => neutralizeCsvFormula(String(value ?? ''));
    const text = selectedParts
      .map(part => [part.part_number, part.revision, part.name, part.part_type, part.status].map(cell).join('\t'))
      .join('\n');
    try {
      await navigator.clipboard.writeText(text);
      showToast('success', `Copied ${plural(selectedParts.length, 'part')}`);
    } catch {
      showToast('error', 'Could not copy selected parts');
    }
  };

  const removeDeletedParts = (partIds: number[]) => {
    const deleted = new Set(partIds);
    const drop = (prev: Set<number>) => new Set(Array.from(prev).filter(id => !deleted.has(id)));
    setParts(prev => prev.filter(part => !deleted.has(part.id)));
    setSelectedPartIds(drop);
    setExpandedParts(drop);
    setBomData(prev => {
      const next = { ...prev };
      partIds.forEach(id => delete next[id]);
      return next;
    });
  };

  const handleConfirmDeleteSelectedParts = async () => {
    if (selectedParts.length === 0 || bulkDeletePending) return;
    setBulkDeletePending(true);
    try {
      const results = await Promise.allSettled(selectedParts.map(part => api.deletePart(part.id)));
      const deletedIds = selectedParts.filter((_, index) => results[index].status === 'fulfilled').map(part => part.id);
      if (deletedIds.length > 0) removeDeletedParts(deletedIds);
      const failed = results.length - deletedIds.length;
      if (failed > 0) {
        const firstFailure = results.find((result): result is PromiseRejectedResult => result.status === 'rejected');
        showToast(
          'error',
          firstFailure?.reason?.response?.data?.detail || `Failed to delete ${plural(failed, 'part')}`
        );
      } else {
        showToast('success', `Deleted ${plural(deletedIds.length, 'part')}`);
      }
    } finally {
      setBulkDeletePending(false);
      setBulkDeleteConfirmOpen(false);
    }
  };

  // --- Header overflow menu ---------------------------------------------------
  const menuItems: OverflowMenuItem[] = [
    ...(canOpenImportCenter
      ? [{ key: 'import', label: 'Import parts…', icon: TableCellsIcon, onSelect: () => navigate('/import-center') }]
      : []),
    ...(canCreateParts
      ? [{ key: 'import-bom', label: 'Import BOM…', icon: ArrowUpTrayIcon, onSelect: () => setShowImport(true) }]
      : []),
    {
      key: 'export',
      label: 'Export CSV',
      icon: ArrowDownTrayIcon,
      disabled: visibleParts.length === 0,
      onSelect: exportVisibleParts,
    },
  ];

  // --- Active-filter chips ----------------------------------------------------
  const set = (patch: Partial<PartsListFilters>) => setFilters(prev => ({ ...prev, ...patch }));
  const chips: { key: string; label: string; remove: () => void }[] = [
    ...(filters.search.trim()
      ? [{ key: 'search', label: `Search: ${filters.search.trim()}`, remove: () => set({ search: '' }) }]
      : []),
    ...filters.types.map(type => ({
      key: `type-${type}`,
      label: `Type: ${labelOf(PART_TYPE_FACET_OPTIONS, type)}`,
      remove: () => setFilters(prev => ({ ...prev, types: prev.types.filter(item => item !== type) })),
    })),
    ...filters.statuses.map(status => ({
      key: `status-${status}`,
      label: `Status: ${labelOf(PART_STATUS_OPTIONS, status)}`,
      remove: () => setFilters(prev => ({ ...prev, statuses: prev.statuses.filter(item => item !== status) })),
    })),
    ...filters.flags.map(flag => ({
      key: `flag-${flag}`,
      label: labelOf(PART_FLAG_OPTIONS, flag),
      remove: () => setFilters(prev => ({ ...prev, flags: prev.flags.filter(item => item !== flag) })),
    })),
    ...(filters.show === 'all' ? [{ key: 'show', label: 'Every part', remove: () => set({ show: 'top' }) }] : []),
  ];

  if (loading && !hasLoaded) {
    return (
      <div className="space-y-6">
        <div className="flex items-center justify-between">
          <div className="h-8 w-48 animate-pulse bg-slate-700" />
          <div className="h-10 w-32 animate-pulse bg-slate-700" />
        </div>
        <div className="card">
          <SkeletonTable rows={8} columns={6} />
        </div>
      </div>
    );
  }

  return (
    <div className="space-y-4" data-tour="eng-parts">
      {loading && (
        <p aria-live="polite" className="text-sm text-surface-500">
          Updating parts…
        </p>
      )}
      {loadError && (
        <p role="alert" className="text-amber-300">
          The parts list could not refresh. Displayed data may be out of date.{' '}
          <button className="underline" onClick={() => void loadParts()}>
            Retry
          </button>
        </p>
      )}

      {/* Header */}
      <div className="flex flex-wrap items-center gap-3">
        <h1 className="text-2xl font-bold text-white">Parts &amp; Assemblies</h1>
        <div className="relative min-w-[14rem] max-w-md flex-1">
          <MagnifyingGlassIcon
            className="absolute left-3 top-1/2 h-4 w-4 -translate-y-1/2 text-slate-500"
            aria-hidden="true"
          />
          <input
            type="search"
            placeholder="Search part #, name, customer"
            value={filters.search}
            onChange={event => set({ search: event.target.value })}
            className="input py-2 pl-9 text-sm"
            aria-label="Search parts"
          />
        </div>
        <div className="ml-auto flex items-center gap-2">
          <OverflowMenu items={menuItems} label="More parts actions" className="border border-fd-line p-2" />
          {canCreateParts && (
            <Button onClick={() => setShowCreateModal(true)} className="flex items-center gap-2">
              <PlusIcon className="h-4 w-4" aria-hidden="true" />
              New part
            </Button>
          )}
        </div>
      </div>

      <div className="lg:hidden">
        <Button
          variant="secondary"
          size="sm"
          className="flex items-center gap-2"
          aria-expanded={filtersOpen}
          aria-controls="parts-filter-rail"
          onClick={() => setFiltersOpen(open => !open)}
        >
          <FunnelIcon className="h-4 w-4" aria-hidden="true" />
          Filters
        </Button>
      </div>

      <div className="flex flex-col gap-4 lg:grid lg:grid-cols-[240px_minmax(0,1fr)] lg:items-start">
        <PartsFilterRail
          id="parts-filter-rail"
          className={filtersOpen ? '' : 'hidden lg:block'}
          filters={filters}
          onChange={setFilters}
          counts={facetCounts}
          componentCount={componentCount}
          workspace={workspace}
          deviceFilters={deviceFilters}
          onSaveOnDevice={() => setSaveFilterDialogOpen(true)}
          onApplyDeviceFilter={applyDeviceFilter}
          onImportDeviceFilter={entry =>
            void workspace.saveView(entry.name, 'private', serializePartsFilters(parsePartsFilters(entry)))
          }
          onDeleteDeviceFilter={filterId => persistDeviceFilters(deviceFilters.filter(item => item.id !== filterId))}
        />

        <div className="min-w-0 space-y-3">
          <div className="flex flex-wrap items-center gap-2 text-sm">
            <span className="font-medium text-fd-ink tabular-nums" aria-live="polite">
              {plural(visibleParts.length, 'part')}
            </span>
            {chips.map(chip => (
              <span
                key={chip.key}
                className="inline-flex items-center gap-1 border border-fd-line bg-fd-raised px-2 py-0.5 text-xs text-fd-body-2"
              >
                {chip.label}
                <button
                  type="button"
                  onClick={chip.remove}
                  className="text-fd-mute hover:text-fd-ink"
                  aria-label={`Remove filter ${chip.label}`}
                >
                  <XMarkIcon className="h-3.5 w-3.5" aria-hidden="true" />
                </button>
              </span>
            ))}
            {hasActivePartsFilters(filters) && (
              <button
                type="button"
                onClick={() => setFilters(prev => clearPartsFilters(prev))}
                className="text-xs text-fd-link hover:underline"
              >
                Clear all
              </button>
            )}
          </div>

          {selectedParts.length > 0 && (
            <div className="flex flex-col gap-2 border border-cyan-500/30 bg-cyan-500/10 px-3 py-2 sm:flex-row sm:items-center sm:justify-between">
              <div className="text-sm text-cyan-100 tabular-nums">
                <span className="font-semibold">{selectedParts.length}</span> part
                {selectedParts.length !== 1 ? 's' : ''} selected
                {visibleSelectedCount !== selectedParts.length && (
                  <span className="text-cyan-200/70"> · {visibleSelectedCount} visible in current filter</span>
                )}
              </div>
              <div className="flex flex-wrap gap-2">
                <Button variant="secondary" size="sm" onClick={copySelectedParts} className="flex items-center gap-2">
                  <ClipboardDocumentListIcon className="h-4 w-4" aria-hidden="true" />
                  Copy list
                </Button>
                <Button variant="secondary" size="sm" onClick={exportSelectedParts} className="flex items-center gap-2">
                  <ArrowDownTrayIcon className="h-4 w-4" aria-hidden="true" />
                  Export CSV
                </Button>
                {canDeleteParts && (
                  <Button
                    variant="danger"
                    size="sm"
                    onClick={() => setBulkDeleteConfirmOpen(true)}
                    className="flex items-center gap-2"
                  >
                    <TrashIcon className="h-4 w-4" aria-hidden="true" />
                    Delete selected
                  </Button>
                )}
                <Button
                  variant="secondary"
                  size="sm"
                  onClick={() => setSelectedPartIds(new Set())}
                  className="flex items-center gap-2"
                >
                  <XMarkIcon className="h-4 w-4" aria-hidden="true" />
                  Clear selection
                </Button>
              </div>
            </div>
          )}

          <PartsTreeTable
            rows={visibleParts}
            groupBy={filters.groupBy}
            bomData={bomData}
            getPartById={getPartById}
            expandedParts={expandedParts}
            onToggleExpanded={toggleInSet(setExpandedParts)}
            selectedPartIds={selectedPartIds}
            onToggleSelected={toggleInSet(setSelectedPartIds)}
            allVisibleSelected={allVisibleSelected}
            onToggleAllVisible={toggleAllVisible}
            collapsedGroups={collapsedGroups}
            onToggleGroup={toggleGroup}
            onOpenPart={partId => navigate(`/parts/${partId}`)}
          />
        </div>
      </div>

      <NewPartModal open={showCreateModal} onClose={() => setShowCreateModal(false)} canPublish={canPublish} />

      {showImport && (
        <BOMImportWizard
          onComplete={async () => {
            await loadParts();
            setShowImport(false);
          }}
          onClose={() => setShowImport(false)}
        />
      )}

      <InputDialog
        open={saveFilterDialogOpen}
        title="Save Parts Filter"
        message="Saves these filters in this browser. Use Save current view to keep a private account view or a team view."
        label="Filter name"
        defaultValue={
          filters.search ||
          filters.types.map(type => labelOf(PART_TYPE_FACET_OPTIONS, type)).join(', ') ||
          'Parts filter'
        }
        submitLabel="Save"
        onSubmit={handleSaveFilter}
        onCancel={() => setSaveFilterDialogOpen(false)}
      />

      <ConfirmDialog
        open={bulkDeleteConfirmOpen}
        title="Delete Selected Parts"
        message={`Delete ${selectedParts.length} selected part${selectedParts.length !== 1 ? 's' : ''}? This will remove them from the active parts list.`}
        confirmLabel="Delete"
        pending={bulkDeletePending}
        variant="danger"
        onConfirm={handleConfirmDeleteSelectedParts}
        onCancel={() => {
          if (!bulkDeletePending) setBulkDeleteConfirmOpen(false);
        }}
      />
    </div>
  );
}
