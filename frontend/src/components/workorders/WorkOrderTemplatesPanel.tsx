/**
 * Work Order Templates — the catalog of jobs the shop re-runs.
 *
 * A template is a NAME plus its own captured copy of a work order's plan (owner
 * decision 2026-11-30). The plan is captured when the template is saved and
 * replaced only by REFRESH (`POST /work-order-templates/{id}/refresh`), which
 * re-captures it from a live work order the planner picks — by default the one it
 * was saved from. Editing that job afterwards changes nothing here; the "Plan"
 * column summarizes the STORED plan and each row says when it was captured, so a
 * planner can tell a stale template from a fresh one and refresh it on purpose.
 *
 * ---------------------------------------------------------------------------
 * A DELETED SOURCE JOB IS PROVENANCE, NOT A BROKEN TEMPLATE
 * ---------------------------------------------------------------------------
 * The template builds from its own stored plan, so the job it was saved from
 * being deleted changes nothing it produces. The server reports it as the
 * informational `plan.source_work_order_deleted`, and the row gets a MUTED
 * provenance note ("saved from WO-…, since deleted") — never a warning, because
 * there is nothing here for the planner to fix.
 *
 * It does still say WHERE the job went, because someone who wants the JOB back —
 * a different want from using the template — otherwise has nowhere to look: Work
 * Orders → Deleted, the `deleted_only=true` archive with a Restore control on
 * every row. That pointer renders only for the admin/manager population that can
 * actually restore (`canRestoreWorkOrders`); for everyone else the tab falls back
 * to the orders list, and a dead link is worse than a shorter note.
 *
 * ---------------------------------------------------------------------------
 * AN UNUSABLE TEMPLATE IS FLAGGED, NEVER HIDDEN
 * ---------------------------------------------------------------------------
 * A template with no plan to build from still comes back with
 * `plan.available = false` and a reason (`plan_snapshot_unreadable` is fixed by
 * Refresh, which stays enabled on such a row). Filtering it out here would be the mask
 * trap invariant 3 documents: the row would simply vanish, and the fixes all start
 * with seeing it. So the row renders, carries the reason in words, and its Use
 * action is disabled to match the server's 409. The reason vocabulary is the
 * server's and is OPEN — an unrecognized token renders its own sentence rather
 * than being dropped.
 *
 * ---------------------------------------------------------------------------
 * EVERY WRITE HERE IS SERVER-GATED, THEREFORE NON-OPTIMISTIC
 * ---------------------------------------------------------------------------
 * Rename can collide with another live name (409, case-insensitive); delete can
 * 404 on a row another session already removed; refresh can 409 when someone
 * else refreshed the template since this list was read (compare-and-swap on
 * `plan_captured_at`) or 404 on a deleted work order; use can be refused for a retired
 * part or an unreleased process sheet. Nothing is painted before the server
 * answers: the dialogs hold `pending`, and the catalog is re-read from the
 * server rather than patched in place.
 *
 * Reads and writes alike are role-gated to admin/manager/supervisor — the trio
 * `work_orders:edit` maps to — so the tab itself is gated on that permission and
 * this panel assumes it.
 */

import React, { useCallback, useEffect, useMemo, useRef, useState } from 'react';
import { Link } from 'react-router-dom';
import {
  BookmarkSquareIcon,
  MagnifyingGlassIcon,
  ArrowPathIcon,
  FireIcon,
  PencilSquareIcon,
  PlayIcon,
  TrashIcon,
} from '@heroicons/react/24/outline';

import api from '../../services/api';
import {
  Button,
  ConfirmDialog,
  DataTable,
  InputDialog,
  StatusBadge,
  useToast,
} from '../ui';
import type { DataTableColumn, DataTableEmpty } from '../ui';
import { useDebouncedValue } from '../../hooks/useDebouncedValue';
import { formatCentralDate } from '../../utils/centralTime';
import { serverErrorDetail } from './copyPlanSkips';
import UseTemplateModal, { templateUnavailableSentence } from './UseTemplateModal';
import { TEMPLATE_NAME_MAX_LENGTH } from './SaveAsTemplateModal';
import RefreshTemplateModal, { planCapturedLabel } from './RefreshTemplateModal';
import TemplateNestsModal from './TemplateNestsModal';
import { apiErrorStatus } from '../../utils/apiError';
import type {
  WorkOrderTemplate,
  WorkOrderTemplateRefreshPayload,
  WorkOrderTemplateUseResult,
} from '../../types';

