import React, { useState, useEffect, useMemo, useRef, useCallback } from 'react';
import api from '../services/api';
import EntityPicker from '../components/operations/EntityPicker';
import {
  PlusIcon,
  MagnifyingGlassIcon,
  ArrowPathIcon,
  XMarkIcon,
  ArrowRightOnRectangleIcon,
  ArrowLeftOnRectangleIcon,
  WrenchScrewdriverIcon,
} from '@heroicons/react/24/outline';
import { Modal } from '../components/ui/Modal';
import { PageHeader } from '../components/ui/PageHeader';
import { useDebouncedValue } from '../hooks/useDebouncedValue';
import { formatCentralDate, formatCentralDateTime } from '../utils/centralTime';
import {
  ErrorState,
  useToast,
  StatusBadge,
  DataTable,
  DataTableColumn,
  MobileDataCard,
  Button,
  FormField,
  Tabs,
} from '../components/ui';
import OwnershipFields from '../components/ownership/OwnershipFields';
import OwnershipChip from '../components/ownership/OwnershipChip';
import { useOwnerDirectory } from '../hooks/useOwnerDirectory';
import type { OwnershipInfo, OwnershipSelection, OwnershipType } from '../types/ownership';
import { COMPANY_OWNERSHIP, isOwnershipComplete, ownershipLabel, ownershipOf, ownershipPayload } from '../utils/ownership';

// A tool or fixture may be customer- or supplier-owned property (AS9100D 8.5.3) —
// customer-furnished tooling is the classic case. Absent = company-owned.
interface Tool extends OwnershipInfo {
  id: number;
  tool_number: string;
  name: string;
  description?: string;
  tool_type: string;
  status: string;
  location?: string;
  assigned_to?: string;
  assigned_to_name?: string;
  manufacturer?: string;
  model_number?: string;
  serial_number?: string;
  purchase_date?: string;
  purchase_cost?: number;
  max_uses?: number;
  current_uses: number;
  max_life_hours?: number;
  current_life_hours: number;
  last_inspection_date?: string;
  next_inspection_date?: string;
  next_replacement_date?: string;
  notes?: string;
  is_active: boolean;
  created_at: string;
}

interface Dashboard {
  total_tools: number;
  checked_out: number;
  replacement_due: number;
  inspection_due: number;
  by_status: Record<string, number>;
  by_type: Record<string, number>;
}

type Tab = 'all' | 'checked_out' | 'replacement' | 'inspection';

