import JobTimelinePanel from '../components/workorders/JobTimelinePanel';
import JobForecastPanel from '../components/workorders/JobForecastPanel';
import CommentsPanel from '../components/comments/CommentsPanel';
import React, { useEffect, useState, useCallback, useMemo, useRef } from 'react';
import { Link, useParams, useNavigate, useLocation } from 'react-router-dom';
import api from '../services/api';
import { InspectionSignOffControl, canSignOffInspection } from '../components/quality/InspectionSignOff';
import {
  OfficeOperationCompleteResult,
  OperationHold,
  User,
  WorkOrder,
  WorkOrderOperation,
  LaserNestInfo,
  LaserNestRevision,
  MatchingTemplateNest,
  WorkCenter,
} from '../types';
import { WorkOrderBlocker, WorkOrderBlockerCategory, WorkOrderBlockerSeverity } from '../types/aiForward';
import { useWebSocket } from '../hooks/useWebSocket';
import { buildWsUrl, getAccessToken } from '../services/realtime';
import { useAuth } from '../context/AuthContext';
import { WorkOrderChangeFlags } from '../components/workorders/WorkOrderChangeFlags';
import WorkOrderBatchStatus from '../components/workorders/WorkOrderBatchStatus';
import { canAttachDocumentsToWorkOrder, canPublishDocuments } from '../utils/recordWriteAccess';
import {
  hasPermission,
  userCanChangeWorkOrderPart,
  userCanCorrectRecordedWork,
  userCanReleaseWorkOrders,
} from '../utils/permissions';
import { customerPoDashboardUrl } from '../utils/customerPurchaseOrders';
import { apiErrorDetail } from '../utils/apiError';
import CustomerPOAutocomplete from '../components/workorders/CustomerPOAutocomplete';
import LaserNestManualModal from '../components/laser/LaserNestManualModal';
import LaserNestImportWizard from '../components/laser/LaserNestImportWizard';
import WorkOrderPdfPreviewModal from '../components/workorders/WorkOrderPdfPreviewModal';
import ReplaceNestDialog, {
  replaceNestLabel,
  type ReplaceNestOutcome,
  type ReplaceNestTarget,
} from '../components/laser/ReplaceNestDialog';
import ApplyNestToTemplatesDialog from '../components/laser/ApplyNestToTemplatesDialog';
import NestRevisionHistory from '../components/laser/NestRevisionHistory';
import { CompleteWorkModal, CompleteWorkSubmit } from '../components/workorders/CompleteWorkModal';
import MaterialTiesPanel from '../components/workorders/MaterialTiesPanel';
import {
  NestTieSummaryNotice,
  releaseUntiedNestWarning,
  useWorkOrderNestTieSummary,
} from '../components/laser/NestTieSummaryNotice';
import OperationMaterialTieModal from '../components/workorders/OperationMaterialTieModal';
import DuplicateWorkOrderModal from '../components/workorders/DuplicateWorkOrderModal';
import ChangeWorkOrderPartModal from '../components/workorders/ChangeWorkOrderPartModal';
import SaveAsTemplateModal from '../components/workorders/SaveAsTemplateModal';
import BackflushPreviewPanel from '../components/workorders/BackflushPreviewPanel';
import OperationHoursSource from '../components/workorders/OperationHoursSource';
import LearnedEstimateChip from '../components/workorders/LearnedEstimateChip';
import { OperationCard, operationGroupClass } from '../components/workorders/OperationCard';
import LaserNestSummary, { laserNestSpecLine } from '../components/workorders/LaserNestSummary';
import LaserNestCutList from '../components/laser/LaserNestCutList';
import WorkOrderJumpSearch from '../components/workorders/WorkOrderJumpSearch';
import { shouldShowWorkOrderJumpSearch, type WorkOrderJumpMatch } from '../utils/workOrderJumpSearch';
import { formatNestUnits, laserAssemblyFingerprint } from '../utils/nestUnits';
import LaserNestRemainingStrip from '../components/laser/LaserNestRemainingStrip';
import RoutingEditor from '../components/workorders/RoutingEditor';
import { isOperationFinished, routingEditableWorkOrder } from '../utils/routingChange';
import OperationStepsPanel from '../components/processSheets/OperationStepsPanel';
import {
  extractStepsBypassed,
  extractStepsIncomplete,
  stepsBypassedMessage,
  stepsIncompleteMessage,
} from '../utils/processSheetErrors';
import { Breadcrumbs } from '../components/ui/Breadcrumbs';
import { getBreadcrumbParent } from '../utils/routeMeta';
import { MiniStat, MiniStatStrip, CockpitPanel } from '../components/cockpit';
import { ContextualAIStrip } from '../components/ai';
import {
  ConfirmDialog,
  EmptyState,
  ErrorState,
  useToast,
  statusColor,
  Button,
  ComboBox,
  type ComboBoxOption,
  FormField,
  InputDialog,
  LoadingButton,
  Modal,
  SkeletonDetail,
  Spinner,
  UnitBadge,
} from '../components/ui';
import { useUnsavedChanges } from '../hooks/useUnsavedChanges';
import { BELOW_DESKTOP_QUERY, useMediaQuery } from '../hooks/useMediaQuery';
import {
  formatCentralDate,
  formatCentralDateTime,
  formatCompactCentralDateTime,
  getCentralDateStamp,
  isDateBeforeTodayInCentral,
} from '../utils/centralTime';
import { formatOperationLabel, operationNumberText, sortOperationsForDisplay } from '../utils/operationLabel';
import { formatShortQuantity, shortUnitLabel, SHORT_EPSILON } from '../utils/shortCount';
import { parentAssemblyWorkOrderOption } from '../utils/parentAssemblyLink';
import {
  isOpenEntriesRefusal,
  isOverrideReasonRefusal,
  isReopenRequiredRefusal,
  joinOperatorNames,
  operationMayHaveLabor,
  operationUnaccountedChip,
} from '../utils/officeCompletion';
// The held-operation vocabulary the two kiosks already speak. Imported rather
// than re-derived so the office page and the floor name one hold the same way:
// same category labels, same "Held by Dana R. · <Central time>" attribution line,
// same independence of reason from attribution. Pure helpers over the shared
// `OperationHold` / `ResumeOperationResult` shapes -- no kiosk runtime is pulled in.
import {
  clearHoldOutcome,
  formatHoldAttribution,
  holdIsUnexplained,
  holdNoteText,
  holdReasonFields,
  holdReasonLabel,
  holdSeverityLabel,
  holdTitleText,
  namedOpenBlockers,
  offTheBoardSentence,
  resolveBlockerOutcome,
  stillHeldSentence,
} from '../components/kiosk/heldOperations';
import { sortWorkCentersForLaserDispatch } from '../utils/laserWorkCenters';
import {
  ArrowLeftIcon,
  ArrowPathIcon,
  PlayIcon,
  PauseIcon,
  CheckCircleIcon,
  ExclamationTriangleIcon,
  PrinterIcon,
  CubeIcon,
  TrashIcon,
  ArrowUpTrayIcon,
  DocumentTextIcon,
  EyeIcon,
  PaperClipIcon,
  PlusIcon,
  PencilSquareIcon,
  CheckIcon,
  CalendarDaysIcon,
  FlagIcon,
  MinusCircleIcon,
  XMarkIcon,
  BuildingOffice2Icon,
  HashtagIcon,
  IdentificationIcon,
  ClockIcon,
  ChartBarIcon,
  ClipboardDocumentCheckIcon,
  UserGroupIcon,
  WrenchScrewdriverIcon,
  DocumentDuplicateIcon,
  BookmarkSquareIcon,
  InformationCircleIcon,
  ArrowsRightLeftIcon,
  ArrowUturnLeftIcon,
} from '@heroicons/react/24/outline';

const CURRENT_WORK_ORDER_STATUSES = ['released', 'in_progress', 'on_hold'];

/** Unstarted means no recorded work. The server refuses the PUT if this misses labor. */
function workOrderLooksUnstarted(workOrder: WorkOrder): boolean {
  if ((workOrder.quantity_complete || 0) > 0 || (workOrder.quantity_scrapped || 0) > 0) return false;
  if (workOrder.actual_start) return false;
  return !(workOrder.operations || []).some(
    op =>
      op.status === 'in_progress' ||
      op.status === 'complete' ||
      (op.quantity_complete || 0) > 0 ||
      (op.quantity_scrapped || 0) > 0 ||
      Boolean(op.actual_start)
  );
}

/** Why Complete is disabled on a READY operation of a held work order (the server refuses it 409). */
const WORK_ORDER_HOLD_COMPLETE_TITLE = 'Resume the work order first — completing would start this operation';

/**
 * Resume Work Order confirm copy: where the job goes back to is the server's call, made
 * from its release record FIRST — a job with work done but no release on record still
 * lands in Draft, so the release condition leads each clause rather than the work one.
 */
const RESUME_WORK_ORDER_MESSAGE =
  'Lift the hold on this work order?\n\n' +
  'It goes back to In Progress if it was released and work had started, to Released if it was released ' +
  'but nothing has run, and otherwise to Draft — then release it to put it back on the floor.\n\n' +
  'Holds on individual operations stay in place; clear those separately.';

/**
 * A Start / Resume refusal that means the work order's state moved under the page
 * (400 wrong status, 404 gone, 409 draft / on hold / concurrent write): the only useful
 * next step is to re-read it. A 503, 403 or network error is not one — the job is as
 * the page shows it, and the user may retry or cancel.
 */
const isStateMovedRefusal = (err: any): boolean => [400, 404, 409].includes(err?.response?.status);

/**
 * A Complete refusal that means the job moved under the open modal (the generic state
 * refusal above) — EXCEPT the two the modal answers itself: "still clocked in" (it offers
 * the acknowledge-and-close resubmit) and "say why you are booking more" (it raises the
 * override-reason field). Those leave the page as it is; every other one re-reads it, so
 * the header, the row's buttons and the modal's own recorded / upstream-short / ceiling
 * figures stop describing a job that no longer exists (realtime is dark — nothing else
 * would refresh them).
 */
const isCompleteStateMovedRefusal = (err: any): boolean => {
  if (!isStateMovedRefusal(err)) return false;
  const detail = err?.response?.data?.detail;
  return !isOpenEntriesRefusal(detail) && !isOverrideReasonRefusal(detail);
};

/** Hold Work Order confirm copy. */
const HOLD_WORK_ORDER_MESSAGE =
  'Put this work order on hold?\n\n' +
  'The floor cannot check in to or start any of its operations until it is resumed. ' +
  'Operators already clocked in can still clock out and record what they made.';

/**
 * Cap for the inline Notes / Special Instructions editor.
 *
 * Mirrors `WorkOrderUpdate.notes` / `.special_instructions`
 * (`Field(None, max_length=2000)` in backend/app/schemas/work_order.py). Kept in
 * sync deliberately: without it an over-long note comes back as a raw 422 after
 * the planner has already typed it.
 */
const WO_NOTE_MAX_LENGTH = 2000;
// Mirrors WorkOrderUpdate.unit_number (Field(None, max_length=50)) for the same
// reason WO_NOTE_MAX_LENGTH mirrors the notes cap: without it an over-long value
// comes back as a raw 422 after the round trip instead of being refused at the key.
const WO_UNIT_NUMBER_MAX_LENGTH = 50;
// Mirrors WorkOrderUpdate.customer_po (Field(None, max_length=50)), same reason.
const WO_CUSTOMER_PO_MAX_LENGTH = 50;

/**
 * Which fields a concurrent editor moved since an inline editor opened, named
 * for the lost-update dialog — "notes", "due date", "notes and special
 * instructions". Named rather than generic so the planner knows where to look
 * before deciding to overwrite someone else's work.
 *
 * Both maps are keyed by the human label. Values are compared trimmed, matching
 * what the save writes, so whitespace alone never reads as someone else's edit.
 * `fallback` covers the caller that detected a difference some other way.
 */
// Labels the lost-update dialog uses to name a field. Consts, not inline
// literals: describeChangedFields keys both maps by label, so the same string
// spelled two ways would make that field read as permanently changed.
const NOTES_LABEL = 'notes';
const INSTRUCTIONS_LABEL = 'special instructions';
const DUE_DATE_LABEL = 'due date';
const UNIT_NUMBER_LABEL = 'unit #';
const CUSTOMER_PO_LABEL = 'customer PO';
const CUSTOMER_LABEL = 'customer';

function describeChangedFields(
  current: Record<string, string>,
  baseline: Record<string, string>,
  fallback: string
): string {
  const changed = Object.keys(current).filter(
    label => (current[label] ?? '').trim() !== (baseline[label] ?? '').trim()
  );
  return changed.join(' and ') || fallback;
}

/**
 * How many runs this operation is expected to produce — nest planned runs, else
 * its own component quantity, else the work order's ordered quantity.
 *
 * Extracted so the Qty column and the material-tie editor's default planned
 * total cannot drift apart: the tie's plan figure is `qty_per_run × runs`, and a
 * different `runs` in the two places would show a planner one number and tie
 * another.
 */
function operationRunTarget(op: WorkOrderOperation, quantityOrdered: number | null | undefined): number {
  return Number(op.laser_nest?.planned_runs || op.component_quantity || quantityOrdered || 0);
}

/**
 * Everything the Operations section derives per operation, computed ONCE and read
 * by both layouts -- the desktop table and the card list below `lg`. The actions
 * these values gate mirror the server's refusals, so the two layouts must never
 * compute them separately and drift apart.
 */
interface OperationRowView {
  op: WorkOrderOperation;
  /** First operation of a new `operation_group` (the table draws a heavier divider). */
  isNewGroup: boolean;
  operationTarget: number;
  sequenceBlockReason: string | null;
  workOrderHoldBlocksComplete: boolean;
  unaccountedChip: number;
  cancelledNest: boolean;
  holdSummary: HoldSummary | null;
  estHours: string;
}

function buildOperationViews(
  operations: WorkOrderOperation[],
  workOrder: Pick<WorkOrder, 'quantity_ordered' | 'status'>,
  lowestIncompleteOperation: WorkOrderOperation | null
): OperationRowView[] {
  let lastGroup = '';
  return operations.map(op => {
    const isNewGroup = Boolean(op.operation_group && op.operation_group !== lastGroup);
    if (op.operation_group) lastGroup = op.operation_group;
    const operationTarget = operationRunTarget(op, workOrder.quantity_ordered);
    // Non-null only while the SERVER would refuse this operation's
    // office verbs — see `lowestIncompleteOperation`. Doubles as the
    // hover explanation, so the disabled control says why it is
    // disabled instead of looking broken. Strict `>` mirrors the
    // gate's `sequence < candidate.sequence`: operations sharing a
    // sequence number do not block each other, and the blocking
    // operation never blocks itself.
    const sequenceBlockReason =
      lowestIncompleteOperation && op.sequence > lowestIncompleteOperation.sequence
        ? `Previous operations must be completed first — this work order runs its operations in sequence, and operation ${operationNumberText(lowestIncompleteOperation.operation_number, lowestIncompleteOperation.sequence)} (${lowestIncompleteOperation.name}) is not complete.`
        : null;

    // Completing a READY operation STARTS it first, and the server
    // refuses a start on a held work order (409). Mirrored here so
    // the button does not offer what the server will refuse. An
    // IN_PROGRESS operation stays completable on a held job: work
    // already running when it was held must always be closable.
    const workOrderHoldBlocksComplete = op.status === 'ready' && workOrder.status === 'on_hold';

    // Owner ruling 1 (SF10): received units still neither good nor
    // scrapped, on an open operation that has progress (0 = no chip).
    // Advisory only: the Complete button stays governed by the
    // server-mirrored gates above, and the server decides what a
    // submit closes.
    const unaccountedChip = operationUnaccountedChip(op, operationTarget);

    // WHY this row is held, for the compact in-row disclosure below.
    // Computed once and reused by the confirm dialog's copy so the
    // pre-click reason and the in-dialog reason cannot diverge.
    // Non-null only for an ON_HOLD row -- `hold_context` is null on
    // every other one, by construction on the server.
    const cancelledNest = op.cancelled_nest_id != null;
    const holdSummary = op.status === 'on_hold' && !cancelledNest ? summarizeHold(op.hold_context) : null;

    const estHours = (Number(op.setup_time_hours || 0) + Number(op.run_time_hours || 0)).toFixed(2);

    return {
      op,
      isNewGroup,
      operationTarget,
      sequenceBlockReason,
      workOrderHoldBlocksComplete,
      unaccountedChip,
      cancelledNest,
      holdSummary,
      estHours,
    };
  });
}

/**
 * Card-layout additions to the shared action buttons: a phone-sized hit area
 * (44px, the app's `.btn` minimum) so the same controls are comfortable to tap.
 * Appended only in the card layout -- the table's markup is unchanged.
 */
const OPERATION_CARD_ACTION_CLASS = 'inline-flex min-h-[44px] items-center gap-1 px-2';

interface MaterialRequirement {
  bom_item_id: number;
  item_number: number;
  part_id: number;
  part_number: string;
  part_name: string;
  part_type: string;
  quantity_per_assembly: number;
  quantity_required: number;
  scrap_factor: number;
  scrap_allowance: number;
  total_required: number;
  unit_of_measure: string;
  item_type: string;
  is_optional: boolean;
  notes: string | null;
}

interface MaterialRequirementsResponse {
  work_order_id: number;
  work_order_number: string;
  quantity_ordered: number;
  has_bom: boolean;
  bom_id?: number;
  bom_revision?: string;
  materials: MaterialRequirement[];
}

interface ActiveShopUser {
  user_id: number;
  user_name?: string;
  work_order_number?: string;
  operation?: string;
  work_center?: string;
  clock_in?: string;
  entry_type?: string;
}

interface WorkOrderDocument {
  id: number;
  document_number: string;
  revision: string;
  title: string;
  document_type: string;
  description?: string | null;
  part_id?: number | null;
  work_order_id?: number | null;
  vendor_id?: number | null;
  file_name?: string | null;
  file_size?: number | null;
  mime_type?: string | null;
  status: string;
  created_at: string;
}

const formatDateTimeCT = (value?: string) => formatCentralDateTime(value, { timeZoneName: 'short' });

// The desktop Operations table's cell chrome, kept compact (owner, 2026-12-09).
const OPS_TH = 'px-3 py-2 text-left text-xs font-medium text-slate-400 uppercase whitespace-nowrap';
const OPS_TD = 'px-3 py-2';
// An icon-only action in that table: a small square hit area with a hover wash.
const OPERATION_TABLE_ACTION_CLASS = 'inline-flex items-center rounded p-1 hover:bg-slate-700/50';

/**
 * Who-over-when for the Operations table's Started / Completed cells: the person on
 * the first line, a one-line timestamp (year only when it is not this year) on the
 * second, and the full Central date-time with its zone on hover.
 */
function OperationStamp({ who, at }: { who: string | null; at?: string | null }) {
  if (!who && !at) return <span className="text-slate-500">-</span>;
  return (
    <div>
      {/* A long name is cut to keep the column narrow; the whole name is on hover. */}
      <div className="max-w-[7rem] truncate" title={who ?? undefined}>
        {who ?? '-'}
      </div>
      {at && (
        <div className="text-xs text-slate-400" title={formatDateTimeCT(at)}>
          {formatCompactCentralDateTime(at)}
        </div>
      )}
    </div>
  );
}

/**
 * "Op 20" for an operation, falling back to its sequence when the routing never
 * got an operation number. Same expression the Report-Blocker picker uses; named
 * so the Clear Hold copy and that picker cannot drift apart.
 */
const operationLabel = (op: WorkOrderOperation): string => formatOperationLabel(op.operation_number, op.sequence);

/**
 * The lines that answer "why is this held?", in reading order.
 *
 * Shared by the compact in-row disclosure and the full Clear Hold dialog so the
 * two can never say different things about one hold.
 *
 * TWO RULES HERE ARE CORRECTNESS, NOT COPY:
 *
 * 1. **Reason and attribution are INDEPENDENT.** A BARE hold (no note, category
 *    OTHER) -- exactly the accidental fat-finger case -- files no blocker at all,
 *    so `blocker` is null while `held_by_name` / `held_at` still carry provenance.
 *    Gating one on the other makes the mis-tap render as both anonymous and
 *    reasonless, the single case that most needs to read as an accident.
 * 2. **Free text is read DIRECTLY off `note` / `title`, never behind `has_note`.**
 *    The work-order response deliberately omits `has_note` (nothing is withheld
 *    from an identified office session, so the flag is redundant here), and an
 *    absent flag is falsy -- a `has_note` gate would print "no reason recorded"
 *    over a hold that has a written one.
 *
 * All-null is a REAL state, not an error: the server reports what was recorded
 * and never infers a holder from `operation.updated_at`.
 */
interface HoldSummary {
  /** "Machine down · High" -- category and severity. Null when no blocker is open. */
  headline: string | null;
  /** The blocker's own title, dropped when it is only restating the headline. */
  title: string | null;
  /** The operator's written note, verbatim. */
  note: string | null;
  /** "Held by Dana R. · Aug 11, 2026, 2:14 PM" -- Central, via the shared formatter. */
  attribution: string | null;
  /** Nothing was recorded at all: no open blocker AND no holder. */
  unexplained: boolean;
}

/**
 * ABSENT is not the same claim as EMPTY, and conflating them puts a false
 * statement on a quality record. Returns null when the block did not arrive.
 *
 * `hold_contexts_for_operations` gives EVERY id it is asked about a key -- an
 * operation with neither a blocker nor a hold event maps to an ALL-NULL
 * `HoldContext`, not to a missing one -- and `_enrich_work_order_operations`
 * passes every ON_HOLD row through it. So on a served response an `on_hold` row
 * ALWAYS carries an object, and `hold_context == null` can only mean the block
 * did not arrive. Two reachable paths produce that:
 *
 *  - `hydrateOperationsFromShopFloor` overwrites `status` from
 *    `GET /shop-floor/operations/{id}`, whose `all_operations` rows carry no hold
 *    block, so a row that only reads `on_hold` AFTER hydration still holds the
 *    work-order read's null; or
 *  - SPA/API deploy skew, before the field ships.
 *
 * Returning null (rather than an all-null summary) is what stops both cases
 * rendering as the affirmative "On hold -- reason not recorded" / "Who placed the
 * hold was not recorded". That is a claim no reason was ever WRITTEN, printed
 * directly above the control that lifts an AS9100D hold, over a hold that may
 * have an open NCR-driven blocker behind it. Same posture as the shop floor's
 * `<OperationHoldReason>`, which renders nothing when `hold` is absent.
 *
 * The genuinely-recorded-nothing case still reports as such, and still reads as
 * the mis-tap it usually is -- it just has to come from a block the server sent.
 */
function summarizeHold(hold?: OperationHold | null): HoldSummary | null {
  if (!hold) return null;
  const fields = holdReasonFields(hold);
  const category = holdReasonLabel(fields?.category);
  const severity = holdSeverityLabel(fields?.severity);
  const headline = [category, severity].filter(Boolean).join(' \u00b7 ') || null;
  return {
    headline,
    // Echo suppression (a title that only restates the category chip) lives in the
    // shared `holdTitleText`, so this panel and the shop-floor `OperationHoldReason`
    // cannot decide differently about the same blocker.
    title: holdTitleText(hold),
    note: holdNoteText(hold),
    attribution: formatHoldAttribution(hold),
    unexplained: holdIsUnexplained(hold),
  };
}

/**
 * The Clear Hold confirm body: why it is held, who held it, and the two things
 * clearing it does NOT do.
 *
 * A plain string because `ConfirmDialog.message` renders `whitespace-pre-line` --
 * the blank lines below are load-bearing paragraph breaks, not padding.
 *
 * The second paragraph is the honesty the reported bug turned on: clearing a hold
 * and closing a blocker are decoupled server-side (the resume endpoint lifts the
 * status and hands back whatever blockers are still open), so a dialog that
 * implied otherwise would let a live quality stop read as cleared.
 */
function clearHoldMessage(op: WorkOrderOperation, workOrderNumber: string): string {
  const hold = summarizeHold(op.hold_context);
  const lines: string[] = [`${workOrderNumber} \u00b7 ${operationLabel(op)} \u2014 ${op.name}`, ''];

  if (!hold) {
    // The block did not arrive (see `summarizeHold`) -- which is NOT the same as
    // "nothing was recorded", and must not be worded as it. Say the reason could
    // not be loaded and give the reader a way to get it, so nobody lifts a hold
    // believing this screen already told them there was no reason behind it.
    lines.push('Why it is held: could not be loaded. Refresh the page to see the reason before clearing it.');
  } else if (hold.unexplained) {
    lines.push('Why it is held: not recorded. No blocker is open on it, and no one was recorded placing the hold.');
  } else {
    lines.push(
      `Why it is held: ${hold.headline ?? (hold.note ? 'see the recorded note below' : 'no reason recorded')}`
    );
    if (hold.title) lines.push(hold.title);
    if (hold.note) lines.push(`\u201c${hold.note}\u201d`);
    lines.push(hold.attribution ?? 'Who placed the hold was not recorded.');
  }

  lines.push('');
  if (op.hold_context?.blocker) {
    lines.push(
      'Clearing the hold does NOT close the blocker. It stays open until a supervisor or manager resolves it in the Blockers panel below.'
    );
  } else if (op.hold_context) {
    lines.push('Clearing the hold is all that is needed. There is no blocker to resolve.');
  }
  lines.push('');
  lines.push(
    'The operation goes back to where it was. If nobody has clocked time on it yet it returns to Pending, and it will not show on the dispatch board or at the kiosk until the work order is released and any earlier operations are finished.'
  );
  return lines.join('\n');
}

const isPdfDocument = (document: WorkOrderDocument) =>
  document.mime_type === 'application/pdf' || Boolean(document.file_name?.toLowerCase().endsWith('.pdf'));

const formatFileSize = (bytes?: number | null) => {
  if (!bytes) return '-';
  if (bytes < 1024) return `${bytes} B`;
  if (bytes < 1024 * 1024) return `${(bytes / 1024).toFixed(1)} KB`;
  return `${(bytes / 1024 / 1024).toFixed(1)} MB`;
};

const getOperationProgressMetrics = (workOrder: WorkOrder) => {
  // Cancelled nests keep their operation rows for history and restoration, but
  // their planned work no longer contributes to the active route's progress.
  // A SKIPPED step (taken off a released job) produced nothing and is no obligation, so it is
  // left out of progress exactly as the server's `active_work_order_operations` leaves it out.
  const operations = (workOrder.operations || []).filter(op => op.cancelled_nest_id == null && op.status !== 'skipped');
  if (operations.length === 0) {
    const ordered = Number(workOrder.quantity_ordered || 0);
    const complete = Number(workOrder.quantity_complete || 0);
    return {
      operation_count: 0,
      operations_complete: 0,
      percent: ordered > 0 ? Math.min(100, Math.max(0, (complete / ordered) * 100)) : 0,
      label: `${complete}/${ordered}`,
    };
  }

  // Sequence and labels can repeat across independent component operations.
  // Only the persisted operation ID identifies whose progress this is.
  const progressByKey = new Map<number, number>();
  const completeByKey = new Map<number, boolean>();
  operations.forEach(op => {
    const target = Number(op.component_quantity || workOrder.quantity_ordered || 0);
    const complete = Number(op.quantity_complete || 0);
    const hasCompletionEvidence = op.status === 'complete' || Boolean(op.actual_end && op.completed_by);
    const ratio = hasCompletionEvidence ? 1 : target > 0 ? Math.min(1, Math.max(0, complete / target)) : 0;
    const key = op.id;
    progressByKey.set(key, Math.max(progressByKey.get(key) || 0, ratio));
    completeByKey.set(key, Boolean(completeByKey.get(key)) || hasCompletionEvidence);
  });

  const operationCount = progressByKey.size;
  const operationsComplete = Array.from(completeByKey.values()).filter(Boolean).length;
  const progressTotal = Array.from(progressByKey.values()).reduce((sum, ratio) => sum + ratio, 0);
  const percent = operationCount > 0 ? Math.round((progressTotal / operationCount) * 1000) / 10 : 0;

  return {
    operation_count: operationCount,
    operations_complete: operationsComplete,
    percent,
    label: `${operationsComplete}/${operationCount} ops`,
  };
};

const syncOperationProgressSummary = (workOrder: WorkOrder): WorkOrder => {
  const metrics = getOperationProgressMetrics(workOrder);
  return {
    ...workOrder,
    operation_count: metrics.operation_count,
    operations_complete: metrics.operations_complete,
    operation_progress_percent: metrics.percent,
  };
};

const getDetailWorkOrderProgress = (workOrder: WorkOrder) => getOperationProgressMetrics(workOrder);

