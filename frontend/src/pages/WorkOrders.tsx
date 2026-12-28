import { useQueuedSearchParams } from '../hooks/useQueuedSearchParams';
import { GROUPED_LOAD_CAP, useWorkOrderBrowse } from '../hooks/useWorkOrderBrowse';
import { WorkOrderBrowseParams, WorkOrderTypeFilter } from '../types/workOrderBrowse';
import { useTableWorkspace } from '../hooks/useTableWorkspace';
import { TableWorkspaceControls } from '../components/ui/TableWorkspaceControls';
import { getPriorityClasses, getPriorityLabel, getPriorityTone, PRIORITY_HELP_TEXT } from '../utils/priority';
import { customerPoDashboardUrl } from '../utils/customerPurchaseOrders';
import { formatNestUnits } from '../utils/nestUnits';
import React, { useEffect, useState, useMemo, useCallback, useRef } from 'react';
import { Link, useNavigate } from 'react-router-dom';
import api from '../services/api';
import { Part, WorkOrderSummary, WorkOrderStatus, WorkOrderBulkReleaseResponse } from '../types';
import { useWebSocket } from '../hooks/useWebSocket';
import { buildWsUrl, getAccessToken } from '../services/realtime';
import { useAuth } from '../context/AuthContext';
import {
  hasPermission,
  userCanChangeWorkOrderPart,
  userCanCorrectRecordedWork,
  userCanReleaseWorkOrders,
} from '../utils/permissions';
import {
  formatCentralDate,
  formatCentralDateTime,
  getCentralDateStamp,
  isDateBeforeTodayInCentral,
} from '../utils/centralTime';
import {
  PlusIcon,
  MagnifyingGlassIcon,
  Squares2X2Icon,
  ListBulletIcon,
  ChevronRightIcon,
  ChevronDownIcon,
  ClockIcon,
  ExclamationTriangleIcon,
  TrashIcon,
  CheckCircleIcon,
  ArrowsRightLeftIcon,
  ArrowUpTrayIcon,
  DocumentDuplicateIcon,
  PencilSquareIcon,
  CheckIcon,
  XMarkIcon,
  BookmarkSquareIcon,
  FireIcon,
} from '@heroicons/react/24/outline';
import { SkeletonTable } from '../components/ui/Skeleton';
import {
  ConfirmDialog,
  ComboBox,
  EmptyState,
  ErrorState,
  useToast,
  DataTable,
  DataTableColumn,
  LoadingButton,
  MobileDataCard,
  StatusBadge,
  Button,
  Tabs,
  UnitBadge,
  LaserNestBadge,
  OverflowMenu,
} from '../components/ui';
import type { OverflowMenuItem, Tab } from '../components/ui';
import { PageHeader } from '../components/ui/PageHeader';
import { MiniStat, MiniStatStrip } from '../components/cockpit';
import { useOptimisticMutation } from '../hooks/useOptimisticMutation';
import { useDebouncedValue } from '../hooks/useDebouncedValue';
import LaserNestImportWizard from '../components/laser/LazyLaserNestImportWizard';
import { ResponsiveViews } from '../components/ui/ResponsiveViews';
import DuplicateWorkOrderModal from '../components/workorders/DuplicateWorkOrderModal';
import BulkChangePartModal from '../components/workorders/BulkChangePartModal';
import { BULK_CHANGE_PART_MAX } from '../components/workorders/changePart';
import SaveAsTemplateModal from '../components/workorders/SaveAsTemplateModal';
import { createdWorkOrders } from '../components/workorders/UseTemplateModal';
import WorkOrderTemplatesPanel from '../components/workorders/WorkOrderTemplatesPanel';
import WorkOrderOperationsModal from '../components/workorders/WorkOrderOperationsModal';
import { CompleteWorkModal, CompleteWorkSubmit } from '../components/workorders/CompleteWorkModal';
import { extractStepsBypassed, stepsBypassedMessage } from '../utils/processSheetErrors';
import {
  formatStatusBreakdown,
  groupWorkOrdersByCustomerPo,
} from '../utils/workOrderCustomerPoGroups';



// A finished job's due date is its promise date, and OTD scores against
// `coalesce(must_ship_by, due_date)` -- moving it retroactively rewrites a delivery
// result that is already recorded. `PUT /work-orders/{id}` REFUSES that change with
// a 409, so this is the matching client gate, not the enforcement: hiding the pencil
// here (and on the detail page) keeps the UI from offering an edit the server will
// reject. Also the list the overdue badge and the overdue stat suppress on.
const TERMINAL_WO_STATUSES = ['complete', 'closed', 'cancelled'];
const CURRENT_WORK_ORDER_STATUSES = ['released', 'in_progress', 'on_hold'];

// Bulk release: only a DRAFT can be released (the server refuses anything else), so
// only a draft row gets a checkbox, joins a select-all, or is sent.
const isDraftWorkOrder = (wo: WorkOrderSummary) => wo.status === 'draft';
// Bulk change part: the server accepts DRAFT and RELEASED only (every other rule —
// recorded work, ties, stock movements — is the dialog's dry run), so for a role
// that may change parts those rows are selectable too.
const isChangePartCandidate = (wo: WorkOrderSummary) => wo.status === 'draft' || wo.status === 'released';
// An Admin may also select IN_PROGRESS jobs for Change part — the record-correction
// override (`correct_recorded_work`), which the dialog then requires. Never for release.
const isCorrectionCandidate = (wo: WorkOrderSummary) => isChangePartCandidate(wo) || wo.status === 'in_progress';
// `POST /work-orders/bulk-release` takes 1-50 ids — one desktop page of this list.
const BULK_RELEASE_MAX = 50;
// How many work order numbers the confirm dialog names before summarizing the rest.
const BULK_RELEASE_LIST_LIMIT = 10;
// Never mutated: the selection read when the stored one belongs to another view.
const EMPTY_ID_SET: Set<number> = new Set();

type GroupBy = 'none' | 'customer_po' | 'part' | 'status' | 'assembly';

/**
 * The three views this page serves off `?tab=`.
 *
 * `deleted` is the restore archive: `GET /work-orders/?deleted_only=true`, the ONLY
 * read in the app that returns soft-deleted work orders. It is gated on the same
 * population the backend's DELETE and RESTORE verbs admit (admin/manager, plus
 * superuser), so a hidden control and a refused call agree.
 */
type WorkOrdersTab = 'orders' | 'templates' | 'deleted';

const WORK_ORDER_PANEL_IDS: Record<WorkOrdersTab, string> = {
  orders: 'work-orders-panel-orders',
  templates: 'work-orders-panel-templates',
  deleted: 'work-orders-panel-deleted',
};

/** The tab strip's `aria-controls` target. Only render this when the strip is shown. */
function workOrderPanelProps(tab: WorkOrdersTab): {
  id: string;
  role: 'tabpanel';
  'aria-labelledby': string;
} {
  const id = WORK_ORDER_PANEL_IDS[tab];
  return { id, role: 'tabpanel', 'aria-labelledby': `${id}-tab` };
}

const statusOptions: { value: string; label: string }[] = [
  { value: '', label: 'All Active' },
  { value: 'draft', label: 'Draft' },
  { value: 'released', label: 'Released' },
  { value: 'in_progress', label: 'In Progress' },
  { value: 'on_hold', label: 'On Hold' },
  { value: 'complete', label: 'Complete' },
  { value: 'closed', label: 'Closed' },
];

const groupOptions: { value: GroupBy; label: string }[] = [
  { value: 'customer_po', label: 'Customer / PO' },
  { value: 'none', label: 'List' },
  { value: 'part', label: 'By Part' },
  { value: 'assembly', label: 'By Assembly' },
  { value: 'status', label: 'By Status' },
];

const parseGroupBy = (value: string | null): GroupBy => {
  if (value === 'none' || value === 'part' || value === 'status' || value === 'assembly') return value;
  // Default, plus the old `group=customer` bookmark: Customer → PO.
  return 'customer_po';
};

/**
 * One-click quick filter over `work_order_type`, server-side (`work_order_type` on
 * `GET /work-orders/browse`). Nest packages are the `laser_cutting` work orders —
 * standalone nest jobs AND the laser children the import hangs off a production
 * job — so the planner reaches them without paging past every production order.
 * Rides in the URL as `?type=` like every other filter (absent = all types).
 */
const typeOptions: { value: WorkOrderTypeFilter | ''; label: string }[] = [
  { value: '', label: 'All types' },
  { value: 'laser_cutting', label: 'Nest packages' },
  { value: 'production', label: 'Production' },
];

const parseTypeFilter = (value: string | null): WorkOrderTypeFilter | '' =>
  value === 'laser_cutting' || value === 'production' ? value : '';

const formatStatusLabel = (status: string) => status.replace('_', ' ');

// Sanitize a group name into a per-group CSV filename slug: lowercase, runs of
// non-alphanumerics collapse to a single dash, edge dashes trimmed.
const groupCsvSlug = (name: string) =>
  name.toLowerCase().replace(/[^a-z0-9]+/g, '-').replace(/^-+|-+$/g, '') || 'group';

const getWorkOrderProgress = (wo: WorkOrderSummary) => {
  const operationCount = Number(wo.operation_count || 0);
  if (operationCount > 0 && wo.operation_progress_percent !== undefined) {
    return {
      percent: Math.min(100, Math.max(0, Number(wo.operation_progress_percent || 0))),
      label: `${Number(wo.operations_complete || 0)}/${operationCount} ops`,
      title: 'Progress',
    };
  }

  const ordered = Number(wo.quantity_ordered || 0);
  const complete = Number(wo.quantity_complete || 0);
  return {
    percent: ordered > 0 ? Math.min(100, Math.max(0, (complete / ordered) * 100)) : 0,
    label: `${complete}/${ordered}`,
    title: 'Quantity',
  };
};

// Cell renderers — shared by the flat and grouped DataTable views.
function StatusCell({ status }: { status: WorkOrderStatus }) {
  return <StatusBadge status={status} />;
}

function PriorityText({ priority }: { priority: number }) {
  const tone = getPriorityTone(priority);
  const color = tone === 'critical' ? 'text-red-400' : tone === 'high' ? 'text-amber-400' : 'text-surface-500';
  return (
    <span className={`font-mono uppercase tracking-wider ${color}`} title={PRIORITY_HELP_TEXT}>
      {/* "P5 · Normal" from 1400px up; just "P5" on a laptop, where the column is narrow. */}
      {getPriorityLabel(priority).split(' · ')[0]}
      {getPriorityLabel(priority).includes(' · ') && (
        <span className="hidden min-[1400px]:inline"> · {getPriorityLabel(priority).split(' · ')[1]}</span>
      )}
    </span>
  );
}

function ProgressCell({ wo }: { wo: WorkOrderSummary }) {
  const progress = getWorkOrderProgress(wo);
  return (
    <span className="flex items-center gap-2 whitespace-nowrap" title={`${progress.title}: ${progress.label}`}>
      <span className="h-1.5 w-8 min-[1400px]:w-12 shrink-0 bg-surface-200 rounded-full overflow-hidden">
        <span
          className="block h-full bg-werco-500 rounded-full transition-all"
          style={{ width: `${progress.percent}%` }}
        />
      </span>
      <span className="text-xs font-medium text-surface-500 tabular-nums truncate">
        {/* "1/4 ops" reads as "1/4" on a laptop; the title keeps the word. */}
        {progress.label.replace(/ ops$/, '')}
        {progress.label.endsWith(' ops') && <span className="hidden min-[1400px]:inline"> ops</span>}
      </span>
    </span>
  );
}

/**
 * The two-line cell every Work Orders column uses: a primary line over a secondary
 * one, each cut off with an ellipsis rather than wrapped, so every row is the same
 * height and no column grows past the screen. Paired with `DataTable fixedLayout`.
 */
function StackedCell({
  primary,
  secondary,
  clipSecondary = true,
}: {
  primary: React.ReactNode;
  secondary?: React.ReactNode;
  /**
   * Identity badges stay on one line inside the cell. Laser Nest text is never
   * ellipsized; a long unit number may shrink. Other cells still ellipsize.
   */
  clipSecondary?: boolean;
}) {
  return (
    <div className="min-w-0">
      <div className="truncate whitespace-nowrap leading-5">{primary}</div>
      <div
        className={`${
          clipSecondary
            ? 'truncate whitespace-nowrap'
            : 'flex min-w-0 max-w-full items-center gap-1 overflow-hidden whitespace-nowrap'
        } leading-5 text-xs text-surface-500 min-h-[1.25rem]`}
      >
        {secondary ?? ''}
      </div>
    </div>
  );
}

const isLaserNestWorkOrder = (wo: WorkOrderSummary) => wo.work_order_type === 'laser_cutting';

function WorkOrderIdentitySecondary({ wo }: { wo: WorkOrderSummary }) {
  const laser = isLaserNestWorkOrder(wo);
  const unit = Boolean(wo.unit_number);
  if (!laser && !unit) return null;
  return (
    <span
      data-testid="work-order-identity"
      className="inline-flex min-w-0 max-w-full items-center gap-1 overflow-hidden"
    >
      {laser ? <LaserNestBadge /> : null}
      {unit ? (
        <UnitBadge
          unitNumber={wo.unit_number}
          size="sm"
          className="min-w-0 max-w-full overflow-hidden"
        />
      ) : null}
    </span>
  );
}

// Open inline due-date editor: which row, the draft, and the value the row showed
// when the editor opened. The baseline is the lost-update guard -- see
// `handleDueDateSave` for why `version` cannot carry it on this page.
interface DueDateEditState {
  id: number;
  draft: string;
  baseline: string;
}

interface DueDateCellOptions {
  edit?: DueDateEditState | null;
  saving?: boolean;
  onStartEdit?: (wo: WorkOrderSummary) => void;
  onChangeDraft?: (value: string) => void;
  onSave?: (wo: WorkOrderSummary) => void;
  onCancelEdit?: () => void;
}

/**
 * The due-date pencil. It sits at the end of the cell's second (progress) line so
 * the first line has room for the full date and its Late tag. It appears only for
 * a caller that passed the handlers (i.e. a user who holds work_orders:edit) and
 * only on a job that has not finished.
 */
function DueDateEditButton({ wo, options }: { wo: WorkOrderSummary; options?: DueDateCellOptions }) {
  const onStartEdit = options?.onStartEdit;
  if (!onStartEdit || TERMINAL_WO_STATUSES.includes(wo.status)) return null;
  return (
    <button
      type="button"
      onClick={(e) => {
        e.stopPropagation();
        onStartEdit(wo);
      }}
      aria-label={`Edit due date for ${wo.work_order_number}`}
      title="Edit due date"
      className="shrink-0 p-0.5 rounded text-surface-400 hover:text-werco-600 hover:bg-werco-50"
    >
      <PencilSquareIcon className="h-4 w-4" aria-hidden="true" />
    </button>
  );
}

function DueDateCell({ wo, options }: { wo: WorkOrderSummary; options?: DueDateCellOptions }) {
  const overdue = isWorkOrderOverdue(wo);
  const { edit, saving, onChangeDraft, onSave, onCancelEdit } = options ?? {};
  const editing = Boolean(edit && edit.id === wo.id);

  if (editing && edit) {
    return (
      // The row is click-through to the detail page; every control in here has to
      // stop that, or picking a date navigates away mid-edit. Click only — DataTable
      // rows carry no keyboard handler, so a keydown guard here would assert a hazard
      // that does not exist.
      <div className="flex items-center gap-1" role="presentation" onClick={(e) => e.stopPropagation()}>
        <input
          type="date"
          value={edit.draft}
          autoFocus
          disabled={saving}
          aria-label={`Due date for ${wo.work_order_number}`}
          onChange={(e) => onChangeDraft?.(e.target.value)}
          onKeyDown={(e) => {
            if (e.key === 'Enter') {
              e.preventDefault();
              // A native date input reports '' the moment a complete value is edited
              // back to an incomplete one — retyping the month empties it in passing.
              // Enter at that instant would CLEAR a promise date and toast success.
              // Clearing stays available, deliberately, through the explicit ✓.
              if (edit.draft === '' && edit.baseline !== '') return;
              onSave?.(wo);
            } else if (e.key === 'Escape') {
              e.preventDefault();
              onCancelEdit?.();
            }
          }}
          className="input input-sm w-36 disabled:opacity-50"
        />
        <button
          type="button"
          onClick={() => onSave?.(wo)}
          disabled={saving}
          aria-label={`Save due date for ${wo.work_order_number}`}
          className="p-1 rounded text-emerald-600 hover:bg-emerald-500/10 disabled:opacity-50 disabled:cursor-not-allowed"
        >
          <CheckIcon className="h-4 w-4" aria-hidden="true" />
        </button>
        <button
          type="button"
          onClick={() => onCancelEdit?.()}
          disabled={saving}
          aria-label={`Cancel due date edit for ${wo.work_order_number}`}
          className="p-1 rounded text-surface-400 hover:text-red-600 hover:bg-red-500/10 disabled:opacity-50 disabled:cursor-not-allowed"
        >
          <XMarkIcon className="h-4 w-4" aria-hidden="true" />
        </button>
      </div>
    );
  }

  return (
    <span className="inline-flex max-w-full items-center gap-1.5 whitespace-nowrap">
      <span className={`text-sm font-medium truncate ${overdue ? 'text-red-500' : 'text-surface-700'}`}>
        {wo.due_date ? formatCentralDate(wo.due_date) : '—'}
      </span>
      {overdue && (
        // Below 1400px the cell is too narrow for the tag next to a full date; the red
        // date carries it there, and screen readers still hear "late".
        <>
          <span className="sr-only min-[1400px]:hidden">(late)</span>
          <span className="hidden min-[1400px]:inline-block shrink-0 border border-red-500/40 bg-red-500/10 px-1 font-mono text-[10px] uppercase leading-4 tracking-wider text-red-400">
            Late
          </span>
        </>
      )}
    </span>
  );
}