export interface WorkOrderTemplatesPanelProps {
  /**
   * Where the created draft(s) go. The panel does not navigate itself — the same
   * split the Duplicate dialog uses, so the hand-off shape stays one thing.
   *
   * The envelope is the template one, a strict superset of the duplicate
   * envelope: one use can create SEVERAL work orders, so the caller must branch
   * on `work_orders` rather than assume `work_order` is the only one. There is
   * no single destination for a batch.
   */
  onUsed: (result: WorkOrderTemplateUseResult) => void;
  /**
   * Does this user hold the admin/manager (+superuser) tier that
   * `GET /work-orders/?deleted_only=true` and `POST /work-orders/{id}/restore` admit?
   *
   * Only decides whether the "source work order deleted" note points at the Deleted
   * tab. It never gates the template itself — that note is context and the row is
   * usable either way. Passed in rather than read from `useAuth` so this panel stays
   * a presentation component with no provider requirement, and defaults to the
   * narrower answer.
   */
  canRestoreWorkOrders?: boolean;
}

/**
 * The muted provenance note on a template whose source job was soft-deleted.
 *
 * Deliberately short and free of any instruction: the template keeps its own
 * plan, Use works, and there is nothing to fix. Anything longer reads as a
 * warning again.
 */
export function sourceDeletedNote(template: WorkOrderTemplate): string {
  const number = template.plan.source_work_order_number ?? `work order #${template.source_work_order_id}`;
  return `Saved from ${number}, since deleted.`;
}

/** "3 ops · 21 nests · 63 runs · 2 ties" — only the parts that are non-zero. */
function planSummaryParts(template: WorkOrderTemplate): string[] {
  const plan = template.plan;
  if (!plan.available) return [];
  const parts: string[] = [`${plan.operation_count} op${plan.operation_count === 1 ? '' : 's'}`];
  if (plan.nest_count > 0) {
    parts.push(`${plan.nest_count} nest${plan.nest_count === 1 ? '' : 's'}`);
    parts.push(`${plan.planned_runs_total} run${plan.planned_runs_total === 1 ? '' : 's'}`);
  }
  if (plan.open_material_tie_count > 0) {
    parts.push(`${plan.open_material_tie_count} open tie${plan.open_material_tie_count === 1 ? '' : 's'}`);
  }
  return parts;
}