const hydrateOperationsFromShopFloor = async (workOrder: WorkOrder): Promise<WorkOrder> => {
  const firstOperationId = workOrder.operations?.[0]?.id;
  if (!firstOperationId) return syncOperationProgressSummary(workOrder);

  try {
    const details = await api.getOperationDetails(firstOperationId);
    const liveOperations = Array.isArray(details?.all_operations) ? details.all_operations : [];
    if (liveOperations.length === 0) return syncOperationProgressSummary(workOrder);

    const liveById = new Map<number, Partial<WorkOrderOperation>>(
      liveOperations.map((op: Partial<WorkOrderOperation> & { id: number }) => [op.id, op])
    );
    return syncOperationProgressSummary({
      ...workOrder,
      operations: workOrder.operations.map(op => {
        const liveOp = liveById.get(op.id);
        if (!liveOp) return op;

        return {
          ...op,
          status: liveOp.status ?? op.status,
          quantity_complete: liveOp.quantity_complete ?? op.quantity_complete,
          quantity_scrapped: liveOp.quantity_scrapped ?? op.quantity_scrapped,
          actual_setup_hours: liveOp.actual_setup_hours ?? op.actual_setup_hours,
          actual_run_hours: liveOp.actual_run_hours ?? op.actual_run_hours,
          actual_start: liveOp.actual_start ?? op.actual_start,
          actual_end: liveOp.actual_end ?? op.actual_end,
          started_by: liveOp.started_by ?? op.started_by,
          completed_by: liveOp.completed_by ?? op.completed_by,
          laser_nest: liveOp.laser_nest ?? op.laser_nest,
        };
      }),
    });
  } catch {
    return syncOperationProgressSummary(workOrder);
  }
};

const HEADER_TERMINAL_STATUSES = ['complete', 'closed', 'cancelled'];

/**
 * Record-header badge. Color is an exception only: overdue is red, a hold, an
 * unresolved blocker, or a failed blocker load is amber, and a normal released
 * or in-progress job stays neutral. An empty list is neutral only after a
 * successful read — a failed read must not look unblocked. Operation pills
 * keep `statusColor`; this is the title row only.
 */
function workOrderHeaderStatusClass(
  workOrder: { status: string; due_date?: string | null },
  unresolvedBlockers: number,
  blockersUnverified: boolean
): string {
  const terminal = HEADER_TERMINAL_STATUSES.includes(workOrder.status);
  const overdue = Boolean(workOrder.due_date) && !terminal && isDateBeforeTodayInCentral(workOrder.due_date as string);
  if (overdue) return 'border border-fd-red/40 bg-fd-red/15 text-fd-red';
  if (workOrder.status === 'on_hold' || (!terminal && (unresolvedBlockers > 0 || blockersUnverified))) {
    return 'border border-fd-amber/40 bg-fd-amber/15 text-fd-amber';
  }
  return 'border border-fd-line bg-fd-sunken text-fd-body';
}