export default function ToolManagement() {
  const { showToast } = useToast();
  const [actionBusy, setActionBusy] = useState(false);
  const [actionError, setActionError] = useState('');
  const [tools, setTools] = useState<Tool[]>([]);
  const [dashboard, setDashboard] = useState<Dashboard | null>(null);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState('');
  const tabRequest = useRef(0);
  const [historyLoading, setHistoryLoading] = useState(false);
  const [historyError, setHistoryError] = useState(false);
  const [tabError, setTabError] = useState(false);
  const [search, setSearch] = useState('');
  const debouncedSearch = useDebouncedValue(search, 250);
  const [statusFilter, setStatusFilter] = useState('');
  const [typeFilter, setTypeFilter] = useState('');
  const [ownershipFilter, setOwnershipFilter] = useState<'' | OwnershipType>('');
  const [activeTab, setActiveTab] = useState<Tab>('all');
  const [showCreateModal, setShowCreateModal] = useState(false);
  const [showCheckoutModal, setShowCheckoutModal] = useState(false);
  const [showCheckinModal, setShowCheckinModal] = useState(false);
  const [selectedTool, setSelectedTool] = useState<Tool | null>(null);
  const [detailTool, setDetailTool] = useState<Tool | null>(null);
  const [showDetailModal, setShowDetailModal] = useState(false);
  const [toolHistory, setToolHistory] = useState<any[]>([]);

  const [createForm, setCreateForm] = useState({
    tool_number: '',
    name: '',
    description: '',
    tool_type: 'cutting_tool',
    location: '',
    manufacturer: '',
    model_number: '',
    serial_number: '',
    purchase_cost: '',
    max_uses: '',
    max_life_hours: '',
  });
  const [createOwnership, setCreateOwnership] = useState<OwnershipSelection>(COMPANY_OWNERSHIP);
  // Customer / supplier lists for the create form's owner picker — fetched only when
  // the picker is switched away from company-owned, never on page load.
  const ownerDirectory = useOwnerDirectory();
  const [checkoutForm, setCheckoutForm] = useState({ checked_out_to: '', work_order_id: '', notes: '' });
  const [checkinForm, setCheckinForm] = useState({ condition: 'good', notes: '', uses_this_session: '' });

  const loadData = useCallback(async () => {
    try {
      setError('');
      setDashboard(await api.getToolDashboard());
    } catch {
      setError('Unable to load tool dashboard.');
    }
  }, []);
  useEffect(() => {
    loadData();
  }, [loadData]);

  const loadTabData = useCallback(async (tab: Tab) => {
    const request = ++tabRequest.current;
    setLoading(true);
    try {
      setTabError(false);
      let data: Tool[] = [];
      if (tab === 'checked_out') data = await api.getToolsCheckedOut();
      else if (tab === 'replacement') data = await api.getToolsReplacementDue();
      else if (tab === 'inspection') data = await api.getToolsInspectionDue();
      else data = await api.getTools({ include_inactive: false });
      if (request === tabRequest.current) setTools(data || []);
    } catch (err) {
      console.error('Failed to load tab data:', err);
      if (request === tabRequest.current) setTabError(true);
    } finally {
      if (request === tabRequest.current) setLoading(false);
    }
  }, []);

  useEffect(() => {
    loadTabData(activeTab);
  }, [activeTab, loadTabData]);

  const filteredTools = useMemo(() => {
    return tools.filter(t => {
      if (statusFilter && t.status !== statusFilter) return false;
      if (typeFilter && t.tool_type !== typeFilter) return false;
      if (ownershipFilter && ownershipOf(t) !== ownershipFilter) return false;
      if (debouncedSearch) {
        const s = debouncedSearch.toLowerCase();
        return (
          t.tool_number?.toLowerCase().includes(s) ||
          t.name?.toLowerCase().includes(s) ||
          t.serial_number?.toLowerCase().includes(s) ||
          t.location?.toLowerCase().includes(s)
        );
      }
      return true;
    });
  }, [tools, statusFilter, typeFilter, ownershipFilter, debouncedSearch]);

  const handleCreate = async () => {
    if (actionBusy) return;
    if (!isOwnershipComplete(createOwnership)) {
      setActionError(
        createOwnership.ownership === 'customer'
          ? 'Choose the customer that owns this tool.'
          : 'Choose the supplier that owns this tool.'
      );
      return;
    }
    setActionBusy(true);
    setActionError('');
    try {
      await api.createTool({
        ...createForm,
        purchase_cost: createForm.purchase_cost ? parseFloat(createForm.purchase_cost) : undefined,
        max_uses: createForm.max_uses ? parseInt(createForm.max_uses) : undefined,
        max_life_hours: createForm.max_life_hours ? parseFloat(createForm.max_life_hours) : undefined,
        ...ownershipPayload(createOwnership),
      });
      setShowCreateModal(false);
      setCreateOwnership(COMPANY_OWNERSHIP);
      setCreateForm({
        tool_number: '',
        name: '',
        description: '',
        tool_type: 'cutting_tool',
        location: '',
        manufacturer: '',
        model_number: '',
        serial_number: '',
        purchase_cost: '',
        max_uses: '',
        max_life_hours: '',
      });
      loadData();
      loadTabData(activeTab);
    } catch (err: any) {
      const detail = err.response?.data?.detail;
      setActionError(
        typeof detail === 'string'
          ? detail
          : Array.isArray(detail)
            ? detail.map((item: any) => item.msg).join('; ')
            : 'Unable to save. Check your entries and try again.'
      );
      showToast('error', err.response?.data?.detail || 'Failed to create tool');
    } finally {
      setActionBusy(false);
    }
  };

  const handleCheckout = async () => {
    if (!selectedTool) return;
    if (actionBusy) return;
    setActionBusy(true);
    setActionError('');
    try {
      await api.checkoutTool(selectedTool.id, {
        ...checkoutForm,
        work_order_id: checkoutForm.work_order_id ? parseInt(checkoutForm.work_order_id) : undefined,
      });
      setShowCheckoutModal(false);
      setCheckoutForm({ checked_out_to: '', work_order_id: '', notes: '' });
      loadData();
      loadTabData(activeTab);
    } catch (err: any) {
      const detail = err.response?.data?.detail;
      setActionError(
        typeof detail === 'string'
          ? detail
          : Array.isArray(detail)
            ? detail.map((item: any) => item.msg).join('; ')
            : 'Unable to save. Check your entries and try again.'
      );
      showToast('error', err.response?.data?.detail || 'Failed to checkout tool');
    } finally {
      setActionBusy(false);
    }
  };

  const handleCheckin = async () => {
    if (!selectedTool) return;
    if (actionBusy) return;
    setActionBusy(true);
    setActionError('');
    try {
      await api.checkinTool(selectedTool.id, {
        ...checkinForm,
        uses_this_session: checkinForm.uses_this_session ? parseInt(checkinForm.uses_this_session) : undefined,
      });
      setShowCheckinModal(false);
      setCheckinForm({ condition: 'good', notes: '', uses_this_session: '' });
      loadData();
      loadTabData(activeTab);
    } catch (err: any) {
      const detail = err.response?.data?.detail;
      setActionError(
        typeof detail === 'string'
          ? detail
          : Array.isArray(detail)
            ? detail.map((item: any) => item.msg).join('; ')
            : 'Unable to save. Check your entries and try again.'
      );
      showToast('error', err.response?.data?.detail || 'Failed to checkin tool');
    } finally {
      setActionBusy(false);
    }
  };

  const openDetail = async (tool: Tool) => {
    setDetailTool(tool);
    setShowDetailModal(true);
    setToolHistory([]);
    setHistoryLoading(true);
    setHistoryError(false);
    try {
      const history = await api.getToolHistory(tool.id);
      setToolHistory(history || []);
    } catch {
      setHistoryError(true);
    } finally {
      setHistoryLoading(false);
    }
  };

  const renderRowActions = (tool: Tool) => (
    <div className="flex gap-1">
      {tool.status === 'available' && (
        <button
          onClick={e => {
            e.stopPropagation();
            setSelectedTool(tool);
            setShowCheckoutModal(true);
          }}
          className="text-xs px-2 py-1 bg-blue-500/100 text-white rounded hover:bg-blue-600"
          title="Checkout"
          aria-label="Checkout tool"
        >
          <ArrowRightOnRectangleIcon className="w-4 h-4" aria-hidden="true" />
        </button>
      )}
      {(tool.status === 'checked_out' || tool.status === 'in_use') && (
        <button
          onClick={e => {
            e.stopPropagation();
            setSelectedTool(tool);
            setShowCheckinModal(true);
          }}
          className="text-xs px-2 py-1 bg-green-500/100 text-white rounded hover:bg-green-600"
          title="Check In"
          aria-label="Check in tool"
        >
          <ArrowLeftOnRectangleIcon className="w-4 h-4" aria-hidden="true" />
        </button>
      )}
    </div>
  );

  const columns: Array<DataTableColumn<Tool>> = [
    {
      key: 'tool_number',
      header: 'Tool #',
      sortable: true,
      accessor: t => t.tool_number,
      className: 'font-medium text-blue-400',
    },
    {
      key: 'name',
      header: 'Name',
      sortable: true,
      accessor: t => t.name,
    },
    {
      key: 'tool_type',
      header: 'Type',
      sortable: true,
      accessor: t => t.tool_type,
      className: 'capitalize',
      render: t => t.tool_type?.replace(/_/g, ' '),
    },
    {
      key: 'status',
      header: 'Status',
      sortable: true,
      accessor: t => t.status,
      render: t => <StatusBadge status={t.status} />,
    },
    {
      key: 'location',
      header: 'Location',
      sortable: true,
      accessor: t => t.location ?? '',
      render: t => t.location || '-',
    },
    {
      // Company tooling renders nothing; only property that is not the company's is labelled.
      key: 'ownership',
      header: 'Ownership',
      sortable: true,
      accessor: t => ownershipLabel(t) ?? '',
      csv: t => ownershipLabel(t) ?? 'Company',
      render: t => <OwnershipChip record={t} />,
    },
    {
      key: 'uses',
      header: 'Uses',
      sortable: true,
      align: 'right',
      accessor: t => t.current_uses,
      csv: t => `${t.current_uses}${t.max_uses ? ` / ${t.max_uses}` : ''}`,
      render: t => `${t.current_uses}${t.max_uses ? ` / ${t.max_uses}` : ''}`,
    },
    {
      key: 'actions',
      header: 'Actions',
      render: t => renderRowActions(t),
    },
  ];

  const renderToolCard = (tool: Tool) => (
    <MobileDataCard
      title={tool.tool_number}
      subtitle={tool.name}
      badge={<StatusBadge status={tool.status} />}
      onClick={() => openDetail(tool)}
      fields={[
        { label: 'Type', value: <span className="capitalize">{tool.tool_type?.replace(/_/g, ' ')}</span> },
        { label: 'Location', value: tool.location || '-' },
        { label: 'Uses', value: `${tool.current_uses}${tool.max_uses ? ` / ${tool.max_uses}` : ''}` },
        ...(ownershipLabel(tool) ? [{ label: 'Ownership', value: <OwnershipChip record={tool} />, fullWidth: true }] : []),
      ]}
      actions={renderRowActions(tool)}
    />
  );

  if (loading) {
    return (
      <div className="space-y-4">
        <PageHeader title="Tool & Fixture Management" />
        <p className="sr-only" role="status">
          Loading tools
        </p>
        <div className="h-64 animate-pulse rounded-sm border border-fd-line bg-fd-panel" />
      </div>
    );
  }

  if (error) {
    return (
      <div className="space-y-4">
        <PageHeader title="Tool & Fixture Management" />
        <ErrorState message={error} onRetry={loadData} />
      </div>
    );
  }

  const tabs: { key: Tab; label: string; count?: number }[] = [
    { key: 'all', label: 'All Tools', count: dashboard?.total_tools },
    { key: 'checked_out', label: 'Checked Out', count: dashboard?.checked_out },
    { key: 'replacement', label: 'Replacement Due', count: dashboard?.replacement_due },
    { key: 'inspection', label: 'Inspection Due', count: dashboard?.inspection_due },
  ];

  const toolsPanelId = `tools-panel-${activeTab}`;

  return (
    <div className="space-y-4">
      <PageHeader
        title="Tool & Fixture Management"
        actions={
          <Button
            variant={!loading && !tabError && filteredTools.length === 0 ? 'secondary' : 'primary'}
            onClick={() => setShowCreateModal(true)}
            className="inline-flex items-center"
          >
            <PlusIcon className="w-5 h-5 mr-2" />
            New Tool
          </Button>
        }
      />

      {/* Counts stay on the tab badges. The shared badge skin stays neutral. */}
      <Tabs
        tabs={tabs.map(tab => ({
          id: tab.key,
          label: tab.label,
          badge: tab.count,
          panelId: `tools-panel-${tab.key}`,
        }))}
        activeTab={activeTab}
        onChange={tabId => setActiveTab(tabId as Tab)}
      />

      <div role="tabpanel" id={toolsPanelId} aria-labelledby={`${toolsPanelId}-tab`} className="space-y-4">
      {/* Filters */}
      <div className="flex gap-3 flex-wrap">
        <div className="relative flex-1 min-w-[200px]">
          <MagnifyingGlassIcon className="absolute left-3 top-2.5 w-5 h-5 text-slate-400" />
          <input
            type="text"
            placeholder="Search tools..."
            aria-label="Search tools"
            value={search}
            onChange={e => setSearch(e.target.value)}
            className="w-full pl-10 pr-4 py-2 border border-slate-600 rounded-lg focus:ring-2 focus:ring-blue-500"
          />
        </div>
        <select
          value={statusFilter}
          onChange={e => setStatusFilter(e.target.value)}
          className="px-3 py-2 border border-slate-600 rounded-lg"
        >
          <option value="">All Statuses</option>
          <option value="available">Available</option>
          <option value="checked_out">Checked Out</option>
          <option value="maintenance">Maintenance</option>
          <option value="needs_repair">Needs Repair</option>
          <option value="retired">Retired</option>
        </select>
        <select
          value={typeFilter}
          onChange={e => setTypeFilter(e.target.value)}
          className="px-3 py-2 border border-slate-600 rounded-lg"
        >
          <option value="">All Types</option>
          <option value="cutting_tool">Cutting Tool</option>
          <option value="fixture">Fixture</option>
          <option value="jig">Jig</option>
          <option value="gauge">Gauge</option>
          <option value="die">Die</option>
          <option value="mold">Mold</option>
          <option value="other">Other</option>
        </select>
        <select
          value={ownershipFilter}
          onChange={e => setOwnershipFilter(e.target.value as '' | OwnershipType)}
          className="px-3 py-2 border border-slate-600 rounded-lg"
          aria-label="Filter by ownership"
        >
          <option value="">All Owners</option>
          <option value="company">Company-owned</option>
          <option value="customer">Customer-owned</option>
          <option value="supplier">Supplier-owned</option>
        </select>
        <button
          onClick={loadData}
          className="p-2 text-slate-400 hover:text-slate-300"
          title="Refresh"
          aria-label="Refresh tools"
        >
          <ArrowPathIcon className="w-5 h-5" aria-hidden="true" />
        </button>
      </div>

      {/* Table */}
      <DataTable
        columns={columns}
        data={filteredTools}
        rowKey={t => t.id}
        onRowClick={openDetail}
        defaultSort={{ key: 'tool_number', dir: 'asc' }}
        pageSize={25}
        csvExport={{ filename: 'tools' }}
        error={tabError}
        onRetry={() => loadTabData(activeTab)}
        empty={{
          icon: WrenchScrewdriverIcon,
          title: search.trim() || statusFilter || typeFilter || ownershipFilter
            ? 'No tools found'
            : activeTab === 'all' ? 'No tools yet' : 'No tools in this view',
          description:
            search.trim() || statusFilter || typeFilter || ownershipFilter
              ? 'No tools match the current filters.'
              : activeTab === 'all'
                ? 'Add the first tool or fixture to start tracking your crib.'
                : 'No tools currently need attention in this view.',
          action: { label: 'New Tool', onClick: () => setShowCreateModal(true) },
        }}
        mobileCards={renderToolCard}
      />
      </div>

      {/* Tool Detail Modal */}
      <Modal open={showDetailModal && !!detailTool} onClose={() => setShowDetailModal(false)} size="lg" padded={false}>
        {actionError && (
          <p role="alert" className="text-red-300 p-3">
            {actionError}
          </p>
        )}
        {actionBusy && (
          <p role="status" className="text-slate-400 p-3">
            Saving…
          </p>
        )}
        {detailTool && (
          <>
            <div className="flex justify-between items-center border-b border-fd-line p-4">
              <div className="flex items-center gap-3">
                <h3 className="text-lg font-semibold text-fd-ink">
                  {detailTool.tool_number} — {detailTool.name}
                </h3>
                <StatusBadge status={detailTool.status} />
                <OwnershipChip record={detailTool} />
              </div>
              <button
                onClick={() => setShowDetailModal(false)}
                aria-label="Close"
                className="text-fd-mute hover:text-fd-ink"
              >
                <XMarkIcon className="w-5 h-5" aria-hidden="true" />
              </button>
            </div>
            <div className="p-4 grid grid-cols-1 md:grid-cols-3 gap-4">
              <div>
                <h4 className="font-medium text-slate-300 mb-2">Details</h4>
                <div className="space-y-1 text-sm">
                  <div>
                    <span className="text-slate-400">Manufacturer:</span> {detailTool.manufacturer || '-'}
                  </div>
                  <div>
                    <span className="text-slate-400">Model:</span> {detailTool.model_number || '-'}
                  </div>
                  <div>
                    <span className="text-slate-400">Serial:</span> {detailTool.serial_number || '-'}
                  </div>
                  <div>
                    <span className="text-slate-400">Purchase Cost:</span>{' '}
                    {detailTool.purchase_cost ? `$${detailTool.purchase_cost.toFixed(2)}` : '-'}
                  </div>
                  <div>
                    <span className="text-slate-400">Purchase Date:</span>{' '}
                    {detailTool.purchase_date ? formatCentralDate(detailTool.purchase_date) : '-'}
                  </div>
                </div>
              </div>
              <div>
                <h4 className="font-medium text-slate-300 mb-2">Usage &amp; Life</h4>
                <div className="space-y-1 text-sm">
                  <div>
                    <span className="text-slate-400">Uses:</span> {detailTool.current_uses}
                    {detailTool.max_uses ? ` / ${detailTool.max_uses}` : ''}
                  </div>
                  <div>
                    <span className="text-slate-400">Life Hours:</span> {detailTool.current_life_hours.toFixed(1)}
                    {detailTool.max_life_hours ? ` / ${detailTool.max_life_hours}` : ''} hrs
                  </div>
                  <div>
                    <span className="text-slate-400">Last Inspection:</span>{' '}
                    {detailTool.last_inspection_date ? formatCentralDate(detailTool.last_inspection_date) : '-'}
                  </div>
                  <div>
                    <span className="text-slate-400">Next Inspection:</span>{' '}
                    {detailTool.next_inspection_date ? formatCentralDate(detailTool.next_inspection_date) : '-'}
                  </div>
                  {detailTool.notes && (
                    <div>
                      <span className="text-slate-400">Notes:</span> {detailTool.notes}
                    </div>
                  )}
                </div>
              </div>
              <div>
                <h4 className="font-medium text-slate-300 mb-2">Recent History</h4>
                {historyLoading ? (
                  <p role="status">Loading history…</p>
                ) : historyError ? (
                  <p role="alert">
                    Unable to load history.{' '}
                    <button className="underline" onClick={() => openDetail(detailTool)}>
                      Retry
                    </button>
                  </p>
                ) : toolHistory.length === 0 ? (
                  <p className="text-sm text-slate-400">No history</p>
                ) : (
                  <div className="space-y-2 max-h-40 overflow-y-auto">
                    {toolHistory.slice(0, 10).map((h: any, i: number) => (
                      <div key={i} className="text-xs border-l-2 border-slate-600 pl-2">
                        <div className="font-medium">{h.action || h.event_type}</div>
                        <div className="text-slate-400">{h.created_at ? formatCentralDateTime(h.created_at) : ''}</div>
                        {h.notes && <div className="text-slate-400">{h.notes}</div>}
                      </div>
                    ))}
                  </div>
                )}
              </div>
            </div>
            <div className="flex justify-end gap-2 p-4 border-t">
              {detailTool.status === 'available' && (
                <Button
                  onClick={() => {
                    setSelectedTool(detailTool);
                    setShowDetailModal(false);
                    setShowCheckoutModal(true);
                  }}
                >
                  Checkout
                </Button>
              )}
              {(detailTool.status === 'checked_out' || detailTool.status === 'in_use') && (
                <button
                  onClick={() => {
                    setSelectedTool(detailTool);
                    setShowDetailModal(false);
                    setShowCheckinModal(true);
                  }}
                  className="px-4 py-2 bg-green-600 text-white rounded-lg hover:bg-green-700"
                >
                  Check In
                </button>
              )}
              <Button variant="secondary" onClick={() => setShowDetailModal(false)}>
                Close
              </Button>
            </div>
          </>
        )}
      </Modal>

      {/* Create Tool Modal */}
      <Modal
        open={showCreateModal}
        onClose={() => setShowCreateModal(false)}
        size="lg"
        closeOnBackdrop={false}
        padded={false}
      >
        {actionError && (
          <p role="alert" className="text-red-300 p-3">
            {actionError}
          </p>
        )}
        {actionBusy && (
          <p role="status" className="text-slate-400 p-3">
            Saving…
          </p>
        )}
        <div className="flex justify-between items-center border-b border-fd-line p-4">
          <h3 className="text-lg font-semibold text-fd-ink">New Tool</h3>
          <button onClick={() => setShowCreateModal(false)} aria-label="Close" className="text-fd-mute hover:text-fd-ink">
            <XMarkIcon className="w-5 h-5" aria-hidden="true" />
          </button>
        </div>
        <div className="p-4 space-y-3">
          <div className="grid grid-cols-2 gap-3">
            <FormField label="Tool Number" required labelClassName="block text-sm font-medium text-slate-300 mb-1">
              {field => (
                <input
                  {...field}
                  type="text"
                  value={createForm.tool_number}
                  onChange={e => setCreateForm(f => ({ ...f, tool_number: e.target.value }))}
                  className="w-full px-3 py-2 border rounded-lg"
                />
              )}
            </FormField>
            <FormField label="Name" required labelClassName="block text-sm font-medium text-slate-300 mb-1">
              {field => (
                <input
                  {...field}
                  type="text"
                  value={createForm.name}
                  onChange={e => setCreateForm(f => ({ ...f, name: e.target.value }))}
                  className="w-full px-3 py-2 border rounded-lg"
                />
              )}
            </FormField>
          </div>
          <FormField label="Type" labelClassName="block text-sm font-medium text-slate-300 mb-1">
            {field => (
              <select
                {...field}
                value={createForm.tool_type}
                onChange={e => setCreateForm(f => ({ ...f, tool_type: e.target.value }))}
                className="w-full px-3 py-2 border rounded-lg"
              >
                <option value="cutting_tool">Cutting Tool</option>
                <option value="fixture">Fixture</option>
                <option value="jig">Jig</option>
                <option value="gauge">Gauge</option>
                <option value="die">Die</option>
                <option value="mold">Mold</option>
                <option value="other">Other</option>
              </select>
            )}
          </FormField>
          <FormField label="Description" labelClassName="block text-sm font-medium text-slate-300 mb-1">
            {field => (
              <textarea
                {...field}
                value={createForm.description}
                onChange={e => setCreateForm(f => ({ ...f, description: e.target.value }))}
                rows={2}
                className="w-full px-3 py-2 border rounded-lg"
              />
            )}
          </FormField>
          <div className="grid grid-cols-2 gap-3">
            <FormField label="Location" labelClassName="block text-sm font-medium text-slate-300 mb-1">
              {field => (
                <input
                  {...field}
                  type="text"
                  value={createForm.location}
                  onChange={e => setCreateForm(f => ({ ...f, location: e.target.value }))}
                  className="w-full px-3 py-2 border rounded-lg"
                />
              )}
            </FormField>
            <FormField label="Manufacturer" labelClassName="block text-sm font-medium text-slate-300 mb-1">
              {field => (
                <input
                  {...field}
                  type="text"
                  value={createForm.manufacturer}
                  onChange={e => setCreateForm(f => ({ ...f, manufacturer: e.target.value }))}
                  className="w-full px-3 py-2 border rounded-lg"
                />
              )}
            </FormField>
          </div>
          <OwnershipFields
            value={createOwnership}
            onChange={setCreateOwnership}
            directory={ownerDirectory}
            disabled={actionBusy}
            labelClassName="block text-sm font-medium text-slate-300 mb-1"
          />
          <div className="grid grid-cols-3 gap-3">
            <FormField label="Purchase Cost" labelClassName="block text-sm font-medium text-slate-300 mb-1">
              {field => (
                <input
                  {...field}
                  type="number"
                  value={createForm.purchase_cost}
                  onChange={e => setCreateForm(f => ({ ...f, purchase_cost: e.target.value }))}
                  className="w-full px-3 py-2 border rounded-lg"
                />
              )}
            </FormField>
            <FormField label="Max Uses" labelClassName="block text-sm font-medium text-slate-300 mb-1">
              {field => (
                <input
                  {...field}
                  type="number"
                  value={createForm.max_uses}
                  onChange={e => setCreateForm(f => ({ ...f, max_uses: e.target.value }))}
                  className="w-full px-3 py-2 border rounded-lg"
                />
              )}
            </FormField>
            <FormField label="Max Life (hrs)" labelClassName="block text-sm font-medium text-slate-300 mb-1">
              {field => (
                <input
                  {...field}
                  type="number"
                  value={createForm.max_life_hours}
                  onChange={e => setCreateForm(f => ({ ...f, max_life_hours: e.target.value }))}
                  className="w-full px-3 py-2 border rounded-lg"
                />
              )}
            </FormField>
          </div>
        </div>
        <div className="flex justify-end gap-2 p-4 border-t">
          <Button variant="secondary" onClick={() => setShowCreateModal(false)}>
            Cancel
          </Button>
          <Button
            onClick={handleCreate}
            disabled={actionBusy || !createForm.tool_number || !createForm.name || !isOwnershipComplete(createOwnership)}
          >
            Create
          </Button>
        </div>
      </Modal>

      {/* Checkout Modal */}
      <Modal
        open={showCheckoutModal && !!selectedTool}
        onClose={() => setShowCheckoutModal(false)}
        size="md"
        closeOnBackdrop={false}
        padded={false}
      >
        {actionError && (
          <p role="alert" className="text-red-300 p-3">
            {actionError}
          </p>
        )}
        {actionBusy && (
          <p role="status" className="text-slate-400 p-3">
            Saving…
          </p>
        )}
        {selectedTool && (
          <>
            <div className="flex justify-between items-center border-b border-fd-line p-4">
              <h3 className="text-lg font-semibold text-fd-ink">Checkout: {selectedTool.tool_number}</h3>
              <button
                onClick={() => setShowCheckoutModal(false)}
                aria-label="Close"
                className="text-fd-mute hover:text-fd-ink"
              >
                <XMarkIcon className="w-5 h-5" aria-hidden="true" />
              </button>
            </div>
            <div className="p-4 space-y-3">
              <FormField label="Checked Out To" required labelClassName="block text-sm font-medium text-slate-300 mb-1">
                {field => (
                  <EntityPicker
                    {...field}
                    kind="user"
                    valueMode="label"
                    value={checkoutForm.checked_out_to}
                    onChange={value => setCheckoutForm(f => ({ ...f, checked_out_to: value }))}
                  />
                )}
              </FormField>
              <FormField label="Work Order" labelClassName="block text-sm font-medium text-slate-300 mb-1">
                {field => (
                  <EntityPicker
                    {...field}
                    kind="workOrder"
                    value={checkoutForm.work_order_id}
                    onChange={value => setCheckoutForm(f => ({ ...f, work_order_id: value }))}
                  />
                )}
              </FormField>
              <FormField label="Notes" labelClassName="block text-sm font-medium text-slate-300 mb-1">
                {field => (
                  <textarea
                    {...field}
                    value={checkoutForm.notes}
                    onChange={e => setCheckoutForm(f => ({ ...f, notes: e.target.value }))}
                    rows={2}
                    className="w-full px-3 py-2 border rounded-lg"
                  />
                )}
              </FormField>
            </div>
            <div className="flex justify-end gap-2 p-4 border-t">
              <Button variant="secondary" onClick={() => setShowCheckoutModal(false)}>
                Cancel
              </Button>
              <Button onClick={handleCheckout} disabled={actionBusy || !checkoutForm.checked_out_to}>
                Checkout
              </Button>
            </div>
          </>
        )}
      </Modal>

      {/* Checkin Modal */}
      <Modal
        open={showCheckinModal && !!selectedTool}
        onClose={() => setShowCheckinModal(false)}
        size="md"
        closeOnBackdrop={false}
        padded={false}
      >
        {actionError && (
          <p role="alert" className="text-red-300 p-3">
            {actionError}
          </p>
        )}
        {actionBusy && (
          <p role="status" className="text-slate-400 p-3">
            Saving…
          </p>
        )}
        {selectedTool && (
          <>
            <div className="flex justify-between items-center border-b border-fd-line p-4">
              <h3 className="text-lg font-semibold text-fd-ink">Check In: {selectedTool.tool_number}</h3>
              <button
                onClick={() => setShowCheckinModal(false)}
                aria-label="Close"
                className="text-fd-mute hover:text-fd-ink"
              >
                <XMarkIcon className="w-5 h-5" aria-hidden="true" />
              </button>
            </div>
            <div className="p-4 space-y-3">
              <FormField label="Condition" labelClassName="block text-sm font-medium text-slate-300 mb-1">
                {field => (
                  <select
                    {...field}
                    value={checkinForm.condition}
                    onChange={e => setCheckinForm(f => ({ ...f, condition: e.target.value }))}
                    className="w-full px-3 py-2 border rounded-lg"
                  >
                    <option value="good">Good</option>
                    <option value="worn">Worn</option>
                    <option value="damaged">Damaged</option>
                    <option value="needs_repair">Needs Repair</option>
                  </select>
                )}
              </FormField>
              <FormField label="Uses This Session" labelClassName="block text-sm font-medium text-slate-300 mb-1">
                {field => (
                  <input
                    {...field}
                    type="number"
                    value={checkinForm.uses_this_session}
                    onChange={e => setCheckinForm(f => ({ ...f, uses_this_session: e.target.value }))}
                    className="w-full px-3 py-2 border rounded-lg"
                  />
                )}
              </FormField>
              <FormField label="Notes" labelClassName="block text-sm font-medium text-slate-300 mb-1">
                {field => (
                  <textarea
                    {...field}
                    value={checkinForm.notes}
                    onChange={e => setCheckinForm(f => ({ ...f, notes: e.target.value }))}
                    rows={2}
                    className="w-full px-3 py-2 border rounded-lg"
                  />
                )}
              </FormField>
            </div>
            <div className="flex justify-end gap-2 p-4 border-t">
              <Button variant="secondary" onClick={() => setShowCheckinModal(false)}>
                Cancel
              </Button>
              <button
                onClick={handleCheckin}
                className="px-4 py-2 bg-green-600 text-white rounded-lg hover:bg-green-700"
              >
                Check In
              </button>
            </div>
          </>
        )}
      </Modal>
    </div>
  );
}