export default function WorkOrderTemplatesPanel({
  onUsed,
  canRestoreWorkOrders = false,
}: WorkOrderTemplatesPanelProps) {
  const { showToast } = useToast();
  const [templates, setTemplates] = useState<WorkOrderTemplate[]>([]);
  const [loading, setLoading] = useState(true);
  const [loadError, setLoadError] = useState(false);
  const [search, setSearch] = useState('');
  const debouncedSearch = useDebouncedValue(search.trim(), 250);

  const [useTarget, setUseTarget] = useState<WorkOrderTemplate | null>(null);
  const [renameTarget, setRenameTarget] = useState<WorkOrderTemplate | null>(null);
  const [renaming, setRenaming] = useState(false);
  const [deleteTarget, setDeleteTarget] = useState<WorkOrderTemplate | null>(null);
  const [deleting, setDeleting] = useState(false);
  const [refreshTarget, setRefreshTarget] = useState<WorkOrderTemplate | null>(null);
  const [refreshing, setRefreshing] = useState(false);
  // The template whose stored nests are open (replace a nest / read its history).
  const [nestsTarget, setNestsTarget] = useState<WorkOrderTemplate | null>(null);

  // Guards a slow response from overwriting a newer one (the search box can
  // change the query while a request is in flight).
  const loadRequestRef = useRef(0);

  const loadTemplates = useCallback(async () => {
    const requestId = loadRequestRef.current + 1;
    loadRequestRef.current = requestId;
    try {
      const response = await api.listWorkOrderTemplates(
        debouncedSearch ? { search: debouncedSearch } : undefined
      );
      if (requestId !== loadRequestRef.current) return;
      // The envelope, not a bare array — read `.templates` rather than trusting
      // the response to be iterable.
      setTemplates(response?.templates ?? []);
      setLoadError(false);
    } catch (err) {
      if (requestId !== loadRequestRef.current) return;
      console.error('Failed to load work order templates:', err);
      setLoadError(true);
    } finally {
      if (requestId !== loadRequestRef.current) return;
      setLoading(false);
    }
  }, [debouncedSearch]);

  useEffect(() => {
    loadTemplates();
  // The panel refetches on mount and after its own rename/delete. It needs no
  // external refresh signal: it is rendered only on the templates tab, and the
  // save-as-template dialog lives on the ORDERS tab, so the two are never
  // co-mounted and switching tabs remounts this component.
  }, [loadTemplates]);

  const handleRename = useCallback(
    async (name: string) => {
      const target = renameTarget;
      if (!target || renaming) return;
      setRenaming(true);
      try {
        await api.updateWorkOrderTemplate(target.id, { name });
        showToast('success', `Template renamed to "${name}".`);
        // Closes only on success: a 409 on a colliding name keeps the dialog up
        // with the typed value, which is the one thing the planner needs to edit.
        setRenameTarget(null);
        await loadTemplates();
      } catch (err) {
        showToast('error', serverErrorDetail(err, 'Failed to rename this template'));
      } finally {
        setRenaming(false);
      }
    },
    [renameTarget, renaming, loadTemplates, showToast]
  );

  const handleRefresh = useCallback(
    async (payload: WorkOrderTemplateRefreshPayload) => {
      const target = refreshTarget;
      if (!target || refreshing) return;
      setRefreshing(true);
      try {
        const refreshed = await api.refreshWorkOrderTemplate(target.id, payload);
        // Quote the source off the RESPONSE: the planner may have picked another
        // work order, and the toast must name what the server actually captured.
        const from = refreshed.plan.source_work_order_number ?? `work order #${refreshed.source_work_order_id}`;
        showToast('success', `Template "${refreshed.name}" now holds the plan captured from ${from}.`);
        setRefreshTarget(null);
        await loadTemplates();
      } catch (err) {
        showToast('error', serverErrorDetail(err, 'Failed to refresh this template'));
        // A 409 is a stale compare-and-swap: somebody else refreshed it since this
        // list was read. Retrying from this dialog would refuse forever, so close
        // it and re-read — the row then shows the plan it holds now. Anything else
        // (a 404 on the picked job, a 503) keeps the dialog up to correct or retry.
        if (apiErrorStatus(err) === 409) {
          setRefreshTarget(null);
          await loadTemplates();
        }
      } finally {
        setRefreshing(false);
      }
    },
    [refreshTarget, refreshing, loadTemplates, showToast]
  );

  const handleDelete = useCallback(async () => {
    const target = deleteTarget;
    if (!target || deleting) return;
    setDeleting(true);
    try {
      await api.deleteWorkOrderTemplate(target.id);
      showToast(
        'success',
        `Template "${target.name}" deleted. The work orders it created are untouched, and so is ` +
          'the job it was saved from.'
      );
      setDeleteTarget(null);
      await loadTemplates();
    } catch (err) {
      showToast('error', serverErrorDetail(err, 'Failed to delete this template'));
      setDeleteTarget(null);
      // A 404 here means somebody else already deleted it — re-read so the row
      // stops being offered rather than sitting there refusing every click.
      await loadTemplates();
    } finally {
      setDeleting(false);
    }
  }, [deleteTarget, deleting, loadTemplates, showToast]);

  const columns = useMemo<Array<DataTableColumn<WorkOrderTemplate>>>(
    () => [
      {
        key: 'name',
        header: 'Template',
        sortable: true,
        accessor: (template) => template.name,
        render: (template) => (
          <div className="min-w-0">
            <p className="font-semibold text-surface-900">{template.name}</p>
            {template.notes?.trim() ? (
              <p className="text-sm text-surface-500 line-clamp-2">{template.notes.trim()}</p>
            ) : null}
            {/* Provenance, in the secondary text colour the notes above use — NOT
                the red error treatment. The template keeps its own plan; only the
                job it was saved from is gone. The Deleted-tab pointer rides along
                for the reader who wants that JOB back, and only when they could
                actually restore it. */}
            {template.plan.source_work_order_deleted === true && (
              <p
                data-testid={`template-source-deleted-${template.id}`}
                className="mt-1 text-xs text-surface-500"
              >
                {sourceDeletedNote(template)}
                {canRestoreWorkOrders && (
                  <>
                    {' '}
                    <Link to="/work-orders?tab=deleted" className="underline hover:no-underline">
                      Find it on the Deleted tab.
                    </Link>
                  </>
                )}
              </p>
            )}
            {!template.plan.available && (
              <p
                data-testid={`template-unavailable-${template.id}`}
                className="mt-1 text-xs font-medium text-fd-red"
              >
                {templateUnavailableSentence(template.plan.unavailable_reason)}
              </p>
            )}
          </div>
        ),
      },
      {
        key: 'kind',
        header: 'Kind',
        sortable: true,
        accessor: (template) => (template.plan.nest_count > 0 ? 'Nest group' : 'Production'),
        render: (template) => {
          const nestBearing = template.plan.nest_count > 0;
          return (
            <div className="flex flex-wrap items-center gap-1.5">
              <span
                className={`badge ${
                  nestBearing
                    ? 'border border-fd-blue/40 bg-fd-blue/10 text-fd-blue'
                    : 'border border-fd-line bg-fd-panel text-slate-300'
                }`}
              >
                {nestBearing ? 'Nest group' : 'Production'}
              </span>
              {/* `sequential_operations === false` is a dispatch POOL: operations
                  run in parallel, in any order, on any work center — no
                  lower-sequence operation blocks, held or not. The copy carries
                  the setting, so it belongs on the card a planner picks from. */}
              {template.plan.sequential_operations === false && (
                <span
                  className="badge border border-fd-amber/40 bg-fd-amber/10 text-fd-amber"
                  title="Operations run in any order rather than in sequence"
                >
                  Pool
                </span>
              )}
            </div>
          );
        },
      },
      {
        key: 'source',
        header: 'Source WO',
        sortable: true,
        accessor: (template) => template.plan.source_work_order_number ?? '',
        csv: (template) => template.plan.source_work_order_number ?? '',
        render: (template) => (
          <div className="min-w-0">
            <p className="font-mono text-sm text-surface-800">
              {template.plan.source_work_order_number ?? `#${template.source_work_order_id}`}
            </p>
            {template.plan.source_status ? (
              <div className="mt-1">
                <StatusBadge status={template.plan.source_status} />
              </div>
            ) : null}
          </div>
        ),
      },
      {
        key: 'plan',
        header: 'Plan',
        accessor: (template) => template.plan.operation_count,
        csv: (template) => planSummaryParts(template).join(' / '),
        render: (template) => {
          const parts = planSummaryParts(template);
          const captured = planCapturedLabel(template);
          return (
            <div className="min-w-0">
              {parts.length === 0 ? (
                <span className="text-surface-500">—</span>
              ) : (
                <span className="text-sm text-surface-700 tabular-nums">{parts.join(' · ')}</span>
              )}
              {captured ? (
                <p data-testid={`template-captured-${template.id}`} className="mt-0.5 text-xs text-surface-500">
                  {captured}
                </p>
              ) : null}
            </div>
          );
        },
      },
      {
        key: 'work_centers',
        header: 'Work centers',
        accessor: (template) => template.plan.work_centers.join(', '),
        render: (template) =>
          template.plan.work_centers.length > 0 ? (
            <span className="text-sm text-surface-600 line-clamp-2">
              {template.plan.work_centers.join(' → ')}
            </span>
          ) : (
            <span className="text-surface-500">—</span>
          ),
      },
      {
        key: 'created',
        header: 'Saved',
        sortable: true,
        accessor: (template) => template.created_at ?? '',
        csv: (template) => (template.created_at ? formatCentralDate(template.created_at) : ''),
        render: (template) => (
          <span className="text-sm text-surface-600">
            {template.created_at ? formatCentralDate(template.created_at) : '—'}
          </span>
        ),
      },
      {
        key: 'actions',
        header: '',
        className: 'w-80',
        render: (template) => {
          const unusable = !template.plan.available;
          // No stopPropagation guard on the wrapper: this DataTable has no
          // onRowClick, so there is nothing to stop. Adding one "just in case" is an
          // inert handler that reads as if row click-through exists.
          return (
            <div className="flex flex-wrap items-center justify-end gap-1.5">
              <Button
                size="sm"
                onClick={() => setUseTarget(template)}
                disabled={unusable}
                title={unusable ? templateUnavailableSentence(template.plan.unavailable_reason) : undefined}
                aria-label={`Use template ${template.name}`}
              >
                <PlayIcon className="h-4 w-4 mr-1" aria-hidden="true" />
                Use
              </Button>
              {/* A nest group's stored nests: replace one with a new PDF (recorded as a
                  revision) or read its change history. Offered only while the plan is
                  readable — there are no nests to list otherwise. */}
              {template.plan.available && template.plan.nest_count > 0 && (
                <Button
                  variant="ghost"
                  size="sm"
                  onClick={() => setNestsTarget(template)}
                  aria-haspopup="dialog"
                  aria-label={`Nests in template ${template.name}`}
                  title="View, replace or trace this template's laser nests"
                >
                  <FireIcon className="h-4 w-4 mr-1" aria-hidden="true" />
                  Nests
                </Button>
              )}
              {/* Enabled even on an unusable row: re-capturing is the fix for a
                  plan this version cannot read. */}
              <Button
                variant="ghost"
                size="sm"
                onClick={() => setRefreshTarget(template)}
                aria-label={`Refresh template ${template.name} from a work order`}
                title="Re-capture this template's plan from a work order"
              >
                <ArrowPathIcon className="h-4 w-4 mr-1" aria-hidden="true" />
                Refresh
              </Button>
              <Button
                variant="ghost"
                size="sm"
                onClick={() => setRenameTarget(template)}
                aria-label={`Rename template ${template.name}`}
              >
                <PencilSquareIcon className="h-4 w-4 mr-1" aria-hidden="true" />
                Rename
              </Button>
              <Button
                variant="ghost"
                size="sm"
                onClick={() => setDeleteTarget(template)}
                className="text-red-300 hover:text-red-200"
                aria-label={`Delete template ${template.name}`}
              >
                <TrashIcon className="h-4 w-4 mr-1" aria-hidden="true" />
                Delete
              </Button>
            </div>
          );
        },
      },
    ],
    [canRestoreWorkOrders]
  );

  const empty: DataTableEmpty = useMemo(
    () =>
      debouncedSearch
        ? {
            icon: BookmarkSquareIcon,
            title: 'No templates match that search',
            description: 'The search covers template names and notes. Clear it to see the whole catalog.',
          }
        : {
            icon: BookmarkSquareIcon,
            title: 'No work order templates yet',
            description:
              'Open a work order and choose "Save as template". It captures the plan — operations, nests and ' +
              'material ties — under a name, and each use builds a new draft from that saved plan.',
          },
    [debouncedSearch]
  );

  return (
    <div className="space-y-4">
      <div className="card rounded-sm border-fd-line p-2.5 sm:p-3">
        <div className="relative min-w-0">
          <MagnifyingGlassIcon
            className="h-5 w-5 absolute left-4 top-1/2 transform -translate-y-1/2 text-surface-400"
            aria-hidden="true"
          />
          <input
            type="text"
            placeholder="Search templates by name or note..."
            aria-label="Search work order templates"
            value={search}
            onChange={(e) => setSearch(e.target.value)}
            className="input pl-11"
          />
        </div>
        <p className="mt-2.5 pt-2.5 border-t border-fd-line text-xs text-surface-500">
          Each template keeps the plan as it was captured from a work order — later edits to that job do not
          change it; <strong className="text-surface-700">Refresh</strong> re-captures it. Using one builds a new{' '}
          <strong className="text-surface-700">draft</strong>, so nothing reaches the dispatch board or the kiosk
          until somebody releases it.
        </p>
      </div>

      <DataTable
        columns={columns}
        data={templates}
        rowKey={(template) => template.id}
        loading={loading}
        error={loadError}
        onRetry={loadTemplates}
        empty={empty}
        defaultSort={{ key: 'name', dir: 'asc' }}
        pageSize={25}
        csvExport={{ filename: 'work-order-templates' }}
        rowClassName={(template) => (template.plan.available ? '' : 'opacity-70')}
      />

      <UseTemplateModal
        open={useTarget !== null}
        template={useTarget}
        onClose={() => setUseTarget(null)}
        onUsed={onUsed}
      />

      <InputDialog
        open={renameTarget !== null}
        title="Rename template"
        message={
          renameTarget
            ? `Renames the label only — "${renameTarget.name}" keeps the same captured plan, and every draft it already created is untouched.`
            : ''
        }
        label={`Template name (max ${TEMPLATE_NAME_MAX_LENGTH} characters)`}
        defaultValue={renameTarget?.name ?? ''}
        submitLabel="Rename"
        pending={renaming}
        onSubmit={handleRename}
        onCancel={() => {
          if (!renaming) setRenameTarget(null);
        }}
      />

      <RefreshTemplateModal
        template={refreshTarget}
        pending={refreshing}
        onSubmit={handleRefresh}
        onCancel={() => {
          if (!refreshing) setRefreshTarget(null);
        }}
      />

      {nestsTarget && (
        <TemplateNestsModal
          template={nestsTarget}
          onClose={() => setNestsTarget(null)}
          // A replaced nest moves the plan's captured time; re-read the catalog so the
          // row (and the next Refresh's compare-and-swap guard) are current.
          onChanged={loadTemplates}
        />
      )}

      <ConfirmDialog
        open={deleteTarget !== null}
        title="Delete template"
        message={
          deleteTarget
            ? `Delete the template "${deleteTarget.name}"?\n\nThis removes a name from this list and nothing else: ` +
              'the work order it was saved from, and every draft it has already created, are untouched. The name ' +
              'becomes available again immediately, and you can save a new template from any live work order.'
            : ''
        }
        confirmLabel="Delete"
        pending={deleting}
        variant="danger"
        onConfirm={handleDelete}
        onCancel={() => {
          if (!deleting) setDeleteTarget(null);
        }}
      />
    </div>
  );
}