export default function WorkOrderDetail() {
  const { id } = useParams();
  const navigate = useNavigate();
  const location = useLocation();
  const { user } = useAuth();
  // Laser-nest PDF attach keeps the document-control roles (its own route gate).
  const canPublish = canPublishDocuments(user);
  // Upload-to / attach-to this work order also opens to the per-user Engineering grant.
  const canAttachWorkOrderPdf = canAttachDocumentsToWorkOrder(user);
  const { showToast } = useToast();
  const isAdminView = user?.role === 'admin' || !!user?.is_superuser;
  // Soft-deleting a WO is admin/manager (plus superuser) — the backend widened
  // the DELETE gate to include manager. Kept separate from isAdminView so only
  // the Delete button opens to managers; other admin-only chrome is unchanged.
  const canDeleteWorkOrder = user?.role === 'admin' || user?.role === 'manager' || !!user?.is_superuser;
  // Manual laser-nest manage actions are limited to admin/manager/supervisor —
  // the same trio the backend RBAC allows (routings:create maps to exactly that
  // set plus platform_admin).
  const canManageNests = hasPermission(user?.role, 'routings:create');
  // Office over-count correction is a supervisor-tier action: work_orders:edit
  // maps to exactly admin/manager/supervisor. The backend enforces RBAC too —
  // this only keeps the UI honest about what the server will allow.
  const canCorrectCount = hasPermission(user?.role, 'work_orders:edit') || !!user?.is_superuser;
  // Inline notes / special-instructions edit — same work_orders:edit tier, and
  // the same endpoint (PUT /work-orders/{id}, require_role ADMIN/MANAGER/
  // SUPERVISOR). Named separately so the gate reads at its call site.
  const canEditNotes = canCorrectCount;
  const canEditUnitNumber = canCorrectCount;
  // Customer PO is routinely received AFTER the job is raised (work started on a
  // verbal or a blanket order), so it is editable at any status, like unit #. The
  // server applies no status gate to it either.
  const canEditCustomerPo = canCorrectCount;
  // Customer, same tier and same posture as the PO: it is often settled after the
  // job is raised, and PUT /work-orders/{id} applies no status gate to it.
  const canEditCustomer = canCorrectCount;
  // Start / Resume Work Order / Hold Work Order are all ADMIN/MANAGER/SUPERVISOR
  // on the backend (`POST /work-orders/{id}/start`, `POST /work-orders/{id}/resume`,
  // and the `PUT /work-orders/{id}` status write) — exactly what work_orders:edit
  // maps to. Named separately so the gate reads at its call site: an operator
  // offered Start would only meet a 403.
  const canStartWorkOrder = canCorrectCount;
  // Release (`POST /work-orders/{id}/release`) is require_role([ADMIN, MANAGER,
  // SUPERVISOR]) on the backend. It reads the SAME shared gate as the work-order
  // list's row Release and bulk selection, so the two screens can never disagree
  // about who releases; until this gate existed every role saw Release on a draft
  // and anyone below supervisor clicked straight into a 403.
  const canReleaseWorkOrder = userCanReleaseWorkOrders(user);
  // Change part (`POST /work-orders/{id}/change-part`) is require_role([ADMIN,
  // MANAGER]) — narrower than work_orders:edit, so a supervisor is not offered it.
  const canChangePart = userCanChangeWorkOrderPart(user);
  // The record-correction override (`correct_recorded_work`) is Admin-only on the
  // server; it is also what lets an Admin change the part on an IN_PROGRESS job.
  const canCorrectRecordedWork = userCanCorrectRecordedWork(user);
  // Material-tie PATCH/untie is require_role([ADMIN, MANAGER, SUPERVISOR]) on
  // the backend — the same tier work_orders:edit maps to. Reads are open to any
  // authenticated tenant user, so the panel itself is not gated.
  const canEditMaterialTies = canCorrectCount;
  // Office operation-complete mirrors the backend gate, which is
  // require_role([ADMIN, MANAGER, SUPERVISOR, QUALITY]) — the same set as
  // complete_work_order, its larger sibling. QUALITY is included deliberately:
  // it can complete an entire work order, so refusing it a single operation
  // would be incoherent. It matters more than it looks — completing an
  // operation now consumes tied material, so this button moves stock and writes
  // hash-chain rows. Operators complete work from the shop floor / kiosk.
  const canCompleteOperation = canCorrectCount || user?.role === 'quality';
  // In-process inspection sign-off: POST /shop-floor/operations/{id}/inspection is
  // require_role([ADMIN, MANAGER, SUPERVISOR, QUALITY]) and refuses API tokens.
  const canSignOff = canSignOffInspection(user);
  // Duplicate is require_role([ADMIN, MANAGER, SUPERVISOR]) on the backend —
  // the same trio work_orders:edit maps to. Named separately from
  // canCorrectCount so the gate reads at its call site: hiding the control and
  // refusing the call must agree, or a supervisor sees a button that 403s.
  const canDuplicateWorkOrder = canCorrectCount;
  // Saving a template is the same backend trio (require_role ADMIN/MANAGER/
  // SUPERVISOR on every /work-order-templates verb), which is exactly what
  // work_orders:edit maps to. Named separately so the gate reads at its call
  // site — a hidden control and a refused call have to agree.
  const canSaveAsTemplate = canCorrectCount;
  // Flipping the operation-sequencing mode writes through the same
  // PUT /work-orders/{id} the due-date and notes editors use, whose backend gate
  // is require_role([ADMIN, MANAGER, SUPERVISOR]) — exactly what work_orders:edit
  // maps to. Named separately so the gate reads at its call site: hiding the
  // control and refusing the call have to agree, or a supervisor sees a switch
  // that 403s.
  const canEditSequencing = canCorrectCount;
  // Closing a blocker is ADMIN/MANAGER/SUPERVISOR on the backend
  // (`POST /work-order-blockers/{id}/resolve`, require_role([ADMIN, MANAGER,
  // SUPERVISOR])) -- exactly what work_orders:edit maps to. Until this gate
  // existed the Resolve button rendered for EVERY role, so an operator or a
  // viewer looking at a stuck job was offered the one control that would 403 on
  // them, and nothing on the page offered the one that would work. Named
  // separately from canCorrectCount so the gate reads at its call site: a hidden
  // control and a refused call have to agree. Clearing the HOLD is deliberately
  // NOT gated with it -- `PUT /shop-floor/operations/{id}/resume` takes
  // `get_current_user`, any authenticated tenant user, which is why the copy
  // under the hidden button points there.
  const canResolveBlocker = canCorrectCount;
  // Changing the routing (add / skip / restore / reorder / edit a step) is
  // require_role([ADMIN, MANAGER, SUPERVISOR]) on every route — exactly what
  // work_orders:edit maps to. The work-order half (terminal, laser, deleted) is
  // `routingEditableWorkOrder`, evaluated where the work order is in hand.
  const canChangeRouting = canCorrectCount;
  const [routingEditorOpen, setRoutingEditorOpen] = useState(false);
  const [workOrder, setWorkOrder] = useState<WorkOrder | null>(null);

  // Inline due-date edit shares the same work_orders:edit tier, AND is refused on a
  // finished job: `PUT /work-orders/{id}` returns 409 when a due date would change on
  // a COMPLETE/CLOSED/CANCELLED work order, because that date is the promise date its
  // delivery performance was scored against. The server is the enforcement; this keeps
  // the pencil from offering an edit it will reject. The work-order list gates the
  // same way. Note this is due-date-specific — `notes` / `special_instructions` /
  // `unit_number` deliberately stay editable at any status, so their editors are
  // gated on the permission alone.
  const canEditDueDate = canCorrectCount && !['complete', 'closed', 'cancelled'].includes(workOrder?.status ?? '');
  const [loading, setLoading] = useState(true);
  const [secondaryErrors, setSecondaryErrors] = useState({
    materials: false,
    blockers: false,
    documents: false,
    documentChoices: false,
  });
  const [secondaryLoading, setSecondaryLoading] = useState({
    materials: true,
    blockers: true,
    documents: true,
    documentChoices: true,
  });
  const [secondaryCheckedAt, setSecondaryCheckedAt] = useState<Record<keyof typeof secondaryErrors, string | null>>({
    materials: null,
    blockers: null,
    documents: null,
    documentChoices: null,
  });
  const lastVerifiedSuffix = (key: keyof typeof secondaryErrors) => {
    const checkedAt = secondaryCheckedAt[key];
    return checkedAt ? ` Last verified ${formatDateTimeCT(checkedAt)}.` : '';
  };
  const [error, setError] = useState('');
  // A RELOAD of a work order already on screen that failed (the 30 s poll, a
  // focus/visibility/realtime refresh, the re-read after an action). The page
  // keeps the last good work order and says it may be stale, rather than
  // swapping to the full-page ErrorState — which would unmount everything on
  // it, the Comments panel's unsent draft or open edit included. Only a failed
  // FIRST load (nothing to show yet) and a 403/404 (the job is gone or no longer
  // ours to see) take the full-page error path.
  const [refreshError, setRefreshError] = useState<string | null>(null);
  const [refreshRetrying, setRefreshRetrying] = useState(false);
  const [lastLoadedAt, setLastLoadedAt] = useState<string | null>(null);
  // The work order id whose load last succeeded — the "already on screen" test.
  // A ref, because loadWorkOrder is a stable callback that must not re-create
  // (and restart every poll) each time the work order changes.
  const loadedWorkOrderIdRef = useRef<number | null>(null);
  const routeIdRef = useRef(id);
  routeIdRef.current = id;
  const [deleting, setDeleting] = useState(false);
  const [deleteConfirmOpen, setDeleteConfirmOpen] = useState(false);
  // Work-order Start / Resume / Hold. All three are server-GATED (the server may
  // refuse: a draft, a hold, a stale version, the role), so each keeps its own
  // in-flight flag and the page reflects only what the server returns after a
  // reload — never an optimistic status flip.
  const [starting, setStarting] = useState(false);
  const [resumeConfirmOpen, setResumeConfirmOpen] = useState(false);
  const [resuming, setResuming] = useState(false);
  const [holdConfirmOpen, setHoldConfirmOpen] = useState(false);
  const [holding, setHolding] = useState(false);
  const [returnToDraftOpen, setReturnToDraftOpen] = useState(false);
  const [returningToDraft, setReturningToDraft] = useState(false);
  const [duplicateOpen, setDuplicateOpen] = useState(false);
  const [saveTemplateOpen, setSaveTemplateOpen] = useState(false);
  const [changePartOpen, setChangePartOpen] = useState(false);
  // In-flight flag for the "Sequential operations" switch. It ONLY drives the
  // pending chrome — the switch's checked state is read from the server value,
  // never from a local draft (see handleSequencingToggle).
  const [savingSequencing, setSavingSequencing] = useState(false);
  const [deleteNestTarget, setDeleteNestTarget] = useState<LaserNestInfo | null>(null);
  const [highlightedNestId, setHighlightedNestId] = useState<number | null>(null);
  const [highlightedOperationId, setHighlightedOperationId] = useState<number | null>(null);
  const [nestRevealNonce, setNestRevealNonce] = useState(0);
  const [restoreNestTarget, setRestoreNestTarget] = useState<WorkOrderOperation | null>(null);
  const [holdNestTarget, setHoldNestTarget] = useState<WorkOrderOperation | null>(null);
  const [holdingNestOpId, setHoldingNestOpId] = useState<number | null>(null);
  const [completing, setCompleting] = useState(false);
  const [completingOpId, setCompletingOpId] = useState<number | null>(null);
  // Which operation's read-only "Process steps" evidence panel is expanded
  // (one at a time — it fetches the steps view on open).
  const [stepsOpenOpId, setStepsOpenOpId] = useState<number | null>(null);
  // Below `lg` the Operations table cannot fit (phones, iPad portrait), so the
  // section renders a card list instead. ONE layout or the other, never both behind
  // CSS: jsdom ignores CSS, and two copies would duplicate every control and the
  // `operation-<id>` anchors. `false` (the test stub's answer) is the desktop table.
  const compactOperations = useMediaQuery(BELOW_DESKTOP_QUERY);
  // Per-operation material tie editor. `null` = closed; otherwise the operation
  // every tie created in that dialog is scoped to (operation scope is hard-coded
  // there, not a default — see the modal's docstring).
  const [tieTarget, setTieTarget] = useState<WorkOrderOperation | null>(null);
  // Freshness seam for MaterialTiesPanel. A tie write does NOT bump
  // `work_orders.updated_at`, which is the panel's only other load dependency,
  // so without this a tie created from the Operations table would leave a stale
  // list sitting directly beneath it.
  const [tieRefreshToken, setTieRefreshToken] = useState(0);
  // Release-confirm warning for untied laser nests (null = closed). Warning only.
  const [releaseWarning, setReleaseWarning] = useState<string | null>(null);
  const [releaseChecking, setReleaseChecking] = useState(false);
  const [releasing, setReleasing] = useState(false);
  // "N of M nests have no sheet tied" — office-only (this page), work_orders:edit
  // to match the endpoint's ADMIN / MANAGER / SUPERVISOR gate. Re-read when the
  // work order changes or a tie is written from this page.
  const { summary: nestTieSummary, refresh: refreshNestTieSummary } = useWorkOrderNestTieSummary(
    workOrder?.id,
    canEditMaterialTies,
    `${workOrder?.updated_at ?? ''}:${tieRefreshToken}`
  );
  // Drives the CompleteWorkModal: either the work-order-level completion or a
  // specific operation. `null` = closed. The modal collects the good and scrap
  // TOTALS (prefilled with what is recorded), a scrap reason when the scrap total
  // rises, and — owner ruling 1 — an override reason when the desk books more good
  // than the floor counted, before we call the API.
  //
  // An operation target stores only the ID: the operation the modal renders is looked
  // up in the CURRENT work order (`completeOperation` below), so a re-read after a
  // refusal refreshes the figures the modal reasons with, not just the page around it.
  const [completeTarget, setCompleteTarget] = useState<
    { kind: 'work_order' } | { kind: 'operation'; operationId: number } | null
  >(null);
  // The server's refusal of the current completion attempt, rendered INLINE in the
  // modal (verbatim) so the entered totals stay put for a retry. Cleared on open and
  // on every submit.
  const [completeError, setCompleteError] = useState<string | null>(null);
  // Supervisor "Correct count" (office reduce-production): the target operation,
  // its small quantity+reason form, and the server refusal rendered INLINE in
  // the modal (verbatim — the whole point of a server-gated correction is that
  // the user reads WHY it was refused). `null` target = closed. Gated below to
  // work_orders:edit (admin/manager/supervisor — operators use the shop floor).
  const [correctTarget, setCorrectTarget] = useState<WorkOrderOperation | null>(null);
  const [correctData, setCorrectData] = useState({ quantity: 1, reason: '' });
  const [correctError, setCorrectError] = useState<string | null>(null);
  // Owner ruling 1: a COMPLETE operation cannot be short, so the server refuses a
  // correction that would leave one short (409) unless the request reopens it. True
  // while that refusal is on screen: the primary action becomes the explicit
  // "Reopen … and correct" confirm. Any edit to the quantity withdraws the offer.
  const [correctReopenOffered, setCorrectReopenOffered] = useState(false);
  const [correctingOpId, setCorrectingOpId] = useState<number | null>(null);
  const [materialReqs, setMaterialReqs] = useState<MaterialRequirementsResponse | null>(null);
  const [blockers, setBlockers] = useState<WorkOrderBlocker[]>([]);
  const [blockerForm, setBlockerForm] = useState<{
    operation_id: string;
    category: WorkOrderBlockerCategory;
    severity: WorkOrderBlockerSeverity;
    note: string;
  }>({
    operation_id: '',
    category: 'material_missing',
    severity: 'high',
    note: '',
  });
  const [submittingBlocker, setSubmittingBlocker] = useState(false);
  const [resolvingBlockerId, setResolvingBlockerId] = useState<number | null>(null);
  const [resolveBlockerTarget, setResolveBlockerTarget] = useState<WorkOrderBlocker | null>(null);
  // Clear Hold (office lift of an ON_HOLD operation). `clearHoldTarget` is the
  // operation the confirm is open for; `clearingHoldOpId` is the in-flight id.
  // NON-OPTIMISTIC by convention: this is a server-GATED action (409 on a
  // cancelled-nest tombstone, 400 when the row is not actually on hold, and the
  // status it lands on is the server's promotion rule to decide, not ours), so
  // nothing on the page moves until the refetch returns.
  const [clearHoldTarget, setClearHoldTarget] = useState<WorkOrderOperation | null>(null);
  const [clearingHoldOpId, setClearingHoldOpId] = useState<number | null>(null);
  const [userNameById, setUserNameById] = useState<Record<number, string>>({});
  const [activeUsersOnWorkOrder, setActiveUsersOnWorkOrder] = useState<ActiveShopUser[]>([]);
  // Batch ZIP import runs through the LaserNestImportWizard modal.
  const [nestImportWizardOpen, setNestImportWizardOpen] = useState(false);
  // Manual nest entry + per-nest PDF management.
  const [nestModalOpen, setNestModalOpen] = useState(false);
  const [nestModalTarget, setNestModalTarget] = useState<LaserNestInfo | null>(null);
  // The operation the edited nest sits on. The nest itself carries no operation
  // id, but material ties are OPERATION-scoped, so without this the modal can't
  // read or write the tie for the nest being edited.
  const [nestModalOperationId, setNestModalOperationId] = useState<number | undefined>(undefined);
  const [assemblyParts, setAssemblyParts] = useState<Array<{ id: number; part_number: string; name: string }>>([]);
  // Header assembly editor — same pencil / ComboBox / save-cancel shape as Customer.
  const [assemblyEditing, setAssemblyEditing] = useState(false);
  const [assemblyDraft, setAssemblyDraft] = useState('');
  const [assemblyBaseline, setAssemblyBaseline] = useState('');
  const [assemblyPartsError, setAssemblyPartsError] = useState(false);
  const [savingAssembly, setSavingAssembly] = useState(false);
  // Bumped on every start, cancel, and route change so a late getParts from an
  // earlier edit cannot set assemblyPartsError or replace assemblyParts after a
  // newer edit has loaded.
  const assemblyPartsRequestRef = useRef(0);
  const [parentLinkOpen, setParentLinkOpen] = useState(false);
  const [parentLinkId, setParentLinkId] = useState('');
  const [parentLinkSaving, setParentLinkSaving] = useState(false);
  const [parentLinkOptions, setParentLinkOptions] = useState<ComboBoxOption[]>([]);
  const [parentLinkError, setParentLinkError] = useState(false);
  const [parentLinkLoading, setParentLinkLoading] = useState(false);
  const parentLinkRequestRef = useRef(0);
  const [previewNestId, setPreviewNestId] = useState<number | null>(null);
  // Nest replacement (migration 138): the open Replace dialog, the nest whose change
  // history is open, and the "also update these templates?" follow-up.
  const [replaceNestTarget, setReplaceNestTarget] = useState<ReplaceNestTarget | null>(null);
  const [historyNestId, setHistoryNestId] = useState<number | null>(null);
  const [templateFollowUp, setTemplateFollowUp] = useState<{
    revision: LaserNestRevision;
    templates: MatchingTemplateNest[];
  } | null>(null);
  const [nestActionId, setNestActionId] = useState<number | null>(null);
  const [nestActionError, setNestActionError] = useState('');
  const nestAttachInputRef = useRef<HTMLInputElement | null>(null);
  const [nestAttachTargetId, setNestAttachTargetId] = useState<number | null>(null);
  // Inline due-date edit (pencil in the Due Date tile). NON-optimistic — the
  // tile shows only what the server returns after the refresh. `version` is
  // real optimistic locking: the WO endpoint rejects a stale version with 409
  // ("modified by someone else"). On 409 we refetch the work order so the
  // next save attempt carries a fresh version.
  const [dueDateEditing, setDueDateEditing] = useState(false);
  const [dueDateDraft, setDueDateDraft] = useState('');
  const [savingDueDate, setSavingDueDate] = useState(false);
  // What the server held when the due-date editor opened, for the same
  // lost-update guard the notes editor uses — see the notesBaseline comment.
  const [dueDateBaseline, setDueDateBaseline] = useState('');
  // Unit # inline edit — same shape and same lost-update guard as the due date
  // above, for the same reason: `version` cannot carry the guard, because the page
  // refetches on every work_order broadcast and this endpoint emits one.
  const [unitNumberEditing, setUnitNumberEditing] = useState(false);
  const [unitNumberDraft, setUnitNumberDraft] = useState('');
  const [savingUnitNumber, setSavingUnitNumber] = useState(false);
  const [unitNumberBaseline, setUnitNumberBaseline] = useState('');
  // Customer PO inline edit — same shape and same lost-update guard as unit #.
  const [customerPoEditing, setCustomerPoEditing] = useState(false);
  const [customerPoDraft, setCustomerPoDraft] = useState('');
  const [savingCustomerPo, setSavingCustomerPo] = useState(false);
  const [customerPoBaseline, setCustomerPoBaseline] = useState('');
  // Customer inline edit — picks from the company's customer list (loaded when
  // the editor opens), same lost-update guard as the PO.
  const [customerEditing, setCustomerEditing] = useState(false);
  const [customerDraft, setCustomerDraft] = useState('');
  const [savingCustomer, setSavingCustomer] = useState(false);
  const [customerBaseline, setCustomerBaseline] = useState('');
  const [customerNames, setCustomerNames] = useState<string[] | null>(null);
  const [customerNamesError, setCustomerNamesError] = useState(false);
  // Inline Notes / Special Instructions edit (pencil in the panel header).
  // Deliberately NOT gated on work-order status — draft, released, in progress,
  // on hold, complete, closed and cancelled are all editable. That is the point:
  // the shop-floor instruction worth writing down ("item 80 uses R.375, not the
  // usual R.19") is usually learned AFTER release, and a note is documentation,
  // not production record — it moves no stock and completes no operation. The
  // server agrees: PUT /work-orders/{id} carries no status gate on these two
  // fields (its only 409s are status TRANSITIONS), so hiding the control on a
  // released WO would refuse something the API allows. Gated on work_orders:edit
  // alone, which is exactly the role trio the endpoint enforces.
  // Same posture as the due-date edit: NON-optimistic — the panel renders only
  // what the refetch returns — and the optimistic-lock `version` is sent, so a
  // 409 refetches and keeps the editor open holding the user's draft.
  //
  // But `version` alone does NOT protect this editor, and the lost update it
  // misses is the whole reason `notesBaseline` exists below: this page refetches
  // on every work_order broadcast (`scheduleRealtimeRefresh`), and PUT
  // /work-orders/{id} broadcasts one. So a concurrent planner's note edit
  // quietly advances `workOrder.version` UNDER the open editor, and the next
  // save then returns a clean 200 having erased words this user never saw.
  const [notesEditing, setNotesEditing] = useState(false);
  const [notesDraft, setNotesDraft] = useState('');
  const [instructionsDraft, setInstructionsDraft] = useState('');
  const [savingNotes, setSavingNotes] = useState(false);
  // What the server held when the editor opened — the reference the lost-update
  // guard in handleNotesSave compares against. Seeded by startNotesEdit.
  const [notesBaseline, setNotesBaseline] = useState({ notes: '', special_instructions: '' });
  // Non-null while the lost-update dialog is open, holding which editor hit the
  // conflict and what the server had when we noticed. One dialog serves both
  // inline editors so their concurrency behavior cannot drift apart.
  // `fields` is frozen at detection rather than recomputed for the dialog:
  // Replace adopts the new baseline before the write finishes, which would leave
  // the still-open dialog describing a difference that no longer exists while
  // its spinner runs.
  const [fieldConflict, setFieldConflict] = useState<
    | { kind: 'notes'; fields: string; notes: string; special_instructions: string }
    | { kind: 'due_date'; fields: string; due_date: string }
    | { kind: 'unit_number'; fields: string; unit_number: string }
    | { kind: 'customer_po'; fields: string; customer_po: string }
    | { kind: 'customer_name'; fields: string; customer_name: string }
    | { kind: 'assembly_unit'; fields: string; assembly_unit: string }
    | null
  >(null);
  // Active work centers (laser-first order) for the per-nest reassign selects,
  // loaded once when the laser card is manageable and has nest ops.
  const [workCenters, setWorkCenters] = useState<WorkCenter[]>([]);
  const [reassigningOpId, setReassigningOpId] = useState<number | null>(null);
  const [workOrderDocuments, setWorkOrderDocuments] = useState<WorkOrderDocument[]>([]);
  const [availablePdfDocuments, setAvailablePdfDocuments] = useState<WorkOrderDocument[]>([]);
  const [documentUploadFile, setDocumentUploadFile] = useState<File | null>(null);
  const [documentTitle, setDocumentTitle] = useState('');
  const [attachDocumentId, setAttachDocumentId] = useState('');
  const [documentBusy, setDocumentBusy] = useState(false);
  const [documentError, setDocumentError] = useState('');
  const [documentUploadInputKey, setDocumentUploadInputKey] = useState(0);
  const [selectedDocumentId, setSelectedDocumentId] = useState<number | null>(null);
  const realtimeRefreshRef = useRef<NodeJS.Timeout | null>(null);
  const loadRequestRef = useRef(0);
  const workOrderId = useMemo(() => (id ? parseInt(id, 10) : null), [id]);
  const realtimeUrl = useMemo(() => {
    if (!id) return null;
    const token = getAccessToken();
    if (!token) return null;
    return buildWsUrl(`/ws/work-order/${id}`, { token });
  }, [id]);

  const loadWorkOrder = useCallback(async () => {
    if (!id) return;
    // A callback captured on the previous :id must not start a new load after
    // navigation. Incrementing loadRequestRef here would drop the new job's
    // in-flight read and then paint the previous work order onto this route.
    if (routeIdRef.current !== id) return;
    const requestId = loadRequestRef.current + 1;
    loadRequestRef.current = requestId;
    const currentWorkOrderId = parseInt(id, 10);

    try {
      const response = await api.getWorkOrder(currentWorkOrderId);
      if (requestId !== loadRequestRef.current) return;
      if (routeIdRef.current !== id) return;
      const hydratedWorkOrder = await hydrateOperationsFromShopFloor(response);
      if (requestId !== loadRequestRef.current) return;
      if (routeIdRef.current !== id) return;
      setWorkOrder({
        ...hydratedWorkOrder,
        operations: sortOperationsForDisplay(hydratedWorkOrder.operations || []),
      });
      // Cleared on success rather than when a load starts, so a poll running
      // while an error is on screen does not flash the page back in between.
      setError('');
      setRefreshError(null);
      loadedWorkOrderIdRef.current = currentWorkOrderId;
      setLastLoadedAt(new Date().toISOString());
      setLoading(false);
      setSecondaryLoading({ materials: true, blockers: true, documents: true, documentChoices: true });

      // The primary job is usable immediately. Each supporting section publishes
      // its own result, while a failed refresh leaves last-good content visible.
      const settleSecondary = async <T,>(
        key: keyof typeof secondaryErrors,
        request: Promise<T>,
        apply: (value: T) => void
      ) => {
        try {
          const value = await request;
          if (requestId !== loadRequestRef.current) return;
          apply(value);
          setSecondaryErrors(previous => ({ ...previous, [key]: false }));
          setSecondaryCheckedAt(previous => ({ ...previous, [key]: new Date().toISOString() }));
        } catch {
          if (requestId !== loadRequestRef.current) return;
          setSecondaryErrors(previous => ({ ...previous, [key]: true }));
        } finally {
          if (requestId === loadRequestRef.current) setSecondaryLoading(previous => ({ ...previous, [key]: false }));
        }
      };
      await Promise.all([
        settleSecondary('materials', api.getMaterialRequirements(currentWorkOrderId), setMaterialReqs),
        settleSecondary(
          'blockers',
          api.getWorkOrderBlockers({ work_order_id: currentWorkOrderId, limit: 50 }),
          setBlockers
        ),
        settleSecondary('documents', api.getDocuments({ work_order_id: currentWorkOrderId, limit: 100 }), value =>
          setWorkOrderDocuments((value as WorkOrderDocument[]).filter(isPdfDocument))
        ),
        settleSecondary('documentChoices', api.getDocuments({ limit: 500 }), value =>
          setAvailablePdfDocuments(
            (value as WorkOrderDocument[]).filter(isPdfDocument).filter(document => !document.work_order_id)
          )
        ),
      ]);
    } catch (err) {
      if (requestId !== loadRequestRef.current) return;
      if (routeIdRef.current !== id) return;
      const status = (err as { response?: { status?: number } } | null)?.response?.status;
      const recordGone = status === 403 || status === 404;
      if (loadedWorkOrderIdRef.current === currentWorkOrderId && !recordGone) {
        setRefreshError("Couldn't refresh this work order. The details below may be out of date.");
      } else {
        loadedWorkOrderIdRef.current = null;
        setError('Failed to load work order');
      }
    } finally {
      if (requestId !== loadRequestRef.current) return;
      // The route id can change before the next load increments the request
      // ref. Clearing loading here would paint the missing-job error while
      // this callback still belongs to the previous work order.
      if (routeIdRef.current !== id) return;
      setLoading(false);
    }
  }, [id]);
  const loadWorkOrderRef = useRef(loadWorkOrder);
  loadWorkOrderRef.current = loadWorkOrder;

  const retryRefresh = useCallback(async () => {
    setRefreshRetrying(true);
    try {
      await loadWorkOrder();
    } finally {
      setRefreshRetrying(false);
    }
  }, [loadWorkOrder]);

  const scheduleRealtimeRefresh = useCallback(() => {
    if (realtimeRefreshRef.current) return;
    realtimeRefreshRef.current = setTimeout(() => {
      realtimeRefreshRef.current = null;
      // Always refresh the job currently on screen. A timer started on the
      // previous :id must not call that route's loadWorkOrder, which returns
      // without loading the newly opened job.
      void loadWorkOrderRef.current();
    }, 500);
  }, []);

  useWebSocket({
    url: realtimeUrl,
    enabled: Boolean(realtimeUrl),
    onMessage: message => {
      if (message.type === 'connected' || message.type === 'ping') return;
      if (!['work_order_update', 'shop_floor_update', 'dashboard_update'].includes(message.type)) return;
      const messageWorkOrderId = message.data?.work_order_id;
      if (workOrderId && messageWorkOrderId && messageWorkOrderId !== workOrderId) return;
      if (workOrderId && !messageWorkOrderId) return;
      scheduleRealtimeRefresh();
    },
  });

  useEffect(() => {
    setLoading(true);
    setError('');
    setRefreshError(null);
    setLastLoadedAt(null);
    loadedWorkOrderIdRef.current = null;
    setWorkOrder(null);
    setMaterialReqs(null);
    setBlockers([]);
    setNestImportWizardOpen(false);
    setDueDateEditing(false);
    // Same reason as the due-date editor: the route keeps this component
    // mounted across an :id change, so an editor left open would carry the
    // PREVIOUS work order's draft text onto the next one — and Save would write
    // it there. Drafts themselves need no reset; startNotesEdit re-seeds them.
    setNotesEditing(false);
    // The other inline header editors carry a draft the same way (start* re-seeds it).
    setUnitNumberEditing(false);
    setCustomerPoEditing(false);
    setCustomerEditing(false);
    setAssemblyEditing(false);
    assemblyPartsRequestRef.current += 1;
    setAssemblyPartsError(false);
    setFieldConflict(null);
    setWorkOrderDocuments([]);
    setSecondaryErrors({ materials: false, blockers: false, documents: false, documentChoices: false });
    setSecondaryLoading({ materials: true, blockers: true, documents: true, documentChoices: true });
    setSecondaryCheckedAt({ materials: null, blockers: null, documents: null, documentChoices: null });
    setAvailablePdfDocuments([]);
    setDocumentUploadFile(null);
    setDocumentTitle('');
    setDocumentUploadInputKey(key => key + 1);
    setAttachDocumentId('');
    setDocumentError('');
    setSelectedDocumentId(null);
    setPreviewNestId(null);
  }, [workOrderId]);

  useEffect(() => {
    loadWorkOrder();
  }, [loadWorkOrder]);

  useEffect(() => {
    return () => {
      if (realtimeRefreshRef.current) {
        clearTimeout(realtimeRefreshRef.current);
        realtimeRefreshRef.current = null;
      }
    };
  }, [workOrderId]);

  useEffect(() => {
    if (selectedDocumentId && !workOrderDocuments.some(document => document.id === selectedDocumentId)) {
      setSelectedDocumentId(null);
    }
  }, [selectedDocumentId, workOrderDocuments]);

  useEffect(() => {
    const interval = window.setInterval(() => {
      loadWorkOrder();
    }, 30000);

    const refreshWhenVisible = () => {
      if (document.visibilityState === 'visible') {
        loadWorkOrder();
      }
    };

    const refreshOnFocus = () => {
      loadWorkOrder();
    };

    document.addEventListener('visibilitychange', refreshWhenVisible);
    window.addEventListener('focus', refreshOnFocus);

    return () => {
      window.clearInterval(interval);
      document.removeEventListener('visibilitychange', refreshWhenVisible);
      window.removeEventListener('focus', refreshOnFocus);
    };
  }, [loadWorkOrder]);

  useEffect(() => {
    if (!isAdminView) {
      setUserNameById({});
      return;
    }

    let cancelled = false;

    const loadUserDirectory = async () => {
      try {
        const users: User[] = await api.getUsers(true);
        if (cancelled) return;
        const lookup: Record<number, string> = {};
        users.forEach(item => {
          const fullName = `${item.first_name || ''} ${item.last_name || ''}`.trim();
          lookup[item.id] = fullName || item.email || `User #${item.id}`;
        });
        setUserNameById(lookup);
      } catch {
        if (!cancelled) {
          setUserNameById({});
        }
      }
    };

    loadUserDirectory();
    return () => {
      cancelled = true;
    };
  }, [isAdminView]);

  useEffect(() => {
    if (!isAdminView || !workOrder?.work_order_number) {
      setActiveUsersOnWorkOrder([]);
      return;
    }

    let cancelled = false;

    const loadActiveUsers = async () => {
      try {
        const response = await api.getActiveUsers();
        if (cancelled) return;
        const activeUsers: ActiveShopUser[] = Array.isArray(response?.active_users) ? response.active_users : [];
        setActiveUsersOnWorkOrder(activeUsers.filter(entry => entry.work_order_number === workOrder.work_order_number));
      } catch {
        if (!cancelled) {
          setActiveUsersOnWorkOrder([]);
        }
      }
    };

    loadActiveUsers();

    return () => {
      cancelled = true;
    };
  }, [isAdminView, workOrder?.work_order_number, workOrder?.updated_at]);

  // Load the active work centers once the laser card is both manageable and
  // populated — they feed the per-nest reassign selects (laser-first order).
  const hasNestOps = Boolean(workOrder?.operations?.some(op => op.laser_nest));
  useEffect(() => {
    if (!canManageNests || !hasNestOps) return;

    let cancelled = false;

    const loadWorkCenters = async () => {
      try {
        const centers = await api.getWorkCenters(true);
        if (cancelled) return;
        setWorkCenters(sortWorkCentersForLaserDispatch((centers ?? []).filter(wc => wc.is_active)));
      } catch {
        if (!cancelled) setWorkCenters([]);
      }
    };

    loadWorkCenters();
    return () => {
      cancelled = true;
    };
  }, [canManageNests, hasNestOps]);

  const handleRelease = async () => {
    try {
      await api.releaseWorkOrder(workOrder!.id);
      loadWorkOrder();
    } catch (err: any) {
      showToast('error', err.response?.data?.detail || 'Failed to release work order');
    }
  };

  // Release on a laser job with untied nests WARNS first and never refuses (the
  // plan's recommended default; the owner has not ruled). The figure is re-read
  // at click time, whatever the loaded summary shows: a sheet tied since the page
  // loaded is not warned about, and a click before the page's own read resolved
  // (or after it failed) is still checked. A failed click-time read releases
  // anyway, so the warning never becomes a gate.
  const handleReleaseClick = async () => {
    if (canEditMaterialTies) {
      setReleaseChecking(true);
      try {
        const latest = await refreshNestTieSummary();
        if (latest && latest.untied_count > 0) {
          setReleaseWarning(releaseUntiedNestWarning(latest));
          return;
        }
      } finally {
        setReleaseChecking(false);
      }
    }
    await handleRelease();
  };

  const handleConfirmReleaseWithUntied = async () => {
    setReleasing(true);
    try {
      await handleRelease();
    } finally {
      setReleasing(false);
      setReleaseWarning(null);
    }
  };

  // Start a RELEASED work order. Non-optimistic: the status shown is whatever the
  // reload returns. A refusal (409 draft / on hold, 400 not released, 403 role)
  // is shown verbatim, and a state refusal (400 / 404 / 409) re-reads the page:
  // the job's status moved under us (e.g. a supervisor held it), and with
  // realtime pushes off nothing else would refresh the header.
  const handleStart = async () => {
    if (!workOrder || starting) return;
    setStarting(true);
    try {
      const result = await api.startWorkOrder(workOrder.id);
      const message = typeof result?.message === 'string' && result.message ? result.message : 'Work order started';
      showToast('success', message);
      await loadWorkOrder();
    } catch (err: any) {
      const detail = err?.response?.data?.detail;
      showToast('error', typeof detail === 'string' && detail ? detail : 'Failed to start work order');
      if (isStateMovedRefusal(err)) await loadWorkOrder();
    } finally {
      setStarting(false);
    }
  };

  // "Resume Work Order" — lifts a WORK-ORDER hold. The server decides where the
  // job goes back to from its release record and says so in `message`, which is
  // shown verbatim. A DRAFT landing is a `warning`: the call succeeded, but the
  // job is NOT back on the floor until someone releases it — `success` would
  // hide that, `error` would claim a failure that did not happen.
  //
  // On a refusal the toast carries the server's text either way, and then:
  //  - 400 (not on hold) / 404 / 409 (concurrent write): the job moved under the
  //    page — someone else resumed or edited it. Retrying can never succeed, so
  //    close the dialog and re-read, and the header shows the job as it is now.
  //  - anything else (503 audit not saved — nothing changed, safe to retry; 403;
  //    a network error): keep the dialog open beside the action that failed.
  const handleConfirmResume = async () => {
    if (!workOrder || resuming) return;
    setResuming(true);
    try {
      const result = await api.resumeWorkOrder(workOrder.id);
      const message = result?.message || 'Work order resumed';
      showToast(result?.status === 'draft' ? 'warning' : 'success', message);
      setResumeConfirmOpen(false);
      await loadWorkOrder();
    } catch (err: any) {
      const detail = err?.response?.data?.detail;
      showToast('error', typeof detail === 'string' && detail ? detail : 'Failed to resume work order');
      if (isStateMovedRefusal(err)) {
        setResumeConfirmOpen(false);
        await loadWorkOrder();
      }
    } finally {
      setResuming(false);
    }
  };

  // "Hold Work Order" — the existing version-gated PUT (status: on_hold), through
  // the page's one shared writer so the stale-version 409 is handled in one place.
  const handleConfirmReturnToDraft = async () => {
    if (!workOrder || returningToDraft) return;
    setReturningToDraft(true);
    try {
      await saveWorkOrderPatch(
        { status: 'draft' },
        {
          successMessage: `${workOrder.work_order_number} is back in draft. Release it when it is ready for the floor.`,
          failureMessage: 'Failed to return the work order to draft',
          onSuccess: () => setReturnToDraftOpen(false),
        }
      );
    } finally {
      setReturningToDraft(false);
    }
  };

  const handleConfirmHold = async () => {
    if (!workOrder || holding) return;
    setHolding(true);
    try {
      await saveWorkOrderPatch(
        { status: 'on_hold' },
        {
          successMessage: `${workOrder.work_order_number} is on hold. Resume Work Order puts it back on the floor.`,
          failureMessage: 'Failed to put the work order on hold',
          onSuccess: () => setHoldConfirmOpen(false),
        }
      );
    } finally {
      setHolding(false);
    }
  };

  const handleDelete = () => {
    if (!workOrder || deleting) return;
    setDeleteConfirmOpen(true);
  };

  const handleConfirmDelete = async () => {
    if (!workOrder || deleting) return;
    setDeleting(true);
    try {
      await api.deleteWorkOrder(workOrder.id);
      navigate('/work-orders');
    } catch (err: any) {
      showToast('error', err.response?.data?.detail || 'Failed to delete work order');
      setDeleting(false);
      setDeleteConfirmOpen(false);
    }
  };

  // Opening the modal is decoupled from the API call. The header / per-row
  // "Complete" buttons just set the target; the CompleteWorkModal collects the
  // quantities + scrap reason and calls handleCompleteSubmit on confirm. The
  // in-flight guards (`completing` / `completingOpId`) wrap only the API call,
  // not the dialog, so a server-gated completion reflects only what the server
  // returns (non-optimistic).
  const handleComplete = () => {
    if (completing) return;
    setCompleteError(null);
    setCompleteTarget({ kind: 'work_order' });
  };

  const handleCompleteOperation = (operation: WorkOrderOperation) => {
    if (completingOpId === operation.id) return;
    setCompleteError(null);
    setCompleteTarget({ kind: 'operation', operationId: operation.id });
  };

  // The operation the Complete modal is for, read from the CURRENT work order — so a
  // re-read (after a refusal that means the job moved) refreshes every figure the modal
  // reasons with. Null when the target is the work order, or when the operation is no
  // longer on the job (the modal then has nothing to complete and closes).
  const completeOperation =
    completeTarget?.kind === 'operation'
      ? ((workOrder?.operations || []).find(op => op.id === completeTarget.operationId) ?? null)
      : null;

  const handleCompleteSubmit = async (values: CompleteWorkSubmit) => {
    if (!completeTarget) return;
    const { quantityComplete, quantityScrapped, scrapReason, scrapReasonCodeId, overrideReason } = values;
    setCompleteError(null);
    if (completeTarget.kind === 'work_order') {
      setCompleting(true);
      try {
        // Force-complete (owner ruling 1 at the work-order grain): the server
        // bounds the booked quantity by what the floor recorded (override reason
        // to exceed it) and refuses a shortfall the scrap does not cover. A null
        // scrap total leaves the recorded work-order scrap untouched.
        const completeRes: unknown = await api.completeWorkOrder(
          workOrder!.id,
          quantityComplete,
          quantityScrapped,
          scrapReason,
          scrapReasonCodeId,
          overrideReason
        );
        setCompleteTarget(null);
        // Force-complete override summary: an authorized user completed the WO
        // with required step records bypassed (deliberate, audited — the action
        // SUCCEEDED by design, so this is an info notice, never an error).
        const bypassed = extractStepsBypassed(completeRes);
        if (bypassed) {
          showToast('info', stepsBypassedMessage(bypassed));
        }
        loadWorkOrder();
      } catch (err: any) {
        // Server-gated: the verbatim refusal stays INLINE beside the totals the
        // user entered, never a success. (String guard: object details must
        // never reach the renderer.)
        const detail = err.response?.data?.detail;
        setCompleteError(typeof detail === 'string' && detail ? detail : 'Failed to complete work order');
        // The job moved under the modal: re-read it (the refusal stays on screen).
        if (isCompleteStateMovedRefusal(err)) await loadWorkOrder();
      } finally {
        setCompleting(false);
      }
    } else {
      const operation = completeOperation;
      if (!operation) return;
      const operationId = operation.id;
      setCompletingOpId(operationId);
      try {
        const result: OfficeOperationCompleteResult = await api.completeWOOperation(operationId, quantityComplete, {
          quantityScrapped,
          scrapReason,
          scrapReasonCodeId,
          overrideReason,
          acknowledgeOpenEntries: values.acknowledgeOpenEntries,
        });
        setCompleteTarget(null);
        const label = operationLabel(operation);
        if (result?.is_fully_complete === false) {
          // Owner ruling 1: saved, but the operation stays OPEN — a partial
          // result, so the warning tone, never "completed". The "No change"
          // answer wrote nothing at all and says so verbatim.
          const message = typeof result.message === 'string' ? result.message : '';
          if (message.startsWith('No change')) {
            showToast('info', message);
          } else {
            const left = Math.max(0, Number(result.operation?.quantity_unaccounted ?? 0));
            const unit = shortUnitLabel(!!operation.laser_nest, left);
            showToast(
              'warning',
              left > SHORT_EPSILON
                ? `Progress saved — ${label} left open, ${formatShortQuantity(left)} ${unit} not yet accounted for`
                : `Progress saved — ${label} left open`
            );
          }
        } else {
          // An acknowledged short close clocked the operators still on the
          // operation out — say who, because their unreported pieces were not
          // counted.
          const closedNames = joinOperatorNames((result?.closed_time_entries ?? []).map(entry => entry.operator_name));
          if (closedNames) showToast('info', `${label} completed — clocked out ${closedNames}`);
        }
        loadWorkOrder();
      } catch (err: any) {
        // 409 STEPS_INCOMPLETE: required process-sheet steps lack conforming
        // records. The detail is an OBJECT (not a string), so surface the
        // missing labels/serials readably and open the operation's evidence
        // panel so the gaps are visible inline.
        const missing = extractStepsIncomplete(err);
        if (missing) {
          showToast('error', stepsIncompleteMessage(missing));
          setCompleteTarget(null);
          setStepsOpenOpId(operationId);
        } else {
          // Every other refusal (short-count, still-clocked-in, override reason,
          // hold, sequence) stays INLINE and verbatim; the modal offers the
          // follow-up the refusal names.
          const detail = err.response?.data?.detail;
          setCompleteError(typeof detail === 'string' && detail ? detail : 'Failed to complete operation');
          // A refusal that means the job moved (held meanwhile, a stale short or
          // scrap figure, completed elsewhere) re-reads the page; the modal's figures
          // follow, because it renders the operation from the reloaded work order.
          if (isCompleteStateMovedRefusal(err)) await loadWorkOrder();
        }
      } finally {
        setCompletingOpId(null);
      }
    }
  };

  // Supervisor "Correct count": opens the small quantity+reason modal for an
  // operation. Server-gated ⇒ NON-optimistic — the on-screen count never moves
  // locally; success refetches the WO, refusal renders the verbatim `detail`
  // INLINE in the modal.
  const openCorrectModal = (operation: WorkOrderOperation) => {
    setCorrectTarget(operation);
    setCorrectData({ quantity: 1, reason: '' });
    setCorrectError(null);
    setCorrectReopenOffered(false);
  };

  const closeCorrectModal = () => {
    setCorrectTarget(null);
    setCorrectData({ quantity: 1, reason: '' });
    setCorrectError(null);
    setCorrectReopenOffered(false);
  };

  // `reopen` is sent ONLY from the explicit confirm the server's "would leave it
  // short" refusal unlocks — never on a first attempt — so a correction can never
  // reopen a completed operation as a side effect.
  const handleCorrectSubmit = async (reopen = false) => {
    if (!correctTarget || correctingOpId !== null) return;
    const quantity = Number(correctData.quantity || 0);
    const reason = correctData.reason.trim();
    if (quantity <= 0 || !reason) return;
    setCorrectingOpId(correctTarget.id);
    setCorrectError(null);
    try {
      await api.reduceWOOperationProduction(correctTarget.id, {
        quantity_delta: quantity,
        reason,
        source: 'desktop',
        ...(reopen ? { reopen_operation: true } : {}),
      });
      const identity = `operation ${operationNumberText(correctTarget.operation_number, correctTarget.sequence)} ${correctTarget.name}`;
      showToast(
        'success',
        reopen
          ? `Removed ${quantity} from ${identity} and reopened it — it is in progress again`
          : `Removed ${quantity} from ${identity}`
      );
      closeCorrectModal();
      loadWorkOrder();
    } catch (err: any) {
      // Verbatim server refusal, inline (string guard: object details must
      // never reach the renderer).
      const detail = err.response?.data?.detail;
      setCorrectError(typeof detail === 'string' && detail ? detail : 'Failed to correct the completed quantity');
      // Owner ruling 1: the one refusal that names its own way forward. A
      // reopen attempt that is refused again (e.g. a later operation already
      // completed with these units) withdraws the offer.
      setCorrectReopenOffered(!reopen && isReopenRequiredRefusal(detail));
    } finally {
      setCorrectingOpId(null);
    }
  };

  // Called by the import wizard after a successful import. The wizard owns the
  // pick → preview → review → import flow; here we just close it and route to
  // the freshly-created child laser WO. When THIS work order is itself
  // laser_cutting the backend imports onto it directly and returns its own id —
  // navigating to the same route wouldn't remount, so refresh in place instead.
  const handleNestPackageImported = (childWorkOrderId?: number) => {
    setNestImportWizardOpen(false);
    if (childWorkOrderId && childWorkOrderId !== workOrder?.id) {
      navigate(`/work-orders/${childWorkOrderId}`);
    } else {
      loadWorkOrder();
    }
  };

  // --- Shared write for the page's inline work-order field editors ----------
  // Both the due-date pencil and the notes panel patch the same endpoint with
  // the same concurrency policy, so they share one writer: the version is read
  // here (never from a caller's snapshot), and the 409 response is handled in
  // exactly one place. Callers keep their own in-flight flag and their own
  // `onSuccess` so the editor closes before the refetch, preserving the
  // non-optimistic posture — read mode shows server state, never the draft.
  //
  // Returns true only on a committed write, so a caller can leave its dialog up
  // on failure.
  const saveWorkOrderPatch = async (
    patch: Record<string, unknown>,
    options: { successMessage: string; failureMessage: string; onSuccess?: () => void }
  ): Promise<boolean> => {
    if (!workOrder) return false;
    try {
      await api.updateWorkOrder(workOrder.id, { ...patch, version: workOrder.version });
      showToast('success', options.successMessage);
      options.onSuccess?.();
      await loadWorkOrder();
      return true;
    } catch (err: any) {
      const detail = err?.response?.data?.detail;
      showToast('error', typeof detail === 'string' && detail ? detail : options.failureMessage);
      if (err?.response?.status === 409) {
        // Stale version — someone else changed the WO between our last refetch
        // and this write. Refetch so the next attempt carries a fresh version;
        // the editor stays open holding the user's draft so a retry doesn't cost
        // them their typing. The refetch leaves the editor's baseline behind on
        // purpose: if that concurrent change touched a field this editor owns,
        // the retry trips the lost-update guard and asks before overwriting.
        await loadWorkOrder();
      }
      return false;
    }
  };

  // --- Inline due-date edit ------------------------------------------------
  // Same lost-update guard as the notes editor, for the same reason: `version`
  // cannot carry it, because the page refetches on every work_order broadcast
  // and this endpoint emits one. Without the guard, a concurrent reschedule is
  // silently overwritten with a clean 200 — and a due date is a promise date
  // feeding OTD, so losing someone's change is not cosmetic.
  const dueDateServerStamp = workOrder?.due_date ? getCentralDateStamp(workOrder.due_date) : '';

  const startDueDateEdit = () => {
    // getCentralDateStamp passes date-only strings through verbatim and
    // normalizes datetimes to the Central calendar date.
    setDueDateDraft(dueDateServerStamp);
    setDueDateBaseline(dueDateServerStamp);
    setDueDateEditing(true);
  };

  const performDueDateSave = async () => {
    setSavingDueDate(true);
    try {
      await saveWorkOrderPatch(
        { due_date: dueDateDraft || null },
        {
          successMessage: dueDateDraft ? `Due date set to ${formatCentralDate(dueDateDraft)}` : 'Due date cleared',
          failureMessage: 'Failed to update due date',
          onSuccess: () => setDueDateEditing(false),
        }
      );
    } finally {
      setSavingDueDate(false);
    }
  };

  const handleDueDateSave = async () => {
    if (!workOrder || savingDueDate) return;
    if (dueDateServerStamp !== dueDateBaseline) {
      setFieldConflict({
        kind: 'due_date',
        due_date: dueDateServerStamp,
        fields: DUE_DATE_LABEL,
      });
      return;
    }
    await performDueDateSave();
  };

  // --- Inline unit-# edit --------------------------------------------------
  // Unit assignment routinely happens AFTER the work order is raised, so this has
  // to be editable, not create-only. Empty clears it (`|| null`), matching the
  // due-date editor — a unit typed onto the wrong work order has to be removable,
  // not just overwritten, because the badge is on the kiosk and the TV wall.
  const unitNumberServerValue = workOrder?.unit_number ?? '';

  const startUnitNumberEdit = () => {
    setUnitNumberDraft(unitNumberServerValue);
    setUnitNumberBaseline(unitNumberServerValue);
    setUnitNumberEditing(true);
  };

  const performUnitNumberSave = async () => {
    setSavingUnitNumber(true);
    try {
      const next = unitNumberDraft.trim();
      await saveWorkOrderPatch(
        { unit_number: next || null },
        {
          successMessage: next ? `Unit # set to ${next}` : 'Unit # cleared',
          failureMessage: 'Failed to update unit #',
          onSuccess: () => setUnitNumberEditing(false),
        }
      );
    } finally {
      setSavingUnitNumber(false);
    }
  };

  const handleUnitNumberSave = async () => {
    if (!workOrder || savingUnitNumber) return;
    if (unitNumberServerValue !== unitNumberBaseline) {
      setFieldConflict({
        kind: 'unit_number',
        unit_number: unitNumberServerValue,
        fields: UNIT_NUMBER_LABEL,
      });
      return;
    }
    await performUnitNumberSave();
  };

  // --- Inline customer-PO edit ---------------------------------------------
  // The PO often arrives after the work order was raised. Empty clears it
  // (`|| null`), so a PO typed onto the wrong job can be removed, not only
  // overwritten. Suggestions come from the same CustomerPOAutocomplete the
  // create form uses, filtered to this work order's customer.
  const customerPoServerValue = workOrder?.customer_po ?? '';

  const startCustomerPoEdit = () => {
    setCustomerPoDraft(customerPoServerValue);
    setCustomerPoBaseline(customerPoServerValue);
    setCustomerPoEditing(true);
  };

  const performCustomerPoSave = async () => {
    setSavingCustomerPo(true);
    try {
      const next = customerPoDraft.trim();
      await saveWorkOrderPatch(
        { customer_po: next || null },
        {
          successMessage: next ? `Customer PO set to ${next}` : 'Customer PO cleared',
          failureMessage: 'Failed to update customer PO',
          onSuccess: () => setCustomerPoEditing(false),
        }
      );
    } finally {
      setSavingCustomerPo(false);
    }
  };

  const handleCustomerPoSave = async () => {
    if (!workOrder || savingCustomerPo) return;
    if (customerPoServerValue !== customerPoBaseline) {
      setFieldConflict({
        kind: 'customer_po',
        customer_po: customerPoServerValue,
        fields: CUSTOMER_PO_LABEL,
      });
      return;
    }
    await performCustomerPoSave();
  };

  // --- Inline customer edit ------------------------------------------------
  // Picks from the customer master (GET /customers/names), never free text, so a
  // work order's customer always names a real customer record — the same rule the
  // create form enforces. A customer not yet in the list is added on the Customers
  // page first. The PO is left as it is: it is a separate field with its own editor.
  const customerServerValue = workOrder?.customer_name ?? '';

  const startCustomerEdit = () => {
    setCustomerDraft(customerServerValue);
    setCustomerBaseline(customerServerValue);
    setCustomerEditing(true);
    setCustomerNamesError(false);
    api
      .getCustomerNames()
      .then(rows => setCustomerNames(rows.map(row => row.name)))
      .catch(() => setCustomerNamesError(true));
  };

  // The work order's current customer is always an option, even when it is not
  // (or no longer) in the master list — a legacy free-text name must still read as
  // the selection rather than blanking the picker.
  const customerOptions = useMemo(() => {
    const names = new Set(customerNames ?? []);
    if (customerServerValue) names.add(customerServerValue);
    return Array.from(names)
      .sort((a, b) => a.localeCompare(b))
      .map(name => ({ value: name, label: name }));
  }, [customerNames, customerServerValue]);

  const performCustomerSave = async () => {
    setSavingCustomer(true);
    try {
      const next = customerDraft.trim();
      await saveWorkOrderPatch(
        { customer_name: next || null },
        {
          successMessage: next ? `Customer set to ${next}` : 'Customer cleared',
          failureMessage: 'Failed to update customer',
          onSuccess: () => setCustomerEditing(false),
        }
      );
    } finally {
      setSavingCustomer(false);
    }
  };

  const handleCustomerSave = async () => {
    if (!workOrder || savingCustomer) return;
    if (customerServerValue !== customerBaseline) {
      setFieldConflict({
        kind: 'customer_name',
        customer_name: customerServerValue,
        fields: CUSTOMER_LABEL,
      });
      return;
    }
    await performCustomerSave();
  };

  // --- Inline assembly edit on a laser nest work order ---------------------
  // Same picker + save/cancel shape as Customer. Saving calls
  // POST /laser-nests/{id}/unit on one live nest; the server stamps every live
  // nest on the job so the list, detail, floor, and no-assembly worklist agree.
  const assemblyDraftSeed = workOrder?.nest_units?.[0] ? String(workOrder.nest_units[0].part_id) : '';
  const assemblyServerFingerprint = laserAssemblyFingerprint(workOrder);
  const hasLaserAssembly = (workOrder?.nest_units?.length ?? 0) > 0;
  const laserAssemblyNestId = workOrder?.operations?.find(op => op.laser_nest)?.laser_nest?.id ?? null;
  const canEditLaserAssembly =
    canManageNests && workOrder?.work_order_type === 'laser_cutting' && laserAssemblyNestId != null;

  const startAssemblyEdit = () => {
    if (!canEditLaserAssembly) return;
    const requestId = ++assemblyPartsRequestRef.current;
    setAssemblyDraft(assemblyDraftSeed);
    setAssemblyBaseline(assemblyServerFingerprint);
    setAssemblyEditing(true);
    setAssemblyPartsError(false);
    api
      .getParts({ part_type: 'assembly', active_only: true, top_level_only: true, limit: 500 })
      .then(parts => {
        if (requestId !== assemblyPartsRequestRef.current) return;
        setAssemblyParts(parts.map(part => ({ id: part.id, part_number: part.part_number, name: part.name })));
      })
      .catch(() => {
        if (requestId !== assemblyPartsRequestRef.current) return;
        setAssemblyPartsError(true);
      });
  };

  const cancelAssemblyEdit = () => {
    assemblyPartsRequestRef.current += 1;
    setAssemblyEditing(false);
    setAssemblyPartsError(false);
  };

  useEffect(() => {
    if (!parentLinkOpen || !workOrder) return;
    const requestId = ++parentLinkRequestRef.current;
    const linkingWorkOrderId = workOrder.id;
    setParentLinkLoading(true);
    setParentLinkError(false);
    const currentParentId = workOrder.parent_work_order_id ?? null;
    void api
      .getWorkOrders({ eligible_laser_parent_for: linkingWorkOrderId })
      .then(async rows => {
        if (requestId !== parentLinkRequestRef.current) return;
        const options = (Array.isArray(rows) ? rows : []).map(parentAssemblyWorkOrderOption);
        if (currentParentId != null && !options.some(option => option.value === String(currentParentId))) {
          try {
            const currentParent = await api.getWorkOrder(currentParentId);
            if (requestId !== parentLinkRequestRef.current) return;
            options.unshift(parentAssemblyWorkOrderOption(currentParent));
          } catch {
            if (requestId !== parentLinkRequestRef.current) return;
            options.unshift({
              value: String(currentParentId),
              label: `Work order ${currentParentId}`,
            });
          }
        }
        setParentLinkOptions(options);
      })
      .catch(() => {
        if (requestId !== parentLinkRequestRef.current) return;
        // Keep the current parent selectable so a failed list load cannot
        // hide No parent assembly and trap an existing link.
        setParentLinkOptions(
          currentParentId != null
            ? [{ value: String(currentParentId), label: `Work order ${currentParentId}` }]
            : []
        );
        setParentLinkError(true);
      })
      .finally(() => {
        if (requestId !== parentLinkRequestRef.current) return;
        setParentLinkLoading(false);
      });
    return () => {
      parentLinkRequestRef.current += 1;
    };
  }, [parentLinkOpen, workOrder?.id, workOrder?.parent_work_order_id]);

  useEffect(() => {
    if (!assemblyEditing) return;
    // Nest rows already use scroll-mt-32 so a hash jump lands below the sticky
    // top bar and the pinned "left to cut" strip. The Assembly tile needs the
    // same offset: block:'nearest' treats a tile hidden under those bars as
    // already on screen.
    document.getElementById('wo-assembly-tile')?.scrollIntoView?.({ block: 'start', behavior: 'smooth' });
    // Default focus() scrolls the input into view. The ComboBox has no
    // scroll-mt-32, so that scroll can abort the tile's smooth scroll and
    // leave the editor under the sticky top bar and left-to-cut strip.
    document.getElementById('wo-assembly-edit')?.focus({ preventScroll: true });
  }, [assemblyEditing, assemblyPartsError]);

  const assemblyOptions = useMemo(() => {
    const options = assemblyParts.map(part => ({
      value: String(part.id),
      label: `${part.part_number} — ${part.name}`,
    }));
    for (const current of workOrder?.nest_units ?? []) {
      if (!options.some(option => option.value === String(current.part_id))) {
        options.unshift({
          value: String(current.part_id),
          label: `${current.part_number} — ${current.part_name}`,
        });
      }
    }
    return options;
  }, [assemblyParts, workOrder?.nest_units]);

  const performAssemblySave = async () => {
    if (!laserAssemblyNestId) return;
    setSavingAssembly(true);
    try {
      const next = assemblyDraft.trim();
      await api.setLaserNestUnit(laserAssemblyNestId, next ? Number(next) : null);
      showToast(
        'success',
        next ? 'Assembly saved for this laser work order.' : 'Assembly cleared for this laser work order.'
      );
      setAssemblyEditing(false);
      await loadWorkOrder();
    } catch (err: unknown) {
      showToast('error', apiErrorDetail(err, 'The assembly could not be saved.'));
    } finally {
      setSavingAssembly(false);
    }
  };

  const handleAssemblySave = async () => {
    if (!workOrder || savingAssembly) return;
    if (assemblyServerFingerprint !== assemblyBaseline) {
      setFieldConflict({
        kind: 'assembly_unit',
        assembly_unit: assemblyServerFingerprint,
        fields: 'assembly',
      });
      return;
    }
    await performAssemblySave();
  };

  // --- Operation sequencing mode -------------------------------------------
  // `sequential_operations` decides which rule promotes an operation to READY:
  // walk the routing in order (an operation unlocks only once every
  // lower-sequence operation is COMPLETE or SKIPPED, whatever its work center),
  // or run FULLY PARALLEL (OFF, owner decision 2026-11-30: no lower-sequence
  // operation ever blocks, on any work center, and not even when it is ON_HOLD —
  // a held operation stops only itself; to stop the whole job, hold the work
  // order). Parallel is right for the 18-item batch WOs and a brake-and-roll set
  // whose roll operations need not wait on the brake; it is wrong for a routing
  // like the 4-op weld assembly whose build order matters.
  //
  // Absent reads as OFF — parallel is what a work order served without the column
  // actually behaves as, and what migration 081's server_default gives every row
  // that predates it. Do not flip that fallback to `?? true`.
  const sequentialOperations = workOrder?.sequential_operations ?? false;
  // The flag is IGNORED on laser_cutting work orders: nest dispatch
  // (`is_laser_dispatch_work_order`) short-circuits above it at every backend
  // seam and is its own rule — it drops predecessor gating entirely (since
  // 2026-11-30 the same gating as a parallel work order) but ignores the flag's
  // value. So the switch is not rendered there at all; a control that
  // changes a column the server never reads is worse than no control.
  const sequencingApplies = workOrder?.work_order_type !== 'laser_cutting';

  // The lowest-sequence operation that is NOT complete, or `null` when nothing
  // on this work order blocks anything. It is the client-side mirror of the
  // server's out-of-sequence guard: both office operation verbs
  // (`POST /work-orders/operations/{id}/start` and `.../complete`) run the shared
  // `operation_action_gates.operation_blocked_by_predecessors` and refuse 400
  // "Previous operations must be completed first" while a LOWER-sequence
  // operation of the same work order is not COMPLETE. "Some lower-sequence
  // operation is incomplete" is exactly "this operation sits above the lowest
  // incomplete one", so one scan answers it for every row.
  //
  // Without this the page offers Complete on all three weld-cell operations of a
  // sequenced routing — the shape this feature exists for — and the server 400s
  // whichever one the user picks, AFTER they have filled in the quantity/scrap
  // modal. Parallel (OFF), that same call succeeds, so sequencing turns a rare
  // mismatch into the common one.
  //
  // Three boundaries are the server's, not this file's taste:
  //
  //  * SEQUENCED ONLY. A parallel (OFF) work order is deliberately left ungated:
  //    the server's OFF rule never blocks an operation behind a predecessor, so
  //    there is nothing to mirror. (A held work order is refused by the
  //    work-order start gate, which this predecessor mirror does not model.)
  //  * NO WORK-CENTER LOGIC. Under sequencing `work_order_runs_operations_in_parallel`
  //    resolves to False, so a predecessor blocks from EVERY work center, its own
  //    included. A same-cell waiver here would re-open the reported defect.
  //  * LASER IS NEVER BLOCKED. `is_laser_dispatch_work_order` short-circuits above
  //    the flag at every backend seam and drops predecessor gating entirely —
  //    which is what `sequencingApplies` already encodes, so a nest WO carrying a
  //    stored `sequential_operations = true` still gates nothing.
  //
  // Advisory only, like every other capability on this page: the server is still
  // the enforcement, and this never enables a control the server would refuse.
  const lowestIncompleteOperation = useMemo(() => {
    if (!workOrder || !sequencingApplies || !sequentialOperations) return null;
    return workOrder.operations.reduce<WorkOrderOperation | null>(
      (lowest, candidate) =>
        // SKIPPED is finished for the gate (server: FINISHED_OPERATION_STATUSES), so a skipped
        // step never blocks the ones after it.
        isOperationFinished(candidate.status) || (lowest !== null && lowest.sequence <= candidate.sequence)
          ? lowest
          : candidate,
      null
    );
  }, [workOrder, sequencingApplies, sequentialOperations]);

  // NON-OPTIMISTIC, and the refetch inside `saveWorkOrderPatch` is the reason
  // rather than a nicety: turning sequencing ON demotes un-started READY
  // operations back to PENDING server-side, so the Status column sitting beside
  // this switch is stale the instant the write lands. Patching the flag locally
  // would leave three weld operations reading READY under a rule that just
  // unlocked one of them. The switch renders `workOrder.sequential_operations`
  // and nothing else, so a refused write (409 stale version, 403 role) leaves it
  // showing the value the server still holds.
  const handleSequencingToggle = async () => {
    if (!workOrder || savingSequencing || !sequencingApplies || !canEditSequencing) return;
    const next = !sequentialOperations;
    setSavingSequencing(true);
    try {
      await saveWorkOrderPatch(
        { sequential_operations: next },
        {
          successMessage: next
            ? 'Operations now run in sequence — each one unlocks when the previous is complete'
            : 'Operations can now run in any order',
          failureMessage: 'Failed to change operation sequencing',
        }
      );
    } finally {
      setSavingSequencing(false);
    }
  };

  // --- Inline notes / special-instructions edit ----------------------------
  // Compared against the server values (not a snapshot taken at open) so that a
  // draft typed back to the saved text stops counting as dirty.
  // Trimmed on both sides because the save writes trimmed text: a trailing space
  // typed into a saved note is not an unsaved change, and prompting to discard
  // one (or writing a byte-identical value that still bumps `version` and costs
  // an audit row) would be noise.
  const notesDirty =
    notesEditing &&
    (notesDraft.trim() !== (workOrder?.notes ?? '').trim() ||
      instructionsDraft.trim() !== (workOrder?.special_instructions ?? '').trim());
  const { confirmDiscard: confirmDiscardNotes } = useUnsavedChanges(
    notesDirty,
    'You have unsaved note changes. Discard them?'
  );
  // Only reachable for a value that was already over the cap when it arrived
  // (maxLength stops the user typing past it), but it turns that into a legible
  // refusal instead of a raw 422 from the server's max_length validator.
  const notesTooLong = notesDraft.length > WO_NOTE_MAX_LENGTH;
  const instructionsTooLong = instructionsDraft.length > WO_NOTE_MAX_LENGTH;

  const startNotesEdit = () => {
    const notes = workOrder?.notes ?? '';
    const instructions = workOrder?.special_instructions ?? '';
    setNotesDraft(notes);
    setInstructionsDraft(instructions);
    setNotesBaseline({ notes, special_instructions: instructions });
    setNotesEditing(true);
  };

  const cancelNotesEdit = () => {
    if (!confirmDiscardNotes()) return;
    setNotesEditing(false);
  };

  // The write itself. Reached either straight from Save (no conflict) or from
  // the lost-update dialog's Replace — the two entry points share it so the
  // null-on-empty rule can't drift between them.
  const performNotesSave = async () => {
    setSavingNotes(true);
    try {
      await saveWorkOrderPatch(
        {
          // An emptied field is sent as null, not '': "cleared" should read as
          // absent everywhere downstream (traveler print, kiosk, notifications),
          // not as a present-but-blank note.
          notes: notesDraft.trim() || null,
          special_instructions: instructionsDraft.trim() || null,
        },
        {
          successMessage: 'Notes updated',
          failureMessage: 'Failed to update notes',
          onSuccess: () => setNotesEditing(false),
        }
      );
    } finally {
      setSavingNotes(false);
    }
  };

  const handleNotesSave = async () => {
    if (!workOrder || savingNotes || notesTooLong || instructionsTooLong) return;

    // Lost-update guard — see the notesBaseline comment in the state block for
    // why `version` cannot carry this. Compare what the server holds NOW against
    // what it held when the editor opened, and refuse a save that would
    // overwrite someone else's words, putting the choice in front of the user
    // instead. Replacing their note stays allowed — as a decision, not an
    // accident. Deliberately keyed on the note TEXT, not on `version`: the
    // WorkOrder row maps version_id_col, so every operation completion bumps it
    // and a version-keyed check would make notes unsavable on any live job.
    //
    // Scope, precisely: this is refetch-then-compare, so it catches a concurrent
    // edit the page has ALREADY pulled in. One landing between the last refetch
    // and this click still gets through to the server — the optimistic-lock 409
    // is the net for that window, and saveWorkOrderPatch leaves the baseline
    // behind on a 409 on purpose so the retry lands here and asks.
    const serverNotes = workOrder.notes ?? '';
    const serverInstructions = workOrder.special_instructions ?? '';
    if (
      serverNotes.trim() !== notesBaseline.notes.trim() ||
      serverInstructions.trim() !== notesBaseline.special_instructions.trim()
    ) {
      setFieldConflict({
        kind: 'notes',
        notes: serverNotes,
        special_instructions: serverInstructions,
        fields: describeChangedFields(
          { [NOTES_LABEL]: serverNotes, [INSTRUCTIONS_LABEL]: serverInstructions },
          { [NOTES_LABEL]: notesBaseline.notes, [INSTRUCTIONS_LABEL]: notesBaseline.special_instructions },
          NOTES_LABEL
        ),
      });
      return;
    }

    await performNotesSave();
  };

  // Which editor's in-flight flag this dialog should reflect. Scoped to the kind
  // that RAISED the conflict, never `savingNotes || savingDueDate`: both editors
  // can be open at once, `pending` disables Confirm AND Cancel and refuses
  // backdrop/Escape, so an unrelated save in flight on the other editor would
  // freeze this dialog — spinner running for work it isn't doing.
  const conflictPending =
    fieldConflict?.kind === 'due_date'
      ? savingDueDate
      : fieldConflict?.kind === 'unit_number'
        ? savingUnitNumber
        : fieldConflict?.kind === 'customer_po'
          ? savingCustomerPo
          : fieldConflict?.kind === 'customer_name'
            ? savingCustomer
            : fieldConflict?.kind === 'assembly_unit'
              ? savingAssembly
              : savingNotes;

  // Confirmed overwrite, for whichever editor raised the conflict. Adopting the
  // server's value as the new baseline is what makes this confirmation cover
  // exactly the change we showed them, so a retry after a FAILED write doesn't
  // re-ask about a change already approved. It is not a promise that a third
  // edit can't slip in: one landing while this dialog is open is refetched (so
  // `version` is fresh and there is no 409) and this Replace overwrites it
  // unasked. Closing that would mean re-comparing at click time and re-opening
  // the dialog with the newer value.
  const handleConflictReplace = async () => {
    if (!fieldConflict || conflictPending) return;
    if (fieldConflict.kind === 'notes') {
      setNotesBaseline({
        notes: fieldConflict.notes,
        special_instructions: fieldConflict.special_instructions,
      });
      await performNotesSave();
    } else if (fieldConflict.kind === 'due_date') {
      setDueDateBaseline(fieldConflict.due_date);
      await performDueDateSave();
    } else if (fieldConflict.kind === 'unit_number') {
      setUnitNumberBaseline(fieldConflict.unit_number);
      await performUnitNumberSave();
    } else if (fieldConflict.kind === 'customer_po') {
      setCustomerPoBaseline(fieldConflict.customer_po);
      await performCustomerPoSave();
    } else if (fieldConflict.kind === 'customer_name') {
      setCustomerBaseline(fieldConflict.customer_name);
      await performCustomerSave();
    } else if (fieldConflict.kind === 'assembly_unit') {
      setAssemblyBaseline(fieldConflict.assembly_unit);
      await performAssemblySave();
    }
    // Closed either way. On success the editor is gone; on failure the error
    // toast carries the reason and the editor is still open holding the draft,
    // so a retry from Save re-runs the guard against the adopted baseline.
    setFieldConflict(null);
  };

  // --- Per-nest work-center reassign ---------------------------------------
  // Server-gated (refused while the op is in progress) ⇒ NON-optimistic: the
  // select stays on the op's current WC until the refetch confirms the move,
  // and a refusal surfaces the server's verbatim detail.
  const handleReassignNestWorkCenter = async (operation: WorkOrderOperation, nextWorkCenterId: number) => {
    if (!nextWorkCenterId || nextWorkCenterId === operation.work_center_id) return;
    setReassigningOpId(operation.id);
    try {
      await api.updateOperation(operation.id, {
        work_center_id: nextWorkCenterId,
        version: operation.version,
      });
      const target = workCenters.find(wc => wc.id === nextWorkCenterId);
      showToast(
        'success',
        `${operationLabel(operation)} moved to ${target ? target.name || target.code : `work center #${nextWorkCenterId}`}`
      );
      await loadWorkOrder();
    } catch (err: any) {
      const detail = err?.response?.data?.detail;
      showToast('error', typeof detail === 'string' && detail ? detail : 'Failed to reassign work center');
    } finally {
      setReassigningOpId(null);
    }
  };

  const handleUploadWorkOrderPdf = async (event: React.FormEvent) => {
    event.preventDefault();
    if (!canAttachWorkOrderPdf || !workOrder || !documentUploadFile) return;

    const isPdfFile =
      documentUploadFile.type === 'application/pdf' || documentUploadFile.name.toLowerCase().endsWith('.pdf');
    if (!isPdfFile) {
      setDocumentError('Only PDF files can be attached to the work order preview.');
      return;
    }

    setDocumentBusy(true);
    setDocumentError('');
    try {
      const formData = new FormData();
      formData.append('file', documentUploadFile);
      formData.append('title', documentTitle.trim() || documentUploadFile.name.replace(/\.pdf$/i, ''));
      formData.append('document_type', 'drawing');
      formData.append('revision', 'A');
      formData.append('work_order_id', String(workOrder.id));
      await api.uploadDocument(formData);
      setDocumentUploadFile(null);
      setDocumentTitle('');
      setDocumentUploadInputKey(key => key + 1);
      await loadWorkOrder();
    } catch (err: any) {
      setDocumentError(err.response?.data?.detail || 'Failed to upload work order PDF');
    } finally {
      setDocumentBusy(false);
    }
  };

  const handleAttachExistingPdf = async (event: React.FormEvent) => {
    event.preventDefault();
    if (!canAttachWorkOrderPdf || !workOrder || !attachDocumentId) return;

    setDocumentBusy(true);
    setDocumentError('');
    try {
      await api.attachDocumentToWorkOrder(Number(attachDocumentId), workOrder.id);
      setAttachDocumentId('');
      await loadWorkOrder();
    } catch (err: any) {
      setDocumentError(err.response?.data?.detail || 'Failed to attach PDF to work order');
    } finally {
      setDocumentBusy(false);
    }
  };

  const handleCreateBlocker = async (event: React.FormEvent) => {
    event.preventDefault();
    if (!workOrder) return;

    setSubmittingBlocker(true);
    try {
      await api.createWorkOrderBlocker(workOrder.id, {
        operation_id: blockerForm.operation_id ? Number(blockerForm.operation_id) : undefined,
        category: blockerForm.category,
        severity: blockerForm.severity,
        note: blockerForm.note.trim() || undefined,
        put_operation_on_hold: true,
      });
      setBlockerForm({ operation_id: '', category: 'material_missing', severity: 'high', note: '' });
      await loadWorkOrder();
    } catch (err: any) {
      showToast('error', err.response?.data?.detail || 'Failed to report blocker');
    } finally {
      setSubmittingBlocker(false);
    }
  };

  /**
   * RESOLVE A BLOCKER -- and say what that did to the OPERATION.
   *
   * The bug this closes: resolving a blocker fired an unconditional green
   * "Resolved blocker" toast. An owner cleared a blocker on a held laser nest,
   * read the green toast, and the operation was still ON_HOLD -- because a second
   * blocker still named it and the server withheld the resume. The 200 could not
   * express that, so the page could not either.
   *
   * It can now: `operation_outcome` on the response accounts for the operation.
   * Two of its three states earn `warning` -- the repo's documented "succeeded but
   * did not do everything asked" variant:
   *
   * 1. `operation_still_held` -- a resume was OWED and withheld. The blocker IS
   *    closed (green would not be a lie about the blocker), but the job is still
   *    stopped, which is the thing the person actually came here to change.
   * 2. resumed but `operation_status === 'pending'` -- the hold really lifted, and
   *    the job still did not return to the dispatch board or the kiosk (both
   *    surface READY work only). "Resolved" alone sends the shop looking for a
   *    card that is not going to appear.
   *
   * `warning`, never `error`: the write SUCCEEDED. Claiming a failure would send
   * someone hunting for a blocker that is, in fact, closed.
   *
   * The JUDGEMENT comes from the shared `resolveBlockerOutcome`, not from
   * re-reading `operation_still_held` here -- the same discipline `clearHoldOutcome`
   * enforces across the three screens that clear a hold. THE WORDS ARE SHARED TOO:
   * `stillHeldSentence` and `offTheBoardSentence` live beside those verdicts in
   * heldOperations.ts, and the second of them is the very sentence Clear Hold
   * prints two handlers below -- one server fact, one explanation. Both shortfalls
   * compose into ONE toast: two toasts for one click read as two things going
   * wrong.
   *
   * A blocker that never held anything (no operation, or an operation that was not
   * on hold) reports `fellShort: false` and keeps the plain success toast. Warning
   * there would be a new kind of dishonesty, not a fix.
   *
   * Non-optimistic throughout, as before: the shared InputDialog stays open and
   * pending until the server answers, and closes only on success.
   */
  const handleResolveBlocker = async (note: string) => {
    const blocker = resolveBlockerTarget;
    if (!blocker || resolvingBlockerId !== null) return;
    setResolvingBlockerId(blocker.id);
    try {
      const result = await api.resolveWorkOrderBlocker(blocker.id, note);
      await loadWorkOrder();
      setResolveBlockerTarget(null);

      const { stillHeld, landedPending, openBlockers: open, withheldReason, fellShort } = resolveBlockerOutcome(result);
      if (!fellShort) {
        showToast('success', `Resolved blocker "${blocker.title}"`);
        return;
      }
      // Both sentences come from the shared vocabulary, not from prose typed
      // here: `stillHeldSentence` is the one exhaustive reader of the server's
      // closed reason list, and `offTheBoardSentence` is the SAME explanation
      // Clear Hold prints two handlers below. One rule, one place -- a second
      // copy is how one page ends up describing one server answer two ways.
      //
      // A LIST, though the two are mutually exclusive today: `operation_still_held`
      // means the row is ON_HOLD after the call and `landedPending` requires a
      // resume to have happened, so the server cannot report both. Collecting them
      // means a server that someday can is reported in full rather than having one
      // half silently dropped -- the failure mode this whole change exists to end.
      const shortfalls: string[] = [];
      if (stillHeld) shortfalls.push(stillHeldSentence(withheldReason, open));
      if (landedPending) shortfalls.push(offTheBoardSentence('The hold cleared, but the job'));
      showToast('warning', `Resolved blocker "${blocker.title}". ${shortfalls.join(' ')}`);
    } catch (err: any) {
      showToast('error', err.response?.data?.detail || 'Failed to resolve blocker');
    } finally {
      setResolvingBlockerId(null);
    }
  };

  /**
   * CLEAR HOLD -- the office lift of an ON_HOLD operation.
   *
   * The bug this closes: this page had no control that cleared a hold at all
   * (`resumeOperation` had zero call sites here), so an owner who held a nest
   * could only get it back by walking to a kiosk. The three existing call sites
   * are all shop-floor screens.
   *
   * NON-OPTIMISTIC, per the app convention for a server-GATED action: nothing
   * moves until `loadWorkOrder()` returns, and a refusal renders the server's
   * `detail` verbatim.
   *
   * THE RESPONSE IS BOUND, AND THAT IS THE POINT. `PUT /shop-floor/operations/
   * {id}/resume` returns two facts a green toast would bury:
   *
   * 1. `open_blockers` -- resuming does NOT resolve the blocker that caused the
   *    hold; the endpoint returns whatever is still open precisely so operation
   *    status and blocker status cannot silently diverge. Swallowing it lets a
   *    live quality stop read as cleared.
   * 2. `status === "pending"` -- resume RESTORES, it does not release. An
   *    operation with no labor evidence is floored at PENDING and lifted to
   *    READY only by the server's own promotion rule, so a hold placed on a
   *    PENDING op (or on one whose WO is still DRAFT, or whose predecessor is
   *    incomplete) comes back PENDING and stays off the board -- the dispatch
   *    board and the kiosk surface READY work only. "Resumed" there sends the
   *    shop looking for a card that is never going to appear.
   *
   * Either one earns the `warning` variant -- the repo's documented "succeeded
   * but did not do everything asked" case. BOTH at once compose into ONE toast:
   * two stacked toasts about one click read as two failures.
   *
   * Cancelled nests use the separate Restore nest action. The resume endpoint
   * still refuses cancellation races and older responses without the marker.
   */
  const handleConfirmClearHold = async () => {
    const op = clearHoldTarget;
    if (!op || !workOrder || clearingHoldOpId !== null) return;
    setClearingHoldOpId(op.id);
    try {
      const result = await api.resumeOperation(op.id);
      await loadWorkOrder();
      setClearHoldTarget(null);

      const label = `${workOrder.work_order_number} \u00b7 ${operationLabel(op)}`;
      // The success-vs-warning JUDGEMENT comes from the shared `clearHoldOutcome`
      // (heldOperations.ts), the same one the two shop-floor screens use; only the
      // WORDING below is office-specific. Re-deriving `status === 'pending'` here
      // is how three screens end up disagreeing about one server answer.
      const { landedPending, openBlockers: open, fellShort } = clearHoldOutcome(result);
      const shortfalls: string[] = [];
      // `offTheBoardSentence` is shared with the resolve-a-blocker handler above:
      // both verbs can leave a resume floored at PENDING, and that is ONE fact
      // about the server, so it is worded in ONE place. The subject is the only
      // difference the two call sites earn -- this toast has already named the
      // operation, so it can say "It".
      if (landedPending) shortfalls.push(offTheBoardSentence());
      if (open.length > 0) {
        shortfalls.push(
          `${open.length === 1 ? 'A blocker is' : `${open.length} blockers are`} still open ` +
            `(${namedOpenBlockers(open)}). Clearing a hold does not close a blocker \u2014 ` +
            'a supervisor or manager closes it in the Blockers panel.'
        );
      }
      if (fellShort) {
        showToast('warning', `${label}: hold cleared. ${shortfalls.join(' ')}`);
      } else {
        showToast('success', `${label}: hold cleared.`);
      }
    } catch (err: any) {
      showToast('error', err.response?.data?.detail || 'Failed to clear the hold');
    } finally {
      setClearingHoldOpId(null);
    }
  };

  // --- Manual laser nest handlers -----------------------------------------
  const openAddNestModal = () => {
    setNestModalTarget(null);
    // A nest being CREATED has no operation yet — the modal ties on the
    // operation the create returns, not on one passed in here.
    setNestModalOperationId(undefined);
    setNestActionError('');
    setNestModalOpen(true);
  };

  const openEditNestModal = (nest: LaserNestInfo, operationId?: number) => {
    setNestModalTarget(nest);
    setNestModalOperationId(operationId);
    setNestActionError('');
    setNestModalOpen(true);
  };

  // The modal calls this on every successful save. On a partial create (nest
  // persisted but its PDF failed to attach) it passes a non-fatal warning we
  // surface in the nest-action banner so the operator knows to retry via the
  // per-nest "Attach PDF" action.
  const handleNestSaved = async (warning?: string) => {
    setNestActionError(warning || '');
    // The nest modal's edit path can create/update/cancel the tie on the nest's
    // operation, and a tie write does NOT bump `work_orders.updated_at` — so the
    // WO refetch below is not enough to refresh MaterialTiesPanel. Bump its own
    // freshness seam, exactly like the OperationMaterialTieModal wiring.
    setTieRefreshToken(token => token + 1);
    await loadWorkOrder();
  };

  const handleDeleteNest = (nest: LaserNestInfo) => {
    if (nestActionId !== null) return;
    setDeleteNestTarget(nest);
  };

  // --- Nest replacement (migration 138) -----------------------------------
  const openReplaceNest = (nest: LaserNestInfo, operation: WorkOrderOperation) => {
    setNestActionError('');
    setReplaceNestTarget({
      kind: 'work_order',
      laserNestId: nest.id,
      completedRuns: Number(nest.completed_runs || 0),
      operationStatus: operation.status,
      nest: {
        cnc_number: nest.cnc_number ?? null,
        nest_name: nest.nest_name,
        planned_runs: Number(nest.planned_runs || 0),
        material: nest.material ?? null,
        thickness: nest.thickness ?? null,
        sheet_size: nest.sheet_size ?? null,
        revision: nest.revision,
        has_document: nest.has_document,
        document_file_name: nest.document_file_name,
      },
    });
  };

  // The dialog already toasted (success, or a warning carrying the server's
  // warnings). Server-gated: the page shows the new nest only after the re-read.
  const handleNestReplaced = async (outcome: ReplaceNestOutcome) => {
    setReplaceNestTarget(null);
    if (previewNestId !== null) setPreviewNestId(null);
    await loadWorkOrder();
    if (outcome.kind === 'work_order' && outcome.result.matching_templates.length > 0) {
      setTemplateFollowUp({ revision: outcome.result.revision, templates: outcome.result.matching_templates });
    }
  };

  const handleConfirmRestoreNest = async () => {
    const op = restoreNestTarget;
    if (op?.cancelled_nest_id == null || nestActionId !== null) return;
    setNestActionId(op.cancelled_nest_id);
    try {
      const result = await api.restoreLaserNest(op.cancelled_nest_id);
      await loadWorkOrder();
      setRestoreNestTarget(null);
      const held = result.operation_status === 'on_hold';
      const pending = result.operation_status === 'pending';
      showToast(
        held || pending ? 'warning' : 'success',
        `${operationLabel(op)}: nest restored.` +
          (held
            ? ' An open blocker keeps it on hold; review the Blockers panel.'
            : pending
              ? ' It is pending and will appear on the board once eligible.'
              : ' It is available to run.')
      );
    } catch (err: any) {
      showToast('error', err.response?.data?.detail || 'Failed to restore the nest');
    } finally {
      setNestActionId(null);
    }
  };

  const handleConfirmHoldNest = async () => {
    const op = holdNestTarget;
    if (!op?.laser_nest || holdingNestOpId !== null) return;
    setHoldingNestOpId(op.id);
    try {
      await api.holdOperation(op.id, { source: 'desktop' });
      await loadWorkOrder();
      setHoldNestTarget(null);
      showToast('info', `${operationLabel(op)}: nest on hold. Use Clear hold to make it available again.`);
    } catch (err: any) {
      showToast('error', err.response?.data?.detail || 'Failed to put the nest on hold');
    } finally {
      setHoldingNestOpId(null);
    }
  };

  const handleConfirmDeleteNest = async () => {
    const nest = deleteNestTarget;
    if (!nest || nestActionId !== null) return;
    setNestActionId(nest.id);
    setNestActionError('');
    try {
      await api.deleteLaserNest(nest.id);
      if (previewNestId === nest.id) setPreviewNestId(null);
      await loadWorkOrder();
    } catch (err: any) {
      setNestActionError(err?.response?.data?.detail || 'Failed to delete laser nest');
    } finally {
      setNestActionId(null);
      setDeleteNestTarget(null);
    }
  };

  const handleDetachNestPdf = async (nest: LaserNestInfo) => {
    setNestActionId(nest.id);
    setNestActionError('');
    try {
      await api.detachLaserNestDocument(nest.id);
      if (previewNestId === nest.id) setPreviewNestId(null);
      await loadWorkOrder();
    } catch (err: any) {
      setNestActionError(err?.response?.data?.detail || 'Failed to detach PDF');
    } finally {
      setNestActionId(null);
    }
  };

  // Trigger the hidden file input for the nest whose "Attach PDF" was clicked.
  const promptAttachNestPdf = (nestId: number) => {
    if (!canPublish) return;
    setNestAttachTargetId(nestId);
    setNestActionError('');
    nestAttachInputRef.current?.click();
  };

  const handleNestAttachFileChange = async (event: React.ChangeEvent<HTMLInputElement>) => {
    if (!canPublish) return;
    const file = event.target.files?.[0] || null;
    const targetId = nestAttachTargetId;
    // Reset the input so re-selecting the same file fires onChange again.
    event.target.value = '';
    if (!file || !targetId || !workOrder) return;

    const isPdf = file.type === 'application/pdf' || file.name.toLowerCase().endsWith('.pdf');
    if (!isPdf) {
      setNestActionError('Only PDF files can be attached to a laser nest.');
      return;
    }

    setNestActionId(targetId);
    setNestActionError('');
    try {
      const formData = new FormData();
      formData.append('file', file);
      formData.append('title', file.name.replace(/\.pdf$/i, ''));
      formData.append('document_type', 'drawing');
      formData.append('revision', 'A');
      formData.append('work_order_id', String(workOrder.id));
      const uploaded = await api.uploadDocument(formData);
      await api.attachLaserNestDocument(targetId, uploaded.id);
      await loadWorkOrder();
    } catch (err: any) {
      setNestActionError(err?.response?.data?.detail || 'Failed to attach PDF');
    } finally {
      setNestActionId(null);
      setNestAttachTargetId(null);
    }
  };

  // Laser nests surface per-operation on the WorkOrderResponse; collect them
  // (with their operation context) for the left-to-cut strip and the nest list.
  // Memoized on the operations array so a re-render that did not reload the work
  // order (the poll, a focus refresh) hands both the same entries.
  const workOrderOperations = workOrder?.operations;
  const laserNests = useMemo(
    () =>
      (workOrderOperations || [])
        .filter((op): op is WorkOrderOperation & { laser_nest: LaserNestInfo } => Boolean(op.laser_nest))
        .map(op => ({ operation: op, nest: op.laser_nest })),
    [workOrderOperations]
  );

  useEffect(() => {
    setHighlightedNestId(null);
    setHighlightedOperationId(null);
    setNestRevealNonce(0);
  }, [id]);

  const jumpToWorkOrderMatch = useCallback(
    (match: WorkOrderJumpMatch) => {
      setHighlightedOperationId(match.operationId);
      setHighlightedNestId(match.nestId);
      const targetId = match.nestId != null ? `nest-${match.nestId}` : `operation-${match.operationId}`;
      if (match.nestId != null) {
        setNestRevealNonce(nonce => nonce + 1);
        navigate(
          { pathname: location.pathname, search: location.search, hash: `#nest-${match.nestId}` },
          { replace: true, preventScrollReset: true }
        );
      }
      const scrollToTarget = () => {
        const el = document.getElementById(targetId);
        if (el && typeof el.scrollIntoView === 'function') el.scrollIntoView({ block: 'nearest' });
      };
      scrollToTarget();
      window.setTimeout(scrollToTarget, 0);
      window.setTimeout(scrollToTarget, 50);
    },
    [location.pathname, location.search, navigate]
  );

  const clearJumpHighlight = useCallback(() => {
    setHighlightedNestId(null);
    setHighlightedOperationId(null);
  }, []);

  if (loading) {
    return (
      <>
        <SkeletonDetail />
        <p className="sr-only" role="status">
          Loading work order
        </p>
      </>
    );
  }

  if (error || !workOrder) {
    return (
      <ErrorState
        title="Couldn't load work order"
        message={error || 'Work order not found'}
        onRetry={() => {
          setLoading(true);
          loadWorkOrder();
        }}
      />
    );
  }

  const operationProgress = getDetailWorkOrderProgress(workOrder);
  const selectedDocument = workOrderDocuments.find(document => document.id === selectedDocumentId) || null;
  const previewNest = laserNests.find(({ nest }) => nest.id === previewNestId && nest.has_document)?.nest;
  const historyNest = laserNests.find(({ nest }) => nest.id === historyNestId)?.nest;
  // A nest on a finished job, or whose operation is complete, is the record of what
  // was cut: the server refuses its replacement 409, so it is not offered.
  const nestReplaceableWorkOrder = !['complete', 'closed', 'cancelled'].includes(workOrder.status);
  // The Laser Nest Package card renders the full per-nest detail (material,
  // thickness, sheet, runs, PDF actions) on every WO type — on laser_cutting
  // WOs (child or standalone) the import/manual endpoints operate on the WO
  // directly, so the card is the re-import / manual-add surface there too.
  // When nests exist we de-dup: the Operations table cell collapses to a
  // compact identifier that opens the nest PDF (or, with none attached,
  // cross-links to the panel by stable nest id), rather than repeating the
  // same fields.
  const nestPanelShown = laserNests.length > 0;

  // Parent crumb resolved from the shared route source (keeps label/href in sync
  // with the sidebar + top-bar title); falls back to the Work Orders list.
  const woParent = getBreadcrumbParent('/work-orders/0') ?? { label: 'Work Orders', href: '/work-orders' };

  // ---- Operations section: ONE source for both layouts ----------------------
  // The desktop table and the card list (below `lg`) both render from these
  // views and render functions. In particular the action buttons are server-gated
  // and mirror the server's refusals, so they exist exactly once
  // (`renderOperationActions`) -- a layout can restyle them, never re-decide them.
  const operationViews = buildOperationViews(workOrder.operations, workOrder, lowestIncompleteOperation);

  const operationActorName = (userId?: number | null) => (userId ? userNameById[userId] || `User #${userId}` : '-');

  // The Part column earns its width only when some operation is for a component part
  // (a nest-only or single-part routing would show a column of dashes).
  const showOperationPartColumn = workOrder.operations.some(o => Boolean(o.component_part_number));
  const showOperationWorkCenterColumn = workOrder.work_order_type === 'batch_pool';
  const operationTableColumnCount =
    6 + (showOperationPartColumn ? 1 : 0) + (showOperationWorkCenterColumn ? 1 : 0) + (isAdminView ? 2 : 0);

  const renderOperationStatusPill = ({ op, cancelledNest }: OperationRowView) => (
    <span className={`inline-flex px-2 py-1 rounded-full text-xs font-medium capitalize ${statusColor(op.status)}`}>
      {cancelledNest ? 'Nest cancelled' : op.status.replace('_', ' ')}
    </span>
  );

  const renderInspectionControl = ({ op, cancelledNest }: OperationRowView) =>
    op.requires_inspection || op.inspection_complete ? (
      <InspectionSignOffControl
        operationId={op.id}
        operationLabel={`${operationLabel(op)} — ${op.name}`}
        requiresInspection={Boolean(op.requires_inspection)}
        inspectionComplete={Boolean(op.inspection_complete)}
        inspectionType={op.inspection_type}
        /* A cancelled nest keeps its chip but is not signable, and
           neither is a skipped step: it never ran, so there is no
           work to inspect. Restore it first. */
        canSignOff={canSignOff && !cancelledNest && op.status !== 'skipped'}
        onSignedOff={() => loadWorkOrder()}
      />
    ) : null;

  // Owner ruling 1: what a Complete must still account for (good + scrap) on an
  // open operation with progress. On a sequenced routing an operation left open
  // short holds every later one, so the shortfall is shown where the count is.
  // The id is what the Complete button's aria-describedby points at.
  const renderUnaccountedChip = ({ op, unaccountedChip }: OperationRowView) =>
    unaccountedChip > SHORT_EPSILON ? (
      <span
        id={`op-unaccounted-${op.id}`}
        data-testid={`op-unaccounted-${op.id}`}
        className="mt-1 inline-flex rounded-sm border border-fd-amber/50 bg-fd-amber/10 px-1.5 py-0.5 text-xs font-medium tabular-nums text-fd-amber"
        title="Received units recorded neither good nor scrapped. Completing needs them counted or reported as scrap with a reason."
      >
        {formatShortQuantity(unaccountedChip)} unaccounted
      </span>
    ) : null;

  // WHY IT IS HELD -- disclosed on the row, BEFORE anyone clicks Clear Hold.
  // Reason and attribution render on their own terms: a bare hold (mis-tap at
  // the kiosk -- no note, category OTHER) files no blocker, so it has a holder and
  // no reason, and gating one on the other would make exactly that case read as
  // anonymous AND reasonless. Free text is read straight off note/title: this
  // response withholds nothing, and `has_note` is not sent.
  const renderOperationNotices = ({ op, cancelledNest, holdSummary }: OperationRowView) => (
    <>
      {op.status === 'skipped' && (
        <div
          className="mt-2 min-w-[14rem] rounded-sm border border-fd-line bg-slate-900/50 px-2 py-1.5 text-xs text-slate-300"
          data-testid={`op-skipped-${op.id}`}
        >
          <div className="font-semibold uppercase tracking-wide text-slate-400">Skipped</div>
          <p className="mt-1">{op.skip_reason || 'No reason recorded'}</p>
          <div className="mt-1 text-slate-500">
            {op.skipped_by_name
              ? op.skipped_by_name
              : op.skipped_by != null
                ? op.skipped_by === user?.id
                  ? 'You'
                  : userNameById[op.skipped_by] || `User #${op.skipped_by}`
                : 'Who skipped it was not recorded'}
            {op.skipped_at ? ` · ${formatDateTimeCT(op.skipped_at)}` : ''}
          </div>
        </div>
      )}
      {cancelledNest && (
        <p className="mt-2 text-xs text-amber-300">
          This nest was cancelled. Restore it to return its planned runs to this work order.
        </p>
      )}
      {holdSummary && (
        <div className="mt-2 rounded-sm border border-amber-500/40 bg-amber-500/10 px-2 py-1.5 text-xs">
          <div className="flex flex-wrap items-center gap-1.5 font-semibold text-amber-300">
            <ExclamationTriangleIcon className="h-4 w-4 flex-shrink-0" aria-hidden="true" />
            <span>{holdSummary.headline ?? 'On hold — reason not recorded'}</span>
          </div>
          {holdSummary.title && <div className="mt-1 text-amber-100">{holdSummary.title}</div>}
          {holdSummary.note && <p className="mt-1 text-amber-100">{holdSummary.note}</p>}
          <div className="mt-1 text-amber-200/70">
            {holdSummary.attribution ?? 'Who placed the hold was not recorded'}
          </div>
        </div>
      )}
    </>
  );

  // The operation's action buttons -- the ONLY copy, shared by the table's Actions
  // cell and the card's actions row. `layout` changes styling alone (a phone-sized
  // hit area on cards); which buttons appear, and when they are disabled, is
  // decided here once. Every one is server-gated and non-optimistic.
  const renderOperationActions = (
    { op, cancelledNest, sequenceBlockReason, workOrderHoldBlocksComplete, unaccountedChip }: OperationRowView,
    layout: 'table' | 'card'
  ) => {
    const actionClass = (base: string) =>
      layout === 'card' ? `${base} ${OPERATION_CARD_ACTION_CLASS}` : `${base} ${OPERATION_TABLE_ACTION_CLASS}`;
    // The table shows each action as its icon (the name stays in the accessible name
    // and the tooltip); the card has room for the word too.
    const actionLabel = (text: string) => (layout === 'table' ? <span className="sr-only">{text}</span> : <> {text}</>);
    return (
      <>
        {op.laser_nest &&
          !cancelledNest &&
          ['pending', 'ready', 'in_progress'].includes(op.status) &&
          CURRENT_WORK_ORDER_STATUSES.includes(workOrder.status) && (
            <button
              type="button"
              onClick={() => setHoldNestTarget(op)}
              disabled={holdingNestOpId !== null || clearingHoldOpId !== null}
              className={actionClass('text-amber-400 hover:text-amber-300 text-sm font-medium disabled:opacity-50')}
              title="Temporarily hold this nest"
            >
              <PauseIcon className="h-5 w-5 inline" />
              {actionLabel('Hold nest')}
            </button>
          )}
        {/* CLEAR HOLD -- first in the group because on a held row
          it is the only action that moves the job. Ungated on
          purpose: `PUT /shop-floor/operations/{id}/resume` takes
          `get_current_user`, i.e. any authenticated tenant user,
          so gating it here would hide a control the server allows.
          Styled like its siblings (icon + text) rather than as a
          <Button>, which is the established chrome for this cell. */}
        {cancelledNest &&
          canCorrectCount &&
          op.status === 'on_hold' &&
          !['complete', 'closed', 'cancelled'].includes(workOrder.status) && (
            <button
              type="button"
              onClick={() => setRestoreNestTarget(op)}
              disabled={nestActionId !== null}
              title="Restore this cancelled nest"
              className={actionClass('text-amber-400 hover:text-amber-300 text-sm font-medium disabled:opacity-50')}
            >
              <ArrowPathIcon className="h-5 w-5 inline" />
              {actionLabel('Restore nest')}
            </button>
          )}
        {op.status === 'on_hold' && !cancelledNest && (
          <button
            type="button"
            onClick={() => setClearHoldTarget(op)}
            disabled={clearingHoldOpId !== null || holdingNestOpId !== null}
            className={actionClass(
              'text-amber-400 hover:text-amber-300 text-sm font-medium disabled:opacity-50 disabled:cursor-not-allowed'
            )}
            title="Lift the hold on this operation"
          >
            {clearingHoldOpId === op.id ? (
              <>
                <ArrowPathIcon className="h-5 w-5 inline animate-spin" />
                {actionLabel('Clearing...')}
              </>
            ) : (
              <>
                <PlayIcon className="h-5 w-5 inline" />
                {actionLabel('Clear hold')}
              </>
            )}
          </button>
        )}
        <button
          type="button"
          onClick={() => setStepsOpenOpId(stepsOpenOpId === op.id ? null : op.id)}
          aria-expanded={stepsOpenOpId === op.id}
          className={actionClass('text-fd-cyan hover:text-cyan-300 text-sm font-medium')}
          title="Process steps evidence"
        >
          <ClipboardDocumentCheckIcon className="h-5 w-5 inline" />
          {actionLabel('Steps')}
        </button>
        {/* Per-operation material tie. Gated on
          `canEditMaterialTies` (work_orders:edit — the
          same trio the tie endpoints enforce), NOT on
          `canCompleteOperation`, which is a larger set:
          QUALITY may complete an operation but may not
          decide what stock it eats. The dialog is always
          OPERATION-scoped; it never creates a
          whole-work-order tie. */}
        {canEditMaterialTies && op.status !== 'skipped' && (
          <button
            type="button"
            onClick={() => setTieTarget(op)}
            className={actionClass('text-fd-blue hover:text-blue-300 text-sm font-medium')}
            title="Tie stock material to this operation"
          >
            <CubeIcon className="h-5 w-5 inline" />
            {actionLabel('Material')}
          </button>
        )}
        {canCompleteOperation && !cancelledNest && !isOperationFinished(op.status) && workOrder.status !== 'draft' && (
          <button
            onClick={() => handleCompleteOperation(op)}
            // Both conditions ride this one control: the gates mirror
            // (READY on a held job, out of sequence) disables it, and
            // the row's "n unaccounted" chip is read with it.
            aria-describedby={unaccountedChip > SHORT_EPSILON ? `op-unaccounted-${op.id}` : undefined}
            disabled={completingOpId === op.id || sequenceBlockReason !== null || workOrderHoldBlocksComplete}
            className={actionClass(
              'text-green-600 hover:text-green-300 text-sm font-medium disabled:opacity-50 disabled:cursor-not-allowed'
            )}
            title={
              workOrderHoldBlocksComplete
                ? WORK_ORDER_HOLD_COMPLETE_TITLE
                : (sequenceBlockReason ?? 'Complete Operation')
            }
          >
            {completingOpId === op.id ? (
              <>
                <ArrowPathIcon className="h-5 w-5 inline animate-spin" />
                {actionLabel('Completing...')}
              </>
            ) : (
              <>
                <CheckCircleIcon className="h-5 w-5 inline" />
                {actionLabel('Complete')}
              </>
            )}
          </button>
        )}
        {op.status === 'complete' && (
          <span
            className={
              layout === 'card'
                ? `text-slate-500 text-sm ${OPERATION_CARD_ACTION_CLASS}`
                : 'px-1 text-xs text-slate-500'
            }
          >
            Done
          </span>
        )}
        {/* Supervisor over-count correction — only when there is
          a recorded count to walk back. The server decides what
          is actually correctable (non-optimistic). */}
        {canCorrectCount && Number(op.quantity_complete || 0) > 0 && (
          <button
            type="button"
            onClick={() => openCorrectModal(op)}
            disabled={correctingOpId === op.id}
            className={actionClass(
              'text-amber-400 hover:text-amber-300 text-sm font-medium disabled:opacity-50 disabled:cursor-not-allowed'
            )}
            title="Correct over-counted quantity"
          >
            <MinusCircleIcon className="h-5 w-5 inline" />
            {actionLabel('Correct count')}
          </button>
        )}
      </>
    );
  };

  // The per-nest details and actions shown under a nest row's "More" in the Laser
  // Nest Package list. Every gate and handler is the page's own; the list only
  // decides where they render.
  const renderNestActions = ({ operation, nest }: { operation: WorkOrderOperation; nest: LaserNestInfo }) => {
    const acting = nestActionId === nest.id;
    return (
      <div className="flex flex-col gap-2">
        <div className="flex flex-wrap gap-x-4 gap-y-1 text-xs text-fd-mute">
          {nest.cnc_number && nest.nest_name !== nest.cnc_number && <span>{nest.nest_name}</span>}
          <span>{operationLabel(operation)}</span>
          <span>
            WC:{' '}
            <span className="font-semibold text-fd-body">
              {operation.work_center_name || `#${operation.work_center_id}`}
            </span>
          </span>
        </div>
        <div className="flex flex-wrap items-center gap-1.5">
          {CURRENT_WORK_ORDER_STATUSES.includes(workOrder.status) && operation.status === 'on_hold' && (
            <button
              type="button"
              onClick={() => setClearHoldTarget(operation)}
              disabled={clearingHoldOpId !== null || holdingNestOpId !== null}
              className="btn-secondary btn-sm flex items-center gap-1 text-amber-400"
              aria-label={`Clear hold on nest ${nest.cnc_number || nest.nest_name}`}
            >
              <PlayIcon className="h-4 w-4" /> Clear hold
            </button>
          )}
          {CURRENT_WORK_ORDER_STATUSES.includes(workOrder.status) &&
            ['pending', 'ready', 'in_progress'].includes(operation.status) && (
              <button
                type="button"
                onClick={() => setHoldNestTarget(operation)}
                disabled={holdingNestOpId !== null || clearingHoldOpId !== null}
                className="btn-secondary btn-sm flex items-center gap-1 text-amber-400"
                aria-label={`Hold nest ${nest.cnc_number || nest.nest_name}`}
              >
                <PauseIcon className="h-4 w-4" /> Hold nest
              </button>
            )}
          {canManageNests && (
            <div className="flex flex-wrap items-center gap-1.5">
              <select
                value={String(operation.work_center_id)}
                onChange={e => handleReassignNestWorkCenter(operation, Number(e.target.value))}
                // A finished run's labor history belongs to the machine it
                // ran on — the server 409s completed moves, so don't offer
                // them. A partly run (in_progress) nest may move; the server
                // refuses only while someone is clocked in, with its own text.
                disabled={reassigningOpId === operation.id || operation.status === 'complete'}
                aria-label={`Work center for ${nest.cnc_number || nest.nest_name}`}
                title={operation.status === 'complete' ? 'Completed operations cannot be moved' : undefined}
                className="input !h-8 !py-0 !px-2 text-xs disabled:cursor-not-allowed disabled:opacity-50"
              >
                {/* Keep the current WC selectable even if it fell off the
                  active list, so the select never renders blank. */}
                {!workCenters.some(wc => wc.id === operation.work_center_id) && (
                  <option value={String(operation.work_center_id)}>
                    {operation.work_center_name || `WC #${operation.work_center_id}`}
                  </option>
                )}
                {workCenters.map(wc => (
                  <option key={wc.id} value={String(wc.id)}>
                    {wc.name || wc.code}
                  </option>
                ))}
              </select>
              {/* Viewing the PDF is the row's own PDF button; only attach / detach live here. */}
              {nest.has_document ? (
                <button
                  type="button"
                  onClick={() => handleDetachNestPdf(nest)}
                  disabled={acting}
                  className="btn-secondary btn-sm"
                  title="Detach PDF"
                >
                  Detach PDF
                </button>
              ) : (
                canPublish && (
                  <button
                    type="button"
                    onClick={() => promptAttachNestPdf(nest.id)}
                    disabled={acting}
                    className="btn-secondary btn-sm flex items-center gap-1"
                  >
                    <PaperClipIcon className="h-4 w-4" />
                    Attach PDF
                  </button>
                )
              )}
              {nestReplaceableWorkOrder && operation.status !== 'complete' && (
                <button
                  type="button"
                  onClick={() => openReplaceNest(nest, operation)}
                  disabled={acting}
                  aria-haspopup="dialog"
                  aria-label={`Replace nest ${nest.cnc_number || nest.nest_name}`}
                  className="btn-secondary btn-sm flex items-center gap-1"
                  title="Replace this nest with a new nest PDF, recording what changed"
                >
                  <ArrowPathIcon className="h-4 w-4" />
                  Replace nest
                </button>
              )}
              <button
                type="button"
                onClick={() => openEditNestModal(nest, operation.id)}
                className="btn-secondary btn-sm flex items-center gap-1"
                title="Edit nest"
              >
                <PencilSquareIcon className="h-4 w-4" />
                Edit
              </button>
              {canEditLaserAssembly && (
                <button
                  type="button"
                  onClick={() => startAssemblyEdit()}
                  className="btn-secondary btn-sm flex items-center gap-1"
                  title="Set assembly"
                  data-testid="set-nest-assembly"
                >
                  Set assembly
                </button>
              )}
              <button
                type="button"
                onClick={() => handleDeleteNest(nest)}
                disabled={acting}
                className="btn-secondary btn-sm flex items-center gap-1 text-fd-red hover:text-fd-red/80"
                title="Cancel nest"
              >
                <TrashIcon className="h-4 w-4" />
                Cancel nest
              </button>
            </div>
          )}
        </div>
      </div>
    );
  };

  // Rendered for every WO type: on laser_cutting WOs (child or standalone) the backend
  // operates on the WO directly, so this card doubles as the re-import / manual-add
  // surface. Hidden only when there is nothing to show (no nests) AND nothing the
  // viewer could do (no manage rights). With nests it leads the page (above
  // Operations); without, it keeps its old place lower down.
  const laserNestPackageCard =
    canManageNests || laserNests.length > 0 ? (
      <div className="card card-compact">
        <div className="flex flex-col lg:flex-row lg:items-start lg:justify-between gap-3 mb-3">
          <div className="flex items-start gap-3 min-w-0">
            <ArrowUpTrayIcon className="h-5 w-5 text-fd-red mt-0.5 flex-shrink-0" />
            <div className="min-w-0">
              <h2 className="card-title">Laser Nest Package</h2>
              <p className="card-subtitle truncate">
                {workOrder.work_order_type === 'laser_cutting'
                  ? 'Import a zipped Ermaksan folder, a nest-report PDF, or a server folder path to add nests to this laser work order.'
                  : 'Import a zipped Ermaksan folder, a nest-report PDF, or a server folder path to create the linked laser cutting work order.'}
              </p>
            </div>
          </div>
          <div className="flex flex-wrap items-center gap-2">
            {canManageNests && (
              <>
                <Button
                  size="sm"
                  onClick={() => setNestImportWizardOpen(true)}
                  className="flex items-center gap-1.5 whitespace-nowrap"
                >
                  <ArrowUpTrayIcon className="h-4 w-4" />
                  Import nest package
                </Button>
                <Button
                  variant="secondary"
                  size="sm"
                  onClick={openAddNestModal}
                  className="flex items-center gap-1.5 whitespace-nowrap"
                >
                  <PlusIcon className="h-4 w-4" />
                  Add nest manually
                </Button>
                {canEditLaserAssembly && (
                  <Button
                    variant="secondary"
                    size="sm"
                    type="button"
                    data-testid="set-work-order-assembly"
                    className="whitespace-nowrap"
                    onClick={() => startAssemblyEdit()}
                  >
                    {hasLaserAssembly ? 'Change assembly' : 'Set assembly'}
                  </Button>
                )}
              </>
            )}
          </div>
        </div>

        {/* Hidden file input shared by all per-nest "Attach PDF" actions. */}
        {canPublish && (
          <input
            ref={nestAttachInputRef}
            type="file"
            aria-label="Attach nest PDF"
            accept="application/pdf"
            onChange={handleNestAttachFileChange}
            className="hidden"
          />
        )}

        {nestActionError && (
          <div className="mt-3 rounded border border-fd-red/40 bg-fd-red/10 px-3 py-2 text-sm text-fd-red">
            {nestActionError}
          </div>
        )}

        {laserNests.length > 0 && (
          <div className="mt-4">
            <h3 className="mb-2 text-xs font-semibold uppercase tracking-wide text-fd-mute">
              Nests on this work order
            </h3>
            {shouldShowWorkOrderJumpSearch(workOrder.operations) && (
              <WorkOrderJumpSearch
                operations={workOrder.operations}
                nestJob
                onJump={jumpToWorkOrderMatch}
                onClearHighlight={clearJumpHighlight}
              />
            )}
            <LaserNestCutList
              entries={laserNests}
              onViewPdf={setPreviewNestId}
              onViewHistory={setHistoryNestId}
              renderActions={renderNestActions}
              highlightedNestId={highlightedNestId}
              revealNestId={highlightedNestId}
              revealNonce={nestRevealNonce}
            />
          </div>
        )}
      </div>
    ) : null;

  return (
    <div className="space-y-6">
      {/* Breadcrumbs — Work Orders › {WO number} */}
      <Breadcrumbs crumbs={[{ label: woParent.label, href: woParent.href }, { label: workOrder.work_order_number }]} />

      {refreshError && (
        <div
          role="status"
          className="flex flex-wrap items-center justify-between gap-2 border border-fd-amber/40 bg-fd-amber/10 px-3 py-2 text-sm text-fd-body-2"
        >
          <span>
            {refreshError}
            {lastLoadedAt ? ` Last loaded ${formatDateTimeCT(lastLoadedAt)}.` : ''}
          </span>
          <LoadingButton
            variant="ghost"
            size="sm"
            loading={refreshRetrying}
            loadingText="Retrying…"
            focusableWhileLoading
            onClick={() => void retryRefresh()}
          >
            Retry
          </LoadingButton>
        </div>
      )}

      {/* Header — one record title, status on the number, actions in one cluster. */}
      <div className="flex flex-wrap items-start justify-between gap-3">
        <div className="flex min-w-0 items-center">
          <button
            type="button"
            onClick={() => navigate(woParent.href)}
            className="mr-4 text-fd-mute hover:text-fd-ink"
            aria-label="Back to work orders"
          >
            <ArrowLeftIcon className="h-6 w-6" />
          </button>
          <div className="min-w-0">
            <div className="flex flex-wrap items-center gap-2.5">
              <h1 className="font-mono text-2xl font-bold tabular-nums tracking-tight text-fd-ink">
                {workOrder.work_order_number}
              </h1>
              <UnitBadge unitNumber={workOrder.unit_number} size="md" />
              <span
                className={`inline-flex items-center rounded-sm px-2 py-0.5 text-xs font-medium capitalize ${workOrderHeaderStatusClass(
                  workOrder,
                  blockers.filter(item => item.status === 'open' || item.status === 'acknowledged').length,
                  secondaryErrors.blockers
                )}`}
              >
                {workOrder.status.replace('_', ' ')}
                {secondaryErrors.blockers && !HEADER_TERMINAL_STATUSES.includes(workOrder.status) && (
                  <span className="sr-only">. Blockers could not be verified</span>
                )}
              </span>
            </div>
            <p className="text-sm text-fd-mute">Work Order Details</p>
            {(() => {
              const units = formatNestUnits(workOrder.nest_units);
              if (units) {
                return (
                  <p className="mt-1 text-sm text-fd-body" title={units.title} data-testid="wo-assembly-unit">
                    Assembly / Unit: <span className="font-mono">{units.label}</span>
                    {units.description ? ` · ${units.description}` : ''}
                  </p>
                );
              }
              if (workOrder.work_order_type === 'laser_cutting' && laserAssemblyNestId != null) {
                return (
                  <p className="mt-1 text-sm text-fd-body" data-testid="wo-assembly-unit">
                    Assembly / Unit: <span className="font-mono">No assembly</span>
                  </p>
                );
              }
              if (workOrder.part_number || workOrder.part_name) {
                return (
                  <p className="mt-1 text-sm text-fd-body" data-testid="wo-part-header">
                    {workOrder.part_number && <span className="font-mono">{workOrder.part_number}</span>}
                    {workOrder.part_number && workOrder.part_name ? ' · ' : ''}
                    {workOrder.part_name}
                  </p>
                );
              }
              return null;
            })()}
            {workOrder.work_order_type === 'laser_cutting' && !workOrder.part_id && canManageNests && (
              <button
                type="button"
                className="btn-secondary btn-sm mt-2"
                onClick={() => {
                  setParentLinkId(workOrder.parent_work_order_id ? String(workOrder.parent_work_order_id) : '');
                  setParentLinkError(false);
                  setParentLinkOpen(true);
                }}
                data-testid="link-parent-assembly"
              >
                {workOrder.parent_work_order_id ? 'Change parent assembly' : 'Link parent assembly'}
              </button>
            )}
          </div>
        </div>
        {/* Actions wrap onto further rows rather than squeezing: `whitespace-nowrap`
            is inherited, so no button label breaks mid-label. */}
        <div className="flex flex-wrap items-center gap-2 whitespace-nowrap">
          {workOrder.status === 'draft' && canReleaseWorkOrder && (
            <LoadingButton
              type="button"
              onClick={() => void handleReleaseClick()}
              loading={releaseChecking}
              className="flex items-center"
            >
              <PlayIcon className="h-5 w-5 mr-2" />
              Release
            </LoadingButton>
          )}
          {workOrder.status === 'released' && canStartWorkOrder && (
            <LoadingButton
              type="button"
              onClick={handleStart}
              loading={starting}
              loadingText="Starting..."
              className="btn-success flex items-center"
            >
              <PlayIcon className="h-5 w-5 mr-2" aria-hidden="true" />
              Start
            </LoadingButton>
          )}
          {/* Work-order hold controls. "Resume Work Order", never "Clear Hold":
              that label already names the OPERATION-level action on the
              operations table below, and the two lift different holds. */}
          {workOrder.status === 'on_hold' && canStartWorkOrder && (
            <Button type="button" onClick={() => setResumeConfirmOpen(true)} className="flex items-center">
              <PlayIcon className="h-5 w-5 mr-2" aria-hidden="true" />
              Resume Work Order
            </Button>
          )}
          {(workOrder.status === 'released' || workOrder.status === 'in_progress') && canStartWorkOrder && (
            <Button
              type="button"
              variant="secondary"
              size="sm"
              onClick={() => setHoldConfirmOpen(true)}
              className="flex items-center"
            >
              <PauseIcon className="h-5 w-5 mr-2" aria-hidden="true" />
              Hold Work Order
            </Button>
          )}
          {CURRENT_WORK_ORDER_STATUSES.includes(workOrder.status) &&
            canStartWorkOrder &&
            workOrderLooksUnstarted(workOrder) && (
              <Button
                type="button"
                variant="secondary"
                size="sm"
                onClick={() => setReturnToDraftOpen(true)}
                className="flex items-center"
              >
                <ArrowUturnLeftIcon className="h-5 w-5 mr-2" aria-hidden="true" />
                Return to Draft
              </Button>
            )}
          {workOrder.status === 'in_progress' && (
            <Button
              onClick={handleComplete}
              disabled={completing}
              className="flex items-center disabled:opacity-50 disabled:cursor-not-allowed"
            >
              {completing ? (
                <ArrowPathIcon className="h-5 w-5 mr-2 animate-spin" />
              ) : (
                <CheckCircleIcon className="h-5 w-5 mr-2" />
              )}
              {completing ? 'Completing...' : 'Complete'}
            </Button>
          )}
          {canDuplicateWorkOrder && (
            <Button variant="secondary" size="sm" onClick={() => setDuplicateOpen(true)} className="flex items-center">
              <DocumentDuplicateIcon className="h-5 w-5 mr-2" />
              Duplicate
            </Button>
          )}
          {/* Offered only where the server could accept it: a draft or released job
              that builds a part (not a laser nest pool) — plus, for an Admin, an
              in-progress one, which can only take a record correction. Every other
              eligibility rule (recorded work, material ties, stock movements) is the
              dialog's dry run. */}
          {canChangePart &&
            (workOrder.status === 'draft' ||
              workOrder.status === 'released' ||
              (canCorrectRecordedWork && workOrder.status === 'in_progress')) &&
            workOrder.part_id != null &&
            workOrder.work_order_type !== 'laser_cutting' && (
              <Button
                variant="secondary"
                size="sm"
                onClick={() => setChangePartOpen(true)}
                className="flex items-center"
              >
                <ArrowsRightLeftIcon className="h-5 w-5 mr-2" aria-hidden="true" />
                Change part
              </Button>
            )}
          {canSaveAsTemplate && (
            <Button
              variant="secondary"
              size="sm"
              onClick={() => setSaveTemplateOpen(true)}
              className="flex items-center"
            >
              <BookmarkSquareIcon className="h-5 w-5 mr-2" aria-hidden="true" />
              Save as template
            </Button>
          )}
          <Button
            variant="secondary"
            size="sm"
            onClick={() => window.open(`/print/traveler/${workOrder.id}?autoprint=1`, '_blank')}
            className="flex items-center"
          >
            <PrinterIcon className="h-5 w-5 mr-2" />
            Print Traveler
          </Button>
          {canDeleteWorkOrder && (
            <Button
              variant="secondary"
              size="sm"
              onClick={handleDelete}
              disabled={deleting}
              className="flex items-center text-fd-red hover:text-fd-red disabled:opacity-50 disabled:cursor-not-allowed"
            >
              <TrashIcon className="h-5 w-5 mr-2" />
              {deleting ? 'Deleting...' : 'Delete'}
            </Button>
          )}
        </div>
      </div>

      {/* Pinned "what's left to cut" summary for a laser nest work order. */}
      {nestPanelShown && <LaserNestRemainingStrip entries={laserNests} />}

      {/* Unverified engineering changes on this unit (Unit Change Log PR 5b). */}
      <WorkOrderChangeFlags workOrder={workOrder} user={user} onChanged={() => void loadWorkOrder()} />

      <WorkOrderBatchStatus
        batch={workOrder.batch}
        currentWorkOrder={workOrder}
        canRelease={canReleaseWorkOrder}
        onReleased={() => void loadWorkOrder()}
      />

      <ContextualAIStrip
        entityType="work_order"
        entityId={workOrder.id}
        title="AI for this work order"
        onApplied={() => loadWorkOrder()}
      />

      {/* Work Order Information — compact KPI strip. Columns come from the strip's
          own width, not the viewport: every tile is at least 11rem (room for a
          "Nov 30, 2026" due date or a customer PO beside its edit pencil without a
          mid-word break), as many fit per row as the width allows, and `auto-rows-fr`
          keeps every row the same height, so the tiles stay one uniform size at any
          screen width or zoom level. */}
      <MiniStatStrip className="grid auto-rows-fr grid-cols-[repeat(auto-fit,minmax(min(11rem,100%),1fr))] gap-2">
        <MiniStat
          icon={CubeIcon}
          iconBg="bg-fd-blue/15"
          iconColor="text-fd-blue"
          label="Qty Ordered"
          value={workOrder.quantity_ordered}
        />
        <MiniStat
          icon={CheckCircleIcon}
          iconBg="bg-fd-green/15"
          iconColor="text-fd-green"
          label="Qty Complete"
          value={workOrder.quantity_complete}
          valueColor="text-green-600"
        />
        <MiniStat
          icon={ChartBarIcon}
          iconBg="bg-werco-navy-600/20"
          iconColor="text-werco-400"
          label="Op Progress"
          value={`${operationProgress.percent}%`}
          valueColor="text-werco-400"
          subtitle={operationProgress.label}
        />
        <MiniStat
          icon={CalendarDaysIcon}
          iconBg="bg-fd-amber/15"
          iconColor="text-fd-amber"
          label="Due Date"
          value={
            dueDateEditing ? (
              <span className="flex items-center gap-1">
                <label htmlFor="wo-due-date-edit" className="sr-only">
                  Due date
                </label>
                <input
                  id="wo-due-date-edit"
                  type="date"
                  value={dueDateDraft}
                  onChange={e => setDueDateDraft(e.target.value)}
                  disabled={savingDueDate}
                  className="input !px-1.5 !py-0.5 text-sm font-normal"
                />
                <button
                  type="button"
                  onClick={handleDueDateSave}
                  disabled={savingDueDate}
                  aria-label="Save due date"
                  className="text-fd-green hover:text-fd-green/80 disabled:cursor-not-allowed disabled:opacity-50"
                >
                  <CheckIcon className="h-4 w-4" />
                </button>
                <button
                  type="button"
                  onClick={() => setDueDateEditing(false)}
                  disabled={savingDueDate}
                  aria-label="Cancel due date edit"
                  className="text-fd-mute hover:text-fd-red disabled:cursor-not-allowed disabled:opacity-50"
                >
                  <XMarkIcon className="h-4 w-4" />
                </button>
              </span>
            ) : (
              <span className="inline-flex items-center gap-1.5">
                {workOrder.due_date ? formatCentralDate(workOrder.due_date) : '-'}
                {canEditDueDate && (
                  <button
                    type="button"
                    onClick={startDueDateEdit}
                    aria-label="Edit due date"
                    className="text-fd-mute hover:text-fd-blue"
                  >
                    <PencilSquareIcon className="h-4 w-4" />
                  </button>
                )}
              </span>
            )
          }
        />
        <MiniStat
          icon={FlagIcon}
          iconBg="bg-fd-red/15"
          iconColor="text-fd-red"
          label="Priority"
          value={workOrder.priority}
        />
        <MiniStat
          icon={BuildingOffice2Icon}
          iconBg="bg-fd-cyan/15"
          iconColor="text-fd-cyan"
          label="Customer"
          value={
            customerEditing ? (
              <span className="flex flex-col gap-1">
                {/* Same layout as the customer-PO editor: buttons above, the picker
                    on its own full-width row (a tile can be as narrow as 11rem). */}
                <span className="flex justify-end gap-1">
                  <button
                    type="button"
                    onClick={handleCustomerSave}
                    disabled={savingCustomer || customerNames === null}
                    aria-label="Save customer"
                    className="text-fd-green hover:text-fd-green/80 disabled:cursor-not-allowed disabled:opacity-50"
                  >
                    <CheckIcon className="h-4 w-4" />
                  </button>
                  <button
                    type="button"
                    onClick={() => setCustomerEditing(false)}
                    disabled={savingCustomer}
                    aria-label="Cancel customer edit"
                    className="text-fd-mute hover:text-fd-red disabled:cursor-not-allowed disabled:opacity-50"
                  >
                    <XMarkIcon className="h-4 w-4" />
                  </button>
                </span>
                {customerNamesError ? (
                  <span className="text-xs font-normal text-fd-red">Could not load customers.</span>
                ) : customerNames === null ? (
                  <span className="text-xs font-normal text-fd-mute">Loading customers…</span>
                ) : (
                  <ComboBox
                    id="wo-customer-edit"
                    ariaLabel="Customer"
                    options={customerOptions}
                    value={customerDraft}
                    onChange={setCustomerDraft}
                    emptyOptionLabel="No customer"
                    placeholder="Search customers"
                    noResultsLabel="No matching customer. Add it on the Customers page first."
                    disabled={savingCustomer}
                    className="input w-full !px-1.5 !py-0.5 !text-sm font-normal"
                  />
                )}
              </span>
            ) : (
              <span className="inline-flex items-center gap-1.5">
                {workOrder.customer_name || '-'}
                {canEditCustomer && (
                  <button
                    type="button"
                    onClick={startCustomerEdit}
                    aria-label={workOrder.customer_name?.trim() ? 'Edit customer' : 'Add customer'}
                    className="text-fd-mute hover:text-fd-blue"
                  >
                    <PencilSquareIcon className="h-4 w-4" />
                  </button>
                )}
              </span>
            )
          }
        />
        <MiniStat
          icon={IdentificationIcon}
          iconBg="bg-fd-cyan/15"
          iconColor="text-fd-cyan"
          label="Unit #"
          value={
            unitNumberEditing ? (
              <span className="flex items-center gap-1">
                <label htmlFor="wo-unit-number-edit" className="sr-only">
                  Unit #
                </label>
                <input
                  id="wo-unit-number-edit"
                  type="text"
                  maxLength={WO_UNIT_NUMBER_MAX_LENGTH}
                  value={unitNumberDraft}
                  onChange={e => setUnitNumberDraft(e.target.value)}
                  disabled={savingUnitNumber}
                  className="input !px-1.5 !py-0.5 text-sm font-normal"
                />
                <button
                  type="button"
                  onClick={handleUnitNumberSave}
                  disabled={savingUnitNumber}
                  aria-label="Save unit #"
                  className="text-fd-green hover:text-fd-green/80 disabled:cursor-not-allowed disabled:opacity-50"
                >
                  <CheckIcon className="h-4 w-4" />
                </button>
                <button
                  type="button"
                  onClick={() => setUnitNumberEditing(false)}
                  disabled={savingUnitNumber}
                  aria-label="Cancel unit # edit"
                  className="text-fd-mute hover:text-fd-red disabled:cursor-not-allowed disabled:opacity-50"
                >
                  <XMarkIcon className="h-4 w-4" />
                </button>
              </span>
            ) : (
              <span className="inline-flex items-center gap-1.5">
                {workOrder.unit_number || '-'}
                {canEditUnitNumber && (
                  <button
                    type="button"
                    onClick={startUnitNumberEdit}
                    aria-label="Edit unit #"
                    className="text-fd-mute hover:text-fd-blue"
                  >
                    <PencilSquareIcon className="h-4 w-4" />
                  </button>
                )}
              </span>
            )
          }
        />
        <MiniStat
          icon={HashtagIcon}
          iconBg="bg-fd-blue/15"
          iconColor="text-fd-blue"
          label="Customer PO"
          value={
            customerPoEditing ? (
              <span className="flex flex-col gap-1">
                {/* Buttons ABOVE the input, the input on its own full-width row: a
                    tile can be as narrow as 11rem, too narrow for a PO beside
                    two buttons, and the suggestion list opens BELOW the input, where
                    it would cover buttons placed there (the first click on Save would
                    only close the list). Enter saves and Escape cancels as well. */}
                <span className="flex justify-end gap-1">
                  <button
                    type="button"
                    onClick={handleCustomerPoSave}
                    disabled={savingCustomerPo}
                    aria-label="Save customer PO"
                    className="text-fd-green hover:text-fd-green/80 disabled:cursor-not-allowed disabled:opacity-50"
                  >
                    <CheckIcon className="h-4 w-4" />
                  </button>
                  <button
                    type="button"
                    onClick={() => setCustomerPoEditing(false)}
                    disabled={savingCustomerPo}
                    aria-label="Cancel customer PO edit"
                    className="text-fd-mute hover:text-fd-red disabled:cursor-not-allowed disabled:opacity-50"
                  >
                    <XMarkIcon className="h-4 w-4" />
                  </button>
                </span>
                <label htmlFor="wo-customer-po-edit" className="sr-only">
                  Customer PO
                </label>
                <CustomerPOAutocomplete
                  id="wo-customer-po-edit"
                  value={customerPoDraft}
                  customerName={workOrder.customer_name}
                  maxLength={WO_CUSTOMER_PO_MAX_LENGTH}
                  onChange={setCustomerPoDraft}
                  onSelect={() => undefined}
                  disabled={savingCustomerPo}
                  autoFocus
                  // The autocomplete handles Enter (pick a highlighted suggestion)
                  // and Escape (close an open list) itself, marks them
                  // defaultPrevented, and still forwards them here.
                  onKeyDown={e => {
                    if (e.defaultPrevented) return;
                    if (e.key === 'Enter') {
                      e.preventDefault();
                      void handleCustomerPoSave();
                    } else if (e.key === 'Escape') {
                      e.preventDefault();
                      setCustomerPoEditing(false);
                    }
                  }}
                  className="input w-full !px-1.5 !py-0.5 !text-sm font-normal"
                />
              </span>
            ) : (
              <span className="inline-flex items-center gap-1.5">
                {workOrder.customer_po || '-'}
                {canEditCustomerPo && (
                  <button
                    type="button"
                    onClick={startCustomerPoEdit}
                    aria-label={workOrder.customer_po?.trim() ? 'Edit customer PO' : 'Add customer PO'}
                    className="text-fd-mute hover:text-fd-blue"
                  >
                    <PencilSquareIcon className="h-4 w-4" />
                  </button>
                )}
              </span>
            )
          }
          // Not a tile-level `href`: the tile now holds the edit button, and a
          // button nested in a link is invalid and unreachable by keyboard.
          subtitle={
            !customerPoEditing && workOrder.customer_po?.trim() ? (
              <Link
                to={customerPoDashboardUrl(workOrder.customer_name, workOrder.customer_po)}
                className="hover:text-fd-blue"
              >
                Track all work orders →
              </Link>
            ) : undefined
          }
        />
        {workOrder.work_order_type === 'laser_cutting' && laserAssemblyNestId != null && (
          <div id="wo-assembly-tile" data-testid="wo-assembly-tile" className="h-full min-w-0 scroll-mt-32">
            <MiniStat
              icon={CubeIcon}
              iconBg="bg-fd-blue/15"
              iconColor="text-fd-blue"
              label="Assembly"
              value={
                assemblyEditing ? (
                  <span className="flex flex-col gap-1">
                    <span className="flex justify-end gap-1">
                      <button
                        type="button"
                        onClick={() => void handleAssemblySave()}
                        disabled={savingAssembly || assemblyPartsError}
                        aria-label="Save assembly"
                        className="text-fd-green hover:text-fd-green/80 disabled:cursor-not-allowed disabled:opacity-50"
                      >
                        <CheckIcon className="h-4 w-4" />
                      </button>
                      <button
                        type="button"
                        onClick={cancelAssemblyEdit}
                        disabled={savingAssembly}
                        aria-label="Cancel assembly edit"
                        className="text-fd-mute hover:text-fd-red disabled:cursor-not-allowed disabled:opacity-50"
                      >
                        <XMarkIcon className="h-4 w-4" />
                      </button>
                    </span>
                    {assemblyPartsError ? (
                      <span className="text-xs font-normal text-fd-red">Could not load assemblies.</span>
                    ) : (
                      <ComboBox
                        id="wo-assembly-edit"
                        ariaLabel="Assembly"
                        options={assemblyOptions}
                        value={assemblyDraft}
                        onChange={setAssemblyDraft}
                        emptyOptionLabel="No assembly"
                        placeholder="Search assemblies"
                        noResultsLabel="No matching main assembly. Add it on the Parts page first."
                        disabled={savingAssembly}
                        minPopupWidth={420}
                        nowrapLabels
                        className="input w-full !px-1.5 !py-0.5 !text-sm font-normal scroll-mt-32"
                      />
                    )}
                  </span>
                ) : (
                  <span className="inline-flex items-center gap-1.5">
                    {formatNestUnits(workOrder.nest_units)?.label || 'No assembly'}
                    {canEditLaserAssembly && (
                      <button
                        type="button"
                        onClick={startAssemblyEdit}
                        aria-label={hasLaserAssembly ? 'Edit assembly' : 'Add assembly'}
                        className="text-fd-mute hover:text-fd-blue"
                      >
                        <PencilSquareIcon className="h-4 w-4" />
                      </button>
                    )}
                  </span>
                )
              }
            />
          </div>
        )}
        <MiniStat
          icon={ClockIcon}
          iconBg="bg-fd-mute/15"
          iconColor="text-fd-mute"
          label="Actual Hours"
          value={Number(workOrder.actual_hours || 0).toFixed(2)}
        />
      </MiniStatStrip>

      {/* With nests, the Laser Nest Package (what is left to cut) leads the page. */}
      {nestPanelShown && laserNestPackageCard}

      {/* Operations */}
      <div className="card card-compact">
        <div className="mb-3 flex flex-col gap-3 lg:flex-row lg:items-start lg:justify-between">
          <div className="flex flex-wrap items-center gap-3">
            <h2 className="card-title">Operations / Routing</h2>
            {canChangeRouting && routingEditableWorkOrder(workOrder) && !routingEditorOpen && (
              <Button size="sm" variant="secondary" onClick={() => setRoutingEditorOpen(true)}>
                <PencilSquareIcon className="mr-1 h-4 w-4" aria-hidden="true" /> Edit routing
              </Button>
            )}
          </div>
          {/* Operation sequencing mode. Rendered beside the routing it governs,
              because the Status column below is what it changes. */}
          {!sequencingApplies ? (
            <p className="flex items-start gap-2 rounded-sm border border-fd-line bg-fd-sunken px-3 py-2 text-xs text-fd-mute lg:max-w-md">
              <InformationCircleIcon className="h-4 w-4 flex-shrink-0" aria-hidden="true" />
              <span>
                Nest work orders are always pooled — nests can be run in any order, so operation sequencing does not
                apply here.
              </span>
            </p>
          ) : (
            <div className="flex items-start gap-3 rounded-sm border border-fd-line bg-fd-sunken px-3 py-2 lg:max-w-md">
              {canEditSequencing ? (
                <button
                  type="button"
                  role="switch"
                  aria-checked={sequentialOperations}
                  aria-label="Sequential operations"
                  aria-describedby="wo-sequencing-help"
                  disabled={savingSequencing}
                  onClick={handleSequencingToggle}
                  className={`relative mt-0.5 h-[22px] w-[40px] shrink-0 rounded-full border transition-colors duration-150 ease-out disabled:cursor-not-allowed disabled:opacity-50 ${
                    sequentialOperations ? 'border-fd-blue bg-fd-blue' : 'border-fd-line-bright bg-slate-800'
                  }`}
                >
                  <span
                    aria-hidden="true"
                    className={`absolute top-[2px] h-4 w-4 rounded-full bg-white transition-all duration-150 ease-out ${
                      sequentialOperations ? 'right-[2px]' : 'left-[2px]'
                    }`}
                  />
                </button>
              ) : (
                // Read-only viewers still need to know WHICH rule the floor is
                // working under to read the Status column, so the mode is shown
                // even where the control is not offered.
                <span
                  className={`mt-0.5 inline-flex shrink-0 rounded-sm px-2 py-0.5 text-[11px] font-bold uppercase tracking-wide ${
                    sequentialOperations ? 'bg-fd-blue/15 text-fd-blue' : 'bg-slate-800 text-slate-300'
                  }`}
                >
                  {sequentialOperations ? 'On' : 'Off'}
                </span>
              )}
              <div className="min-w-0">
                <p className="text-xs font-semibold uppercase tracking-wide text-fd-ink">Sequential operations</p>
                <p id="wo-sequencing-help" className="mt-0.5 text-xs text-fd-mute">
                  {sequentialOperations
                    ? 'Each operation unlocks when the previous one is complete'
                    : 'Operations can run in any order'}
                </p>
              </div>
              {savingSequencing && <Spinner size="sm" className="mt-0.5 shrink-0" />}
            </div>
          )}
        </div>

        {canChangeRouting && routingEditableWorkOrder(workOrder) && routingEditorOpen && (
          <RoutingEditor workOrder={workOrder} onChanged={loadWorkOrder} onClose={() => setRoutingEditorOpen(false)} />
        )}

        {!nestPanelShown && shouldShowWorkOrderJumpSearch(workOrder.operations) && (
          <WorkOrderJumpSearch
            operations={workOrder.operations}
            nestJob={false}
            onJump={jumpToWorkOrderMatch}
            onClearHighlight={clearJumpHighlight}
          />
        )}

        {workOrder.operations.length === 0 ? (
          <EmptyState
            icon={WrenchScrewdriverIcon}
            title="No operations defined"
            description="This work order has no routing operations yet."
          />
        ) : compactOperations ? (
          // Below `lg`: one card per operation -- 1 column on phones, 2 from `sm`
          // (iPad portrait). Same views and actions as the table; see
          // `renderOperationActions`.
          <ul className="grid grid-cols-1 items-start gap-2 sm:grid-cols-2" aria-label="Operations">
            {operationViews.map(view => {
              const { op } = view;
              return (
                <OperationCard
                  key={op.id}
                  operation={op}
                  label={operationLabel(op)}
                  target={view.operationTarget}
                  nestPanelShown={nestPanelShown}
                  onViewNestPdf={setPreviewNestId}
                  onViewNestHistory={setHistoryNestId}
                  statusPill={renderOperationStatusPill(view)}
                  inspection={renderInspectionControl(view)}
                  notices={renderOperationNotices(view)}
                  unaccountedChip={renderUnaccountedChip(view)}
                  estHours={view.estHours}
                  showWorkCenter={showOperationWorkCenterColumn}
                  adminMeta={
                    isAdminView
                      ? {
                          startedBy: operationActorName(op.started_by),
                          startedAt: formatDateTimeCT(op.actual_start),
                          completedBy: operationActorName(op.completed_by),
                          completedAt: formatDateTimeCT(op.actual_end),
                        }
                      : null
                  }
                  actions={renderOperationActions(view, 'card')}
                  stepsPanel={stepsOpenOpId === op.id ? <OperationStepsPanel operationId={op.id} /> : null}
                  highlighted={highlightedOperationId === op.id}
                />
              );
            })}
          </ul>
        ) : (
          <div className="overflow-x-auto lg:max-h-[clamp(360px,55vh,640px)] lg:overflow-y-auto">
            {/* Compact by design (owner, 2026-12-09): Op # carries the group beneath it,
                Started / Completed are one who-over-when cell each, the timestamp is one
                short line (full value on hover), and the actions are icons with their
                names kept for screen readers and tooltips. The Part column appears only
                when some operation is for a component part. */}
            <table className="min-w-full divide-y divide-slate-700 text-sm">
              <thead className="bg-slate-800/50">
                <tr>
                  <th className={OPS_TH}>Op #</th>
                  <th className={OPS_TH}>Operation</th>
                  {showOperationPartColumn && <th className={OPS_TH}>Part</th>}
                  {showOperationWorkCenterColumn && <th className={OPS_TH}>Work Center</th>}
                  <th className={OPS_TH}>Qty</th>
                  <th className={OPS_TH}>Est. Hours</th>
                  {isAdminView && (
                    <>
                      {/* Central time, like every time in the app; each value's tooltip names the zone. */}
                      <th className={OPS_TH}>Started</th>
                      <th className={OPS_TH}>Completed</th>
                    </>
                  )}
                  <th className={OPS_TH}>Status</th>
                  <th className={`${OPS_TH} text-right`}>Actions</th>
                </tr>
              </thead>
              <tbody className="bg-fd-panel divide-y divide-slate-700">
                {operationViews.map(view => {
                  const { op, isNewGroup, operationTarget } = view;
                  const inspection = renderInspectionControl(view);
                  return (
                    <React.Fragment key={op.id}>
                      <tr
                        id={`operation-${op.id}`}
                        className={`scroll-mt-20 align-top hover:bg-slate-800/50 ${isNewGroup ? 'border-t-2 border-slate-600' : ''} ${
                          highlightedOperationId === op.id ? 'bg-fd-blue/15 ring-2 ring-inset ring-fd-blue' : ''
                        }`}
                        data-highlighted={highlightedOperationId === op.id ? 'true' : undefined}
                      >
                        <td className={`${OPS_TD} whitespace-nowrap`}>
                          <div className="font-medium">{operationNumberText(op.operation_number, op.sequence)}</div>
                          {op.operation_group && (
                            <span
                              className={`mt-0.5 inline-flex rounded px-1.5 py-px text-[10px] font-bold leading-4 ${operationGroupClass(op.operation_group)}`}
                            >
                              {op.operation_group}
                            </span>
                          )}
                        </td>
                        <td className={OPS_TD}>
                          <div className="min-w-[12rem]">
                            <div className="font-medium">{op.name}</div>
                            {/* A nest's server-built description repeats the CNC file,
                                planned runs and sheet; show the shared spec line + CNC#
                                chip instead (the Qty column carries the runs; the chip
                                opens the nest PDF). Same piece as the card. */}
                            {op.laser_nest ? (
                              <LaserNestSummary
                                nest={op.laser_nest}
                                linkToPanel={nestPanelShown}
                                onViewPdf={setPreviewNestId}
                                onViewHistory={setHistoryNestId}
                                className="mt-0.5"
                              />
                            ) : (
                              op.description && <div className="text-xs text-slate-400">{op.description}</div>
                            )}
                            {renderOperationNotices(view)}
                          </div>
                        </td>
                        {showOperationPartColumn && (
                          <td className={OPS_TD}>
                            {op.component_part_number ? (
                              <div>
                                <div className="font-medium text-blue-600 whitespace-nowrap">
                                  {op.component_part_number}
                                </div>
                                {op.component_part_name && (
                                  <div className="text-xs text-slate-400">{op.component_part_name}</div>
                                )}
                              </div>
                            ) : (
                              <span className="text-slate-500">-</span>
                            )}
                          </td>
                        )}
                        {showOperationWorkCenterColumn && (
                          <td className={`${OPS_TD} whitespace-nowrap`}>
                            {op.work_center_name || (op.work_center_id ? `WC #${op.work_center_id}` : '—')}
                          </td>
                        )}
                        <td className={`${OPS_TD} whitespace-nowrap`}>
                          <div className="tabular-nums">
                            <span className="font-medium">{op.quantity_complete}</span>
                            <span className="text-slate-400">/{operationTarget}</span>
                            {op.laser_nest && <span className="text-xs text-slate-400"> runs</span>}
                          </div>
                          {renderUnaccountedChip(view)}
                        </td>
                        <td className={`${OPS_TD} whitespace-nowrap tabular-nums`}>
                          {view.estHours}
                          <LearnedEstimateChip operation={op} />
                          <OperationHoursSource operation={op} />
                        </td>
                        {isAdminView && (
                          <>
                            <td className={`${OPS_TD} whitespace-nowrap text-slate-300`}>
                              <OperationStamp
                                who={op.started_by ? operationActorName(op.started_by) : null}
                                at={op.actual_start}
                              />
                            </td>
                            <td className={`${OPS_TD} whitespace-nowrap text-slate-300`}>
                              <OperationStamp
                                who={op.completed_by ? operationActorName(op.completed_by) : null}
                                at={op.actual_end}
                              />
                            </td>
                          </>
                        )}
                        <td className={`${OPS_TD} whitespace-nowrap`}>
                          {renderOperationStatusPill(view)}
                          {/* In-process inspection point: "Inspection required" until the
                              audited sign-off is recorded, then "Inspected". The Sign off
                              button is offered to the route's four roles only and is
                              NON-optimistic -- the chip flips from the re-read. */}
                          {inspection && <div className="mt-1">{inspection}</div>}
                        </td>
                        <td className={OPS_TD}>
                          <div className="flex items-center justify-end gap-0.5">
                            {renderOperationActions(view, 'table')}
                          </div>
                        </td>
                      </tr>
                      {stepsOpenOpId === op.id && (
                        <tr className={isNewGroup ? '' : 'border-t-0'}>
                          <td colSpan={operationTableColumnCount} className="bg-slate-900/40 p-0">
                            <OperationStepsPanel operationId={op.id} />
                          </td>
                        </tr>
                      )}
                    </React.Fragment>
                  );
                })}
              </tbody>
            </table>
          </div>
        )}
      </div>

      {/* Notes & Instructions — folded into a compact panel, editable in place
          at ANY status (see the notesEditing state block for why). */}
      <CockpitPanel
        title="Notes & Instructions"
        // Opt out of CockpitPanel's lg height cap while editing. Verified in the
        // browser: with the cap on, the two textareas push Save/Cancel below the
        // fold of the panel's internal scroll area, so the editor opens with no
        // visible way to commit it. Read mode keeps the cap.
        bodyClassName={`space-y-3 text-sm${notesEditing ? ' lg:max-h-none' : ''}`}
        headerExtra={
          canEditNotes && !notesEditing ? (
            <Button variant="ghost" size="sm" onClick={startNotesEdit} className="flex items-center gap-1.5">
              <PencilSquareIcon className="h-4 w-4" />
              Edit
            </Button>
          ) : undefined
        }
      >
        {notesEditing ? (
          <div className="space-y-3">
            <FormField
              label="Notes"
              error={notesTooLong ? `Notes must be ${WO_NOTE_MAX_LENGTH} characters or fewer` : null}
              help={`${notesDraft.length} / ${WO_NOTE_MAX_LENGTH}`}
            >
              {field => (
                <textarea
                  {...field}
                  rows={3}
                  maxLength={WO_NOTE_MAX_LENGTH}
                  value={notesDraft}
                  onChange={e => setNotesDraft(e.target.value)}
                  disabled={savingNotes}
                  className="input w-full"
                  placeholder="Planning notes for this work order"
                />
              )}
            </FormField>
            <FormField
              label="Special Instructions"
              error={
                instructionsTooLong ? `Special instructions must be ${WO_NOTE_MAX_LENGTH} characters or fewer` : null
              }
              help={`${instructionsDraft.length} / ${WO_NOTE_MAX_LENGTH}`}
            >
              {field => (
                <textarea
                  {...field}
                  rows={3}
                  maxLength={WO_NOTE_MAX_LENGTH}
                  value={instructionsDraft}
                  onChange={e => setInstructionsDraft(e.target.value)}
                  disabled={savingNotes}
                  className="input w-full"
                  placeholder="Instructions the shop should read before running this job"
                />
              )}
            </FormField>
            <div className="flex items-center gap-2">
              <LoadingButton
                size="sm"
                loading={savingNotes}
                loadingText="Saving..."
                disabled={notesTooLong || instructionsTooLong}
                onClick={handleNotesSave}
              >
                Save
              </LoadingButton>
              <Button variant="secondary" size="sm" onClick={cancelNotesEdit} disabled={savingNotes}>
                Cancel
              </Button>
            </div>
          </div>
        ) : (
          <>
            <div>
              <p className="text-xs uppercase tracking-wide text-slate-400">Notes</p>
              {/* pre-wrap: the editor accepts newlines, so a multi-line note has
                  to render as the planner typed it rather than as one run-on. */}
              <p className="mt-1 whitespace-pre-wrap break-words text-fd-body">{workOrder.notes || 'No notes'}</p>
            </div>
            <div>
              <p className="text-xs uppercase tracking-wide text-slate-400">Special Instructions</p>
              <p className="mt-1 whitespace-pre-wrap break-words text-fd-body">
                {workOrder.special_instructions || 'No special instructions'}
              </p>
            </div>
          </>
        )}
      </CockpitPanel>

      {/* Comments — the people side of the job (questions, hand-offs, @mentions),
          kept beside the planning notes. Keyed on the work order so navigating
          between work orders starts a fresh thread and composer. */}
      <CommentsPanel key={`comments-${workOrder.id}`} entityType="work_order" entityId={workOrder.id} />

      <div className="card card-compact">
        <div className="flex flex-col xl:flex-row xl:items-start xl:justify-between gap-3 mb-3">
          <div className="flex items-start gap-3 min-w-0">
            <DocumentTextIcon className="h-5 w-5 text-fd-blue mt-0.5 flex-shrink-0" />
            <div className="min-w-0">
              <h2 className="card-title">Part Drawing PDF</h2>
              <p className="card-subtitle truncate">Click a drawing or nest to open a full preview.</p>
            </div>
          </div>
          <span className="text-xs font-semibold px-2 py-1 rounded-sm bg-fd-blue/15 text-fd-blue w-fit flex-shrink-0">
            {secondaryLoading.documents
              ? 'Checking attachments'
              : secondaryErrors.documents
                ? 'Attachments unverified'
                : `${workOrderDocuments.length} attached`}
          </span>
        </div>

        {documentError && (
          <div className="mb-3 rounded-sm border border-red-500/30 bg-red-500/10 px-3 py-2 text-sm text-red-300">
            {documentError}
          </div>
        )}

        <div className={`grid grid-cols-1 gap-4 ${canAttachWorkOrderPdf ? 'xl:grid-cols-[minmax(0,1fr)_320px]' : ''}`}>
          <div className="min-w-0 self-start rounded-lg border border-fd-line bg-slate-900/40 overflow-hidden">
            <div className="border-b border-fd-line px-4 py-3">
              <h3 className="text-sm font-semibold text-white">Attached PDFs</h3>
            </div>
            <div className="max-h-[28rem] overflow-y-auto divide-y divide-slate-700">
              {secondaryErrors.documents && (
                <ErrorState
                  message={`Could not verify attached drawings. Previously loaded drawings may be out of date.${lastVerifiedSuffix('documents')}`}
                  onRetry={loadWorkOrder}
                />
              )}
              {secondaryLoading.documents && (
                <p role="status" className="p-4 text-sm text-slate-400">
                  Loading attached drawings…
                </p>
              )}
              {workOrderDocuments.length === 0
                ? !secondaryErrors.documents &&
                  !secondaryLoading.documents && (
                    <EmptyState
                      icon={DocumentTextIcon}
                      title="No drawing PDF attached"
                      description="Upload a PDF or attach an existing drawing to preview the part here."
                      className="px-4 py-5"
                    />
                  )
                : workOrderDocuments.map(document => (
                    <button
                      key={document.id}
                      type="button"
                      aria-label={`Preview ${document.title}`}
                      aria-haspopup="dialog"
                      onClick={() => setSelectedDocumentId(document.id)}
                      className="w-full px-4 py-3 text-left text-slate-300 transition-colors hover:bg-slate-800/50 focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-inset focus-visible:ring-fd-blue"
                    >
                      <div className="flex items-start justify-between gap-3">
                        <div className="min-w-0">
                          <div className="truncate text-sm font-semibold">{document.title}</div>
                          <div className="mt-1 truncate text-xs text-slate-400">
                            {document.file_name || document.document_number}
                          </div>
                        </div>
                        <span className="flex shrink-0 items-center gap-3">
                          <span className="rounded bg-slate-800 px-2 py-0.5 text-xs text-slate-300">
                            {formatFileSize(document.file_size)}
                          </span>
                          <EyeIcon className="h-5 w-5 text-fd-blue" aria-hidden="true" />
                        </span>
                      </div>
                    </button>
                  ))}
            </div>
          </div>

          {canAttachWorkOrderPdf && (
            <div className="min-w-0 space-y-4">
              <form
                onSubmit={handleUploadWorkOrderPdf}
                className="rounded-lg border border-fd-line bg-slate-900/40 p-4 space-y-3"
              >
                <h3 className="text-sm font-semibold text-white">Upload PDF</h3>
                <label className="block">
                  <span className="text-xs font-medium text-slate-400">PDF File</span>
                  <input
                    key={documentUploadInputKey}
                    type="file"
                    aria-label="PDF File"
                    accept=".pdf,application/pdf"
                    onChange={event => {
                      const file = event.target.files?.[0] || null;
                      setDocumentUploadFile(file);
                      if (file && !documentTitle.trim()) {
                        setDocumentTitle(file.name.replace(/\.pdf$/i, ''));
                      }
                      setDocumentError('');
                    }}
                    className="mt-1 block w-full text-sm text-slate-300 file:mr-3 file:rounded file:border-0 file:bg-slate-700 file:px-3 file:py-2 file:text-sm file:font-semibold file:text-slate-100 hover:file:bg-slate-600"
                  />
                </label>
                <label className="block">
                  <span className="text-xs font-medium text-slate-400">Title</span>
                  <input
                    type="text"
                    aria-label="Title"
                    value={documentTitle}
                    onChange={event => setDocumentTitle(event.target.value)}
                    placeholder="Drawing title"
                    className="input mt-1 w-full"
                  />
                </label>
                <Button
                  type="submit"
                  disabled={documentBusy || !documentUploadFile}
                  className="w-full flex items-center justify-center"
                >
                  <ArrowUpTrayIcon className="h-4 w-4 mr-2" />
                  {documentBusy ? 'Uploading...' : 'Upload PDF'}
                </Button>
              </form>

              <form
                onSubmit={handleAttachExistingPdf}
                className="rounded-lg border border-fd-line bg-slate-900/40 p-4 space-y-3"
              >
                <h3 className="text-sm font-semibold text-white">Attach Existing PDF</h3>
                <select
                  value={attachDocumentId}
                  onChange={event => setAttachDocumentId(event.target.value)}
                  className="input w-full"
                >
                  <option value="">
                    {availablePdfDocuments.length === 0 &&
                    !secondaryLoading.documentChoices &&
                    !secondaryErrors.documentChoices
                      ? 'No unassigned PDFs available'
                      : 'Select unassigned PDF'}
                  </option>
                  {availablePdfDocuments.map(document => (
                    <option key={document.id} value={document.id}>
                      {document.title} - {document.file_name || document.document_number}
                    </option>
                  ))}
                </select>
                <Button
                  type="submit"
                  variant="secondary"
                  disabled={documentBusy || !attachDocumentId}
                  className="w-full flex items-center justify-center"
                >
                  <PaperClipIcon className="h-4 w-4 mr-2" />
                  {documentBusy ? 'Attaching...' : 'Attach PDF'}
                </Button>
              </form>
            </div>
          )}
        </div>
      </div>

      {selectedDocument && (
        <WorkOrderPdfPreviewModal
          key={`document-${selectedDocument.id}`}
          source="document"
          sourceId={selectedDocument.id}
          title={selectedDocument.title}
          fileName={selectedDocument.file_name || `${selectedDocument.title}.pdf`}
          description={`${selectedDocument.file_name || selectedDocument.document_number} • Rev ${selectedDocument.revision || '-'} • ${formatCentralDate(selectedDocument.created_at)}`}
          onClose={() => setSelectedDocumentId(null)}
        />
      )}

      {previewNest && (
        <WorkOrderPdfPreviewModal
          key={`nest-${previewNest.id}`}
          source="nest"
          sourceId={previewNest.id}
          title={`Nest ${previewNest.cnc_number || previewNest.nest_name}`}
          fileName={previewNest.document_file_name || `${previewNest.nest_name}.pdf`}
          // The header falls back to `fileName` when no description is given; the
          // owner wants no nest file name on screen, so it is used only as the
          // Download link's `download` attribute.
          description={laserNestSpecLine(previewNest) || 'Laser nest PDF'}
          onClose={() => setPreviewNestId(null)}
        />
      )}

      {/* A replaced nest's change record — readable by anyone who can see the job. */}
      {historyNestId !== null && (
        <NestRevisionHistory
          key={`nest-history-${historyNestId}`}
          title={historyNest ? replaceNestLabel(historyNest) : 'laser nest'}
          laserNestId={historyNestId}
          currentRevision={historyNest?.revision}
          onClose={() => setHistoryNestId(null)}
        />
      )}

      {!nestPanelShown && laserNestPackageCard}

      <JobTimelinePanel key={`timeline-${workOrder.id}`} workOrderId={workOrder.id} />
      {user && ['admin', 'manager', 'supervisor'].includes(user.role) && (
        <JobForecastPanel key={`forecast-${workOrder.id}`} workOrderId={workOrder.id} />
      )}

      <div className="grid grid-cols-1 lg:grid-cols-2 xl:grid-cols-12 gap-4 items-start">
        {isAdminView && (
          <CockpitPanel
            title="Operator Activity (Admin)"
            className="xl:col-span-5"
            headerExtra={
              <span className="text-xs text-slate-400">Live: {activeUsersOnWorkOrder.length} clocked in</span>
            }
          >
            {activeUsersOnWorkOrder.length > 0 ? (
              <div className="overflow-x-auto">
                <table className="min-w-full divide-y divide-slate-700">
                  <thead className="bg-slate-800/50">
                    <tr>
                      <th className="px-3 py-2 text-left text-xs font-medium text-slate-400 uppercase">Operator</th>
                      <th className="px-3 py-2 text-left text-xs font-medium text-slate-400 uppercase">Operation</th>
                      <th className="px-3 py-2 text-left text-xs font-medium text-slate-400 uppercase">Work Center</th>
                      <th className="px-3 py-2 text-left text-xs font-medium text-slate-400 uppercase">Entry Type</th>
                      <th className="px-3 py-2 text-left text-xs font-medium text-slate-400 uppercase">
                        Clocked In (CT)
                      </th>
                    </tr>
                  </thead>
                  <tbody className="bg-fd-panel divide-y divide-slate-700">
                    {activeUsersOnWorkOrder.map(entry => (
                      <tr
                        key={`${entry.user_id}-${entry.clock_in ?? ''}-${entry.operation ?? 'op'}`}
                        className="hover:bg-slate-800/50"
                      >
                        <td className="px-3 py-2 text-sm font-medium text-white truncate">
                          {entry.user_name || userNameById[entry.user_id] || `User #${entry.user_id}`}
                        </td>
                        <td className="px-3 py-2 text-sm text-slate-300 truncate">{entry.operation || '-'}</td>
                        <td className="px-3 py-2 text-sm text-slate-300 truncate">{entry.work_center || '-'}</td>
                        <td className="px-3 py-2 text-sm text-slate-300">
                          {entry.entry_type ? entry.entry_type.toString().replace('_', ' ') : '-'}
                        </td>
                        <td className="px-3 py-2 text-sm text-slate-300 whitespace-nowrap">
                          {formatDateTimeCT(entry.clock_in)}
                        </td>
                      </tr>
                    ))}
                  </tbody>
                </table>
              </div>
            ) : (
              <EmptyState
                icon={UserGroupIcon}
                title="No active operators"
                description="No one is currently clocked in on this work order."
              />
            )}
          </CockpitPanel>
        )}

        <CockpitPanel
          title="Blockers"
          subtitle="Open issues that can stop this work order from moving cleanly."
          className={isAdminView ? 'xl:col-span-7' : 'xl:col-span-12'}
          bodyClassName="lg:max-h-none"
          headerExtra={
            <span className="text-xs font-semibold px-2 py-1 rounded-sm bg-amber-500/20 text-amber-300 w-fit flex items-center gap-1">
              <ExclamationTriangleIcon className="h-3.5 w-3.5" />
              {secondaryLoading.blockers
                ? 'Checking open issues'
                : secondaryErrors.blockers
                  ? 'Unknown open issues'
                  : `${blockers.filter(item => item.status === 'open' || item.status === 'acknowledged').length} open`}
            </span>
          }
        >
          <div id="job-blockers" className="grid grid-cols-1 xl:grid-cols-[1fr_320px] gap-4 scroll-mt-20">
            <div className="space-y-3 xl:max-h-[440px] xl:overflow-y-auto pr-1">
              {secondaryErrors.blockers && (
                <ErrorState
                  message={`Could not verify blockers. Previously loaded issues below may be out of date.${lastVerifiedSuffix('blockers')}`}
                  onRetry={loadWorkOrder}
                />
              )}
              {secondaryLoading.blockers && (
                <p role="status" className="text-sm text-slate-400">
                  Loading blockers…
                </p>
              )}
              {blockers.length === 0
                ? !secondaryErrors.blockers &&
                  !secondaryLoading.blockers && (
                    <div className="rounded-sm border border-fd-line bg-slate-900/40">
                      <EmptyState
                        icon={CheckCircleIcon}
                        title="No blockers reported"
                        description="This work order has no open issues. Use the form to report one if the job is stuck."
                      />
                    </div>
                  )
                : blockers.map(blocker => (
                    <div key={blocker.id} className="rounded-sm border border-fd-line bg-slate-900/40 p-3">
                      <div className="flex flex-col md:flex-row md:items-start md:justify-between gap-3">
                        <div>
                          <div className="flex flex-wrap items-center gap-2">
                            <span className="font-semibold text-white">{blocker.title}</span>
                            <span
                              className={`px-2 py-0.5 rounded text-xs font-semibold ${
                                blocker.severity === 'critical' || blocker.severity === 'high'
                                  ? 'bg-red-500/20 text-red-300'
                                  : blocker.severity === 'medium'
                                    ? 'bg-amber-500/20 text-amber-300'
                                    : 'bg-blue-500/20 text-blue-300'
                              }`}
                            >
                              {blocker.severity}
                            </span>
                            <span
                              className={`px-2 py-0.5 rounded text-xs font-semibold ${
                                blocker.status === 'resolved'
                                  ? 'bg-emerald-500/20 text-emerald-300'
                                  : 'bg-slate-700 text-slate-200'
                              }`}
                            >
                              {blocker.status.replace('_', ' ')}
                            </span>
                          </div>
                          <div className="text-sm text-slate-400 mt-1">
                            {blocker.category.replace('_', ' ')}
                            {blocker.operation_name ? ` • ${blocker.operation_name}` : ''}
                            {blocker.material_part_number ? ` • ${blocker.material_part_number}` : ''}
                          </div>
                          {blocker.note && <p className="text-sm text-slate-300 mt-2">{blocker.note}</p>}
                        </div>
                        {/* RESOLVE is ADMIN/MANAGER/SUPERVISOR on the server. It used to
                        render for every role, so an operator or a viewer staring at a
                        stuck job was shown the one button guaranteed to 403 -- and no
                        other control on this page could get the job moving. Below the
                        gate the copy says who closes a blocker AND points at the thing
                        the reader can actually do, since clearing the hold is open to
                        any authenticated user. Do NOT widen the endpoint to match. */}
                        {(blocker.status === 'open' || blocker.status === 'acknowledged') &&
                          (canResolveBlocker ? (
                            <button
                              type="button"
                              onClick={() => setResolveBlockerTarget(blocker)}
                              disabled={resolvingBlockerId === blocker.id}
                              className="btn-success btn-sm"
                            >
                              {resolvingBlockerId === blocker.id ? 'Resolving...' : 'Resolve'}
                            </button>
                          ) : (
                            <p className="text-xs text-slate-400 md:max-w-[15rem] md:text-right">
                              A supervisor or manager closes a blocker. If it left an operation on hold, you can still
                              clear that hold yourself in Operations / Routing above — clearing a hold does not close
                              the blocker.
                            </p>
                          ))}
                      </div>
                    </div>
                  ))}
            </div>

            <form
              onSubmit={handleCreateBlocker}
              className="rounded-sm border border-fd-line bg-slate-900/40 p-3 space-y-3"
            >
              <h3 className="font-semibold text-white">Report Blocker</h3>
              <div>
                <label htmlFor="blocker-operation" className="text-sm text-slate-400 block mb-1">
                  Operation
                </label>
                <select
                  id="blocker-operation"
                  value={blockerForm.operation_id}
                  onChange={e => setBlockerForm({ ...blockerForm, operation_id: e.target.value })}
                  className="input"
                >
                  <option value="">Whole work order</option>
                  {workOrder.operations.map(op => (
                    <option key={op.id} value={op.id}>
                      {`${operationLabel(op)} - ${op.name}`}
                    </option>
                  ))}
                </select>
              </div>
              <div className="grid grid-cols-2 gap-3">
                <div>
                  <label htmlFor="blocker-category" className="text-sm text-slate-400 block mb-1">
                    Category
                  </label>
                  <select
                    id="blocker-category"
                    value={blockerForm.category}
                    onChange={e =>
                      setBlockerForm({ ...blockerForm, category: e.target.value as WorkOrderBlockerCategory })
                    }
                    className="input"
                  >
                    <option value="material_missing">Material missing</option>
                    <option value="machine_down">Machine down</option>
                    <option value="tooling_missing">Tooling missing</option>
                    <option value="quality_hold">Quality hold</option>
                    <option value="labor_unavailable">Labor unavailable</option>
                    <option value="engineering_question">Engineering question</option>
                    <option value="other">Other</option>
                  </select>
                </div>
                <div>
                  <label htmlFor="blocker-severity" className="text-sm text-slate-400 block mb-1">
                    Severity
                  </label>
                  <select
                    id="blocker-severity"
                    value={blockerForm.severity}
                    onChange={e =>
                      setBlockerForm({ ...blockerForm, severity: e.target.value as WorkOrderBlockerSeverity })
                    }
                    className="input"
                  >
                    <option value="medium">Medium</option>
                    <option value="high">High</option>
                    <option value="critical">Critical</option>
                    <option value="low">Low</option>
                  </select>
                </div>
              </div>
              <div>
                <label htmlFor="blocker-note" className="text-sm text-slate-400 block mb-1">
                  Note
                </label>
                <textarea
                  id="blocker-note"
                  aria-label="Note"
                  value={blockerForm.note}
                  onChange={e => setBlockerForm({ ...blockerForm, note: e.target.value })}
                  className="input"
                  rows={3}
                  maxLength={2000}
                  placeholder="What is stopping the job?"
                />
              </div>
              <Button type="submit" disabled={submittingBlocker} className="w-full">
                {submittingBlocker ? 'Reporting...' : 'Report Blocker'}
              </Button>
            </form>
          </div>
        </CockpitPanel>
      </div>

      {/* Material Ties — the optional link between this work order (or one of
          its operations) and the stock material it depletes. Its own stacked
          section, deliberately not a tab: this page's content is all co-visible.
          `workOrder.updated_at` is the freshness seam — a completion that posts
          consumption bumps the work order, which re-runs the panel's fetch;
          the panel adds no poller of its own. */}
      <MaterialTiesPanel
        workOrderId={workOrder.id}
        workOrderUpdatedAt={workOrder.updated_at}
        // A tie written from the Operations table above does not bump
        // `work_orders.updated_at`, so without this the list right here would go
        // stale the moment someone used the other door onto the same rows.
        refreshToken={tieRefreshToken}
        canEdit={canEditMaterialTies}
        // Only so the panel can compute each tie's live consumption target and flag
        // one that is OVER-consumed — the open loop an office reduce on a COMPLETE
        // operation leaves behind, which nothing else on this page distinguishes
        // from an ordinary tie.
        operations={workOrder.operations}
        notice={<NestTieSummaryNotice summary={nestTieSummary} />}
      />

      {/* Per-operation material tie editor, opened from the Operations table.
          Rendered once here rather than per row so only one dialog exists.
          `onSaved` bumps the token above — a tie write does not touch the work
          order, so nothing else would refresh the panel. */}
      <OperationMaterialTieModal
        open={tieTarget !== null}
        workOrderId={workOrder.id}
        operation={tieTarget}
        operationTarget={tieTarget ? operationRunTarget(tieTarget, workOrder.quantity_ordered) : 0}
        onClose={() => setTieTarget(null)}
        onSaved={() => setTieRefreshToken(token => token + 1)}
      />

      {/* Duplicate this work order's plan onto a new draft. Navigation is the
          caller's job so the dialog stays reusable; the new WO is a draft, so
          landing on it is where the planner reviews and releases. */}
      {canDuplicateWorkOrder && (
        <DuplicateWorkOrderModal
          open={duplicateOpen}
          workOrder={workOrder}
          // This page already has the operations loaded, so the dialog must not
          // re-read the work order just to learn its quantity is nest-derived.
          hasLaserNests={laserNests.length > 0}
          onClose={() => setDuplicateOpen(false)}
          onDuplicated={result => navigate(`/work-orders/${result.work_order.id}`)}
        />
      )}

      {/* Change the part this job builds. Non-optimistic: the page re-reads the
          work order only after the server committed the change. */}
      {canChangePart && (
        <ChangeWorkOrderPartModal
          open={changePartOpen}
          workOrder={workOrder}
          onClose={() => setChangePartOpen(false)}
          onChanged={() => void loadWorkOrder()}
          canCorrectRecordedWork={canCorrectRecordedWork}
        />
      )}

      {/* Catalog this work order's plan under a name. Unlike Duplicate this
          creates NOTHING to navigate to — one row holding a copy of this plan —
          and it must leave this page's record completely untouched, so there is
          no reload on success either. */}
      {canSaveAsTemplate && (
        <SaveAsTemplateModal
          open={saveTemplateOpen}
          workOrder={workOrder}
          // This page already has the nests loaded, so the dialog never has to
          // ask what kind of job this is.
          hasLaserNests={laserNests.length > 0}
          onClose={() => setSaveTemplateOpen(false)}
        />
      )}

      {/* Backflush dry run — the OTHER consumption path: BOM/routing components
          pulled automatically at completion when the finished part has opted in.
          A pure read that writes nothing, loaded on demand. Sits next to the tie
          panel because both legs post to the same ledger and a planner needs to
          see them together. */}
      <BackflushPreviewPanel workOrderId={workOrder.id} />

      {secondaryErrors.materials && (
        <ErrorState
          message={`Could not verify material requirements. Any previously loaded requirements below may be out of date.${lastVerifiedSuffix('materials')}`}
          onRetry={loadWorkOrder}
        />
      )}
      {secondaryLoading.materials && (
        <p role="status" className="text-sm text-slate-400">
          Loading material requirements…
        </p>
      )}
      {secondaryErrors.documentChoices && (
        <ErrorState
          message={`Could not load available drawings to attach.${lastVerifiedSuffix('documentChoices')}`}
          onRetry={loadWorkOrder}
        />
      )}
      {secondaryLoading.documentChoices && (
        <p role="status" className="text-sm text-slate-400">
          Loading available drawings…
        </p>
      )}
      {/* Material Requirements */}
      {materialReqs && materialReqs.has_bom && materialReqs.materials.length > 0 && (
        <div className="card card-compact">
          <div className="flex items-center justify-between mb-3 gap-3">
            <div className="flex items-center gap-2 min-w-0">
              <CubeIcon className="h-5 w-5 text-slate-400 flex-shrink-0" />
              <h2 className="card-title">Material Requirements</h2>
            </div>
            <span className="text-sm text-slate-400 truncate">
              BOM Rev {materialReqs.bom_revision} • Qty: {materialReqs.quantity_ordered}
            </span>
          </div>

          <div className="overflow-x-auto lg:max-h-[clamp(320px,45vh,520px)] lg:overflow-y-auto">
            <table className="min-w-full divide-y divide-slate-700">
              <thead className="bg-slate-800/50">
                <tr>
                  <th className="px-3 py-2 text-left text-xs font-medium text-slate-400 uppercase">Item</th>
                  <th className="px-3 py-2 text-left text-xs font-medium text-slate-400 uppercase">Part Number</th>
                  <th className="px-3 py-2 text-left text-xs font-medium text-slate-400 uppercase">Description</th>
                  <th className="px-3 py-2 text-left text-xs font-medium text-slate-400 uppercase">Type</th>
                  <th className="px-3 py-2 text-right text-xs font-medium text-slate-400 uppercase">Qty/Asm</th>
                  <th className="px-3 py-2 text-right text-xs font-medium text-slate-400 uppercase">Qty Required</th>
                  <th className="px-3 py-2 text-right text-xs font-medium text-slate-400 uppercase">Scrap</th>
                  <th className="px-3 py-2 text-right text-xs font-medium text-slate-400 uppercase">Total Needed</th>
                  <th className="px-3 py-2 text-left text-xs font-medium text-slate-400 uppercase">UOM</th>
                </tr>
              </thead>
              <tbody className="bg-fd-panel divide-y divide-slate-700">
                {materialReqs.materials.map(mat => (
                  <tr key={mat.bom_item_id} className={mat.is_optional ? 'bg-yellow-500/10' : 'hover:bg-slate-800/50'}>
                    <td className="px-3 py-2 text-sm font-medium">{mat.item_number}</td>
                    <td className="px-3 py-2 text-sm font-medium text-blue-600">{mat.part_number}</td>
                    <td className="px-3 py-2 text-sm text-slate-300">{mat.part_name}</td>
                    <td className="px-3 py-2">
                      <span
                        className={`text-xs px-2 py-1 rounded ${
                          mat.part_type === 'purchased'
                            ? 'bg-green-500/20 text-green-300'
                            : mat.part_type === 'manufactured'
                              ? 'bg-blue-500/20 text-blue-300'
                              : mat.part_type === 'raw_material'
                                ? 'bg-yellow-500/20 text-yellow-300'
                                : 'bg-slate-800 text-slate-100'
                        }`}
                      >
                        {mat.part_type.replace('_', ' ')}
                      </span>
                    </td>
                    <td className="px-3 py-2 text-sm text-right">{mat.quantity_per_assembly}</td>
                    <td className="px-3 py-2 text-sm text-right font-medium">{mat.quantity_required}</td>
                    <td className="px-3 py-2 text-sm text-right text-slate-400">
                      {mat.scrap_allowance > 0 ? `+${mat.scrap_allowance}` : '-'}
                    </td>
                    <td className="px-3 py-2 text-sm text-right font-bold text-green-400">{mat.total_required}</td>
                    <td className="px-3 py-2 text-sm text-slate-400">{mat.unit_of_measure}</td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>

          <div className="mt-3 text-sm text-slate-400">
            <span className="bg-yellow-500/10 px-2 py-1 rounded-sm">Optional items</span> highlighted in yellow
          </div>
        </div>
      )}

      {/* Part-less (standalone laser nest) WOs have no part to hang a BOM on —
          skip the "No BOM" nudge entirely rather than pointing at a part that
          doesn't exist. */}
      {materialReqs &&
        !materialReqs.has_bom &&
        !secondaryErrors.materials &&
        !secondaryLoading.materials &&
        workOrder.part_id != null && (
          <div className="card card-compact">
            <EmptyState
              icon={CubeIcon}
              title="No BOM defined for this part"
              description="Material requirements will appear here once a bill of materials is added."
            />
          </div>
        )}

      {canManageNests && (
        <>
          <LaserNestManualModal
            open={nestModalOpen}
            onClose={() => setNestModalOpen(false)}
            workOrderId={workOrder.id}
            nest={nestModalTarget}
            // Operation-scoped material ties hang off this id — the edit path
            // had been discarding it even though the caller already has it.
            workOrderOperationId={nestModalOperationId}
            onSaved={handleNestSaved}
          />
          <LaserNestImportWizard
            open={nestImportWizardOpen}
            onClose={() => setNestImportWizardOpen(false)}
            workOrderId={workOrder.id}
            onImported={handleNestPackageImported}
          />
          <ReplaceNestDialog
            target={replaceNestTarget}
            onClose={() => setReplaceNestTarget(null)}
            onReplaced={handleNestReplaced}
          />
          <ApplyNestToTemplatesDialog
            revision={templateFollowUp?.revision ?? null}
            templates={templateFollowUp?.templates ?? []}
            onClose={() => setTemplateFollowUp(null)}
            onApplied={() => void loadWorkOrder()}
          />
        </>
      )}

      {/* Supervisor "Correct count" — office over-count correction (reduce-
          production). Non-optimistic: the count on screen only changes via the
          post-success refetch, and a refusal renders verbatim INLINE below. */}
      <Modal
        open={correctTarget !== null}
        onClose={() => {
          // Don't let the user dismiss mid-request; reflect only server state.
          if (correctingOpId !== null) return;
          closeCorrectModal();
        }}
        size="md"
        padded={false}
        scroll={false}
      >
        {correctTarget && (
          <>
            <div className="modal-header">
              <h3 className="text-lg font-semibold">
                Correct Count — {operationLabel(correctTarget)} {correctTarget.name}
              </h3>
              <button
                onClick={closeCorrectModal}
                disabled={correctingOpId !== null}
                className="p-2 rounded-lg hover:bg-slate-800 disabled:opacity-50 disabled:cursor-not-allowed"
                aria-label="Close"
              >
                <XMarkIcon className="h-5 w-5" />
              </button>
            </div>

            <div className="modal-body space-y-4">
              <div className="rounded-sm border border-amber-500/40 bg-amber-500/10 px-3 py-2 text-xs text-amber-200/90">
                Removes over-reported good quantity from this operation — a miscount correction, not scrap. Recorded on
                the audit trail with your name and reason.
              </div>

              <p className="text-sm text-slate-400">
                Completed now:{' '}
                <span className="font-semibold text-white">
                  {correctTarget.quantity_complete} /{' '}
                  {Number(correctTarget.component_quantity || workOrder.quantity_ordered || 0)}
                </span>
              </p>

              <div>
                <label htmlFor="wo-correct-qty" className="label">
                  Quantity to remove
                </label>
                <input
                  id="wo-correct-qty"
                  type="number"
                  inputMode="decimal"
                  min={0}
                  value={correctData.quantity}
                  onChange={e => {
                    setCorrectData({ ...correctData, quantity: Number(e.target.value) || 0 });
                    // The reopen offer was for the quantity the server refused;
                    // a different quantity must be asked about again.
                    setCorrectReopenOffered(false);
                  }}
                  className="input h-12 text-center text-xl font-bold"
                  aria-label="Quantity to remove"
                  autoFocus
                />
              </div>

              <div>
                <label htmlFor="wo-correct-reason" className="label">
                  Reason for correction{' '}
                  <span aria-hidden="true" className="text-fd-red">
                    *
                  </span>
                </label>
                <input
                  id="wo-correct-reason"
                  type="text"
                  maxLength={255}
                  value={correctData.reason}
                  onChange={e => setCorrectData({ ...correctData, reason: e.target.value })}
                  className="input"
                  placeholder="e.g. operator double-scanned the tray"
                  aria-label="Reason for correction"
                  aria-required="true"
                />
                <p className="mt-1 text-xs text-slate-400">Recorded on the audit trail. Required.</p>
              </div>

              {/* Server refusal, INLINE and verbatim — the primary display. */}
              {correctError && (
                <div
                  role="alert"
                  data-testid="wo-correct-error"
                  className="rounded-sm border border-red-500/60 bg-red-500/10 px-4 py-3 text-base font-semibold text-red-300"
                >
                  {correctError}
                </div>
              )}
              {/* Owner ruling 1: the refusal above said this correction would leave a
                  completed operation short. Reopening is a real status change (back
                  to in progress, the operations it was releasing wait again), so it
                  is a separate, explicit confirm — never folded into the first try. */}
              {correctReopenOffered && (
                <p data-testid="wo-correct-reopen-note" className="text-sm text-amber-200/90">
                  Reopening returns {operationLabel(correctTarget)} to in progress. It must be completed again — with
                  any short reported as scrap — and operations waiting on it go back to waiting.
                </p>
              )}
            </div>

            <div className="modal-footer">
              <Button variant="secondary" onClick={closeCorrectModal} disabled={correctingOpId !== null}>
                Cancel
              </Button>
              <button
                type="button"
                onClick={() => void handleCorrectSubmit(correctReopenOffered)}
                disabled={
                  correctingOpId !== null ||
                  Number(correctData.quantity || 0) <= 0 ||
                  correctData.reason.trim().length === 0
                }
                className="btn-danger disabled:opacity-50 disabled:cursor-not-allowed"
              >
                {correctingOpId !== null ? (
                  <ArrowPathIcon className="h-5 w-5 animate-spin" />
                ) : correctReopenOffered ? (
                  <>
                    <ArrowPathIcon className="h-5 w-5 mr-2 inline" />
                    Reopen {operationLabel(correctTarget)} and correct
                  </>
                ) : (
                  <>
                    <MinusCircleIcon className="h-5 w-5 mr-2 inline" />
                    Remove from Completed
                  </>
                )}
              </button>
            </div>
          </>
        )}
      </Modal>

      <CompleteWorkModal
        open={completeTarget !== null && (completeTarget.kind === 'work_order' || completeOperation !== null)}
        onClose={() => {
          // Don't let the user dismiss mid-request; reflect only server state.
          if (completing || completingOpId !== null) return;
          setCompleteTarget(null);
        }}
        submitting={completeTarget?.kind === 'operation' ? completingOpId === completeTarget.operationId : completing}
        onSubmit={handleCompleteSubmit}
        error={completeError}
        title={
          completeOperation
            ? `Complete operation "${completeOperation.name}"`
            : `Complete work order ${workOrder.work_order_number}`
        }
        // Owner ruling 1: both fields are TOTALS prefilled with what is RECORDED,
        // and every figure the modal reasons with is the server's (the S12 read
        // model) — the operation's good ceiling / upstream short, the work order's
        // deliverable / accounted loss.
        {...(completeOperation
          ? {
              mode: 'operation' as const,
              subtitle: `Target: ${formatShortQuantity(operationRunTarget(completeOperation, workOrder.quantity_ordered))}${completeOperation.laser_nest ? ' runs' : ''}. Enter the totals, including work already recorded.`,
              target: operationRunTarget(completeOperation, workOrder.quantity_ordered),
              recordedComplete: Number(completeOperation.quantity_complete || 0),
              recordedScrapped: Number(completeOperation.quantity_scrapped || 0),
              upstreamShort: completeOperation.upstream_quantity_short,
              goodCeiling: completeOperation.quantity_good_ceiling,
              laborRecorded: operationMayHaveLabor(completeOperation),
              floorRecorded: completeOperation.quantity_recorded_good,
              isNest: !!completeOperation.laser_nest,
              subjectLabel: operationLabel(completeOperation),
            }
          : {
              mode: 'work_order' as const,
              subtitle: `Ordered: ${workOrder.quantity_ordered}. This completes all remaining operations and may bypass required process-step records.`,
              target: Number(workOrder.quantity_ordered || 0),
              recordedComplete: Number(workOrder.quantity_complete || 0),
              recordedScrapped: Number(workOrder.quantity_scrapped || 0),
              accountedLoss: workOrder.quantity_accounted_loss,
              deliverable: workOrder.quantity_deliverable,
              subjectLabel: workOrder.work_order_number,
            })}
      />

      {/* Resume Work Order confirm. Non-optimistic: `pending` refuses backdrop /
          Escape while the call is on the wire. A retryable refusal (503 audit not
          saved, 403, network) keeps the dialog open beside the action; a refusal
          that means the job moved (400 not on hold, 404, 409) closes it and
          re-reads the page — see handleConfirmResume. */}
      <Modal open={parentLinkOpen} onClose={() => setParentLinkOpen(false)} size="lg">
        <h3 className="text-lg font-semibold">Link parent assembly</h3>
        <p className="mt-2 text-sm text-fd-body">
          Pick the assembly work order this nest package is cutting for. Choose{' '}
          <span className="font-medium">No parent assembly</span> to unlink.
        </p>
        <div className="mt-4">
          {parentLinkError && (
            <p className="mb-2 text-sm text-fd-red" role="alert">
              Could not load assembly work orders.
            </p>
          )}
          <FormField label="Parent assembly work order">
            {({ id }) => (
              <ComboBox
                id={id}
                ariaLabel="Parent assembly work order"
                options={parentLinkOptions}
                value={parentLinkId}
                onChange={setParentLinkId}
                emptyOptionLabel="No parent assembly"
                placeholder={parentLinkLoading ? 'Loading assembly work orders…' : 'Search assembly work orders'}
                noResultsLabel="No matching assembly work order."
                disabled={parentLinkSaving || parentLinkLoading}
                minPopupWidth={560}
                nowrapLabels
                className="input w-full"
              />
            )}
          </FormField>
        </div>
        <div className="mt-4 flex justify-end gap-2">
          <Button type="button" variant="secondary" onClick={() => setParentLinkOpen(false)}>
            Cancel
          </Button>
          <LoadingButton
            type="button"
            loading={parentLinkSaving}
            onClick={() => {
              setParentLinkSaving(true);
              void api
                .linkLaserWorkOrderParent(workOrder.id, parentLinkId ? Number(parentLinkId) : null)
                .then(async () => {
                  showToast('success', 'Parent assembly link saved.');
                  setParentLinkOpen(false);
                  await loadWorkOrder();
                })
                .catch(err => showToast('error', err.response?.data?.detail || 'The parent link could not be saved.'))
                .finally(() => setParentLinkSaving(false));
            }}
          >
            Save link
          </LoadingButton>
        </div>
      </Modal>

      {/* Release with untied laser nests — a WARNING; Release still goes ahead. */}
      <ConfirmDialog
        open={releaseWarning !== null}
        title="Release with untied nests?"
        message={releaseWarning ?? ''}
        confirmLabel="Release anyway"
        cancelLabel="Not yet"
        pending={releasing}
        variant="warning"
        onConfirm={() => void handleConfirmReleaseWithUntied()}
        onCancel={() => {
          if (!releasing) setReleaseWarning(null);
        }}
      />

      <ConfirmDialog
        open={resumeConfirmOpen}
        title="Resume Work Order"
        message={RESUME_WORK_ORDER_MESSAGE}
        confirmLabel="Resume Work Order"
        cancelLabel="Keep it on hold"
        pending={resuming}
        variant="warning"
        onConfirm={handleConfirmResume}
        onCancel={() => {
          if (!resuming) setResumeConfirmOpen(false);
        }}
      />

      <ConfirmDialog
        open={returnToDraftOpen}
        title="Return to Draft"
        message="This takes the job off the floor and parks unstarted operations as pending. Release stays the step that authorizes production. A job with recorded work cannot return to draft."
        confirmLabel="Return to Draft"
        cancelLabel="Cancel"
        pending={returningToDraft}
        variant="warning"
        onConfirm={handleConfirmReturnToDraft}
        onCancel={() => {
          if (!returningToDraft) setReturnToDraftOpen(false);
        }}
      />

      {/* Hold Work Order confirm — the version-gated PUT; closes only on success. */}
      <ConfirmDialog
        open={holdConfirmOpen}
        title="Hold Work Order"
        message={HOLD_WORK_ORDER_MESSAGE}
        confirmLabel="Hold Work Order"
        cancelLabel="Cancel"
        pending={holding}
        variant="warning"
        onConfirm={handleConfirmHold}
        onCancel={() => {
          if (!holding) setHoldConfirmOpen(false);
        }}
      />

      {/* Resolve-blocker note (replaces the native prompt) */}
      <InputDialog
        open={resolveBlockerTarget !== null}
        title="Resolve Blocker"
        message={resolveBlockerTarget ? `Resolve blocker "${resolveBlockerTarget.title}"?` : undefined}
        label="Resolution note"
        defaultValue="Resolved"
        submitLabel="Resolve"
        pending={resolveBlockerTarget !== null && resolvingBlockerId === resolveBlockerTarget.id}
        onSubmit={handleResolveBlocker}
        onCancel={() => {
          if (resolvingBlockerId === null) setResolveBlockerTarget(null);
        }}
      />

      {/* Clear Hold confirm. `variant="warning"` rather than danger: lifting a
          hold destroys nothing, but it is not routine either -- the message
          states WHY the operation is held (who, when, the open blocker's
          category / title / note) and the two things clearing it does NOT do.
          `pending` keeps it non-optimistic: backdrop and Escape are refused
          while the call is on the wire, and it closes only on success, so a
          refusal stays readable against the row that was clicked. */}
      <ConfirmDialog
        open={clearHoldTarget !== null}
        title="Clear hold on this operation"
        message={clearHoldTarget ? clearHoldMessage(clearHoldTarget, workOrder.work_order_number) : ''}
        confirmLabel="Clear hold"
        cancelLabel="Leave it on hold"
        pending={clearHoldTarget !== null && clearingHoldOpId === clearHoldTarget.id}
        variant="warning"
        onConfirm={handleConfirmClearHold}
        onCancel={() => {
          if (clearingHoldOpId === null) setClearHoldTarget(null);
        }}
      />

      {/* Delete work order confirm (soft delete — server may refuse) */}
      <ConfirmDialog
        open={deleteConfirmOpen}
        title="Delete Work Order"
        message={
          CURRENT_WORK_ORDER_STATUSES.includes(workOrder.status)
            ? `Delete current work order ${workOrder.work_order_number}?\n\nThis removes it from active lists, scheduling, and shop floor queues while preserving the record for audit/restore.\n\nYou can put it back from Work Orders \u2192 Deleted.`
            : `Delete work order ${workOrder.work_order_number}?\n\nThis removes it from active lists while preserving the record for audit/restore.\n\nYou can put it back from Work Orders \u2192 Deleted.`
        }
        confirmLabel="Delete"
        pending={deleting}
        variant="danger"
        onConfirm={handleConfirmDelete}
        onCancel={() => {
          if (!deleting) setDeleteConfirmOpen(false);
        }}
      />

      {/* Lost-update guard, shared by both inline editors (notes, due date).
          The page refetches on any work-order broadcast, so the optimistic-lock
          `version` alone would let a concurrent edit be overwritten with a clean
          200 — this is what turns that silent loss into a decision. See
          handleNotesSave / handleDueDateSave. */}
      <ConfirmDialog
        open={fieldConflict !== null}
        title={
          fieldConflict?.kind === 'due_date'
            ? 'Due date changed by someone else'
            : fieldConflict?.kind === 'unit_number'
              ? 'Unit # changed by someone else'
              : fieldConflict?.kind === 'customer_po'
                ? 'Customer PO changed by someone else'
                : fieldConflict?.kind === 'customer_name'
                  ? 'Customer changed by someone else'
                  : fieldConflict?.kind === 'assembly_unit'
                    ? 'Assembly changed by someone else'
                    : 'Notes changed by someone else'
        }
        message={
          fieldConflict
            ? `Someone else changed the ${fieldConflict.fields} ` +
              `on ${workOrder.work_order_number} while you were editing.\n\n` +
              'Saving replaces their version with yours. Your draft is kept either way — ' +
              'keep editing, then cancel the editor if you want to read theirs first.'
            : ''
        }
        confirmLabel="Replace with mine"
        cancelLabel="Keep editing"
        pending={conflictPending}
        variant="warning"
        onConfirm={handleConflictReplace}
        onCancel={() => {
          if (!conflictPending) setFieldConflict(null);
        }}
      />

      <ConfirmDialog
        open={holdNestTarget !== null}
        title="Put nest on hold"
        message={
          holdNestTarget
            ? `${operationLabel(holdNestTarget)} on ${workOrder.work_order_number}\n\n` +
              'Temporarily pause this nest? Active time entries will be stopped. ' +
              'The nest, drawing and planned runs stay on this work order. ' +
              'Use Clear hold to return it to work.'
            : ''
        }
        confirmLabel="Hold nest"
        cancelLabel="Keep available"
        pending={holdingNestOpId !== null}
        variant="warning"
        onConfirm={handleConfirmHoldNest}
        onCancel={() => {
          if (holdingNestOpId === null) setHoldNestTarget(null);
        }}
      />

      <ConfirmDialog
        open={restoreNestTarget !== null}
        title="Restore cancelled nest"
        message={
          restoreNestTarget
            ? `${operationLabel(restoreNestTarget)} on ${workOrder.work_order_number}\n\n` +
              'Restore this nest and add its planned runs back to the work order? ' +
              'Its original drawing and production history are retained. ' +
              'Open blockers stay open and keep the operation on hold.'
            : ''
        }
        confirmLabel="Restore nest"
        cancelLabel="Keep cancelled"
        pending={nestActionId !== null}
        variant="warning"
        onConfirm={handleConfirmRestoreNest}
        onCancel={() => {
          if (nestActionId === null) setRestoreNestTarget(null);
        }}
      />

      {/* Delete laser nest confirm */}
      <ConfirmDialog
        open={deleteNestTarget !== null}
        title="Cancel laser nest"
        message={
          deleteNestTarget
            ? `Cancel laser nest ${deleteNestTarget.cnc_number || deleteNestTarget.nest_name}? This removes its planned runs from the work order. You can restore it from its operation row.`
            : ''
        }
        confirmLabel="Cancel nest"
        cancelLabel="Keep nest"
        pending={deleteNestTarget !== null && nestActionId === deleteNestTarget.id}
        variant="danger"
        onConfirm={handleConfirmDeleteNest}
        onCancel={() => {
          if (nestActionId === null) setDeleteNestTarget(null);
        }}
      />
    </div>
  );
}