function RowActionsCell({
  wo,
  onDelete,
  onDuplicate,
  onSaveTemplate,
  onRelease,
  onComplete,
  isReleasing,
  isDeleting,
}: {
  wo: WorkOrderSummary;
  onDelete?: (wo: WorkOrderSummary) => void;
  onDuplicate?: (wo: WorkOrderSummary) => void;
  onSaveTemplate?: (wo: WorkOrderSummary) => void;
  onRelease?: (wo: WorkOrderSummary) => void;
  onComplete?: (wo: WorkOrderSummary) => void;
  isReleasing: boolean;
  isDeleting: boolean;
}) {
  // The one action a row is most often opened for stays a button; the rest
  // (Duplicate, Save as template, Delete) live behind "⋯" so the column fits.
  const menuItems: OverflowMenuItem[] = [
    ...(onDuplicate
      ? [{ key: 'duplicate', label: 'Duplicate', icon: DocumentDuplicateIcon, onSelect: () => onDuplicate(wo) }]
      : []),
    ...(onSaveTemplate
      ? [{ key: 'template', label: 'Save as template', icon: BookmarkSquareIcon, onSelect: () => onSaveTemplate(wo) }]
      : []),
    ...(onDelete
      ? [{ key: 'delete', label: 'Delete', icon: TrashIcon, danger: true, disabled: isDeleting, onSelect: () => onDelete(wo) }]
      : []),
  ];
  // Stop propagation so action clicks don't trigger the row click-through.
  return (
    <div
      className="flex items-center justify-end gap-0.5"
      role="presentation"
      onClick={(e) => e.stopPropagation()}
      onKeyDown={(e) => e.stopPropagation()}
    >
      {onRelease && wo.status === 'draft' && (
        <button
          onClick={() => onRelease(wo)}
          disabled={isReleasing}
          className="p-1 rounded text-emerald-600 hover:text-emerald-400 hover:bg-emerald-500/10 transition-colors disabled:opacity-50 disabled:cursor-not-allowed"
          title="Release"
          aria-label={`Release ${wo.work_order_number}`}
        >
          <CheckCircleIcon className="h-5 w-5" aria-hidden="true" />
        </button>
      )}
      {onComplete && wo.status === 'in_progress' && (
        <button
          onClick={() => onComplete(wo)}
          className="p-1 rounded text-emerald-400 hover:text-emerald-300 hover:bg-emerald-500/10 transition-colors"
          title="Quick complete"
          aria-label={`Quick complete ${wo.work_order_number}`}
        >
          <CheckCircleIcon className="h-5 w-5" aria-hidden="true" />
        </button>
      )}
      <OverflowMenu items={menuItems} label={`More actions for ${wo.work_order_number}`} />
      <Link
        to={`/work-orders/${wo.id}`}
        className="p-1 rounded text-surface-400 hover:text-werco-600 hover:bg-werco-50 transition-colors"
        aria-label={`View ${wo.work_order_number}`}
      >
        <ChevronRightIcon className="h-5 w-5" aria-hidden="true" />
      </Link>
    </div>
  );
}

interface WorkOrderColumnOptions {
  onOpen: (wo: WorkOrderSummary) => void;
  hideColumn?: 'customer' | 'part' | 'customer_po';
  onDelete?: (wo: WorkOrderSummary) => void;
  onDuplicate?: (wo: WorkOrderSummary) => void;
  /** Catalog this row's plan under a name. Same gate as Duplicate. */
  onSaveTemplate?: (wo: WorkOrderSummary) => void;
  onRelease?: (wo: WorkOrderSummary) => void;
  onComplete?: (wo: WorkOrderSummary) => void;
  releasingIds?: Set<number>;
  deletePending?: boolean;
  dueDateEdit?: DueDateCellOptions;
}

const nestUnitsDisplay = (wo: WorkOrderSummary) => formatNestUnits(wo.nest_units);
const partLabel = (wo: WorkOrderSummary) => {
  const units = nestUnitsDisplay(wo);
  if (units) return units.label;
  // Standalone laser nest WOs carry no part — label them instead of rendering a blank.
  return wo.part_number || (wo.work_order_type === 'laser_cutting' ? 'Nest package' : '—');
};
const partDescription = (wo: WorkOrderSummary) => {
  const units = nestUnitsDisplay(wo);
  if (units) return units.description;
  return wo.part_name || (!wo.part_number && wo.work_order_type === 'laser_cutting' ? 'Laser sheet runs' : '');
};
const partTitle = (wo: WorkOrderSummary) => nestUnitsDisplay(wo)?.title;

function CustomerPoLink({ wo }: { wo: WorkOrderSummary }) {
  return wo.customer_po?.trim() ? (
    <Link
      to={customerPoDashboardUrl(wo.customer_name, wo.customer_po)}
      onClick={(event) => event.stopPropagation()}
      className="font-mono text-fd-link hover:underline"
      aria-label={`Track customer PO ${wo.customer_po}`}
      title={`PO ${wo.customer_po}`}
    >
      PO {wo.customer_po}
    </Link>
  ) : null;
}

/**
 * Priority has no column of its own — it is the second line of the Status cell —
 * but it is the page's default sort and the Sort by menu offers it, so it stays a
 * valid sort key through `useTableWorkspace`'s `sortOnlyColumns`.
 */
const WORK_ORDER_SORT_ONLY_COLUMNS: Array<DataTableColumn<WorkOrderSummary>> = [
  { key: 'priority', header: 'Priority', sortable: true, accessor: (wo) => wo.priority },
];

/**
 * The Work Orders list: five two-line columns plus actions, laid out with
 * `DataTable fixedLayout` so nothing wraps and nothing pushes the table past the
 * screen. Each data column pairs two fields (work order / unit, part / description,
 * customer / PO, due date / progress, status / priority); CSV export still writes
 * every field to its own column through `csvColumns`. Column keys are the sort keys
 * the server and saved layouts already use, so a saved sort keeps working.
 */
function buildWorkOrderColumns({
  onOpen,
  hideColumn,
  onDelete,
  onDuplicate,
  onSaveTemplate,
  onRelease,
  releasingIds,
  onComplete,
  deletePending,
  dueDateEdit,
}: WorkOrderColumnOptions): Array<DataTableColumn<WorkOrderSummary>> {
  const cols: Array<DataTableColumn<WorkOrderSummary>> = [
    {
      key: 'work_order_number',
      header: 'Work Order',
      sortable: true,
      headerClassName: 'w-[11.5rem]',
      className: 'overflow-hidden',
      accessor: (wo) => wo.work_order_number,
      csvColumns: [
        { header: 'Work Order', value: (wo) => wo.work_order_number },
        { header: 'Unit', value: (wo) => wo.unit_number ?? '' },
      ],
      render: (wo) => (
        <StackedCell
          clipSecondary={false}
          primary={
            <Link
              to={`/work-orders/${wo.id}`}
              onClick={(e) => {
                e.stopPropagation();
                if (!e.metaKey && !e.ctrlKey && !e.shiftKey && !e.altKey) {
                  e.preventDefault();
                  onOpen(wo);
                }
              }}
              aria-haspopup="dialog"
              title={`${wo.work_order_number} — View operations`}
              className="font-mono text-[13px] font-semibold text-fd-link hover:text-sky-200 hover:underline"
            >
              {wo.work_order_number}
            </Link>
          }
          secondary={<WorkOrderIdentitySecondary wo={wo} />}
        />
      ),
    },
  ];

  if (hideColumn !== 'part') {
    cols.push({
      key: 'part',
      header: 'Part',
      sortable: true,
      accessor: (wo) => partLabel(wo),
      csvColumns: [
        { header: 'Part', value: (wo) => partLabel(wo) },
        { header: 'Part Name', value: (wo) => partDescription(wo) },
      ],
      render: (wo) => {
        // Below xl the Customer / PO column is hidden (see below) and its fields
        // lead this cell's second line instead, so a laptop still shows them.
        const customer = hideColumn === 'customer' || hideColumn === 'customer_po' ? '' : wo.customer_name || '';
        const hasPo = hideColumn === 'customer_po' ? false : Boolean(wo.customer_po?.trim());
        const description = partDescription(wo);
        const folded = [customer, hasPo ? `PO ${wo.customer_po}` : ''].filter(Boolean).join(' · ');
        return (
          <div title={[partTitle(wo) || partLabel(wo), description, folded].filter(Boolean).join(' — ')}>
            <StackedCell
              primary={<span className="font-mono text-[13px] font-medium text-surface-900">{partLabel(wo)}</span>}
              secondary={
                <>
                  {folded && (
                    // The PO stays the same tracking link the hidden column renders,
                    // so a laptop can still open the customer PO dashboard.
                    <span className="xl:hidden">
                      {customer}
                      {customer && hasPo ? ' · ' : ''}
                      {hasPo && <CustomerPoLink wo={wo} />}
                      {description ? ' · ' : ''}
                    </span>
                  )}
                  {description}
                </>
              }
            />
          </div>
        );
      },
    });
  }

  // Grouped by customer, the group header already names the customer: the column
  // keeps only the PO, on its first line. Customer → PO grouping names both.
  const groupedByCustomer = hideColumn === 'customer';
  const groupedByCustomerPo = hideColumn === 'customer_po';
  // Below xl this column folds into the Part cell's second line — unless the Part
  // column is itself gone (grouped by part), when it stays put.
  const foldBelowXl = hideColumn !== 'part';
  if (!groupedByCustomerPo) {
    cols.push({
      key: 'customer',
      header: groupedByCustomer ? 'Customer PO' : 'Customer / PO',
      sortable: !groupedByCustomer,
      headerClassName: `w-[9rem] min-[1400px]:w-[12rem] 2xl:w-[13rem] ${foldBelowXl ? 'hidden xl:table-cell' : ''}`,
      className: foldBelowXl ? 'hidden xl:table-cell' : undefined,
      accessor: (wo) => (groupedByCustomer ? wo.customer_po ?? '' : wo.customer_name ?? ''),
      csvColumns: groupedByCustomer
        ? [{ header: 'Customer PO', value: (wo) => wo.customer_po ?? '' }]
        : [
            { header: 'Customer', value: (wo) => wo.customer_name ?? '' },
            { header: 'Customer PO', value: (wo) => wo.customer_po ?? '' },
          ],
      render: (wo) =>
        groupedByCustomer ? (
          <StackedCell primary={wo.customer_po?.trim() ? <CustomerPoLink wo={wo} /> : '—'} />
        ) : (
          <StackedCell
            primary={<span className="text-surface-700" title={wo.customer_name || undefined}>{wo.customer_name || '—'}</span>}
            secondary={<CustomerPoLink wo={wo} />}
          />
        ),
    });
  } else {
    cols.push({
      key: 'customer',
      header: 'Customer / PO',
      sortable: false,
      headerClassName: 'hidden',
      className: 'hidden',
      accessor: (wo) => wo.customer_po ?? '',
      csvColumns: [
        { header: 'Customer', value: (wo) => wo.customer_name ?? '' },
        { header: 'Customer PO', value: (wo) => wo.customer_po ?? '' },
      ],
      render: () => null,
    });
  }

  cols.push(
    {
      key: 'due_date',
      header: 'Due / Progress',
      sortable: true,
      headerClassName: 'w-[8.5rem] min-[1400px]:w-[10rem]',
      accessor: (wo) => wo.due_date ?? '',
      csvColumns: [
        { header: 'Due Date', value: (wo) => (wo.due_date ? formatCentralDate(wo.due_date) : '') },
        { header: 'Progress', value: (wo) => getWorkOrderProgress(wo).label },
      ],
      render: (wo) =>
        dueDateEdit?.edit?.id === wo.id ? (
          // The date editor is wider than the cell: it renders unclipped, over the
          // next column, for as long as the edit is open.
          <div className="relative z-10 w-max bg-fd-panel">
            <DueDateCell wo={wo} options={dueDateEdit} />
          </div>
        ) : (
          <StackedCell
            primary={<DueDateCell wo={wo} options={dueDateEdit} />}
            secondary={
              <span className="flex items-center justify-between gap-1">
                <ProgressCell wo={wo} />
                <DueDateEditButton wo={wo} options={dueDateEdit} />
              </span>
            }
          />
        ),
    },
    {
      key: 'status',
      header: 'Status',
      sortable: true,
      headerClassName: 'w-[7.5rem] min-[1400px]:w-[9rem]',
      accessor: (wo) => wo.status,
      csvColumns: [
        { header: 'Status', value: (wo) => wo.status },
        { header: 'Priority', value: (wo) => getPriorityLabel(wo.priority) },
      ],
      render: (wo) => (
        <StackedCell
          primary={<StatusCell status={wo.status} />}
          secondary={<PriorityText priority={wo.priority} />}
        />
      ),
    },
    {
      key: 'actions',
      header: <span className="sr-only">Actions</span>,
      // Release or Quick complete + "⋯" + View.
      headerClassName: 'w-[7rem]',
      className: '!px-2',
      render: (wo) => (
        <RowActionsCell
          wo={wo}
          onDelete={onDelete}
          onDuplicate={onDuplicate}
          onSaveTemplate={onSaveTemplate}
          onRelease={onRelease}
          onComplete={onComplete}
          isReleasing={Boolean(releasingIds?.has(wo.id))}
          isDeleting={Boolean(deletePending)}
        />
      ),
    }
  );

  return cols;
}

