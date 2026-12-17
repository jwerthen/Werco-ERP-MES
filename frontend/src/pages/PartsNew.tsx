import React, { useCallback, useEffect, useMemo, useRef, useState } from 'react';
import { Link, useNavigate, useSearchParams } from 'react-router-dom';
import {
  ArrowDownTrayIcon,
  ChevronLeftIcon,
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
import { Button, ComboBox, ConfirmDialog, InputDialog, OverflowMenu, OverflowMenuItem } from '../components/ui';
import { PageHeader } from '../components/ui/PageHeader';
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
import { CustomerLayout, PartsCustomersView } from '../components/parts/PartsCustomersView';
import { BOMItemSummary, PartsTreeTable } from '../components/parts/PartsTreeTable';
import {
  buildPartsCsv,
  clearPartsFilters,
  computeFacetCounts,
  countComponentParts,
  CUSTOMER_SORT_OPTIONS,
  CustomerSort,
  customerKeyOf,
  DEFAULT_PARTS_FILTERS,
  DevicePartFilter,
  filterCustomerSummaries,
  filterParts,
  groupPartsByCustomer,
  hasActivePartsFilters,
  parsePartsFilters,
  PART_FLAG_OPTIONS,
  PART_STATUS_OPTIONS,
  PART_TYPE_FACET_OPTIONS,
  PartsListFilters,
  partsForCustomer,
  serializePartsFilters,
  sortCustomerSummaries,
  summarizeCustomers,
} from '../components/parts/partsListModel';

const SAVED_FILTERS_KEY = 'werco.parts.savedFilters.v1';
const CUSTOMER_LAYOUT_KEY = 'werco.parts.customerLayout.v1';

/**
 * Which screen the URL names. `?customer=<name>` (one customer's parts; the EMPTY value is
 * "No customer") wins over `?view=all` (the full list); neither is the customers landing.
 */
type PartsScreen = 'customers' | 'customer' | 'all';

function readCustomerLayout(): CustomerLayout {
  try {
    return window.localStorage.getItem(CUSTOMER_LAYOUT_KEY) === 'list' ? 'list' : 'cards';
  } catch {
    return 'cards';
  }
}

const segmentClass = (pressed: boolean) =>
  `px-3 py-1 text-sm ${pressed ? 'bg-fd-blue text-white' : 'text-fd-body-2 hover:bg-fd-raised hover:text-fd-ink'}`;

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

  // --- Screen (URL state, so back/forward and reload land on the same screen) ---
  const [searchParams, setSearchParams] = useSearchParams();
  const customerParam = searchParams.get('customer');
  const screen: PartsScreen =
    customerParam !== null ? 'customer' : searchParams.get('view') === 'all' ? 'all' : 'customers';
  const goToScreen = useCallback(
    (next: { view: 'all' } | { customer: string } | Record<string, never>) => setSearchParams(next),
    [setSearchParams]
  );

  // One filter state (type/status/flags/show/group by) shared by the All parts list and the
  // one-customer screen. Each screen keeps its own search text: the All parts search lives in
  // `filters.search` (what saved views store), the customer screen's search is scoped to that
  // customer and starts empty, and the landing's search filters the customer cards.
  const [filters, setFilters] = useState<PartsListFilters>(DEFAULT_PARTS_FILTERS);
  const debouncedSearch = useDebouncedValue(filters.search.trim(), 250);
  const [customerSearch, setCustomerSearch] = useState('');
  const debouncedCustomerSearch = useDebouncedValue(customerSearch.trim(), 250);
  const [scopedSearch, setScopedSearch] = useState('');
  const debouncedScopedSearch = useDebouncedValue(scopedSearch.trim(), 250);
  const [customerSort, setCustomerSort] = useState<CustomerSort>('parts');
  const [customerLayout, setCustomerLayoutState] = useState<CustomerLayout>(readCustomerLayout);
  const setCustomerLayout = (next: CustomerLayout) => {
    setCustomerLayoutState(next);
    try {
      window.localStorage.setItem(CUSTOMER_LAYOUT_KEY, next);
    } catch {
      // Storage unavailable: the choice still holds for this visit.
    }
  };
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

  // The filters this screen applies. On the customer screen grouping is off and the search is
  // the scoped one; saving a view from there stores these filters (never the customer), and
  // applying any saved view moves to All parts, the list saved views describe.
  const screenFilters = useMemo<PartsListFilters>(
    () => (screen === 'customer' ? { ...filters, search: scopedSearch, groupBy: 'none' } : filters),
    [screen, filters, scopedSearch]
  );
  const savableFilters = useMemo(
    () => ({ ...screenFilters, groupBy: filters.groupBy }),
    [screenFilters, filters.groupBy]
  );
  const applySavedFilters = (raw: Record<string, unknown>) => {
    setFilters(parsePartsFilters(raw));
    resetRowState();
    if (screen !== 'all') goToScreen({ view: 'all' });
  };

  const workspace = useTableWorkspace<Part>(
    'parts',
    'catalog',
    [{ key: 'part_number', header: 'Part' }],
    serializePartsFilters(savableFilters),
    saved => applySavedFilters(saved)
  );

  // --- Customers ---------------------------------------------------------------
  const customerSummaries = useMemo(() => summarizeCustomers(parts, componentPartIds), [parts, componentPartIds]);
  const shownCustomers = useMemo(
    () => sortCustomerSummaries(filterCustomerSummaries(customerSummaries, customerSearch), customerSort),
    [customerSummaries, customerSearch, customerSort]
  );
  const shownCustomerTotals = useMemo(
    () => ({
      customers: shownCustomers.filter(summary => !summary.isNone).length,
      parts: shownCustomers.reduce((total, summary) => total + summary.total, 0),
    }),
    [shownCustomers]
  );
  // Parts the landing search also matches, counted exactly as All parts will show them.
  const landingPartMatches = useMemo(
    () =>
      debouncedCustomerSearch
        ? filterParts(parts, { ...filters, search: debouncedCustomerSearch }, componentPartIds).length
        : 0,
    [parts, filters, debouncedCustomerSearch, componentPartIds]
  );
  const showMatchingParts = () => {
    setFilters(prev => ({ ...prev, search: customerSearch.trim() }));
    goToScreen({ view: 'all' });
  };

  const currentCustomer = useMemo(() => {
    if (customerParam === null) return null;
    const key = customerKeyOf(customerParam);
    const summary = customerSummaries.find(item => item.key === key);
    const label = summary?.label ?? (customerParam.trim() || 'No customer');
    return { key, label, isNone: summary ? summary.isNone : !customerParam.trim(), summary };
  }, [customerParam, customerSummaries]);
  const screenParts = useMemo(
    () => (customerParam === null ? parts : partsForCustomer(parts, customerParam)),
    [parts, customerParam]
  );
  const customerOptions = useMemo(
    () =>
      sortCustomerSummaries(customerSummaries, 'name').map(summary => ({
        value: summary.isNone ? 'none' : `name:${summary.label}`,
        label: summary.label,
        hint: plural(summary.total, 'part'),
      })),
    [customerSummaries]
  );

  const customerStats = (() => {
    const summary = currentCustomer?.summary;
    const assemblies = summary?.types.assembly ?? 0;
    return [plural(summary?.total ?? 0, 'part'), `${assemblies} ${assemblies === 1 ? 'assembly' : 'assemblies'}`].join(
      ' · '
    );
  })();

  // A new screen or customer starts with nothing selected or expanded and an empty scoped search.
  const screenKey = screen === 'customer' ? `customer:${currentCustomer?.key}` : screen;
  const lastScreenKey = useRef(screenKey);
  useEffect(() => {
    if (lastScreenKey.current === screenKey) return;
    lastScreenKey.current = screenKey;
    setSelectedPartIds(new Set());
    setExpandedParts(new Set());
    setScopedSearch('');
  }, [screenKey]);

  const effectiveFilters = useMemo(
    () => ({ ...screenFilters, search: screen === 'customer' ? debouncedScopedSearch : debouncedSearch }),
    [screenFilters, screen, debouncedScopedSearch, debouncedSearch]
  );
  const visibleParts = useMemo(
    () => filterParts(screenParts, effectiveFilters, componentPartIds),
    [screenParts, effectiveFilters, componentPartIds]
  );
  const facetCounts = useMemo(
    () => computeFacetCounts(screenParts, effectiveFilters, componentPartIds),
    [screenParts, effectiveFilters, componentPartIds]
  );
  const componentCount = useMemo(
    () => countComponentParts(screenParts, componentPartIds),
    [screenParts, componentPartIds]
  );
  const partsById = useMemo(() => new Map(parts.map(part => [part.id, part])), [parts]);
  const getPartById = useCallback((partId: number) => partsById.get(partId), [partsById]);

  const selectedParts = useMemo(() => parts.filter(part => selectedPartIds.has(part.id)), [parts, selectedPartIds]);
  // Rows actually on screen: a collapsed customer section's parts match the filters but are
  // hidden, so select-all (and with it bulk delete) must not reach them.
  const [collapsedGroups, setCollapsedGroups] = useState<Set<string>>(new Set());
  const displayedParts = useMemo(
    () =>
      screenFilters.groupBy !== 'customer' || collapsedGroups.size === 0
        ? visibleParts
        : groupPartsByCustomer(visibleParts)
            .filter(group => !collapsedGroups.has(group.key))
            .flatMap(group => group.parts),
    [screenFilters.groupBy, collapsedGroups, visibleParts]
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
      ...serializePartsFilters(savableFilters),
    };
    persistDeviceFilters([entry, ...deviceFilters].slice(0, 12));
    setSaveFilterDialogOpen(false);
    showToast('success', `Saved filter "${entry.name}"`);
  };

  const applyDeviceFilter = (entry: DevicePartFilter) => {
    applySavedFilters(entry);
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
  const setListSearch = (value: string) => (screen === 'customer' ? setScopedSearch(value) : set({ search: value }));
  const chips: { key: string; label: string; remove: () => void }[] = [
    ...(screenFilters.search.trim()
      ? [{ key: 'search', label: `Search: ${screenFilters.search.trim()}`, remove: () => setListSearch('') }]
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
      <div className="space-y-4" data-tour="eng-parts">
        <PageHeader title="Parts & Assemblies" />
        <div className="card card-compact">
          <p role="status" className="sr-only">Loading parts</p>
          <div aria-hidden="true">
            <SkeletonTable rows={8} columns={6} />
          </div>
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
        <div
          role="alert"
          className="flex flex-wrap items-center justify-between gap-2 rounded-sm border border-fd-amber/40 bg-fd-amber/10 px-3 py-2 text-sm text-fd-amber"
        >
          <p>The parts list could not refresh. Displayed data may be out of date.</p>
          <button type="button" className="btn-ghost btn-sm" onClick={() => void loadParts()}>
            Retry
          </button>
        </div>
      )}

      {/* Header */}
      {screen === 'customer' && currentCustomer ? (
        <div className="space-y-2">
          <Link to="/parts" className="inline-flex items-center gap-1 text-sm text-fd-link hover:underline">
            <ChevronLeftIcon className="h-4 w-4" aria-hidden="true" />
            All customers
          </Link>
          <PageHeader
            title={
              <span className={currentCustomer.isNone ? 'text-fd-mute' : undefined}>{currentCustomer.label}</span>
            }
            description={<span className="tabular-nums">{customerStats}</span>}
            actions={
              <>
                <OverflowMenu items={menuItems} label="More parts actions" className="border border-fd-line p-2" />
                {canCreateParts && (
                  <Button onClick={() => setShowCreateModal(true)} className="flex items-center gap-2">
                    <PlusIcon className="h-4 w-4" aria-hidden="true" />
                    {currentCustomer.isNone ? 'New part' : `New ${currentCustomer.label} part`}
                  </Button>
                )}
              </>
            }
          />
          <div className="flex flex-wrap items-center gap-3">
            <div className="w-56">
              <ComboBox
                options={customerOptions}
                value={currentCustomer.isNone ? 'none' : `name:${currentCustomer.label}`}
                onChange={value => goToScreen({ customer: value === 'none' ? '' : value.replace(/^name:/, '') })}
                ariaLabel="Switch customer"
                placeholder="Switch customer"
                noResultsLabel="No matching customers"
                className="input py-1.5 text-sm"
              />
            </div>
          </div>
          <div className="flex flex-wrap items-center gap-3">
            <div className="relative min-w-[14rem] max-w-md flex-1">
              <MagnifyingGlassIcon
                className="absolute left-3 top-1/2 h-4 w-4 -translate-y-1/2 text-slate-500"
                aria-hidden="true"
              />
              <input
                type="search"
                placeholder={`Search ${currentCustomer.label} parts`}
                value={scopedSearch}
                onChange={event => setScopedSearch(event.target.value)}
                className="input py-2 pl-9 text-sm"
                aria-label={`Search ${currentCustomer.label} parts`}
              />
            </div>
          </div>
        </div>
      ) : (
        <>
          <PageHeader
            title="Parts & Assemblies"
            actions={
              <>
                <OverflowMenu items={menuItems} label="More parts actions" className="border border-fd-line p-2" />
                {canCreateParts && (
                  <Button onClick={() => setShowCreateModal(true)} className="flex items-center gap-2">
                    <PlusIcon className="h-4 w-4" aria-hidden="true" />
                    New part
                  </Button>
                )}
              </>
            }
          />
          <div className="flex flex-wrap items-center gap-3">
            <div className="relative min-w-[14rem] max-w-md flex-1">
              <MagnifyingGlassIcon
                className="absolute left-3 top-1/2 h-4 w-4 -translate-y-1/2 text-slate-500"
                aria-hidden="true"
              />
              {screen === 'customers' ? (
                <input
                  type="search"
                  placeholder="Search customers, part #, name"
                  value={customerSearch}
                  onChange={event => setCustomerSearch(event.target.value)}
                  className="input py-2 pl-9 text-sm"
                  aria-label="Search customers and parts"
                />
              ) : (
                <input
                  type="search"
                  placeholder="Search part #, name, customer"
                  value={filters.search}
                  onChange={event => set({ search: event.target.value })}
                  className="input py-2 pl-9 text-sm"
                  aria-label="Search parts"
                />
              )}
            </div>
          </div>

          <div className="flex flex-wrap items-center gap-3">
            <div role="group" aria-label="Parts view" className="inline-flex border border-fd-line bg-fd-panel">
              <button
                type="button"
                aria-pressed={screen === 'customers'}
                className={segmentClass(screen === 'customers')}
                onClick={() => goToScreen({})}
              >
                By customer
              </button>
              <button
                type="button"
                aria-pressed={screen === 'all'}
                className={`border-l border-fd-line ${segmentClass(screen === 'all')}`}
                onClick={() => goToScreen({ view: 'all' })}
              >
                All parts
              </button>
            </div>
            {screen === 'customers' && (
              <>
                <span className="text-sm text-fd-mute tabular-nums" aria-live="polite">
                  {plural(shownCustomerTotals.customers, 'customer')} · {plural(shownCustomerTotals.parts, 'part')}
                </span>
                <div className="ml-auto flex items-center gap-2">
                  <label htmlFor="parts-customer-sort" className="text-xs text-fd-mute">
                    Sort
                  </label>
                  <select
                    id="parts-customer-sort"
                    value={customerSort}
                    onChange={event => setCustomerSort(event.target.value as CustomerSort)}
                    className="input w-auto py-1 text-sm"
                  >
                    {CUSTOMER_SORT_OPTIONS.map(option => (
                      <option key={option.value} value={option.value}>
                        {option.label}
                      </option>
                    ))}
                  </select>
                  <div
                    role="group"
                    aria-label="Customer layout"
                    className="inline-flex border border-fd-line bg-fd-panel"
                  >
                    <button
                      type="button"
                      aria-pressed={customerLayout === 'cards'}
                      className={segmentClass(customerLayout === 'cards')}
                      onClick={() => setCustomerLayout('cards')}
                    >
                      Cards
                    </button>
                    <button
                      type="button"
                      aria-pressed={customerLayout === 'list'}
                      className={`border-l border-fd-line ${segmentClass(customerLayout === 'list')}`}
                      onClick={() => setCustomerLayout('list')}
                    >
                      List
                    </button>
                  </div>
                </div>
              </>
            )}
          </div>
        </>
      )}

      {screen === 'customers' ? (
        <div className="space-y-3">
          {landingPartMatches > 0 && (
            <p className="text-sm text-fd-body-2">
              {plural(landingPartMatches, 'part')} {landingPartMatches === 1 ? 'matches' : 'match'} &ldquo;
              {debouncedCustomerSearch}&rdquo; &mdash;{' '}
              <button type="button" onClick={showMatchingParts} className="text-fd-link hover:underline">
                show them
              </button>
            </p>
          )}
          <PartsCustomersView summaries={shownCustomers} layout={customerLayout} search={customerSearch} />
        </div>
      ) : (
        <>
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
              filters={screenFilters}
              onChange={next => {
                setFilters({
                  ...next,
                  search: filters.search,
                  groupBy: screen === 'customer' ? filters.groupBy : next.groupBy,
                });
              }}
              showGroupBy={screen !== 'customer'}
              counts={facetCounts}
              componentCount={componentCount}
              workspace={workspace}
              deviceFilters={deviceFilters}
              onSaveOnDevice={() => setSaveFilterDialogOpen(true)}
              onApplyDeviceFilter={applyDeviceFilter}
              onImportDeviceFilter={entry =>
                void workspace.saveView(entry.name, 'private', serializePartsFilters(parsePartsFilters(entry)))
              }
              onDeleteDeviceFilter={filterId =>
                persistDeviceFilters(deviceFilters.filter(item => item.id !== filterId))
              }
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
                {hasActivePartsFilters(screenFilters) && (
                  <button
                    type="button"
                    onClick={() => {
                      setFilters(prev => clearPartsFilters(prev));
                      if (screen === 'customer') setScopedSearch('');
                    }}
                    className="text-xs text-fd-link hover:underline"
                  >
                    Clear all
                  </button>
                )}
              </div>

              {selectedParts.length > 0 && (
                <div className="flex flex-col gap-2 rounded-sm border border-fd-blue/40 bg-fd-blue/10 px-3 py-2 sm:flex-row sm:items-center sm:justify-between">
                  <div className="text-sm text-fd-body tabular-nums">
                    <span className="font-semibold">{selectedParts.length}</span> part
                    {selectedParts.length !== 1 ? 's' : ''} selected
                    {visibleSelectedCount !== selectedParts.length && (
                      <span className="text-fd-mute"> · {visibleSelectedCount} visible in current filter</span>
                    )}
                  </div>
                  <div className="flex flex-wrap gap-2">
                    <Button
                      variant="secondary"
                      size="sm"
                      onClick={copySelectedParts}
                      className="flex items-center gap-2"
                    >
                      <ClipboardDocumentListIcon className="h-4 w-4" aria-hidden="true" />
                      Copy list
                    </Button>
                    <Button
                      variant="secondary"
                      size="sm"
                      onClick={exportSelectedParts}
                      className="flex items-center gap-2"
                    >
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
                groupBy={screenFilters.groupBy}
                showCustomerColumn={screen !== 'customer'}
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
        </>
      )}

      <NewPartModal
        open={showCreateModal}
        onClose={() => setShowCreateModal(false)}
        canPublish={canPublish}
        initialCustomerName={
          screen === 'customer' && currentCustomer && !currentCustomer.isNone ? currentCustomer.label : undefined
        }
      />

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