export default function WorkOrders() {
  const { user } = useAuth();
  const navigate = useNavigate();
  const { showToast } = useToast();
  // Backend now permits admin AND manager (plus superuser) to soft-delete a WO.
  const canDeleteWorkOrders = user?.role === 'admin' || user?.role === 'manager' || !!user?.is_superuser;
  // Matches the backend RBAC on the nest endpoints (admin/manager/supervisor,
  // + platform_admin) — the same gate WorkOrderDetail uses for nest actions.
  const canImportNests = hasPermission(user?.role, 'routings:create');
  // Duplicate is require_role([ADMIN, MANAGER, SUPERVISOR]) on the backend —
  // the trio work_orders:edit maps to. A hidden control and a refused call have
  // to agree, so this mirrors WorkOrderDetail's gate exactly.
  // `work_orders:edit` maps to exactly the trio the backend's
  // require_role([ADMIN, MANAGER, SUPERVISOR]) admits (plus superuser/platform-admin
  // via require_role itself), so a hidden control and a refused call agree. Both the
  // Duplicate action and the inline due-date edit go through that tier.
  const canEditWorkOrders = hasPermission(user?.role, 'work_orders:edit') || !!user?.is_superuser;
  // Matches the office completion endpoint, including quality but excluding operators.
  const canCompleteWorkOrders = canEditWorkOrders || user?.role === 'quality';
  const canDuplicateWorkOrders = canEditWorkOrders;
  const canEditDueDate = canEditWorkOrders;
  // Release — single AND bulk — is require_role([ADMIN, MANAGER, SUPERVISOR]) on the
  // backend (plus superuser / platform admin via require_role itself), exactly the
  // population `work_orders:release` maps to. One shared gate (the detail page's
  // Release button reads it too), so the row Release button, the bulk selection and
  // a refused call all agree.
  const canReleaseWorkOrders = userCanReleaseWorkOrders(user);
  // Change part — single and bulk — is require_role([ADMIN, MANAGER]) on the backend:
  // narrower than release, so a supervisor keeps the drafts-only release selection.
  const canChangePart = userCanChangeWorkOrderPart(user);
  // Admin only: the record-correction override, which also opens IN_PROGRESS rows
  // to the Change part selection.
  const canCorrectRecordedWork = canChangePart && userCanCorrectRecordedWork(user);
  const isPartChangeable = useCallback(
    (wo: WorkOrderSummary) => (canCorrectRecordedWork ? isCorrectionCandidate(wo) : isChangePartCandidate(wo)),
    [canCorrectRecordedWork]
  );
  const [nestWizardOpen, setNestWizardOpen] = useState(false);
  const [operationsTarget, setOperationsTarget] = useState<WorkOrderSummary | null>(null);
  const [browseSort, setBrowseSort] = useState<{ key: string; dir: 'asc' | 'desc' } | null>({ key: 'priority', dir: 'asc' });
  // --- The deleted book -----------------------------------------------------
  // Its OWN state, NEVER merged into `workOrders`, and that is load-bearing rather
  // than tidy. Everything this page reports derives from `workOrders`: the customer
  // filter options, `filteredWorkOrders`, the groupings, the Overdue / In Progress /
  // Due Today stats, the "showing X of Y" counter, `workOrdersRef` (the delete
  // rollback index), the due-date conflict lookup and the ErrorState gate. A deleted
  // row landing in that array would silently inflate every one of them — a job
  // somebody deleted would still be counted overdue. Kept apart, the guarantee is
  // STRUCTURAL: no `is_deleted` filter to forget on a derivation added later, and no
  // dependence on the server's provenance tri-state holding.
  //
  // It also carries its own loading/error state, so a failed archive read degrades
  // that one table instead of blanking the orders tab, and vice versa.
  const [deletedWorkOrders, setDeletedWorkOrders] = useState<WorkOrderSummary[]>([]);
  // Starts TRUE, unlike the orders tab's twin. The archive read fires from a passive
  // effect AFTER the first paint, and DataTable's empty state is
  // `!loading && !isError && rows.length === 0` — so `false` here paints "No deleted
  // work orders" for a frame over an archive that is on its way.
  const [deletedLoading, setDeletedLoading] = useState(true);
  const [deletedError, setDeletedError] = useState(false);
  // The archive's own free-text filter, deliberately NOT the orders tab's `search`:
  // that one is a server param on `GET /work-orders/`, this one never leaves the
  // client (same shape as Purchasing's deleted-PO filter). Sharing the state would
  // mean a term typed on one tab silently hides rows on the other.
  const [assemblyParts, setAssemblyParts] = useState<Part[]>([]);
  useEffect(() => {
    let cancelled = false;
    void Promise.resolve(
      typeof api.getParts === 'function'
        ? api.getParts({ part_type: 'assembly', active_only: true, limit: 500 })
        : []
    )
      .then(parts => {
        if (!cancelled) setAssemblyParts(parts);
      })
      .catch(() => {
        if (!cancelled) setAssemblyParts([]);
      });
    return () => {
      cancelled = true;
    };
  }, []);
  const [deletedSearch, setDeletedSearch] = useState('');
  const debouncedDeletedSearch = useDebouncedValue(deletedSearch.trim(), 250);
  const [restoreTarget, setRestoreTarget] = useState<WorkOrderSummary | null>(null);
  const [restorePending, setRestorePending] = useState(false);
  const [searchParams, setSearchParams] = useQueuedSearchParams();
  // Keep the search in the bookmark while debouncing only its server request.
  const search = searchParams.get('search') || '';
  const setSearch = (value: string) => setSearchParams(previous => {
    const next = new URLSearchParams(previous);
    if (value) next.set('search', value); else next.delete('search');
    return next;
  }, { replace: true });
  const debouncedSearch = useDebouncedValue(search.trim(), 250);

  // Structured filters live in the URL (the ProcessSheets idiom) so a filtered
  // view survives reload and can be shared/bookmarked. An ABSENT param means the
  // default (hideCOTS defaults ON — `cots=1` appears only when showing COTS;
  // groupBy defaults to Customer → PO — `group` appears only when leaving that
  // default), so the default state keeps a clean URL. `group=customer` is the old
  // bookmark and reads as the same two-level view. Rapid param changes are
  // handled by the loadRequestRef race guard below.
  const statusFilter = searchParams.get('status') ?? '';
  const customerFilter = searchParams.get('customer') ?? '';
  // An unknown `?type=` (hand-edited URL, stale bookmark) reads as "all types"
  // rather than reaching the server, whose enum would 422 the whole list.
  const typeFilter = parseTypeFilter(searchParams.get('type'));
  const assemblyFilter = searchParams.get('assembly') ?? '';
  const dashboardScope = ['overdue', 'due_today', 'late', 'held_or_blocked'].includes(searchParams.get('scope') || '') ? searchParams.get('scope') : null;
  const hideCOTS = searchParams.get('cots') !== '1';
  const groupParam = searchParams.get('group');
  const groupBy: GroupBy = parseGroupBy(groupParam);

  // Copy-and-set setter: an empty value deletes the param (default = clean URL).
  const setFilterParam = (key: string, value: string) => setSearchParams(previous => {
    const next = new URLSearchParams(previous);
    if (value) next.set(key, value); else next.delete(key);
    return next;
  });
  const setStatusFilter = (value: string) => setFilterParam('status', value);
  // Templates is a TAB here, not a route: `/work-orders/templates` is matched by
  // App.tsx's `/work-orders/:id` route AND by routeMeta's WO-detail pattern, so a
  // real route there would resolve as a work order whose id is the word
  // "templates". The tab rides on `?tab=` through the SAME copy-and-set setter
  // every other filter uses, so switching tabs preserves the status / customer /
  // COTS / grouping params instead of wiping them.
  const setActiveTab = (value: WorkOrdersTab) => setFilterParam('tab', value === 'orders' ? '' : value);
  const setCustomerFilter = (value: string) => setFilterParam('customer', value);
  const setTypeFilter = (value: WorkOrderTypeFilter | '') => setFilterParam('type', value);
  const setAssemblyFilter = (value: string) => setFilterParam('assembly', value);
  const setHideCOTS = (hide: boolean) => setFilterParam('cots', hide ? '' : '1');
  const setGroupBy = (value: GroupBy) => setFilterParam('group', value === 'customer_po' ? '' : value);

  const browse = useWorkOrderBrowse({
    status: statusFilter || undefined, search: debouncedSearch || undefined,
    customer: customerFilter || undefined, hide_cots: hideCOTS,
    work_order_type: typeFilter || undefined,
    assembly_part_id: assemblyFilter ? Number(assemblyFilter) : undefined,
    scope: dashboardScope as WorkOrderBrowseParams['scope'] || undefined,
    sort: (browseSort?.key || 'priority') as WorkOrderBrowseParams['sort'],
    direction: browseSort?.dir || 'asc',
    group: groupBy === 'customer_po' ? 'customer_po' : groupBy,
  }, { loadAll: groupBy !== 'none' });
  const { workOrders, setWorkOrders, loading, loadError, loadWorkOrders } = browse;
  const pageWindow = useRef(browse);
  pageWindow.current = browse;
  useEffect(() => {
    const matchDesktop = () => {
      const current = pageWindow.current;
      if (window.innerWidth >= 1024 && current.workOrders.length > 50) current.setPage(current.page);
    };
    matchDesktop();
    window.addEventListener('resize', matchDesktop);
    return () => window.removeEventListener('resize', matchDesktop);
  }, [workOrders.length]);

  // A deep link to ?tab=templates from someone WITHOUT work_orders:edit falls
  // back to the list: every template verb (reads included) is role-gated to the
  // trio that permission maps to, so showing the tab would only produce a 403.
  //
  // ?tab=deleted falls back the same silent way for anyone outside admin/manager
  // (+superuser): `deleted_only=true` is role-gated on the server to exactly that
  // population, so the tab would render a 403 rather than an archive.
  const tabParam = searchParams.get('tab');
  const activeTab: WorkOrdersTab =
    tabParam === 'templates' && canEditWorkOrders
      ? 'templates'
      : tabParam === 'deleted' && canDeleteWorkOrders
        ? 'deleted'
        : 'orders';

  const [releasingIds, setReleasingIds] = useState<Set<number>>(new Set());
  const [dueDateEdit, setDueDateEdit] = useState<DueDateEditState | null>(null);
  const [savingDueDate, setSavingDueDate] = useState(false);
  const [dueDateConflict, setDueDateConflict] = useState<{ wo: WorkOrderSummary; serverStamp: string } | null>(null);
  const realtimeRefreshRef = useRef<NodeJS.Timeout | null>(null);
  const deletedRequestRef = useRef(0);
  const realtimeUrl = useMemo(() => {
    const token = getAccessToken();
    return buildWsUrl('/ws/updates', token ? { token } : undefined);
  }, [user?.id]);

  const scheduleRealtimeRefresh = useCallback(() => {
    if (realtimeRefreshRef.current) return;
    realtimeRefreshRef.current = setTimeout(() => {
      realtimeRefreshRef.current = null;
      loadWorkOrders();
    }, 600);
  }, [loadWorkOrders]);

  useWebSocket({
    url: realtimeUrl,
    enabled: true,
    onMessage: (message) => {
      if (message.type === 'connected' || message.type === 'ping') return;
      if (['work_order_update', 'dashboard_update', 'shop_floor_update'].includes(message.type)) {
        scheduleRealtimeRefresh();
      }
    }
  });

  useEffect(() => {
    loadWorkOrders();
  }, [loadWorkOrders]);

  useEffect(() => {
    return () => {
      if (realtimeRefreshRef.current) {
        clearTimeout(realtimeRefreshRef.current);
        realtimeRefreshRef.current = null;
      }
    };
  }, []);

  useEffect(() => {
    const interval = window.setInterval(() => {
      loadWorkOrders();
    }, 30000);

    const refreshWhenVisible = () => {
      if (document.visibilityState === 'visible') {
        loadWorkOrders();
      }
    };

    const refreshOnFocus = () => {
      loadWorkOrders();
    };

    document.addEventListener('visibilitychange', refreshWhenVisible);
    window.addEventListener('focus', refreshOnFocus);

    return () => {
      window.clearInterval(interval);
      document.removeEventListener('visibilitychange', refreshWhenVisible);
      window.removeEventListener('focus', refreshOnFocus);
    };
  }, [loadWorkOrders]);

  // Optimistic delete. Deleting a work order is a soft-delete that simply removes
  // an already-loaded row from active lists — the SAFE "record a decision on a
  // loaded row" shape, so we drop the row from the table synchronously and only
  // roll it back (re-inserting at its original index) on the rare server refusal,
  // surfacing the verbatim server detail via the hook's default error toast. The
  // per-call target (which row + where it sat) is threaded through run(ctx), so each
  // delete's rollback restores the row IT removed even if two rows are deleted in
  // quick succession (one hook instance serves every row's Delete control). (WO
  // *release* — single and bulk — stays non-optimistic below, because the server may
  // refuse it. Its only checks are that the work order is still DRAFT and has at
  // least one operation; there is no material or blocker readiness gate.)
  // Mirror the latest list so handleDelete can read the row's current index
  // without depending on (and re-creating) the callback on every list change.
  const deletionScope = `${browse.scope}:${browse.skip}`;
  const currentDeletionScope = useRef(deletionScope);
  currentDeletionScope.current = deletionScope;
  const currentReload = useRef(loadWorkOrders);
  currentReload.current = loadWorkOrders;
  const workOrdersRef = useRef(workOrders);
  workOrdersRef.current = workOrders;

  const { run: runDelete, pending: deletePending } = useOptimisticMutation<unknown, { wo: WorkOrderSummary; index: number; scope: string }>({
    applyOptimistic: ({ wo }) => {
      setWorkOrders((prev) => prev.filter((w) => w.id !== wo.id));
    },
    rollback: ({ wo, index, scope }) => {
      if (scope !== currentDeletionScope.current) return;
      setWorkOrders((prev) => {
        if (prev.some((w) => w.id === wo.id)) return prev;
        const next = [...prev];
        next.splice(Math.min(index, next.length), 0, wo);
        return next;
      });
    },
    mutate: ({ wo }) => api.deleteWorkOrder(wo.id),
    reconcile: () => { void currentReload.current(); },
    errorFallback: 'Failed to delete work order',
  });

  // The row Delete action opens the shared confirm dialog; the optimistic
  // mutation itself only fires from the dialog's confirm.
  const [deleteTarget, setDeleteTarget] = useState<WorkOrderSummary | null>(null);

  const handleDelete = useCallback((wo: WorkOrderSummary) => {
    setDeleteTarget(wo);
  }, []);

  // Duplicate opens the shared dialog; the write itself is server-gated and
  // stays non-optimistic (nothing is added to this list until the server
  // answers — and by then we have navigated to the new draft anyway).
  const [duplicateTarget, setDuplicateTarget] = useState<WorkOrderSummary | null>(null);

  const handleDuplicate = useCallback((wo: WorkOrderSummary) => {
    setDuplicateTarget(wo);
  }, []);

  const [completeTarget, setCompleteTarget] = useState<WorkOrderSummary | null>(null);
  const [completing, setCompleting] = useState(false);
  const [completeError, setCompleteError] = useState<string | null>(null);
  const completePendingRef = useRef(false);

  const handleQuickComplete = useCallback((wo: WorkOrderSummary) => {
    if (!canCompleteWorkOrders || wo.status !== 'in_progress' || completePendingRef.current) return;
    setCompleteError(null);
    setCompleteTarget(wo);
  }, [canCompleteWorkOrders]);

  const handleCompleteSubmit = async (values: CompleteWorkSubmit) => {
    if (!completeTarget || !canCompleteWorkOrders || completePendingRef.current) return;
    completePendingRef.current = true;
    setCompleting(true);
    setCompleteError(null);
    try {
      const result = await api.completeWorkOrder(
        completeTarget.id,
        values.quantityComplete,
        // Browse summaries don't contain recorded scrap, so the modal treats the
        // recorded total as unknown and returns null for an unchanged zero — quick
        // completion cannot erase scrap already recorded on the order.
        values.quantityScrapped,
        values.scrapReason,
        values.scrapReasonCodeId,
        values.overrideReason
      );
      await currentReload.current();
      setCompleteTarget(null);
      showToast('success', `${completeTarget.work_order_number} completed`);
      const bypassed = extractStepsBypassed(result);
      if (bypassed) showToast('info', stepsBypassedMessage(bypassed));
    } catch (err: any) {
      const detail = err?.response?.data?.detail;
      setCompleteError(typeof detail === 'string' && detail ? detail : 'Failed to complete work order');
    } finally {
      completePendingRef.current = false;
      setCompleting(false);
    }
  };

  // Save-as-template writes ONE row and points it at this work order — it copies
  // nothing now and changes nothing on the source, so there is no list state to
  // update and nowhere to navigate. The token below just re-reads the catalog if
  // the Templates tab is already mounted.
  const [saveTemplateTarget, setSaveTemplateTarget] = useState<WorkOrderSummary | null>(null);

  const handleSaveTemplate = useCallback((wo: WorkOrderSummary) => {
    setSaveTemplateTarget(wo);
  }, []);

  const handleConfirmDelete = useCallback(async () => {
    const wo = deleteTarget;
    if (!wo || deletePending) return;
    // Capture the row's current position; run(ctx) closes over it so the rollback
    // (on the rare server refusal) restores THIS row at its original index.
    const index = workOrdersRef.current.findIndex((w) => w.id === wo.id);
    // Stale-target guard: unlike window.confirm, the dialog doesn't block the
    // event loop, and the list background-refreshes (30s poll / WS / focus)
    // while it is open. If the target row is already gone — deleted by another
    // session — confirming must NOT fire the API: the server would refuse and
    // the optimistic rollback would re-insert a phantom row.
    if (index === -1) {
      setDeleteTarget(null);
      showToast('info', 'Work order was already removed');
      return;
    }
    try {
      await runDelete({ wo, index, scope: deletionScope });
    } finally {
      setDeleteTarget(null);
    }
  }, [deleteTarget, deletePending, runDelete, showToast, deletionScope]);

  // Standalone nest import: the wizard created a fresh released laser WO (no
  // parent, no part) — route to it, mirroring WorkOrderDetail's handler.
  const handleNestPackageImported = useCallback((newWorkOrderId?: number) => {
    setNestWizardOpen(false);
    showToast('success', 'Nest package imported — laser work order created.');
    if (newWorkOrderId) {
      navigate(`/work-orders/${newWorkOrderId}`);
    } else {
      loadWorkOrders();
    }
  }, [navigate, loadWorkOrders, showToast]);

  const handleRelease = useCallback(async (wo: WorkOrderSummary) => {
    if (wo.status !== 'draft') return;
    setReleasingIds((prev) => new Set(prev).add(wo.id));
    try {
      await api.releaseWorkOrder(wo.id);
      loadWorkOrders();
    } catch (err: any) {
      showToast('error', err.response?.data?.detail || 'Failed to release work order');
    } finally {
      setReleasingIds((prev) => {
        const next = new Set(prev);
        next.delete(wo.id);
        return next;
      });
    }
  }, [loadWorkOrders, showToast]);

  // --- Bulk release -----------------------------------------------------------
  // Selection exists only where the desktop DataTables render it (flat and grouped);
  // the mobile card list is not a DataTable and keeps the per-row Release button only.
  //
  // The selection is KEYED to the view it was made in: the orders tab plus the browse
  // scope (identity, every filter, sort, grouping) and the loaded page. Any change of
  // filter, page, tab, sort or grouping reads as an empty selection without an effect
  // having to notice — so a select-all on page 1 can never ride along to page 2.
  const selectionScope = `${activeTab}|${deletionScope}`;
  const [bulkSelection, setBulkSelection] = useState<{ scope: string; ids: Set<number> }>(() => ({
    scope: selectionScope,
    ids: new Set(),
  }));
  const selectedIds = bulkSelection.scope === selectionScope ? bulkSelection.ids : EMPTY_ID_SET;

  // Which rows can be ticked: a draft for a releasing role, and a draft or released
  // job for a role that may change parts.
  const isSelectableRow = useCallback(
    (wo: WorkOrderSummary) =>
      (canReleaseWorkOrders && isDraftWorkOrder(wo)) || (canChangePart && isPartChangeable(wo)),
    [canReleaseWorkOrders, canChangePart, isPartChangeable]
  );

  // Drop keys that are no longer a loaded, selectable row after every reload (a draft
  // for a releasing role, a draft or released job for a change-part role; one that
  // moved on, was deleted or filtered out drops), so a later return to a selectable
  // status cannot bring a stale tick back.
  useEffect(() => {
    setBulkSelection((prev) => {
      if (prev.ids.size === 0) return prev;
      const selectable = new Set(workOrders.filter(isSelectableRow).map((wo) => wo.id));
      const kept = new Set(Array.from(prev.ids).filter((id) => selectable.has(id)));
      return kept.size === prev.ids.size ? prev : { ...prev, ids: kept };
    });
  }, [workOrders, isSelectableRow]);

  // Only DRAFT rows ever count, are shown as ticked, or are sent — whatever the
  // stored set holds between a reload and the prune above.
  const selectedWorkOrders = useMemo(
    () => workOrders.filter((wo) => isSelectableRow(wo) && selectedIds.has(wo.id)),
    [workOrders, selectedIds, isSelectableRow]
  );
  // Release sends only the DRAFTS among the selection.
  const selectedDraftWorkOrders = useMemo(
    () => (canReleaseWorkOrders ? selectedWorkOrders.filter(isDraftWorkOrder) : []),
    [selectedWorkOrders, canReleaseWorkOrders]
  );
  const selectedChangePartWorkOrders = useMemo(
    () => (canChangePart ? selectedWorkOrders.filter(isPartChangeable) : []),
    [selectedWorkOrders, canChangePart, isPartChangeable]
  );
  const selectedIdSet = useMemo(
    () => new Set<string | number>(selectedWorkOrders.map((wo) => wo.id)),
    [selectedWorkOrders]
  );
  const bulkSelectionEnabled = (canReleaseWorkOrders || canChangePart) && activeTab === 'orders';
  // What select-all covers, named in its label.
  const selectAllNoun = canCorrectRecordedWork
    ? 'draft, released and in-progress work orders'
    : canChangePart
      ? 'draft and released work orders'
      : 'draft work orders';

  // DataTable copies the set it was handed and adds/removes only its OWN rows, so
  // every group table can share this one selection.
  const handleBulkSelectionChange = useCallback(
    (keys: Set<string | number>) => {
      const requested = new Set<number>();
      keys.forEach((key) => {
        if (typeof key === 'number') requested.add(key);
      });
      const previous = bulkSelection.scope === selectionScope ? bulkSelection.ids : EMPTY_ID_SET;
      const byId = new Map(workOrders.map((wo) => [wo.id, wo]));
      const next = new Set<number>();
      const requestedDrafts: number[] = [];
      requested.forEach((id) => {
        const wo = byId.get(id);
        if (!wo) return;
        if (canReleaseWorkOrders && isDraftWorkOrder(wo)) requestedDrafts.push(id);
        else next.add(id);
      });
      // Keep drafts already selected, then add newly requested drafts in list
      // order until the bulk-release cap. Grouped select-all can otherwise tick
      // more than 50 drafts and disable Release.
      const keptDrafts = requestedDrafts.filter((id) => previous.has(id));
      const addedDrafts = workOrders
        .filter((wo) => requestedDrafts.includes(wo.id) && !previous.has(wo.id))
        .map((wo) => wo.id);
      let draftCount = 0;
      for (const id of keptDrafts) {
        next.add(id);
        draftCount += 1;
      }
      let dropped = 0;
      for (const id of addedDrafts) {
        if (draftCount >= BULK_RELEASE_MAX) {
          dropped += 1;
          continue;
        }
        next.add(id);
        draftCount += 1;
      }
      if (dropped > 0) {
        showToast(
          'warning',
          `Release accepts at most ${BULK_RELEASE_MAX} drafts at a time. Extra drafts were left unselected.`
        );
      }
      setBulkSelection({ scope: selectionScope, ids: next });
    },
    [selectionScope, bulkSelection, workOrders, canReleaseWorkOrders, showToast]
  );
  // A capped select-all leaves extra drafts unselected, so the header never
  // reaches fully checked. The next click must clear that table rather than
  // request the same incomplete select-all again. Released rows a change-part
  // role can still add are not saturated.
  const selectAllSaturated = useCallback(
    (keys: Array<string | number>) => {
      if (!canReleaseWorkOrders) return false;
      const byId = new Map(workOrders.map((wo) => [wo.id, wo]));
      let selectedDraftCount = 0;
      selectedIds.forEach((id) => {
        const wo = byId.get(id);
        if (wo && isDraftWorkOrder(wo)) selectedDraftCount += 1;
      });
      if (selectedDraftCount < BULK_RELEASE_MAX) return false;
      let sawUnselected = false;
      for (const key of keys) {
        if (typeof key !== 'number' || selectedIds.has(key)) continue;
        sawUnselected = true;
        const wo = byId.get(key);
        if (!wo || !isDraftWorkOrder(wo)) return false;
      }
      return sawUnselected;
    },
    [canReleaseWorkOrders, workOrders, selectedIds]
  );
  const clearBulkSelection = useCallback(() => {
    setBulkSelection({ scope: selectionScope, ids: new Set() });
  }, [selectionScope]);
  const deselectWorkOrders = useCallback(
    (ids: number[]) => {
      const drop = new Set(ids);
      setBulkSelection((prev) => {
        const base = prev.scope === selectionScope ? prev.ids : EMPTY_ID_SET;
        return { scope: selectionScope, ids: new Set(Array.from(base).filter((id) => !drop.has(id))) };
      });
    },
    [selectionScope]
  );

  // --- Bulk change part -------------------------------------------------------
  // The dialog owns the dry run / commit; the page owns the selection. A selection
  // drained while the dialog is open (deselect blocked, a reload pruning jobs that
  // moved on) closes it rather than offering "Change 0".
  const [bulkChangePartOpen, setBulkChangePartOpen] = useState(false);
  useEffect(() => {
    if (bulkChangePartOpen && selectedChangePartWorkOrders.length === 0) setBulkChangePartOpen(false);
  }, [bulkChangePartOpen, selectedChangePartWorkOrders.length]);
  const handleBulkChangePartDone = useCallback(() => {
    clearBulkSelection();
    void loadWorkOrders();
  }, [clearBulkSelection, loadWorkOrders]);

  const [bulkReleaseOpen, setBulkReleaseOpen] = useState(false);
  const [bulkReleasePending, setBulkReleasePending] = useState(false);
  const bulkReleasePendingRef = useRef(false);
  // The batch actually on the wire, frozen at the confirm click and held until the
  // request settles. A background reload (poll / focus / websocket) keeps pruning the
  // LIVE selection while the call is in flight — the server releasing them is itself
  // enough to do it — so a dialog read from the live selection would re-word itself
  // mid-request, down to "Release 0". The pending dialog names this batch instead:
  // exactly what was sent, until the answer lands.
  const [bulkReleaseBatch, setBulkReleaseBatch] = useState<WorkOrderSummary[] | null>(null);
  // Idle, the dialog follows the live selection, so a row released elsewhere drops out
  // before it can be sent (the same "only drafts are sent" rule as the prune above).
  const bulkReleaseDialogTargets = bulkReleaseBatch ?? selectedDraftWorkOrders;

  // A background reload can also drain the selection while the dialog is open and
  // IDLE — every ticked draft released elsewhere. Confirming would then send nothing,
  // so close instead of offering "Release 0". A pending dialog is never closed here:
  // it names its frozen batch and closes on the server's answer.
  useEffect(() => {
    if (bulkReleaseOpen && !bulkReleasePending && selectedDraftWorkOrders.length === 0) {
      setBulkReleaseOpen(false);
    }
  }, [bulkReleaseOpen, bulkReleasePending, selectedDraftWorkOrders.length]);

  /**
   * Release every ticked DRAFT in one call. Server-GATED, so NON-optimistic: nothing
   * on the list moves until the server answers, and the list is re-read afterwards
   * rather than patched. The answer is HTTP 200 even when some or all were refused
   * (each id is released on its own), so the counts decide the toast:
   *   - all released  -> success
   *   - some refused  -> warning naming each refused work order with the server's text
   *   - none released -> error with the same per-work-order text
   * A thrown error (network / 403 / 422) released nothing we can know of: error toast,
   * dialog closes, selection kept so a retry is one click.
   */
  const handleConfirmBulkRelease = useCallback(async () => {
    if (bulkReleasePendingRef.current) return;
    // The Release button is disabled above BULK_RELEASE_MAX, so this never truncates.
    // This one array is both the request and what the pending dialog names.
    const targets = selectedDraftWorkOrders;
    if (targets.length === 0) {
      setBulkReleaseOpen(false);
      return;
    }
    const targetIds = targets.map((wo) => wo.id);
    const numberById = new Map(targets.map((wo) => [wo.id, wo.work_order_number]));
    bulkReleasePendingRef.current = true;
    setBulkReleaseBatch(targets);
    setBulkReleasePending(true);
    // Disable the row Release buttons of the batch until the re-read lands, so a
    // single release cannot race the bulk one.
    setReleasingIds((prev) => {
      const next = new Set(prev);
      targetIds.forEach((id) => next.add(id));
      return next;
    });
    try {
      let response: WorkOrderBulkReleaseResponse;
      try {
        response = await api.bulkReleaseWorkOrders(targetIds);
      } catch (err: any) {
        const detail = err?.response?.data?.detail;
        showToast('error', typeof detail === 'string' && detail ? detail : 'Failed to release work orders');
        setBulkReleaseOpen(false);
        return;
      }
      const released = response.released_count;
      const failures = response.results
        .filter((result) => result.status === 'error')
        .map(
          (result) =>
            `${result.work_order_number || numberById.get(result.work_order_id) || `Work order #${result.work_order_id}`}: ` +
            `${result.detail || 'Not released'}`
        );
      const plural = (n: number) => `${n} work order${n === 1 ? '' : 's'}`;
      if (response.error_count === 0) {
        showToast('success', `Released ${plural(released)}`);
      } else if (released > 0) {
        showToast(
          'warning',
          `Released ${plural(released)}; ${plural(response.error_count)} not released:\n${failures.join('\n')}`
        );
      } else {
        showToast('error', `No work orders released:\n${failures.join('\n')}`);
      }
      setBulkReleaseOpen(false);
      clearBulkSelection();
      await loadWorkOrders();
    } finally {
      bulkReleasePendingRef.current = false;
      // Every path above has already closed the dialog, so dropping the frozen batch
      // cannot re-word an open one.
      setBulkReleaseBatch(null);
      setBulkReleasePending(false);
      setReleasingIds((prev) => {
        const next = new Set(prev);
        targetIds.forEach((id) => next.delete(id));
        return next;
      });
    }
  }, [selectedDraftWorkOrders, showToast, clearBulkSelection, loadWorkOrders]);

  /** Selection props for one desktop DataTable, or none when bulk release is off for it. */
  const bulkSelectionPropsFor = (rows: WorkOrderSummary[], selectAllLabel: string) =>
    bulkSelectionEnabled && rows.some(isSelectableRow)
      ? {
          selection: {
            selectedKeys: selectedIdSet,
            onChange: handleBulkSelectionChange,
            selectAllSaturated,
          },
          isRowSelectable: isSelectableRow,
          rowSelectionLabel: (wo: WorkOrderSummary) => `Select ${wo.work_order_number}`,
          selectAllLabel,
        }
      : {};

  // --- Deleted view: load, restore -----------------------------------------
  /**
   * Read the deleted book.
   *
   * `deleted_only=true` is the ONLY way any caller sees a soft-deleted work order —
   * every other read of this endpoint hard-filters `is_deleted == False` — so without
   * this fetch the Restore control below would have nothing to act on. The server also
   * drops its default complete/closed/cancelled exclusion here, deliberately: an
   * archive that hides finished jobs is empty exactly when someone needs it.
   *
   * Kept OUT of `loadWorkOrders`, and out of the 30s poll / focus / websocket refresh
   * loop that drives it: this runs only when the user asks for the view, so the orders
   * tab keeps emitting exactly the requests it always did.
   */
  const loadDeletedWorkOrders = useCallback(async () => {
    // Request-sequence latch. Entering the view fires a read, so Deleted -> Orders ->
    // Deleted can leave two in flight; without this the SLOWER (older) response wins
    // and paints a stale archive — the exact thing re-fetching on every entry exists
    // to prevent. Same shape as `loadRequestRef` above.
    const requestId = deletedRequestRef.current + 1;
    deletedRequestRef.current = requestId;
    setDeletedLoading(true);
    setDeletedError(false);
    try {
      const rows: WorkOrderSummary[] = await api.getWorkOrders({ deleted_only: true });
      if (deletedRequestRef.current !== requestId) return;
      setDeletedWorkOrders(rows);
    } catch (err) {
      console.error('Failed to load deleted work orders:', err);
      if (deletedRequestRef.current !== requestId) return;
      setDeletedError(true);
    } finally {
      if (deletedRequestRef.current === requestId) setDeletedLoading(false);
    }
  }, []);

  // Fetch on every ENTRY into the view, not just the first: somebody else may have
  // deleted or restored a work order since, and a stale archive is how you end up
  // clicking Restore on a row the server will refuse. The tab lives in the URL, so
  // this covers a deep link to ?tab=deleted as well as a click on the strip.
  useEffect(() => {
    if (activeTab !== 'deleted') {
      // `?tab=` is a search param on the SAME route, so leaving this view does not
      // unmount the page and `restoreTarget` would outlive it: come back later and
      // the dialog remounts open, pulling focus and naming a work order the user
      // stopped thinking about two tabs ago. Clear it on the way out.
      setRestoreTarget(null);
      return;
    }
    void loadDeletedWorkOrders();
  }, [activeTab, loadDeletedWorkOrders]);

  const handleRestoreClick = useCallback((wo: WorkOrderSummary) => {
    setRestoreTarget(wo);
  }, []);

  /**
   * Undo a soft delete (invariant 3 — the record was never destroyed, only hidden).
   *
   * Restore is server-GATED, so this is NON-OPTIMISTIC: nothing moves in the UI until
   * the call resolves. On success both books are re-read, which is what takes the row
   * out of the archive and puts it back on the orders tab; on failure the server's
   * `detail` is surfaced verbatim so a retry is a decision rather than a guess, and
   * whether the dialog survives depends on whether the ROW does — see the catch.
   */
  const handleConfirmRestore = useCallback(async () => {
    const wo = restoreTarget;
    if (!wo || restorePending) return;
    setRestorePending(true);
    try {
      const result = await api.restoreWorkOrder(wo.id);
      const skipped = result?.skipped_material_allocations ?? [];
      // Two ways this restore can SUCCEED and still not do everything asked, and
      // `warning` is the house variant for exactly that — `success` would hide the
      // shortfall and send a planner looking for something that is on no list they
      // can open, or running a job whose material demand quietly went missing.
      //
      //  1. Ties the delete cancelled that could not be re-opened (the part was
      //     reclassified into something the shop PRODUCES while the WO was deleted).
      //     The job then runs with no demand for that material: no shortage shows and
      //     stock is never deducted until a count disagrees. It has to be re-tied by
      //     hand.
      //  2. A terminal status. The archive deliberately lists complete/closed/
      //     cancelled work orders, but the default orders list excludes exactly those
      //     — so such a row leaves the Deleted tab without appearing on the other one.
      const offActiveList = TERMINAL_WO_STATUSES.includes(wo.status);
      const statusNote = offActiveList
        ? ` It is ${wo.status}, so it stays off the default work order list until its status changes.`
        : '';
      if (skipped.length > 0) {
        showToast(
          'warning',
          `${wo.work_order_number} restored, but ${skipped.length} material tie` +
            `${skipped.length === 1 ? '' : 's'} did not come back — re-tie ` +
            `${skipped.length === 1 ? 'it' : 'them'} by hand before the job runs.` +
            statusNote
        );
      } else if (offActiveList) {
        showToast('warning', `${wo.work_order_number} restored.${statusNote}`);
      } else {
        showToast('success', `${wo.work_order_number} restored`);
      }
      setRestoreTarget(null);
      await Promise.all([loadWorkOrders(), loadDeletedWorkOrders()]);
    } catch (err: any) {
      showToast('error', err?.response?.data?.detail || 'Failed to restore work order');
      // A 4xx means the SERVER disagrees with what this table is showing —
      // overwhelmingly "Work order is not deleted", i.e. somebody else restored it
      // while this archive sat open. Re-read so the phantom row goes away, and close
      // the dialog WITH it: the re-read drops the row the dialog names, so leaving it
      // up would offer an enabled Restore button for a work order that is no longer in
      // the table and whose every retry can only 400 again.
      //
      // On 5xx/offline neither happens. That says nothing about the row — it is still
      // real and still deleted — so the dialog stays open where a retry is one click,
      // and a failing re-read is not allowed to swap the archive for an error state
      // over a transient blip.
      const statusCode = err?.response?.status;
      if (typeof statusCode === 'number' && statusCode >= 400 && statusCode < 500) {
        setRestoreTarget(null);
        await loadDeletedWorkOrders();
      }
    } finally {
      setRestorePending(false);
    }
  }, [restoreTarget, restorePending, showToast, loadWorkOrders, loadDeletedWorkOrders]);

  /**
   * The archive's search, filtered CLIENT-side over rows already in hand.
   *
   * The archive grows monotonically — nothing ages out, and it keeps the
   * complete/closed/cancelled rows the live list excludes — so within a year finding
   * one work order means paging 25 at a time. A server `search` param would mean a
   * second race surface on a view whose whole read is already latched, for no gain
   * over filtering an array we have fetched; Purchasing's deleted-PO book does the
   * same. Matches the fields somebody actually arrives knowing: the WO number, the
   * part, and whose job it was.
   */
  const filteredDeletedWorkOrders = useMemo(() => {
    const term = debouncedDeletedSearch.toLowerCase();
    if (!term) return deletedWorkOrders;
    return deletedWorkOrders.filter((wo) =>
      [wo.work_order_number, wo.part_number, wo.part_name, wo.customer_name].some((field) =>
        (field || '').toLowerCase().includes(term)
      )
    );
  }, [deletedWorkOrders, debouncedDeletedSearch]);

  /**
   * Columns for the archive — written out rather than bent out of
   * `buildWorkOrderColumns`, on purpose.
   *
   * `GET /work-orders/{id}` 404s on a soft-deleted work order, and that builder emits
   * TWO unconditional detail links (the work-order number cell and the row-actions
   * chevron) that no `undefined` handler can switch off. Every other action it carries
   * — Release, Duplicate, Save as template, Delete, the inline due-date pencil — is
   * likewise something a deleted row cannot honor: Duplicate and Save-as-template read
   * the source WO through that same 404ing endpoint, and Save-as-template would mint a
   * template pointing at a dead job. So this view offers exactly one verb, Restore, and
   * the table below passes no `onRowClick`.
   */
  const deletedWorkOrderColumns = useMemo<Array<DataTableColumn<WorkOrderSummary>>>(
    () => [
      {
        key: 'work_order_number',
        header: 'Work Order',
        sortable: true,
        accessor: (wo) => wo.work_order_number,
        className: 'overflow-hidden',
        render: (wo) => (
          <div className="min-w-0 overflow-hidden">
            {/* Plain text, not a Link — the detail route 404s on a deleted row. */}
            <p className="font-semibold text-surface-900">{wo.work_order_number}</p>
            {isLaserNestWorkOrder(wo) || wo.unit_number ? (
              <div className="mt-1 min-w-0 overflow-hidden">
                <WorkOrderIdentitySecondary wo={wo} />
              </div>
            ) : null}
          </div>
        ),
      },
      {
        key: 'part',
        header: 'Part',
        sortable: true,
        accessor: (wo) => partLabel(wo),
        csv: (wo) => partLabel(wo),
        render: (wo) => (
          <div title={partTitle(wo)}>
            <p className="font-medium text-surface-900">{partLabel(wo)}</p>
            <p className="text-sm text-surface-500 line-clamp-1">{partDescription(wo)}</p>
          </div>
        ),
      },
      {
        key: 'customer',
        header: 'Customer',
        sortable: true,
        accessor: (wo) => wo.customer_name ?? '',
        className: 'text-surface-600',
        // Same position it holds on the live table. "Whose job was it" is a primary
        // way people identify a work order they are hunting for, and without the
        // column the CSV export of the archive omits it too.
        render: (wo) => wo.customer_name || '—',
      },
      {
        key: 'status',
        header: 'Status',
        sortable: true,
        accessor: (wo) => wo.status,
        // Load-bearing on THIS table: the server drops its terminal-status exclusion on
        // the deleted view, so a complete/closed/cancelled job appears here and the
        // reader has to be able to see which it is before restoring it.
        render: (wo) => <StatusCell status={wo.status} />,
      },
      {
        key: 'quantity_ordered',
        header: 'Qty',
        sortable: true,
        align: 'right',
        accessor: (wo) => Number(wo.quantity_ordered || 0),
        csv: (wo) => String(Number(wo.quantity_ordered || 0)),
        render: (wo) => <span className="tabular-nums">{Number(wo.quantity_ordered || 0)}</span>,
      },
      {
        key: 'due_date',
        header: 'Due Date',
        sortable: true,
        accessor: (wo) => wo.due_date ?? '',
        csv: (wo) => (wo.due_date ? formatCentralDate(wo.due_date) : ''),
        // No pencil and no OVERDUE badge: a deleted job is on no schedule, so it is not
        // late, and `PUT /work-orders/{id}` has nothing to reschedule.
        render: (wo) => (
          <span className="text-sm text-surface-700">{wo.due_date ? formatCentralDate(wo.due_date) : '—'}</span>
        ),
      },
      {
        key: 'deleted_at',
        header: 'Deleted',
        sortable: true,
        accessor: (wo) => wo.deleted_at ?? '',
        // UTC over the wire, rendered in shop-local Central like every other timestamp.
        render: (wo) => (wo.deleted_at ? formatCentralDateTime(wo.deleted_at) : '—'),
        csv: (wo) => (wo.deleted_at ? formatCentralDateTime(wo.deleted_at) : ''),
      },
      {
        key: 'deleted_by_name',
        header: 'Deleted By',
        sortable: true,
        accessor: (wo) => wo.deleted_by_name ?? '',
        // Null when that user row is gone. A neutral dash, not a guess about who it
        // was — the audit log still holds the actor either way.
        render: (wo) => wo.deleted_by_name || <span className="text-surface-500">—</span>,
        csv: (wo) => wo.deleted_by_name ?? '',
      },
      {
        key: 'actions',
        header: 'Actions',
        align: 'center',
        // No stopPropagation wrapper: this DataTable passes no onRowClick, so there is
        // nothing to stop. One "just in case" is an inert handler that reads as if row
        // click-through exists here — and it does not, deliberately.
        render: (wo) => (
          <LoadingButton
            variant="secondary"
            size="sm"
            loading={restorePending && restoreTarget?.id === wo.id}
            loadingText="Restoring…"
            disabled={restorePending}
            onClick={() => handleRestoreClick(wo)}
            aria-label={`Restore work order ${wo.work_order_number}`}
          >
            Restore
          </LoadingButton>
        ),
      },
    ],
    [restorePending, restoreTarget, handleRestoreClick]
  );

  // Mobile twin of the archive row. No onClick (the detail route 404s) and no verb but
  // Restore, same as the table.
  const renderDeletedWorkOrderCard = useCallback(
    (wo: WorkOrderSummary) => (
      <MobileDataCard
        title={wo.work_order_number}
        subtitle={wo.customer_name || undefined}
        badge={<StatusBadge status={wo.status} />}
        meta={
          isLaserNestWorkOrder(wo) || wo.unit_number ? (
            <WorkOrderIdentitySecondary wo={wo} />
          ) : undefined
        }
        fields={[
          {
            label: 'Part',
            value: partLabel(wo),
          },
          { label: 'Qty', value: <span className="tabular-nums">{Number(wo.quantity_ordered || 0)}</span> },
          { label: 'Due', value: wo.due_date ? formatCentralDate(wo.due_date) : '—' },
          { label: 'Deleted', value: wo.deleted_at ? formatCentralDateTime(wo.deleted_at) : '—' },
          { label: 'Deleted By', value: wo.deleted_by_name || '—' },
        ]}
        actions={
          // Same as the table cell: no stopPropagation guard, because MobileDataCard
          // is given no onClick here — the detail route 404s on a deleted row.
          <div className="flex justify-end">
            <LoadingButton
              variant="secondary"
              size="sm"
              loading={restorePending && restoreTarget?.id === wo.id}
              loadingText="Restoring…"
              disabled={restorePending}
              onClick={() => handleRestoreClick(wo)}
              aria-label={`Restore work order ${wo.work_order_number}`}
            >
              Restore
            </LoadingButton>
          </div>
        }
      />
    ),
    [restorePending, restoreTarget, handleRestoreClick]
  );

  // --- Inline due-date edit ------------------------------------------------
  // A due date is a promise date feeding OTD (`must_ship_by || due_date`), so a
  // silently-lost reschedule is not cosmetic. Two guards, and BOTH are needed:
  //
  //  1. `version` — the server-side optimistic lock. Stops a write that landed
  //     between our last fetch and this PUT (409, nothing written).
  //  2. a local `baseline` — the value the row showed when the editor opened.
  //     This list refetches every 30s, on window focus, and on every work-order
  //     broadcast, so `version` refreshes UNDER an open editor and its 409 would
  //     never fire. Without the baseline, a concurrent reschedule is overwritten
  //     with a clean 200. The baseline turns that silent loss into a decision.
  //
  // Server-gated ⇒ NON-optimistic (the CLAUDE.md convention): the cell keeps
  // showing the server's date until the refetch confirms the new one.
  const dueDateStampOf = useCallback(
    (wo: WorkOrderSummary) => (wo.due_date ? getCentralDateStamp(wo.due_date) : ''),
    []
  );

  const handleStartDueDateEdit = useCallback((wo: WorkOrderSummary) => {
    // getCentralDateStamp passes date-only strings through verbatim and
    // normalizes datetimes to the Central calendar date — the `<input type="date">`
    // value has to be that stamp, never a raw ISO instant.
    const stamp = wo.due_date ? getCentralDateStamp(wo.due_date) : '';
    setDueDateEdit({ id: wo.id, draft: stamp, baseline: stamp });
  }, []);

  const handleCancelDueDateEdit = useCallback(() => {
    if (savingDueDate) return;
    setDueDateEdit(null);
  }, [savingDueDate]);

  const handleChangeDueDateDraft = useCallback((value: string) => {
    setDueDateEdit((prev) => (prev ? { ...prev, draft: value } : prev));
  }, []);

  const performDueDateSave = useCallback(
    async (wo: WorkOrderSummary, draft: string) => {
      setSavingDueDate(true);
      try {
        await api.updateWorkOrder(wo.id, { due_date: draft || null, version: wo.version ?? 0 });
        showToast(
          'success',
          draft
            ? `${wo.work_order_number} due ${formatCentralDate(draft)}`
            : `Due date cleared on ${wo.work_order_number}`
        );
        setDueDateEdit(null);
        // Awaited: `savingDueDate` must not clear until the fresh row has landed, or
        // an immediate retry re-sends the version we just superseded.
        await loadWorkOrders();
        return true;
      } catch (err: any) {
        const detail = err?.response?.data?.detail;
        showToast('error', typeof detail === 'string' && detail ? detail : 'Failed to update due date');
        if (err?.response?.status === 409) {
          // Stale version. Refetch so a retry carries a fresh one; the editor stays
          // open holding the draft. The baseline is deliberately left behind — if
          // that concurrent write touched the due date, the retry trips the guard
          // below and asks before overwriting it.
          await loadWorkOrders();
        }
        return false;
      } finally {
        setSavingDueDate(false);
      }
    },
    [loadWorkOrders, showToast]
  );

  const handleDueDateSave = useCallback(
    async (wo: WorkOrderSummary) => {
      if (savingDueDate || !dueDateEdit || dueDateEdit.id !== wo.id) return;
      const serverStamp = dueDateStampOf(wo);
      if (serverStamp !== dueDateEdit.baseline) {
        setDueDateConflict({ wo, serverStamp });
        return;
      }
      await performDueDateSave(wo, dueDateEdit.draft);
    },
    [savingDueDate, dueDateEdit, dueDateStampOf, performDueDateSave]
  );

  // Confirmed overwrite. Adopting the server's value as the new baseline is what
  // makes this confirmation cover exactly the change we showed them, so a retry
  // after a FAILED write does not re-ask about a change already approved.
  const handleDueDateConflictReplace = useCallback(async () => {
    if (!dueDateConflict || savingDueDate || !dueDateEdit) return;
    const { wo, serverStamp } = dueDateConflict;
    // Write against the LIVE row, not the snapshot taken when the dialog opened —
    // a poll landing while it is up would otherwise 409 a decision the user just
    // made, over a field nobody touched. Only adopt the live row if its due date
    // still matches what we ASKED about; if it moved again, keep the snapshot so
    // the stale version 409s rather than silently overwriting a change we never
    // showed them.
    const live = workOrders.find((row) => row.id === wo.id);
    const target = live && dueDateStampOf(live) === serverStamp ? live : wo;
    setDueDateEdit((prev) => (prev ? { ...prev, baseline: serverStamp } : prev));
    // Closed up front: `performDueDateSave` clears the editor on success, which
    // would otherwise leave a frame where the dialog is open and no longer pending.
    setDueDateConflict(null);
    await performDueDateSave(target, dueDateEdit.draft);
  }, [dueDateConflict, savingDueDate, dueDateEdit, workOrders, dueDateStampOf, performDueDateSave]);

  const dueDateCellOptions: DueDateCellOptions | undefined = useMemo(
    () =>
      canEditDueDate
        ? {
            edit: dueDateEdit,
            saving: savingDueDate,
            onStartEdit: handleStartDueDateEdit,
            onChangeDraft: handleChangeDueDateDraft,
            onSave: handleDueDateSave,
            onCancelEdit: handleCancelDueDateEdit,
          }
        : undefined,
    [
      canEditDueDate,
      dueDateEdit,
      savingDueDate,
      handleStartDueDateEdit,
      handleChangeDueDateDraft,
      handleDueDateSave,
      handleCancelDueDateEdit,
    ]
  );

  const workOrderColumns = useMemo(
    () =>
      buildWorkOrderColumns({
        onOpen: setOperationsTarget,
        onDelete: canDeleteWorkOrders ? handleDelete : undefined,
        onDuplicate: canDuplicateWorkOrders ? handleDuplicate : undefined,
        onSaveTemplate: canEditWorkOrders ? handleSaveTemplate : undefined,
        onRelease: canReleaseWorkOrders ? handleRelease : undefined,
        onComplete: canCompleteWorkOrders ? handleQuickComplete : undefined,
        releasingIds,
        deletePending,
        dueDateEdit: dueDateCellOptions,
      }),
    [
      canDeleteWorkOrders,
      canDuplicateWorkOrders,
      canEditWorkOrders,
      canCompleteWorkOrders,
      canReleaseWorkOrders,
      handleQuickComplete,
      handleDelete,
      handleDuplicate,
      handleSaveTemplate,
      handleRelease,
      releasingIds,
      deletePending,
      dueDateCellOptions,
    ]
  );

  const workspace = useTableWorkspace('work-orders', 'orders', workOrderColumns,
    { search, status: statusFilter, customer: customerFilter, type: typeFilter, scope: dashboardScope || '', cots: hideCOTS ? '' : '1', group: groupBy },
    filters => {
      const next = new URLSearchParams(searchParams);
      if (filters.search) next.set('search', filters.search); else next.delete('search');
      for (const key of ['status', 'customer', 'type', 'scope', 'cots']) {
        const value = filters[key];
        if (typeof value === 'string' && value) next.set(key, value); else next.delete(key);
      }
      // New views store the group explicitly. An empty or missing group is the
      // previous flat default, so those saved views keep opening as List.
      const savedGroup = filters.group;
      if (savedGroup === 'customer_po' || savedGroup === 'customer') next.delete('group');
      else if (typeof savedGroup === 'string' && savedGroup) next.set('group', savedGroup);
      else next.set('group', 'none');
      setSearchParams(next);
    }, { key: 'priority', dir: 'asc' }, WORK_ORDER_SORT_ONLY_COLUMNS);

  useEffect(() => { setBrowseSort(workspace.layout.sort); }, [workspace.layout.sort]);
  const customers = browse.customers;
  const filteredWorkOrders = workOrders;

  // The row being edited can disappear from the table — a refetch (someone else
  // completed the job), or one of the CLIENT-side filters (customer, hide-COTS)
  // excluding it with no refetch at all. Watch `filteredWorkOrders`, i.e. what the
  // table actually renders: watching `workOrders` missed the filter case entirely,
  // leaving the conflict dialog up and "Replace with mine" clickable for a row the
  // list was no longer showing. Derived from `workOrders`, so it is never
  // transiently empty mid-refetch, and the editor cannot open before the first load.
  //
  // A `warning` toast, not silence: the save SUCCEEDED at nothing, and a scheduler
  // who typed a reschedule and looked away otherwise gets no signal it was dropped.
  useEffect(() => {
    if (!dueDateEdit || savingDueDate) return;
    if (!filteredWorkOrders.some((wo) => wo.id === dueDateEdit.id)) {
      setDueDateEdit(null);
      setDueDateConflict(null);
      showToast('warning', 'The work order you were rescheduling left the list — the date was not saved.');
    }
  }, [filteredWorkOrders, dueDateEdit, savingDueDate, showToast]);

  const groupedTruncationNotice = browse.groupedTruncated ? (
    <p role="status" className="text-sm text-fd-amber">
      Showing the first {filteredWorkOrders.length.toLocaleString()} of {browse.total.toLocaleString()} matching
      work orders (cap {GROUPED_LOAD_CAP.toLocaleString()}). Narrow the filters to see the rest as complete groups.
    </p>
  ) : null;

  const groupedWorkOrders = useMemo(() => {
    if (groupBy === 'none' || groupBy === 'customer_po') return null;
    
    const groups: Record<string, WorkOrderSummary[]> = {};
    filteredWorkOrders.forEach(wo => {
      let key: string;
      switch (groupBy) {
        case 'part':
          key = wo.part_number || (wo.work_order_type === 'laser_cutting' ? 'Nest Packages' : 'No Part');
          break;
        case 'assembly':
          key =
            wo.nest_units?.[0]?.part_number ||
            wo.part_number ||
            (wo.work_order_type === 'laser_cutting' ? 'No assembly' : 'No Part');
          break;
        case 'status':
          key = wo.status;
          break;
        default:
          key = 'Unknown';
      }
      if (!groups[key]) groups[key] = [];
      groups[key].push(wo);
    });
    
    return Object.entries(groups).sort(([a], [b]) => a.localeCompare(b));
  }, [filteredWorkOrders, groupBy]);

  const customerPoGroups = useMemo(() => {
    if (groupBy !== 'customer_po') return null;
    return groupWorkOrdersByCustomerPo(
      filteredWorkOrders,
      (browseSort?.key || 'priority') as WorkOrderBrowseParams['sort'],
      browseSort?.dir || 'asc',
      isWorkOrderOverdue
    );
  }, [filteredWorkOrders, groupBy, browseSort]);

  const [collapsedCustomers, setCollapsedCustomers] = useState<Set<string>>(new Set());
  const [collapsedPos, setCollapsedPos] = useState<Set<string>>(new Set());
  const poCollapseKey = (customer: string, po: string) => `${customer}\t${po}`;
  const toggleCustomer = (key: string) =>
    setCollapsedCustomers(previous => {
      const next = new Set(previous);
      if (next.has(key)) next.delete(key);
      else next.add(key);
      return next;
    });
  const togglePo = (customer: string, po: string) =>
    setCollapsedPos(previous => {
      const key = poCollapseKey(customer, po);
      const next = new Set(previous);
      if (next.has(key)) next.delete(key);
      else next.add(key);
      return next;
    });
  const expandAllGroups = () => {
    setCollapsedCustomers(new Set());
    setCollapsedPos(new Set());
  };
  const collapseAllGroups = () => {
    if (!customerPoGroups) return;
    setCollapsedCustomers(new Set(customerPoGroups.map(group => group.key)));
    setCollapsedPos(
      new Set(customerPoGroups.flatMap(group => group.poGroups.map(po => poCollapseKey(group.key, po.key))))
    );
  };

  const stats = { overdue: browse.stats.overdue, inProgress: browse.stats.in_progress, dueToday: browse.stats.due_today };

  // The page header and the tab strip are built here, ABOVE the work-order
  // loading gate below, and rendered by every branch. A deep link to
  // ?tab=templates used to land on the full-page skeleton — which only the WORK
  // ORDER fetch ever clears — leaving the tab it asked for unreachable.
  //
  // The nest-import wizard is mounted beside this header in every branch: the
  // button that opens it lives in this fragment, which every branch renders, so a
  // wizard mounted only on the orders return is a live button that does nothing
  // on the Templates and Deleted tabs. Everyone who can see either tab clears
  // `canImportNests`, so it was inert for all of them. Keeping the control and
  // its dialog in one place is what stops the next tab reopening the hole; the
  // Modal portals to document.body, so the extra node costs no layout.
  const pageHeader = (
    <PageHeader
      title="Work Orders"
      description="Manage and track manufacturing orders"
      actions={
        <div className="flex w-full flex-wrap gap-2 sm:w-auto sm:justify-end" data-tour="wo-create">
          <Link to="/work-orders/customer-pos" className="btn-secondary btn-sm w-full sm:w-auto">
            Customer POs
          </Link>
          <Link to="/work-orders/new" className="btn-primary btn-sm w-full sm:w-auto">
            <PlusIcon className="h-4 w-4 flex-shrink-0" />
            New Work Order
          </Link>
          {canEditWorkOrders && (
            <Link to="/work-orders/new?batch=1" className="btn-secondary btn-sm w-full sm:w-auto">
              Batch Release
            </Link>
          )}
          {canImportNests && (
            <Button
              variant="secondary"
              size="sm"
              onClick={() => setNestWizardOpen(true)}
              className="w-full sm:w-auto"
            >
              <ArrowUpTrayIcon className="h-4 w-4 flex-shrink-0" />
              Import Nest Package
            </Button>
          )}
          {canEditWorkOrders && (
            <Button
              variant="secondary"
              size="sm"
              onClick={() => setActiveTab('templates')}
              className="w-full sm:w-auto"
            >
              <BookmarkSquareIcon className="h-4 w-4 flex-shrink-0" aria-hidden="true" />
              New from template
            </Button>
          )}
        </div>
      }
    />
  );
  const nestImportWizard = canImportNests && nestWizardOpen && (
    <LaserNestImportWizard
      open={nestWizardOpen}
      onClose={() => setNestWizardOpen(false)}
      onImported={handleNestPackageImported}
    />
  );

  // Each entry is gated on the permission its OWN view needs, not on one blanket
  // gate: Templates on work_orders:edit (the trio every template verb is role-gated
  // to), Deleted on the admin/manager (+superuser) population that `deleted_only=true`
  // and the restore verb admit. PLATFORM_ADMIN is deliberately outside the Deleted
  // gate even though the backend's require_role short-circuits for it — the house
  // convention (see Purchasing) errs toward a hidden control over a button that 403s.
  // The strip renders as soon as any view beyond the list is visible, so nobody who
  // can reach a tab is left without a way back off it.
  const visibleTabs: Tab[] = [
    { id: 'orders', label: 'Work Orders', panelId: WORK_ORDER_PANEL_IDS.orders },
    ...(canEditWorkOrders
      ? [{ id: 'templates', label: 'Templates', panelId: WORK_ORDER_PANEL_IDS.templates }]
      : []),
    ...(canDeleteWorkOrders
      ? [{ id: 'deleted', label: 'Deleted', panelId: WORK_ORDER_PANEL_IDS.deleted }]
      : []),
  ];
  const tabStrip = visibleTabs.length > 1 ? (
    <Tabs tabs={visibleTabs} activeTab={activeTab} onChange={(id) => setActiveTab(id as WorkOrdersTab)} />
  ) : null;

  // Templates is its own view over its own endpoint, and it returns BEFORE the
  // work-order loading gate: the catalog must not wait on (or be hidden by) a
  // fetch it does not use.
  if (activeTab === 'templates') {
    return (
      <div className="space-y-4">
        {pageHeader}
        {nestImportWizard}
        {tabStrip}
        <div {...workOrderPanelProps('templates')}>
        <WorkOrderTemplatesPanel
          // ONE copy: a template's output is a DRAFT nobody has reviewed, so the
          // hand-off is the same as Duplicate's — land on the new work order.
          //
          // SEVERAL: there is nowhere single to go. Five drafts have five
          // numbers, and picking one to navigate to would silently make the
          // other four the ones the planner did not see. The dialog is the
          // surface that names them all (its number → Unit # table); this side
          // just refreshes the list behind it, so switching to All work orders
          // shows the new drafts instead of a set that predates them.
          onUsed={(result) => {
            // The single/batch fallback lives with the envelope it reads, not
            // here: `work_orders[0]` IS `work_order`, and a second copy of that
            // rule is a second place for it to be got wrong.
            const created = createdWorkOrders(result);
            if (created.length === 1) {
              navigate(`/work-orders/${created[0].id}`);
              return;
            }
            void loadWorkOrders();
          }}
          // A template whose source work order was deleted still WORKS (it keeps its
          // own captured plan), so the panel's note about it is provenance, not
          // a remedy — but "where did that job go?" is a real question and the Deleted
          // tab above is the only screen that answers it. Link it for the population
          // that can actually reach that tab; everybody else gets the bare note, since
          // ?tab=deleted falls back to the orders list below Admin/Manager.
          canRestoreWorkOrders={canDeleteWorkOrders}
        />
        </div>
      </div>
    );
  }

  // The archive is its own view over its own request, and — like Templates — it
  // returns ABOVE the work-order loading gate below. `loading` is cleared only by
  // `loadWorkOrders`'s finally, so a deep link to ?tab=deleted falling through to that
  // gate would land on a work-order skeleton and sit there until a fetch this view
  // does not use resolves.
  if (activeTab === 'deleted') {
    return (
      <div className="space-y-4">
        {pageHeader}
        {nestImportWizard}
        {tabStrip}
        <div className="space-y-4" {...workOrderPanelProps('deleted')}>

        <div className="flex items-start gap-2 rounded-sm border border-amber-500/40 bg-amber-500/10 px-3 py-2 text-sm text-amber-200">
          <TrashIcon className="h-5 w-5 flex-shrink-0" aria-hidden="true" />
          {/* "where they still can be" is a hedge, not hedging. A tie the delete
              cancelled and a later nest re-import then DETACHED comes back cancelled,
              and the restore response reports no skip for it — so the toast cannot
              tell anyone, and an unqualified promise here is the last thing they read
              before the job runs with no demand for that material. Same wording as the
              confirm dialog, which already got this right. */}
          <p>
            These work orders are deleted records. They are off scheduling, the dispatch board and every
            shop-floor queue, and nothing can be booked against them. Restore one to put it back in the active
            book — the material ties the delete cancelled are re-opened where they still can be.
          </p>
        </div>

        {/* Same control as the orders tab's search, over the archive's own state. The
            archive never ages out and keeps the terminal-status rows the live list
            drops, so it only grows; without this, finding one job is paging 25 at a
            time. */}
        <div className="card rounded-sm border-fd-line p-2.5 sm:p-3">
          <div className="relative min-w-0">
            <MagnifyingGlassIcon className="h-5 w-5 absolute left-4 top-1/2 transform -translate-y-1/2 text-surface-400" />
            <input
              type="text"
              placeholder="Search by WO#, part, or customer..."
              aria-label="Search deleted work orders"
              value={deletedSearch}
              onChange={(e) => setDeletedSearch(e.target.value)}
              className="input pl-11"
            />
          </div>
        </div>

        <DataTable
          columns={deletedWorkOrderColumns}
          data={filteredDeletedWorkOrders}
          rowKey={(wo) => wo.id}
          // No onRowClick, and no detail link in any cell: GET /work-orders/{id} 404s
          // on a soft-deleted row, so click-through would read as the app breaking.
          rowClassName={() => 'opacity-70'}
          loading={deletedLoading}
          // Named rather than DataTable's generic "Couldn't load this data." — on this
          // page a failed read has to be distinguishable from an empty archive, which
          // is the answer somebody stops looking on.
          error={deletedError ? 'Could not load deleted work orders.' : false}
          onRetry={loadDeletedWorkOrders}
          defaultSort={{ key: 'deleted_at', dir: 'desc' }}
          pageSize={25}
          csvExport={{ filename: 'deleted-work-orders' }}
          mobileCards={renderDeletedWorkOrderCard}
          // An empty archive and an archive the search emptied are different facts, and
          // saying "nothing has been deleted" over a filtered-out row sends someone
          // looking somewhere else for a job that is right here.
          empty={{
            icon: TrashIcon,
            title: debouncedDeletedSearch ? 'No matching deleted work orders' : 'No deleted work orders',
            description: debouncedDeletedSearch
              ? 'No deleted work order matches that search. Clear it to see the whole archive.'
              : 'Deleted work orders appear here so they can be restored.',
          }}
        />

        {/* Restore is server-GATED, so it stays NON-optimistic: the dialog holds
            `pending` while the call is in flight and the row leaves the archive only
            after the server answers. Unlike the deleted-PO twin this one DOES confirm,
            because the restore can come back partial (ties it refused to re-open) and
            because a terminal-status job reappears on no list — both are worth saying
            before the click, not only in the toast afterwards. */}
        <ConfirmDialog
          open={restoreTarget !== null}
          title="Restore Work Order"
          message={
            restoreTarget
              ? `Restore work order ${restoreTarget.work_order_number}?\n\n` +
                'It returns to active lists, scheduling and shop floor queues, and the material ties the ' +
                'delete cancelled are re-opened where they still can be.' +
                (TERMINAL_WO_STATUSES.includes(restoreTarget.status)
                  ? `\n\nIt is ${restoreTarget.status}, so it will not appear on the default work order ` +
                    'list until its status changes.'
                  : '')
              : ''
          }
          confirmLabel="Restore"
          pending={restorePending}
          variant="info"
          onConfirm={handleConfirmRestore}
          onCancel={() => {
            if (!restorePending) setRestoreTarget(null);
          }}
        />
        </div>
      </div>
    );
  }

  const customerOptions = [
    ...(customerFilter && !customers.includes(customerFilter)
      ? [{ value: customerFilter, label: customerFilter }]
      : []),
    ...customers.map(name => ({ value: name, label: name })),
  ];
  const assemblyOptions = assemblyParts.map(part => ({
    value: String(part.id),
    label: `${part.part_number} — ${part.name}`,
  }));

  return (
    <div className="space-y-3">
      {pageHeader}
      {nestImportWizard}
      {tabStrip}
      <div className="space-y-3" {...(tabStrip ? workOrderPanelProps('orders') : {})}>

      {/* Quick Stats */}
      <MiniStatStrip className="grid grid-cols-2 sm:grid-cols-3 gap-2">
        <MiniStat
          label="Overdue"
          value={stats.overdue}
          icon={ExclamationTriangleIcon}
          iconBg={stats.overdue > 0 ? 'bg-fd-red/15' : 'bg-fd-green/15'}
          iconColor={stats.overdue > 0 ? 'text-fd-red' : 'text-fd-green'}
          valueColor={stats.overdue > 0 ? 'text-fd-red' : 'text-fd-green'}
        />
        <MiniStat
          label="In Progress"
          value={stats.inProgress}
          icon={Squares2X2Icon}
          iconBg="bg-fd-raised"
          iconColor="text-fd-mute"
        />
        <MiniStat
          label="Due Today"
          value={stats.dueToday}
          icon={ClockIcon}
          iconBg={stats.dueToday > 0 ? 'bg-fd-amber/15' : 'bg-fd-green/15'}
          iconColor={stats.dueToday > 0 ? 'text-fd-amber' : 'text-fd-green'}
          valueColor={stats.dueToday > 0 ? 'text-fd-amber' : 'text-fd-green'}
        />
      </MiniStatStrip>

      {dashboardScope && (
        <div className="flex flex-wrap items-center gap-3 text-sm text-fd-body" role="status">
          <span>
            {dashboardScope === 'late'
              ? 'Late work orders (past ship-by date, else due date) · Central time'
              : dashboardScope === 'held_or_blocked'
                ? 'Dashboard: Held or blocked work orders'
                : `Dashboard: ${dashboardScope === 'overdue' ? 'Overdue' : 'Due today'} work orders · Central time`}
          </span>
          <button type="button" className="btn-ghost btn-sm" onClick={() => setFilterParam('scope', '')}>
            Clear filter
          </button>
        </div>
      )}
      {/* Filters */}
      <div className="card rounded-sm border-fd-line p-2.5 sm:p-3" data-tour="wo-filters">
        {/* Type quick filter. Counts come from the server and ignore the type filter
            itself, so each chip says what clicking it would show under the other
            filters. They are hidden until the first response carries them. */}
        <div className="mb-2 flex flex-wrap items-center gap-1.5 border-b border-fd-line pb-2" role="group" aria-label="Work order type">
          {typeOptions.map(option => {
            const active = typeFilter === option.value;
            const counts = browse.type_counts ?? {};
            const hasCounts = Object.keys(counts).length > 0;
            const count = option.value
              ? counts[option.value] ?? 0
              : Object.values(counts).reduce((sum, value) => sum + value, 0);
            return (
              <button
                key={option.value || 'all'}
                type="button"
                onClick={() => setTypeFilter(option.value)}
                aria-pressed={active}
                className={`inline-flex items-center gap-1.5 rounded-sm border px-3 py-1.5 text-sm font-medium transition-colors ${
                  active
                    ? 'border-fd-blue/50 bg-fd-blue/20 text-fd-blue'
                    : 'border-fd-line bg-fd-sunken text-fd-body hover:border-fd-line-bright'
                }`}
              >
                {option.value === 'laser_cutting' && <FireIcon className="h-4 w-4 flex-shrink-0" aria-hidden="true" />}
                {option.label}
                {hasCounts && (
                  <span className={`tabular-nums text-xs ${active ? 'text-fd-blue' : 'text-slate-500'}`}>{count}</span>
                )}
              </button>
            );
          })}
        </div>
        <div className="grid grid-cols-1 xs:grid-cols-2 lg:grid-cols-[minmax(18rem,1fr)_11rem_13rem_11rem] gap-2 sm:gap-3">
          {/* Search */}
          <div className="relative min-w-0 xs:col-span-2 lg:col-span-1">
            <MagnifyingGlassIcon className="h-5 w-5 absolute left-4 top-1/2 transform -translate-y-1/2 text-surface-400" />
            <input
              type="text"
              placeholder="Search by WO#, unit #, part, or customer..."
              aria-label="Search work orders"
              maxLength={200}
              value={search}
              onChange={(e) => setSearch(e.target.value)}
              className="input pl-11"
            />
          </div>

          {/* Status Filter */}
          <select
            value={statusFilter}
            onChange={(e) => setStatusFilter(e.target.value)}
            className="input px-3 text-sm sm:px-4 sm:text-base"
            aria-label="Status filter"
          >
            {statusOptions.map(option => (
              <option key={option.value || 'all'} value={option.value}>
                {option.label}
              </option>
            ))}
          </select>

          {/* Customer Filter. A URL-borne customer no loaded row carries is pinned
              into the options — otherwise the combobox shows blank while the filter
              quietly hides every row. */}
          <ComboBox
            ariaLabel="Customer filter"
            options={customerOptions}
            value={customerFilter}
            onChange={setCustomerFilter}
            emptyOptionLabel="All Customers"
            placeholder="All Customers"
            className="!min-h-11 !rounded-sm !py-2.5 !pl-3 !pr-12 !text-base sm:!pl-4"
          />

          <ComboBox
            ariaLabel="Assembly filter"
            options={assemblyOptions}
            value={assemblyFilter}
            onChange={setAssemblyFilter}
            emptyOptionLabel="All assemblies"
            placeholder="All assemblies"
            className="!min-h-11 !rounded-sm !py-2.5 !pl-3 !pr-12 !text-base sm:!pl-4"
          />

          {/* Group By */}
          <select
            value={groupBy}
            onChange={(e) => setGroupBy(e.target.value as GroupBy)}
            className="input px-3 text-sm sm:px-4 sm:text-base xs:col-span-2 lg:col-span-1"
            aria-label="Group work orders"
          >
            {groupOptions.map(option => (
              <option key={option.value} value={option.value}>
                {option.label}
              </option>
            ))}
          </select>
        </div>

        {/* Toggle + count row */}
        <div className="flex flex-col xs:flex-row xs:items-center xs:justify-between gap-2 mt-2 pt-2 border-t border-fd-line">
          <label className="flex items-center gap-2 cursor-pointer group">
            <input
              type="checkbox"
              checked={hideCOTS}
              onChange={(e) => setHideCOTS(e.target.checked)}
              className="checkbox"
              aria-label="Hide COTS/Hardware"
            />
            <span className="text-sm text-surface-600 group-hover:text-surface-900">Hide COTS/Hardware</span>
          </label>
          <span className="text-xs text-surface-500 tabular-nums xs:text-right">
            <span className="sm:hidden">
              <span className="font-semibold text-surface-700">{filteredWorkOrders.length}</span> of {browse.total} matching
            </span>
            <span className="hidden sm:inline">
              Showing <span className="font-semibold text-surface-700">{filteredWorkOrders.length}</span> of {browse.total} matching work orders
            </span>
          </span>
        </div>
      </div>

      <div className="flex flex-wrap items-center gap-2">
        <label htmlFor="work-order-sort" className="text-sm text-surface-500">Sort by</label>
        <select id="work-order-sort" aria-label="Sort work orders" className="input w-auto max-w-full" value={`${workspace.layout.sort?.key || 'priority'}:${workspace.layout.sort?.dir || 'asc'}`}
          onChange={event => { const [key, dir] = event.target.value.split(':'); workspace.change({ ...workspace.layout, sort: { key, dir: dir as 'asc' | 'desc' } }); }}>
          {[['priority','Priority'], ['due_date','Due date'], ['work_order_number','Work order'], ['part','Part'], ['customer','Customer'], ['status','Status']].flatMap(([key, label]) =>
            [<option key={`${key}:asc`} value={`${key}:asc`}>{label} · {key === 'priority' ? 'highest urgency first' : 'ascending'}</option>, <option key={`${key}:desc`} value={`${key}:desc`}>{label} · {key === 'priority' ? 'lowest urgency first' : 'descending'}</option>])}
        </select>
      </div>
      <TableWorkspaceControls workspace={workspace} />

      {/* Bulk release bar. One bar for the whole list — not DataTable's per-table
          `bulkActions` slot, which the grouped view would repeat once per group.
          Desktop only, like the selection itself.

          The count's live region is always mounted while selection is possible, so
          each change is announced. A bare aria-live region, not role="status": that
          role belongs to the toast stack, where "no status on screen" means "no
          success toast was shown". */}
      {bulkSelectionEnabled && (
        <p className="sr-only" aria-live="polite" aria-atomic="true">
          {selectedWorkOrders.length === 0
            ? ''
            : canChangePart
              ? `${selectedWorkOrders.length} work order${selectedWorkOrders.length === 1 ? '' : 's'} selected`
              : `${selectedDraftWorkOrders.length} draft work order${selectedDraftWorkOrders.length === 1 ? '' : 's'} selected for release`}
        </p>
      )}
      {bulkSelectionEnabled && selectedWorkOrders.length > 0 && (
        <div
          className="hidden lg:flex flex-wrap items-center gap-x-3 gap-y-2 rounded-sm border border-fd-line bg-fd-panel px-3 py-2"
          role="group"
          aria-label={canChangePart ? 'Bulk actions' : 'Bulk release'}
          data-testid="bulk-release-bar"
        >
          <span className="text-xs font-mono uppercase tracking-wider text-slate-200 tabular-nums whitespace-nowrap">
            {selectedWorkOrders.length} selected
          </span>
          <span className="text-xs text-fd-mute">
            {canChangePart ? 'Release sends drafts only' : 'Drafts only'} · select all covers the work orders loaded
            on this page
          </span>
          <div className="ml-auto flex items-center gap-2">
            {selectedDraftWorkOrders.length > BULK_RELEASE_MAX && (
              <span className="text-xs text-fd-amber">Release at most {BULK_RELEASE_MAX} at a time</span>
            )}
            {canChangePart && selectedChangePartWorkOrders.length > BULK_CHANGE_PART_MAX && (
              <span className="text-xs text-fd-amber">Change at most {BULK_CHANGE_PART_MAX} at a time</span>
            )}
            <Button size="sm" variant="ghost" onClick={clearBulkSelection} disabled={bulkReleasePending}>
              Clear selection
            </Button>
            {canChangePart && selectedChangePartWorkOrders.length > 0 && (
              <Button
                size="sm"
                variant="secondary"
                disabled={bulkReleasePending || selectedChangePartWorkOrders.length > BULK_CHANGE_PART_MAX}
                onClick={() => setBulkChangePartOpen(true)}
              >
                <ArrowsRightLeftIcon className="h-4 w-4 mr-1.5" aria-hidden="true" />
                Change part
              </Button>
            )}
            {selectedDraftWorkOrders.length > 0 && (
              <LoadingButton
                size="sm"
                variant="primary"
                loading={bulkReleasePending}
                loadingText="Releasing…"
                disabled={selectedDraftWorkOrders.length > BULK_RELEASE_MAX}
                onClick={() => setBulkReleaseOpen(true)}
              >
                <CheckCircleIcon className="h-4 w-4 mr-1.5" aria-hidden="true" />
                Release {selectedDraftWorkOrders.length}
              </LoadingButton>
            )}
          </div>
        </div>
      )}

      {/* Work Orders List */}
      {loading ? <div aria-label="Loading work orders"><SkeletonTable rows={6} columns={8} /></div> : loadError && workOrders.length === 0 ? (
        <ErrorState
          message="Could not load work orders."
          onRetry={loadWorkOrders}
        />
      ) : groupBy === 'customer_po' && customerPoGroups ? (
        <div className="space-y-3" data-tour="wo-list">
          <div className="flex flex-wrap items-center justify-between gap-2">
            <p className="text-sm text-surface-500">
              {customerPoGroups.length} customer{customerPoGroups.length === 1 ? '' : 's'}
            </p>
            <div className="flex gap-2">
              <Button type="button" size="sm" variant="secondary" onClick={expandAllGroups}>
                Expand all
              </Button>
              <Button type="button" size="sm" variant="secondary" onClick={collapseAllGroups}>
                Collapse all
              </Button>
            </div>
          </div>
          {groupedTruncationNotice}
          {customerPoGroups.map(customer => {
            const customerOpen = !collapsedCustomers.has(customer.key);
            return (
              <section key={customer.key} className="card card-flush overflow-hidden" aria-label={customer.label}>
                <div className="flex items-center gap-2 bg-surface-50 px-4 py-3 sm:px-6">
                  <button
                    type="button"
                    className="rounded p-1 text-surface-500 hover:bg-surface-100"
                    aria-expanded={customerOpen}
                    aria-label={`${customerOpen ? 'Collapse' : 'Expand'} ${customer.label}`}
                    onClick={() => toggleCustomer(customer.key)}
                  >
                    <ChevronDownIcon className={`h-4 w-4 transition-transform ${customerOpen ? '' : '-rotate-90'}`} aria-hidden="true" />
                  </button>
                  <div className="min-w-0">
                    <h3 className="font-semibold text-surface-900">{customer.label}</h3>
                    <p className="text-xs text-surface-500">
                      {customer.poCount} PO{customer.poCount === 1 ? '' : 's'} · {customer.workOrderCount} work order{customer.workOrderCount === 1 ? '' : 's'}
                      {customer.inProgressCount > 0 ? ` · ${customer.inProgressCount} in progress` : ''}
                      {customer.overdueCount > 0 ? ` · ${customer.overdueCount} overdue` : ''}
                    </p>
                  </div>
                </div>
                {customerOpen && (
                  <div className="space-y-2 border-t border-surface-200 p-2 sm:p-3">
                    {customer.poGroups.map(po => {
                      const poOpen = !collapsedPos.has(poCollapseKey(customer.key, po.key));
                      return (
                        <div key={po.key} className="overflow-hidden rounded-sm border border-fd-line">
                          <div className="flex items-center justify-between gap-3 bg-fd-sunken px-3 py-2">
                            <div className="flex min-w-0 items-center gap-2">
                              <button
                                type="button"
                                className="rounded p-1 text-surface-500 hover:bg-surface-100"
                                aria-expanded={poOpen}
                                aria-label={`${poOpen ? 'Collapse' : 'Expand'} ${customer.label} ${po.key === 'No PO' ? 'No PO' : `PO ${po.label}`}`}
                                onClick={() => togglePo(customer.key, po.key)}
                              >
                                <ChevronDownIcon className={`h-4 w-4 transition-transform ${poOpen ? '' : '-rotate-90'}`} aria-hidden="true" />
                              </button>
                              <h4 className="font-mono text-sm font-semibold text-surface-900">
                                {po.key === 'No PO' ? (
                                  'No PO'
                                ) : (
                                  <CustomerPoLink wo={po.orders[0]} />
                                )}
                              </h4>
                            </div>
                            <span className="text-xs text-surface-500">
                              {po.orders.length} WO{po.orders.length === 1 ? '' : 's'}
                              {po.earliestDue ? ` · due ${formatCentralDate(po.earliestDue)}` : ''}
                              {` · ${formatStatusBreakdown(po.statusCounts)}`}
                            </span>
                          </div>
                          {poOpen && (
                            <ResponsiveViews
                              desktop={
                                <div className="hidden lg:block">
                                  <DataTable
                                    columns={workspace.displayColumns(buildWorkOrderColumns({
                                      onOpen: setOperationsTarget,
                                      hideColumn: 'customer_po',
                                      onDelete: canDeleteWorkOrders ? handleDelete : undefined,
                                      onDuplicate: canDuplicateWorkOrders ? handleDuplicate : undefined,
                                      onSaveTemplate: canEditWorkOrders ? handleSaveTemplate : undefined,
                                      onRelease: canReleaseWorkOrders ? handleRelease : undefined,
                                      onComplete: canCompleteWorkOrders ? handleQuickComplete : undefined,
                                      releasingIds,
                                      deletePending,
                                      dueDateEdit: dueDateCellOptions,
                                    }))}
                                    {...workspace.tableProps}
                                    fixedLayout
                                    data={po.orders}
                                    manualSorting
                                    rowKey={(wo) => wo.id}
                                    onRowClick={setOperationsTarget}
                                    {...bulkSelectionPropsFor(
                                      po.orders,
                                      `Select all ${selectAllNoun} in ${customer.label} ${po.label}`
                                    )}
                                    className="border-0"
                                    csvExport={{ filename: `work-orders-${groupCsvSlug(`${customer.label}-${po.label}`)}`, label: 'Export loaded rows' }}
                                  />
                                </div>
                              }
                              mobile={
                                <WorkOrderMobileList
                                  workOrders={po.orders}
                                  onOpen={setOperationsTarget}
                                  onDelete={canDeleteWorkOrders ? handleDelete : undefined}
                                  onDuplicate={canDuplicateWorkOrders ? handleDuplicate : undefined}
                                  onSaveTemplate={canEditWorkOrders ? handleSaveTemplate : undefined}
                                  onRelease={canReleaseWorkOrders ? handleRelease : undefined}
                                  onComplete={canCompleteWorkOrders ? handleQuickComplete : undefined}
                                  releasingIds={releasingIds}
                                  deletePending={deletePending}
                                  className="lg:hidden p-3"
                                />
                              }
                            />
                          )}
                        </div>
                      );
                    })}
                  </div>
                )}
              </section>
            );
          })}
          {filteredWorkOrders.length === 0 && <WorkOrdersEmptyState />}
        </div>
      ) : groupBy !== 'none' && groupedWorkOrders ? (
        // Grouped View
        <div className="space-y-4" data-tour="wo-list">
          {groupedTruncationNotice}
          {groupedWorkOrders.map(([groupName, orders]) => (
            <div key={groupName} className="card card-flush overflow-hidden">
              <div className="bg-surface-50 px-4 py-3 sm:px-6 sm:py-4 border-b border-surface-200">
                <div className="flex items-center justify-between">
                  <h3 className="font-semibold text-surface-900 capitalize">
                    {groupBy === 'status' ? formatStatusLabel(groupName) : groupName}
                  </h3>
                  <span className="badge badge-neutral">
                    {orders.length} of {browse.group_totals[groupName] ?? orders.length} orders loaded
                  </span>
                </div>
              </div>
              <ResponsiveViews
                desktop={
              <div className="hidden lg:block">
                <DataTable
                  columns={workspace.displayColumns(buildWorkOrderColumns({
                    onOpen: setOperationsTarget,
                    hideColumn: groupBy === 'part' ? 'part' : undefined,
                    onDelete: canDeleteWorkOrders ? handleDelete : undefined,
                    onDuplicate: canDuplicateWorkOrders ? handleDuplicate : undefined,
                    onSaveTemplate: canEditWorkOrders ? handleSaveTemplate : undefined,
                    onRelease: canReleaseWorkOrders ? handleRelease : undefined,
                    onComplete: canCompleteWorkOrders ? handleQuickComplete : undefined,
                    releasingIds,
                    deletePending,
                    dueDateEdit: dueDateCellOptions,
                  }))}
                  {...workspace.tableProps}
                  fixedLayout
                  data={orders}
                  manualSorting
                  rowKey={(wo) => wo.id}
                  onRowClick={setOperationsTarget}
                  // ONE selection shared by every group table: each table adds or
                  // removes only its own rows, so a tick in one group survives a
                  // select-all in another.
                  {...bulkSelectionPropsFor(
                    orders,
                    `Select all ${selectAllNoun} in ${groupBy === 'status' ? formatStatusLabel(groupName) : groupName}`
                  )}
                  className="border-0"
                  csvExport={{ filename: `work-orders-${groupCsvSlug(groupName)}`, label: 'Export loaded rows' }}
                />
              </div>
                }
                mobile={
              // No bulk selection on mobile: the card list is not a DataTable, so
              // a draft is released one card at a time with its own Release button.
              <WorkOrderMobileList
                workOrders={orders}
                onOpen={setOperationsTarget}
                onDelete={canDeleteWorkOrders ? handleDelete : undefined}
                onDuplicate={canDuplicateWorkOrders ? handleDuplicate : undefined}
                onSaveTemplate={canEditWorkOrders ? handleSaveTemplate : undefined}
                onRelease={canReleaseWorkOrders ? handleRelease : undefined}
                onComplete={canCompleteWorkOrders ? handleQuickComplete : undefined}
                releasingIds={releasingIds}
                deletePending={deletePending}
                className="lg:hidden p-3"
              />
                }
              />
            </div>
          ))}
          {filteredWorkOrders.length === 0 && <WorkOrdersEmptyState />}
        </div>
      ) : (
        // Flat Responsive View
        <div data-tour="wo-list">
          {filteredWorkOrders.length === 0 ? (
            <WorkOrdersEmptyState />
          ) : (
            <>
              <ResponsiveViews
                desktop={
              <div className="hidden lg:block">
                <DataTable
                  columns={workspace.displayColumns(workOrderColumns)}
                  {...workspace.tableProps}
                  fixedLayout
                  data={filteredWorkOrders}
                  rowKey={(wo) => wo.id}
                  onRowClick={setOperationsTarget}
                  // Select-all covers the drafts on THIS loaded page only (the list
                  // is server-paginated) — the label and the bulk bar both say so.
                  {...bulkSelectionPropsFor(filteredWorkOrders, `Select all ${selectAllNoun} on this page`)}
                  defaultSort={{ key: 'priority', dir: 'asc' }}
                  serverPagination={{ page: browse.page, pageSize: 50, hasNext: browse.has_next, onPageChange: browse.setPage, loading: browse.refreshing }}
                  csvExport={{ filename: 'work-orders' }}
                />
              </div>
                }
                mobile={
              // No bulk selection on mobile (see the grouped view above).
              <WorkOrderMobileList
                workOrders={filteredWorkOrders}
                onOpen={setOperationsTarget}
                onDelete={canDeleteWorkOrders ? handleDelete : undefined}
                onDuplicate={canDuplicateWorkOrders ? handleDuplicate : undefined}
                onSaveTemplate={canEditWorkOrders ? handleSaveTemplate : undefined}
                onRelease={canReleaseWorkOrders ? handleRelease : undefined}
                onComplete={canCompleteWorkOrders ? handleQuickComplete : undefined}
                releasingIds={releasingIds}
                deletePending={deletePending}
                className="lg:hidden"
              />
                }
              />
            </>
          )}
        </div>
      )}

      {!loading && workOrders.length > 0 && <div className="flex flex-wrap items-center justify-between gap-3" aria-label="Work order pagination">
        <p className="text-sm text-surface-500" aria-live="polite">{workOrders.length} loaded · {browse.total} matches{browse.refreshing ? ' · Updating…' : ''}</p>
        {groupBy === 'none' && <button className="btn-secondary lg:hidden" disabled={browse.refreshing || !browse.has_next} onClick={browse.loadMore}>{browse.refreshing ? 'Loading…' : browse.has_next ? 'Load 50 more' : 'All matching orders loaded'}</button>}
      </div>}
      {loadError && workOrders.length > 0 && <div role="alert" className="text-amber-300">The update failed. Displayed orders may be out of date. <button className="underline" onClick={() => void loadWorkOrders()}>Retry</button></div>}

      {completeTarget && (
        <CompleteWorkModal
          open
          title={`Complete work order ${completeTarget.work_order_number}`}
          subtitle={`Ordered: ${completeTarget.quantity_ordered}. Completes all remaining operations.`}
          // Owner ruling 1: the list row is a SUMMARY. It carries the recorded
          // header (the prefill) but neither recorded scrap nor the floor's
          // deliverable / accounted loss, and opening the work order to fetch them
          // would run its reconcile-on-read. So those stay UNKNOWN: the modal's
          // shortfall readout is advisory here and the server's 409s (shown inline)
          // decide — a refusal asking for an override reason turns the field on.
          mode="work_order"
          target={Number(completeTarget.quantity_ordered)}
          recordedComplete={Number(completeTarget.quantity_complete || 0)}
          recordedScrapped={null}
          subjectLabel={completeTarget.work_order_number}
          scrapHint="Enter total scrap to update it; leave 0 to keep recorded scrap."
          submitting={completing}
          error={completeError}
          onSubmit={handleCompleteSubmit}
          onClose={() => {
            if (!completePendingRef.current) setCompleteTarget(null);
          }}
        />
      )}

      {/* Duplicate a work order's plan onto a new draft. On success we navigate
          to the new WO rather than refreshing this list — a draft that nobody
          reviews is worse than no copy at all. */}
      {canDuplicateWorkOrders && (
        <DuplicateWorkOrderModal
          open={duplicateTarget !== null}
          workOrder={duplicateTarget}
          // Answer nest-ness from the row we already have wherever we can. Left
          // undefined the dialog probes with `getWorkOrder`, and that endpoint
          // is not a plain read: it runs the operation-quantity reconcile and
          // can COMMIT writes against the SOURCE work order. Nests only ever
          // land on a laser_cutting work order (the auto-created child, the
          // target when it is already laser, or a standalone nest WO), so every
          // other row is a `false` we can state outright — no round trip, and
          // no write fired just because a planner opened a dialog.
          hasLaserNests={duplicateTarget?.work_order_type === 'laser_cutting' ? undefined : false}
          onClose={() => setDuplicateTarget(null)}
          onDuplicated={(result) => navigate(`/work-orders/${result.work_order.id}`)}
        />
      )}

      {/* Save this work order's plan under a name. Writes ONE row holding a
          captured copy of the plan: nothing on the source changes, and there is nowhere to navigate — so it stays on this page
          and only nudges the catalog to re-read. */}
      {canEditWorkOrders && (
        <SaveAsTemplateModal
          open={saveTemplateTarget !== null}
          workOrder={saveTemplateTarget}
          // Answered from the row we already hold — nests only ever land on a
          // laser_cutting work order, and unlike Duplicate this dialog has no
          // reason to probe: `getWorkOrder` runs the operation-quantity
          // reconcile and can COMMIT writes against the very work order this
          // dialog promises not to touch.
          hasLaserNests={saveTemplateTarget?.work_order_type === 'laser_cutting'}
          onClose={() => setSaveTemplateTarget(null)}
          // Nothing to refresh here. This dialog renders only on the ORDERS tab and
          // the templates panel only on the TEMPLATES tab, so the two are never
          // co-mounted: switching tabs remounts the panel, which fetches on mount.
          onSaved={() => setSaveTemplateTarget(null)}
        />
      )}

      {operationsTarget && (
        <WorkOrderOperationsModal
          key={operationsTarget.id}
          workOrderId={operationsTarget.id}
          workOrderNumber={operationsTarget.work_order_number}
          onClose={() => setOperationsTarget(null)}
          onUpdated={() => { void loadWorkOrders(); }}
        />
      )}

      {/* Bulk release confirm. Server-GATED, so `pending` holds the dialog (no
          backdrop / Escape / Cancel) while the call is in flight; it closes on the
          server's answer, never before. While pending it names the frozen batch that
          was sent, not the live selection a reload may be emptying. */}
      <ConfirmDialog
        open={bulkReleaseOpen}
        title="Release Work Orders"
        message={bulkReleaseMessage(bulkReleaseDialogTargets)}
        confirmLabel={`Release ${bulkReleaseDialogTargets.length}`}
        pending={bulkReleasePending}
        variant="info"
        onConfirm={handleConfirmBulkRelease}
        onCancel={() => {
          if (!bulkReleasePending) setBulkReleaseOpen(false);
        }}
      />

      {canChangePart && (
        <BulkChangePartModal
          open={bulkChangePartOpen}
          workOrders={selectedChangePartWorkOrders}
          onClose={() => setBulkChangePartOpen(false)}
          onDeselect={deselectWorkOrders}
          onChanged={handleBulkChangePartDone}
          canCorrectRecordedWork={canCorrectRecordedWork}
        />
      )}

      {/* Delete work order confirm (soft delete; optimistic removal fires on confirm) */}
      <ConfirmDialog
        open={deleteTarget !== null}
        title="Delete Work Order"
        message={
          deleteTarget
            ? CURRENT_WORK_ORDER_STATUSES.includes(deleteTarget.status)
              ? `Delete current work order ${deleteTarget.work_order_number}?\n\nThis removes it from active lists, scheduling, and shop floor queues while preserving the record for audit/restore.\n\nYou can put it back from the Deleted tab.`
              : `Delete work order ${deleteTarget.work_order_number}?\n\nThis removes it from active lists while preserving the record for audit/restore.\n\nYou can put it back from the Deleted tab.`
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

      {/* Lost-update guard for the inline due-date editor. This list refetches on a
          timer, on focus, and on every broadcast, so the optimistic-lock `version`
          refreshes under an open editor and its 409 would never fire — this is what
          turns a silently-overwritten reschedule into a decision. See handleDueDateSave. */}
      <ConfirmDialog
        open={dueDateConflict !== null}
        title="Due date changed by someone else"
        message={
          dueDateConflict
            ? `Someone else changed the due date on ${dueDateConflict.wo.work_order_number} to ` +
              `${dueDateConflict.serverStamp ? formatCentralDate(dueDateConflict.serverStamp) : 'no date'} ` +
              'while you were editing.\n\n' +
              'Saving replaces their date with yours. Your draft is kept either way — cancel ' +
              'to keep theirs.'
            : ''
        }
        confirmLabel="Replace with mine"
        cancelLabel="Keep theirs"
        pending={savingDueDate}
        variant="warning"
        onConfirm={handleDueDateConflictReplace}
        onCancel={() => {
          if (!savingDueDate) setDueDateConflict(null);
        }}
      />
      </div>
    </div>
  );
}

function WorkOrdersEmptyState() {
  return (
    <EmptyState
      icon={ListBulletIcon}
      title="No work orders found"
      description="Try adjusting your filters, or create a new work order to get started."
      action={
        <Link to="/work-orders/new" className="btn-primary">
          <PlusIcon className="h-5 w-5 mr-2 flex-shrink-0" />
          New Work Order
        </Link>
      }
    />
  );
}

/**
 * The bulk-release confirm text: how many, the one thing the server checks, and the
 * first few work order numbers so the planner can see what the click covers.
 */
function bulkReleaseMessage(targets: WorkOrderSummary[]): string {
  const count = targets.length;
  const noun = `draft work order${count === 1 ? '' : 's'}`;
  const named = targets.slice(0, BULK_RELEASE_LIST_LIMIT).map((wo) => wo.work_order_number);
  const more = count - named.length;
  return (
    `Release ${count} ${noun} to production?\n\n` +
    'Each one is released on its own and must have at least one operation. Any the server refuses ' +
    'stay drafts and are listed afterwards.\n\n' +
    named.join(', ') +
    (more > 0 ? `, and ${more} more` : '')
  );
}

function isWorkOrderOverdue(wo: WorkOrderSummary) {
  return Boolean(
    wo.due_date &&
    isDateBeforeTodayInCentral(wo.due_date) &&
    !TERMINAL_WO_STATUSES.includes(wo.status)
  );
}

interface WorkOrderMobileListProps {
  workOrders: WorkOrderSummary[];
  onOpen: (wo: WorkOrderSummary) => void;
  onDelete?: (wo: WorkOrderSummary) => void;
  onDuplicate?: (wo: WorkOrderSummary) => void;
  onSaveTemplate?: (wo: WorkOrderSummary) => void;
  onRelease?: (wo: WorkOrderSummary) => void;
  onComplete?: (wo: WorkOrderSummary) => void;
  releasingIds?: Set<number>;
  deletePending?: boolean;
  className?: string;
}

const WorkOrderMobileList = React.memo(function WorkOrderMobileList({ workOrders, onOpen, onDelete, onDuplicate, onSaveTemplate, onRelease, onComplete, releasingIds, deletePending, className = '' }: WorkOrderMobileListProps) {
  if (workOrders.length === 0) return null;

  return (
    <div className={`space-y-3 ${className}`}>
      {workOrders.map((wo) => (
        <WorkOrderMobileCard
          key={wo.id}
          workOrder={wo}
          onOpen={onOpen}
          onDelete={onDelete}
          onDuplicate={onDuplicate}
          onSaveTemplate={onSaveTemplate}
          onRelease={onRelease}
          onComplete={onComplete}
          isReleasing={Boolean(releasingIds?.has(wo.id))}
          isDeleting={Boolean(deletePending)}
        />
      ))}
    </div>
  );
});

interface WorkOrderMobileCardProps {
  workOrder: WorkOrderSummary;
  onOpen: (wo: WorkOrderSummary) => void;
  onDelete?: (wo: WorkOrderSummary) => void;
  onDuplicate?: (wo: WorkOrderSummary) => void;
  onSaveTemplate?: (wo: WorkOrderSummary) => void;
  onRelease?: (wo: WorkOrderSummary) => void;
  onComplete?: (wo: WorkOrderSummary) => void;
  isReleasing?: boolean;
  isDeleting?: boolean;
}

const WorkOrderMobileCard = React.memo(function WorkOrderMobileCard({ workOrder: wo, onOpen, onDelete, onDuplicate, onSaveTemplate, onRelease, onComplete, isReleasing, isDeleting }: WorkOrderMobileCardProps) {
  const overdue = isWorkOrderOverdue(wo);
  const canRelease = onRelease && wo.status === 'draft';
  const canDelete = Boolean(onDelete);
  const canDuplicate = Boolean(onDuplicate);
  const canSaveTemplate = Boolean(onSaveTemplate);
  const progress = getWorkOrderProgress(wo);

  return (
    <article className={`mobile-card ${overdue ? 'border-red-500/50 bg-red-500/5' : ''}`}>
      <div className="px-4 py-3 border-b border-slate-700/50 flex items-start justify-between gap-3">
        <div className="min-w-0">
          <Link
            to={`/work-orders/${wo.id}`}
            onClick={(event) => {
              if (!event.metaKey && !event.ctrlKey && !event.shiftKey && !event.altKey) {
                event.preventDefault();
                onOpen(wo);
              }
            }}
            aria-haspopup="dialog"
            title="View operations"
            className="block font-mono font-semibold text-werco-400 hover:text-werco-300 whitespace-normal break-words"
          >
            {wo.work_order_number}
          </Link>
          {isLaserNestWorkOrder(wo) || wo.unit_number ? (
            <div className="mt-1">
              <WorkOrderIdentitySecondary wo={wo} />
            </div>
          ) : null}
          <p className="text-sm text-surface-500 truncate mt-0.5">{wo.customer_name || 'No Customer'}</p>
          {wo.customer_po?.trim() && (
            <Link
              to={customerPoDashboardUrl(wo.customer_name, wo.customer_po)}
              className="mt-1 block text-sm text-fd-link hover:underline break-words"
              aria-label={`Track customer PO ${wo.customer_po}`}
            >
              PO {wo.customer_po}
            </Link>
          )}
        </div>
        <StatusBadge status={wo.status} className="flex-shrink-0" />
      </div>

      <div className="px-4 py-3 space-y-3">
        <div className="min-w-0" title={partTitle(wo)}>
          <p className="text-sm font-medium text-surface-900 break-words">
            {nestUnitsDisplay(wo)
              ? partLabel(wo)
              : wo.part_number || (wo.work_order_type === 'laser_cutting' ? 'Nest package' : 'No part number')}
          </p>
          <p className="text-sm text-surface-500 break-words">
            {nestUnitsDisplay(wo)
              ? partDescription(wo)
              : wo.part_name ||
                (wo.work_order_type === 'laser_cutting' && !wo.part_number ? 'Laser sheet runs' : 'No part description')}
          </p>
        </div>

        <div className="grid grid-cols-2 gap-3">
          <div>
            <p className="text-xs uppercase tracking-wide text-surface-500">Due</p>
            <p className={`text-sm font-semibold mt-0.5 ${overdue ? 'text-red-400' : 'text-surface-800'}`}>
              {wo.due_date ? formatCentralDate(wo.due_date) : 'No date'}
            </p>
          </div>
          <div>
            <p className="text-xs uppercase tracking-wide text-surface-500">Priority</p>
            <span className={`badge mt-1 ${getPriorityClasses(wo.priority)}`}>{getPriorityLabel(wo.priority)}</span>
          </div>
        </div>

        <div>
          <div className="flex items-center justify-between gap-3">
            <p className="text-xs uppercase tracking-wide text-surface-500">{progress.title}</p>
            <p className="text-sm font-semibold text-surface-800 tabular-nums">
              {progress.label}
            </p>
          </div>
          <div className="mt-2 h-2 bg-surface-200 rounded-full overflow-hidden">
            <div
              className="h-full bg-werco-500 rounded-full transition-all"
              style={{ width: `${progress.percent}%` }}
            />
          </div>
        </div>
      </div>

      <div className="px-4 py-3 bg-slate-800/50 border-t border-slate-700/50 flex flex-wrap items-center justify-between gap-2">
        <div className="flex min-w-0 flex-wrap items-center gap-2">
          {overdue && <span className="badge badge-danger">Overdue</span>}
        </div>
        <div className="flex min-w-0 flex-wrap items-center gap-2">
          {canRelease && (
            <button
              onClick={() => onRelease?.(wo)}
              disabled={isReleasing}
              className="btn-success btn-sm"
            >
              <CheckCircleIcon className="h-4 w-4 mr-1" />
              Release
            </button>
          )}
          {onComplete && wo.status === 'in_progress' && (
            <Button
              variant="ghost"
              size="sm"
              onClick={() => onComplete(wo)}
              className="text-emerald-400 hover:text-emerald-300"
              aria-label={`Quick complete ${wo.work_order_number}`}
            >
              <CheckCircleIcon className="h-4 w-4 mr-1" aria-hidden="true" />
              Quick complete
            </Button>
          )}
          {canDuplicate && (
            <Button
              variant="ghost"
              size="sm"
              onClick={() => onDuplicate?.(wo)}
              aria-label={`Duplicate ${wo.work_order_number}`}
            >
              <DocumentDuplicateIcon className="h-4 w-4 mr-1" aria-hidden="true" />
              Duplicate
            </Button>
          )}
          {canSaveTemplate && (
            <Button
              variant="ghost"
              size="sm"
              onClick={() => onSaveTemplate?.(wo)}
              aria-label={`Save ${wo.work_order_number} as a template`}
            >
              <BookmarkSquareIcon className="h-4 w-4 mr-1" aria-hidden="true" />
              Template
            </Button>
          )}
          {canDelete && (
            <Button
              variant="ghost"
              size="sm"
              onClick={() => onDelete?.(wo)}
              disabled={isDeleting}
              className="text-red-300 hover:text-red-200"
            >
              <TrashIcon className="h-4 w-4 mr-1" />
              Delete
            </Button>
          )}
          <Button variant="secondary" size="sm" onClick={() => onOpen(wo)} aria-haspopup="dialog">
            Operations
            <ChevronRightIcon className="h-4 w-4 ml-1" />
          </Button>
        </div>
      </div>
    </article>
  );
});
