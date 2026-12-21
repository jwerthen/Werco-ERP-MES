import React, { useCallback, useEffect, useMemo, useRef, useState } from 'react';
import { useLocation, useNavigate } from 'react-router-dom';
import {
  ArrowLeftIcon,
  PlusIcon,
} from '@heroicons/react/24/outline';
import api from '../services/api';
import { useAuth } from '../context/AuthContext';
import { useCompany } from '../context/CompanyContext';
import { ActiveJob, KioskQueueWorkCenter, LaserNestInfo, MyActiveJobResponse, ResumeOpenBlocker, WorkCenter } from '../types';
import {
  clearKioskWorkstation,
  getKioskIdleLogoutSeconds,
  getKioskWorkCenterCode,
  getKioskWorkCenterId,
  readKioskWorkstation,
  saveKioskWorkstation,
} from '../utils/kiosk';
import { formatCentralDateTime, formatCentralTime } from '../utils/centralTime';
import { startBlockKind, startBlockedLabel } from '../utils/startBlock';
import { floorCheckInRefusal, floorCompleteRefusal, nextStepForReason } from '../utils/floorRefusal';
import FloorRefusalReason from '../components/shopfloor/FloorRefusalReason';
import { QualificationJobChip } from '../components/shopfloor/QualificationAlertBanner';
import { useKioskIdleLogout } from '../hooks/useKioskIdleLogout';
import { usePageTitle } from '../hooks/usePageTitle';
import { useWakeLock } from '../hooks/useWakeLock';
import { UnitBadge } from '../components/ui';
import KioskBadgeLogin from '../components/kiosk/KioskBadgeLogin';
import KioskWorkstationPicker from '../components/kiosk/KioskWorkstationPicker';
import KioskNcrFiledScreen from '../components/kiosk/KioskNcrFiledScreen';
import KioskQueueCard from '../components/kiosk/KioskQueueCard';
import KioskHeldCard from '../components/kiosk/KioskHeldCard';
import KioskResumeConfirmModal from '../components/kiosk/KioskResumeConfirmModal';
import KioskBlockerStillOpenScreen from '../components/kiosk/KioskBlockerStillOpenScreen';
import KioskCorrectionScreen from '../components/kiosk/KioskCorrectionScreen';
import KioskReportModal from '../components/kiosk/KioskReportModal';
import KioskHoldModal from '../components/kiosk/KioskHoldModal';
import KioskSuggestModal from '../components/kiosk/KioskSuggestModal';
import KioskMySuggestionsList, { RESPONSE_WITHHELD_DESK } from '../components/kiosk/KioskMySuggestionsList';
import { useMySuggestions } from '../hooks/useMySuggestions';
import { resolveSuggestionPhoto, type UploadedSuggestionPhoto } from '../components/kiosk/suggestionPhoto';
import KioskCompleteModal from '../components/kiosk/KioskCompleteModal';
import type { KioskCompleteMode } from '../components/kiosk/KioskCompleteModal';
import KioskDocViewer, { KioskDocTab, KioskDocTransport } from '../components/kiosk/KioskDocViewer';
import KioskStepsPanel, { StepsTransport } from '../components/kiosk/KioskStepsPanel';
import KioskOneTapLane from '../components/kiosk/KioskOneTapLane';
import KioskModal, { KioskModalClose } from '../components/kiosk/KioskModal';
import { useOneTapPieces, isDefinitiveHttpRefusal } from '../components/kiosk/useOneTapPieces';
import type { OneTapBinding } from '../components/kiosk/useOneTapPieces';
import {
  addStranded,
  clearStranded,
  clearStrandedByKey,
  readStranded,
} from '../components/kiosk/oneTapStrandedStore';
import type { StrandedOneTapRecord } from '../components/kiosk/oneTapStrandedStore';
import KioskJobNotes from '../components/kiosk/KioskJobNotes';
import { KioskChangeList } from '../components/kiosk/KioskChangedChip';
import { VerifyChangeOnWorkOrderDialog } from '../components/parts/changeLog/VerifyChangeOnWorkOrderDialog';
import { canVerifyPartChange } from '../utils/recordWriteAccess';
import type { FloorChangeFlag } from '../types/partChange';
import DispatchNoticeBanner from '../components/kiosk/DispatchNoticeBanner';
import HelpButton from '../components/help/HelpButton';
import ClockPromptBanner from '../components/kiosk/ClockPromptBanner';
import KioskChoiceDialog from '../components/kiosk/KioskChoiceDialog';
import { useClockPrompts } from '../hooks/useClockPrompts';
import type { ClockPrompt } from '../types/laborAi';
import { findSingleJobConflict, openJobLabel, singleJobConflictDialog } from '../utils/singleJobConflict';
import { useDispatchNotice } from '../hooks/useDispatchNotice';
import type { DispatchNoticeSource } from '../hooks/useDispatchNotice';
import LaserNestOperatorPanel from '../components/laser/LaserNestOperatorPanel';
import {
  KIOSK_SOURCE,
  KioskQueueItem,
  KioskWorkCenterQueueResponse,
  formatElapsed,
  formatOperationLabel,
  formatStepsChip,
  kioskErrorMessage,
} from '../components/kiosk/kioskConstants';
import { resumeToast, stillOpenBlockers } from '../components/kiosk/heldOperations';
import {
  clockedOutStepsMessage,
  extractClockOutStepsIncomplete,
  extractStepsIncomplete,
  stepsIncompleteMessage,
} from '../utils/processSheetErrors';
import type { MissingStepInfo, QualityHoldResult } from '../types/processSheet';
import type { FloorSuggestionPayload } from '../types/partChange';
import ProductionRecoveryNotice from '../components/kiosk/ProductionRecoveryNotice';
import NestRevisionChip from '../components/laser/NestRevisionChip';
import { useProductionReportRequest } from '../components/kiosk/useProductionReportRequest';
import { isTerminalProductionRefusal, operationStatusLabel } from '../components/kiosk/productionRecovery';
import { useScrapReasonCodes } from '../hooks/useScrapReasonCodes';
import {
  clockOutOperationStatus,
  formatShortQuantity,
  goodCeiling as resolveGoodCeiling,
} from '../utils/shortCount';

const POLL_INTERVAL_MS = 15_000;

/**
 * The two payloads that carry dispatch notices to this kiosk: the station's
 * queue (`dispatch_notice`, this machine) and the operator's my-active-job
 * (`dispatch_notices`, every machine they are clocked in at). Each keeps its own
 * `server_time`, the only clock a notice is aged against.
 */
interface KioskNoticeSources {
  queue: DispatchNoticeSource;
  activeJob: DispatchNoticeSource;
}

const NO_NOTICE_SOURCES: KioskNoticeSources = { queue: {}, activeJob: {} };

type KioskView =
  | { name: 'queue' }
  | { name: 'confirm'; item: KioskQueueItem }
  | { name: 'production'; job: ActiveJob; tab: 'good' | 'scrap' }
  // Over-count correction (reduce-production) — walk back good pieces the
  // operator OVER-reported on their own open clock-in. Server-gated, non-optimistic.
  | { name: 'correct'; job: ActiveJob }
  // COMPLETE (`finish`) and CLOCK OUT · KEEP OPEN (`leave_open`) share one overlay
  // (owner ruling 1): both ride the clock-out; only `finish` then closes the operation.
  | { name: 'complete'; job: ActiveJob; mode: KioskCompleteMode }
  | { name: 'hold'; job: ActiveJob }
  // SUGGEST (Unit Change Log PR 5a): a floor suggestion to engineering on the running
  // job. Production keeps running — no status flip, no clock-out. Non-optimistic: the
  // overlay stays up with the server's refusal until the operator cancels.
  | { name: 'suggest'; job: ActiveJob }
  // MY SUGGESTIONS (Unit Change Log PR 8): the operator's own suggestions and the office's
  // responses. Read-only; opening it refetches the list.
  | { name: 'mySuggestions' }
  // Lifting a hold from the queue. Server-gated (400 when the op is not held)
  // ⇒ non-optimistic: the confirm stays up until the server answers.
  | { name: 'resumeConfirm'; item: KioskQueueItem }
  // The resume landed but left blockers OPEN. Its own view, like ncrFiled, so
  // the 15s queue poll can't yank the warning off the screen mid-read.
  | {
      name: 'blockerStillOpen';
      blockers: ResumeOpenBlocker[];
      jobLabel: string;
      // The held row's work-order start refusal (verbatim) and status, frozen
      // at the resume: only the operation's hold came off.
      startBlockedReason?: string | null;
      workOrderStatus?: string | null;
    }
  | { name: 'steps'; operationId: number; jobLabel: string; missing?: MissingStepInfo[] | null }
  // Full-screen drawing / nest viewer (Foundry 1h).
  | { name: 'viewer'; operationId: number; initialTab: KioskDocTab }
  // One-tap OOT hold succeeded: the NCR number must stay readable (queue
  // refreshes must not yank it), so it gets its own view like every other verb.
  | { name: 'ncrFiled'; result: QualityHoldResult; jobLabel: string };

/**
 * The logged-in operator's session drives the main api client directly. Every
 * WRITE reports source:"kiosk" — the same A0.1 adoption-telemetry channel
 * clock-in sends (this kiosk uses a normal session, so unlike the crew
 * station's badge tokens the server has no credential to derive it from).
 */
const OPERATOR_STEPS_TRANSPORT: StepsTransport = {
  fetchView: (operationId) => api.getOperationSteps(operationId),
  createRecord: (operationId, stepId, data) =>
    api.recordOperationStep(operationId, stepId, { ...data, source: KIOSK_SOURCE }),
  supersedeRecord: (operationId, stepId, recordId, data) =>
    api.supersedeOperationStepRecord(operationId, stepId, recordId, { ...data, source: KIOSK_SOURCE }),
  uploadAttachment: (operationId, stepId, file) => api.uploadOperationStepAttachment(operationId, stepId, file),
  qualityHold: (operationId, stepId, data) =>
    api.raiseStepQualityHold(operationId, stepId, { ...data, source: KIOSK_SOURCE }),
};

/** Doc-viewer transport: session-authed, shop-floor-fenced reads. Never navigates. */
const OPERATOR_DOC_TRANSPORT: KioskDocTransport = {
  fetchOperationDocuments: (operationId) => api.getOperationDocuments(operationId),
  fetchDocumentBlob: (documentId) => api.fetchShopFloorDocumentBlob(documentId),
};

/**
 * Fence-safe nest-PDF fetcher for LaserNestOperatorPanel on THIS kiosk: the
 * shop-floor inline route via the session client (the /kiosk interceptor guard
 * rejects instead of navigating on a dead session — previewing a nest must
 * never bounce the station to /login).
 */
function operatorNestPdfFetcher(nest: LaserNestInfo | null | undefined): (() => Promise<string>) | undefined {
  if (!nest || nest.document_id == null) return undefined;
  const documentId = nest.document_id;
  return () => api.fetchShopFloorDocumentBlob(documentId);
}

interface KioskToast {
  id: number;
  type: 'success' | 'error' | 'info';
  message: string;
}

let toastSeq = 0;

function jobLabel(job: ActiveJob): string {
  return `${job.work_order_number || '—'} · ${formatOperationLabel(job.operation_number)} ${
    job.operation_name || ''
  }`.trim();
}

/**
 * Everything a one-tap delta needs in order to POST — which on this surface is
 * just the operation, because the credential is the page's own logged-in session
 * rather than a badge token (the crew station carries one in its target).
 *
 * It rides INSIDE the binding, so the id and the stamp travel together and the
 * request is addressed by the same object the binding check validated.
 */
interface OperatorOneTapTarget {
  operationId: number;
}

/**
 * How long the idle logout waits for the one-tap flush before dropping the
 * credential anyway.
 *
 * The shared Axios client sets no default timeout, so an un-answered request
 * would otherwise hold the station SIGNED IN indefinitely — the precise thing
 * the idle timeout exists to prevent, on an unattended shop tablet. Losing the
 * race costs nothing: the request is already on the wire with its header, and a
 * delta that never settles stays pending for the teardown seam to write down.
 */
const IDLE_FLUSH_GRACE_MS = 4000;

/** "00:05" — blocker downtime as H:MM/HH:MM from minutes. */
function formatDowntime(minutes: number): string {
  const total = Math.max(0, Math.round(minutes));
  const h = Math.floor(total / 60);
  const m = total % 60;
  return `${String(h).padStart(2, '0')}:${String(m).padStart(2, '0')}`;
}

/** "41s" / "2m 05s" — average seconds per piece. */
function formatAvgPerPc(seconds: number): string {
  if (seconds < 60) return `${Math.round(seconds)}s`;
  const m = Math.floor(seconds / 60);
  const s = Math.round(seconds % 60);
  return `${m}m ${String(s).padStart(2, '0')}s`;
}

const CLOCK_OPTIONS: Intl.DateTimeFormatOptions = {
  hour: '2-digit',
  minute: '2-digit',
  second: '2-digit',
  hour12: false,
};

const TIME_HM_OPTIONS: Intl.DateTimeFormatOptions = { hour: '2-digit', minute: '2-digit', hour12: false };

/**
 * A0.3 Operator kiosk — touch-first station screen at /kiosk, in the Foundry
 * redesign chrome (design handoff 1a/1b/1c–1g/1i + the 1h doc viewer).
 *
 * Badge login → running job + queue split → report/hold/complete overlays.
 * Every mutation reports source:"kiosk" (A0.1 adoption telemetry). Backend
 * gating errors (sequence/predecessor/hold) are surfaced VERBATIM, never
 * suppressed, and every verb is server-gated ⇒ NON-optimistic. No supervisor
 * verbs live here.
 */
export default function OperatorKiosk() {
  // Renders outside Layout, so the tab title is set here; keep the screen awake.
  usePageTitle('Operator Kiosk · Werco ERP');
  useWakeLock();

  const location = useLocation();
  const navigate = useNavigate();
  const { user, isAuthenticated, isLoading, loginWithEmployeeId, logout } = useAuth();
  const { currentCompany } = useCompany();

  const isPlatformAdmin = user?.role === 'platform_admin' || user?.is_superuser === true;
  const companyReady = !isPlatformAdmin || currentCompany != null;
  const companyId = isPlatformAdmin ? currentCompany?.id : user?.company_id;
  const sessionKey = isAuthenticated ? `${companyId ?? 'unknown'}:${user?.id}` : 'signed-out';
  const sessionKeyRef = useRef(sessionKey);
  sessionKeyRef.current = sessionKey;
  const urlWorkCenterId = getKioskWorkCenterId(location.search);
  const [workCenters, setWorkCenters] = useState<WorkCenter[]>([]);
  const [workCentersSession, setWorkCentersSession] = useState<string | null>(null);
  const [workCentersLoading, setWorkCentersLoading] = useState(false);
  const [workCentersError, setWorkCentersError] = useState<string | null>(null);
  const [choosingWorkstation, setChoosingWorkstation] = useState(false);
  const workstationListRequest = useRef(0);
  // Restore only after the authenticated active list confirms that the saved
  // workstation still exists. Explicit kiosk links continue to open directly.
  const rememberedId = useMemo(
    () => isAuthenticated ? readKioskWorkstation(companyId) : null,
    [isAuthenticated, companyId, sessionKey]
  );
  const availableWorkCenters = workCentersSession === sessionKey ? workCenters : [];
  const workCenterId = urlWorkCenterId ?? availableWorkCenters.find((center) => center.id === rememberedId)?.id ?? null;
  const selectedWorkCenter = availableWorkCenters.find((center) => center.id === workCenterId);
  const workCenterCode = selectedWorkCenter?.code || getKioskWorkCenterCode(location.search);
  const idleLogoutSeconds = getKioskIdleLogoutSeconds(location.search);

  const [queue, setQueue] = useState<KioskQueueItem[]>([]);
  // Held work arrives on its OWN list — `queue` never contains an ON_HOLD row.
  // The list boundary is the safety property, so these stay separate in state
  // too: nothing that renders a startable job card can reach them.
  const [held, setHeld] = useState<KioskQueueItem[]>([]);
  const [heldTruncated, setHeldTruncated] = useState(false);
  const [activeJob, setActiveJob] = useState<ActiveJob | null>(null);
  /**
   * "Verify on this unit" (Unit Change Log PR 5b, owner decision Q2): the flagged change being
   * verified on the RUNNING job, or null. Offered only here and on the office work-order page, never
   * on the crew station; a badge-only sign-in is refused by the server (Q1) and the dialog shows it.
   */
  const [verifyChange, setVerifyChange] = useState<{
    entryId: number;
    workOrder: { id: number; work_order_number: string; unit_number?: string | null };
  } | null>(null);
  // Every open clock the operator holds (`activeJob` is only the first): the logout
  // confirm, the countdown text and the single-job clock-in pre-check read them.
  const [openJobs, setOpenJobs] = useState<ActiveJob[]>([]);
  // Labor AI clock prompts — ride the my-active-job poll. Absent on an older backend → none.
  const [clockPrompts, setClockPrompts] = useState<ClockPrompt[]>([]);
  // Log out tapped while still clocked in here: the question is up.
  const [logoutConfirm, setLogoutConfirm] = useState(false);
  // Clock in tapped on a single-job machine that already runs one of this operator's clocks.
  const [clockInConflict, setClockInConflict] = useState<{ item: KioskQueueItem; job: ActiveJob } | null>(null);
  const [workCenter, setWorkCenter] = useState<KioskQueueWorkCenter | null>(null);
  const [noticeSources, setNoticeSources] = useState<KioskNoticeSources>(NO_NOTICE_SOURCES);
  const [online, setOnline] = useState(true);
  const [initialLoadDone, setInitialLoadDone] = useState(false);
  const [view, setView] = useState<KioskView>({ name: 'queue' });
  // PR 8: the operator's own suggestions. Paused behind the full-screen doc viewer; a different
  // operator's list is cleared at once and a late answer for the previous one is dropped.
  const mySuggestions = useMySuggestions({
    sessionKey,
    enabled: isAuthenticated && companyReady,
    paused: view.name === 'viewer',
  });
  // The "Engineering responded" strip, dismissed for THIS session only (in memory, never browser
  // storage). Keyed by sessionKey and cleared on a user change, but NOT on a workstation change.
  const [responseStripDismissedFor, setResponseStripDismissedFor] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);
  const reportRequest = useProductionReportRequest('kiosk_production_unconfirmed_operator');
  const [terminalClear, setTerminalClear] = useState<{ kind: 'keyed' | 'one-tap'; status: string } | null>(null);
  // Server refusal for the over-count correction, rendered INLINE on the
  // correction screen (verbatim, next to the confirm button) — mirrors the crew
  // station's badgeError pattern. A toast alone proved unreadable on the floor.
  const [correctError, setCorrectError] = useState<string | null>(null);
  // The Suggest overlay's server refusal, shown verbatim inside it (non-optimistic).
  const [suggestError, setSuggestError] = useState<string | null>(null);
  // PR 5c: the suggestion photo already uploaded for this open overlay, reused on a retry.
  const suggestPhotoRef = useRef<UploadedSuggestionPhoto | null>(null);
  // A clock-out the server refused from the COMPLETE / KEEP OPEN overlay — nothing
  // landed, so the refusal renders INLINE in the overlay and the entry stays editable.
  const [completeError, setCompleteError] = useState<string | null>(null);
  const [toasts, setToasts] = useState<KioskToast[]>([]);
  const [nowMs, setNowMs] = useState(() => Date.now());
  // Honest timers (decision 8): server_time rides the queue + my-active-job
  // polls; the skew is computed once per poll and corrects clock + cycle timer.
  const [serverSkewMs, setServerSkewMs] = useState(0);
  // NCR filed from a scrap report THIS session — echoed on the complete modal.
  // Keyed by operation so job A's NCR number can never render on job B's
  // complete summary (e.g. scrap→NCR on A, hold A, clock in to B, complete B).
  const [sessionNcr, setSessionNcr] = useState<{ operationId: number; ncrNumber: string } | null>(null);

  const correctedNowMs = nowMs + serverSkewMs;

  // Lean Phase 1: company scrap reason codes for the scrap picker (this kiosk
  // runs on a normal user session, so the /quality read works). Fail-soft: an
  // empty list falls back to the legacy SCRAP_REASONS tiles.
  const { codes: scrapCodes } = useScrapReasonCodes(isAuthenticated);

  const showToast = useCallback((type: KioskToast['type'], message: string) => {
    const id = ++toastSeq;
    setToasts((prev) => [...prev.slice(-2), { id, type, message }]);
    // Errors must stay readable from arm's length: linger 4x longer.
    window.setTimeout(() => setToasts((prev) => prev.filter((t) => t.id !== id)), type === 'error' ? 12_000 : 3_000);
  }, []);

  const loadWorkCenters = useCallback(async () => {
    if (!isAuthenticated || !companyReady) return;
    const request = ++workstationListRequest.current;
    setWorkCentersLoading(true);
    setWorkCentersError(null);
    try {
      const centers = await api.getWorkCenters(true);
      if (sessionKeyRef.current !== sessionKey || workstationListRequest.current !== request) return;
      const activeCenters = (centers || []).filter((center) => center.is_active !== false);
      setWorkCenters(activeCenters);
      setWorkCentersSession(sessionKey);
      const savedId = readKioskWorkstation(companyId);
      if (savedId != null && !activeCenters.some((center) => center.id === savedId)) {
        clearKioskWorkstation(companyId);
      }
    } catch (error) {
      if (sessionKeyRef.current !== sessionKey || workstationListRequest.current !== request) return;
      setWorkCentersError(kioskErrorMessage(error, 'Could not load workstations. Try again.'));
    } finally {
      if (sessionKeyRef.current === sessionKey && workstationListRequest.current === request) {
        setWorkCentersLoading(false);
      }
    }
  }, [isAuthenticated, companyReady, companyId, sessionKey]);

  useEffect(() => {
    if (isAuthenticated && companyReady) {
      void loadWorkCenters();
    } else {
      setWorkCenters([]);
      setWorkCentersSession(null);
      setWorkCentersError(null);
      setWorkCentersLoading(false);
    }
    return () => { workstationListRequest.current += 1; };
  }, [isAuthenticated, companyReady, loadWorkCenters]);

  useEffect(() => {
    if (isAuthenticated && selectedWorkCenter) saveKioskWorkstation(companyId, selectedWorkCenter.id);
  }, [companyId, isAuthenticated, selectedWorkCenter]);

  // A late response from the previous workstation or badge must not replace
  // the new workstation's queue or restore the signed-out operator's job.
  const refreshIdentity = useMemo(() => ({ sessionKey, workCenterId }), [sessionKey, workCenterId]);
  const refreshIdentityRef = useRef(refreshIdentity);
  refreshIdentityRef.current = refreshIdentity;
  const previousSession = useRef(sessionKey);
  useEffect(() => {
    setQueue([]);
    setHeld([]);
    setHeldTruncated(false);
    setWorkCenter(null);
    setNoticeSources(NO_NOTICE_SOURCES);
    setInitialLoadDone(false);
    setView({ name: 'queue' });
    setChoosingWorkstation(false);
    setCorrectError(null);
    setCompleteError(null);
    setLogoutConfirm(false);
    setClockInConflict(null);
    // A verification belongs to the person who opened it — never carry it into the next session.
    setVerifyChange(null);
    if (previousSession.current !== sessionKey) {
      setActiveJob(null);
      setOpenJobs([]);
      setClockPrompts([]);
      setSessionNcr(null);
      setResponseStripDismissedFor(null);
      previousSession.current = sessionKey;
    }
  }, [sessionKey, workCenterId]);

  // --- Data refresh (15s poll; WebSocket can come later) -------------------
  const refresh = useCallback(async () => {
    if (!isAuthenticated || !companyReady || workCenterId == null) return;
    try {
      // Explicit envelope types — the api client returns `any` here, and this
      // is the seam the backend B1–B8 payload blocks ride in on.
      const [queueRes, activeRes]: [KioskWorkCenterQueueResponse, MyActiveJobResponse] = await Promise.all([
        api.getWorkCenterQueue(workCenterId),
        api.getMyActiveJob('kiosk'),
      ]);
      if (refreshIdentityRef.current !== refreshIdentity) return;
      setQueue(queueRes.queue || []);
      setHeld(queueRes.held || []);
      setHeldTruncated(Boolean(queueRes.held_truncated));
      if (queueRes.work_center) setWorkCenter(queueRes.work_center);
      const jobs: ActiveJob[] = activeRes.active_jobs || (activeRes.active_job ? [activeRes.active_job] : []);
      setActiveJob(jobs[0] || null);
      setOpenJobs(jobs);
      setClockPrompts(activeRes.clock_prompts ?? []);
      // Dispatch notices: absent on an older backend → no banner, never a crash.
      setNoticeSources({
        queue: { notices: [queueRes.dispatch_notice], serverTime: queueRes.server_time ?? null },
        activeJob: { notices: activeRes.dispatch_notices, serverTime: activeRes.server_time ?? null },
      });
      const serverTime = queueRes.server_time || activeRes.server_time;
      const serverMs = serverTime ? Date.parse(serverTime) : NaN;
      if (Number.isFinite(serverMs)) setServerSkewMs(serverMs - Date.now());
      setOnline(true);
    } catch {
      if (refreshIdentityRef.current !== refreshIdentity) return;
      // Transient failure: keep last-known data and all form state; show OFFLINE.
      setOnline(false);
    } finally {
      if (refreshIdentityRef.current === refreshIdentity) setInitialLoadDone(true);
    }
  }, [isAuthenticated, companyReady, workCenterId, refreshIdentity]);

  useEffect(() => {
    if (!isAuthenticated || !companyReady || workCenterId == null) return undefined;
    void refresh();
    const interval = window.setInterval(() => void refresh(), POLL_INTERVAL_MS);
    return () => window.clearInterval(interval);
  }, [isAuthenticated, companyReady, workCenterId, refresh]);

  // 1s ticker — drives the top-bar clock and the cycle timer.
  useEffect(() => {
    if (!isAuthenticated) return undefined;
    const interval = window.setInterval(() => setNowMs(Date.now()), 1000);
    return () => window.clearInterval(interval);
  }, [isAuthenticated]);

  // --- One-tap +1 on REPORT PRODUCTION ---------------------------------------
  // The hook lives HERE, at page level, and not inside KioskReportModal: the
  // modal unmounts the moment it closes, and a tapped-but-unposted delta sitting
  // inside an unmounting subtree is lost production. Owned here, every teardown
  // the modal has is a flush instead of a loss.

  const operatorName =
    `${user?.first_name || ''} ${user?.last_name || ''}`.trim() || user?.employee_id || 'Operator';

  /**
   * WHO the pieces belong to and WHICH operation they were made on — stamped
   * onto every tap, re-checked before every post.
   *
   * This is the attribution guarantee, not a caption. The station outlives the
   * screen: the modal closes, the 15s poll swaps the active job, the idle logout
   * hands the tablet to whoever walks up next. A delta that could not be posted
   * when it was tapped and is then allowed out under whatever pair happens to be
   * bound when it finally can does not merely carry the wrong label — it credits
   * another operator's TimeEntry, lands on another work order's part and lot, and
   * moves stock on the wrong operation (invariant 6). That row is permanent and
   * reads exactly like a real report.
   *
   * One logged-in user per station here, so the operator half is just `user.id` —
   * but it still has to be IN the key: a parked delta can outlive the session
   * that made it (idle logout, an expired token), and the next badge scan on this
   * same tablet is a different person.
   */
  const userId = user?.id ?? null;
  const activeOperationId = activeJob?.operation_id ?? null;

  // "The planner changed this machine's order" — acknowledged per (operator,
  // work center), NOT per tablet: this is a shared station, and the operator who
  // badges in after someone else tapped "Got it" still has to see it. The queue
  // payload and my-active-job can both carry the same notice; the hook dedupes by
  // id. Pure display: it never navigates and never touches the idle timer.
  const dispatchNotice = useDispatchNotice({
    sources: [noticeSources.queue, noticeSources.activeJob],
    scope: isAuthenticated && userId != null ? { kind: 'user', userId } : null,
  });
  const liveBinding = useMemo<OneTapBinding<OperatorOneTapTarget> | null>(() => {
    if (userId == null || activeOperationId == null) return null;
    return {
      key: `user:${userId}|op:${activeOperationId}`,
      identity: { operatorId: userId, operationId: activeOperationId },
      label: `${operatorName} · ${activeJob?.work_order_number || '—'} ${formatOperationLabel(
        activeJob?.operation_number
      )}`,
      // The operation id travels WITH the stamp, so the request is addressed by
      // the very object the binding check validated. Reading it off a page ref
      // instead is the race this replaces: between a ref assignment and the
      // render that follows, a due timer can flush with the old key passing the
      // guard while the new operation does the sending.
      target: { operationId: activeOperationId },
    };
  }, [userId, activeOperationId, activeJob?.work_order_number, activeJob?.operation_number, operatorName]);

  /**
   * The bound pair is HELD across a gap in `activeJob` — but only ever for the
   * SAME credential holder.
   *
   * Why hold at all: `activeJob` is null between jobs, after a completion, and
   * for a beat after every reset, and the ordinary exit flushes (modal close,
   * idle logout) fire in exactly that window. Letting the binding blink to null
   * there would orphan a delta this station could still have banked truthfully —
   * a loss dressed up as a safety check.
   *
   * Why the operator id gates it: holding across a CHANGE OF USER is not a
   * kindness, it is the hole. The pieces would still match by key while a
   * different person's session does the sending, so the report lands on Alice's
   * operation credited to Bob's TimeEntry. So a new user releases the hold
   * immediately and the delta ORPHANS. Nothing is lost by that: the hook keeps
   * its own stamp, so if Alice signs back in on that same job it matches again
   * and banks.
   */
  const unbankedRef = useRef(0);
  const heldPairRef = useRef<{ userId: number; binding: OneTapBinding<OperatorOneTapTarget> } | null>(null);
  if (liveBinding != null && userId != null) {
    heldPairRef.current = { userId, binding: liveBinding };
  } else if (unbankedRef.current <= 0 || heldPairRef.current?.userId !== userId) {
    heldPairRef.current = null;
  }
  const binding = heldPairRef.current?.binding ?? null;

  // The pair the delta ON THE WIRE went out under, captured in `post`. Only
  // `post` learns it, and `onRecorded` needs it to reconcile the notice that
  // `pagehide` may have written defensively for the same pieces.
  const postedBindingRef = useRef<OneTapBinding<OperatorOneTapTarget> | null>(null);

  /**
   * Notices for deltas that could not be sent — declared ABOVE the hook because
   * three of its callbacks maintain this list.
   *
   * Inert by design: it names the pieces, the operator and the job so a human can
   * enter them in the office, and clearing it is the only action. Nothing here
   * ever posts — a stranded delta failed under unknown circumstances (its request
   * may have landed) and the operator who made the pieces is usually gone, so
   * resurrecting it would either double-count or credit the wrong person.
   */
  const [strandedNotices, setStrandedNotices] = useState<StrandedOneTapRecord[]>([]);
  useEffect(() => {
    setStrandedNotices(readStranded('operator'));
  }, []);

  const oneTap = useOneTapPieces<OperatorOneTapTarget>({
    storageKey: 'kiosk_onetap_pending_operator',
    binding,
    // No session ⇒ no post can land, so an armed window parks instead of burning
    // the delta on a request that would 401. The idle logout depends on this
    // NOT being false yet when it flushes — see handleIdleLogout.
    canPost: online && isAuthenticated,
    // NO `keepalive` on this surface, and that is a deliberate limitation, not
    // an oversight: this kiosk runs on a normal session through the shared Axios
    // client (ETag caching + the refresh-token interceptor), and axios cannot
    // set `keepalive` on its request. Reaching around the client with a raw
    // `fetch` to get it would post outside the interceptor that keeps this
    // station's session alive, so we don't. The consequence, stated plainly:
    // the PAGE-UNLOAD flush is BEST-EFFORT here — a tablet closed mid-window may
    // lose the request. The guarantees are carried by the flush paths that run
    // while the document is still alive — the modal closing (below) and the idle
    // logout, both of which change `view` and bank the delta.
    // Addressed from the binding the hook just validated — never from a page
    // ref. The operation id and the stamp are one object, so they cannot come
    // apart between the guard and the request.
    post: (pieces, { binding: sending, requestId }) => {
      postedBindingRef.current = sending;
      return api
        .reportOperationProduction(sending.target.operationId, {
          request_id: requestId, quantity_complete_delta: pieces,
          quantity_scrapped_delta: 0,
          source: KIOSK_SOURCE,
        })
        .then(() => undefined);
    },
    toMessage: (err) => kioskErrorMessage(err, 'Could not save production. Try again.'),
    /**
     * NOT "it carries a status, so the server refused". A 5xx from the proxy in
     * front of this API may never have reached the app — or, for a 504, may have
     * COMMITTED the row and lost only the answer. This endpoint is purely
     * additive with no idempotency key, so an automatic re-post of a delta that
     * already landed counts the pieces twice on a quality record. Definitive
     * means 4xx, minus the two that describe a request of unknown fate.
     */
    isAmbiguousFailure: (err) =>
      !isDefinitiveHttpRefusal((err as { response?: { status?: number } } | null)?.response?.status),
    onRecorded: (pieces) => {
      const banked = postedBindingRef.current;
      showToast('success', `${pieces} pc${pieces === 1 ? '' : 's'} recorded${banked ? ` · ${banked.label}` : ''}`);
      // `pagehide`/`visibilitychange` write a notice DEFENSIVELY, while the delta
      // may still be recoverable in memory — a backgrounded tablet that comes
      // back and banks normally is the common case. Banking under its own pair is
      // the reconcile, or the operator is told to re-enter pieces that are in the
      // ledger already.
      if (banked) {
        clearStrandedByKey('operator', banked.key);
        setStrandedNotices(readStranded('operator'));
      }
      void refresh();
    },
    // No 401 re-scan path on this surface: there is no badge token to re-mint —
    // a dead session is the axios interceptor's business, and the count stays
    // pending and retryable in the lane either way.
    onFailed: (pieces, message) =>
      showToast('error', `${pieces} pc${pieces === 1 ? '' : 's'} NOT saved — ${message}`),
    /**
     * Pieces the hook is handing back because it cannot send them — a teardown it
     * could not bank, a backgrounded tab, or a WRITE-OFF the operator confirmed.
     * These were MADE. Dropping them here is the silent loss the whole feature
     * exists to prevent, so they are written down and shown.
     *
     * The banner refresh is load-bearing now that `discard()` routes through
     * here: the write-off has to leave a visible record in the same breath it
     * clears the lane, or "write off" just means "delete quietly".
     */
    onStranded: (delta) => {
      addStranded('operator', delta);
      setStrandedNotices(readStranded('operator'));
      showToast(
        'error',
        `${delta.pieces} pc${delta.pieces === 1 ? '' : 's'} NOT saved — ${delta.label}. Held for review; nothing was posted.`
      );
    },
  });

  const { flush: flushOneTap } = oneTap;

  // Mirror for the binding hold above, which runs earlier in this render and so
  // reads the PREVIOUS value. That lag can only ever hold the pair a beat longer
  // than needed, never release it early: the render that first makes `unbanked`
  // positive is a tap, and a tap can only happen while a job is open.
  unbankedRef.current = oneTap.unbanked;

  /**
   * Clearing a notice destroys the only remaining record that those pieces
   * exist, so both routes to it (this one and the lane's write-off) go through a
   * dialog that restates the count, the operator and the job first.
   */
  const dismissStranded = useCallback((id: string) => {
    clearStranded('operator', id);
    setStrandedNotices(readStranded('operator'));
  }, []);

  // The two confirmations. Both destroy the record of pieces somebody actually
  // made, so neither happens on a single tap — a gloved thumb on a shop tablet
  // is exactly the input this guards against.
  const [writeOff, setWriteOff] = useState<{ pieces: number; label: string | null } | null>(null);
  const [dismissing, setDismissing] = useState<StrandedOneTapRecord | null>(null);

  // Leaving the report screen BANKS whatever is still inside the undo window.
  // The tap was the commit; the window is only a way out of it, and closing the
  // modal is not one — so Cancel, a keyed confirm, and the idle logout (all of
  // which funnel through a view change) post rather than discard.
  const onReportScreen = view.name === 'production';
  const wasOnReportScreen = useRef(false);
  useEffect(() => {
    if (wasOnReportScreen.current && !onReportScreen) flushOneTap();
    wasOnReportScreen.current = onReportScreen;
  }, [onReportScreen, flushOneTap]);

  // --- Idle auto-logout -----------------------------------------------------
  const handleIdleLogout = useCallback(() => {
    // Clear the SCREEN first, then bank any one-tap delta, and only then drop
    // the credential.
    //
    // The order is load-bearing. `logout()` used to run first, which meant the
    // exit flush the view change triggers went out against a cleared session and
    // 401'd — an idle timeout would quietly destroy pieces the operator had
    // already tapped and committed to. Nothing an operator can act through is on
    // screen once the state below is reset, so holding the token for the length
    // of one bounded request costs nothing an idle logout was protecting.
    //
    // Clearing `activeJob` below does NOT pull the binding out from under the
    // flush: it is held while anything is un-banked, and `canPost` still sees a
    // live session because `logout()` has not run yet. Both are what let this
    // flush BANK the delta rather than strand it — which is the difference
    // between the operator's pieces existing and a notice saying they did.
    //
    // The wait is BOUNDED. The shared client has no default timeout, so a flush
    // that never settles would leave the station signed in forever — an idle
    // logout that depends on the network answering is not an idle logout.
    setView({ name: 'queue' });
    setQueue([]);
    setHeld([]);
    setHeldTruncated(false);
    setActiveJob(null);
    setOpenJobs([]);
    setClockPrompts([]);
    setLogoutConfirm(false);
    setClockInConflict(null);
    setSessionNcr(null);
    void Promise.race([
      flushOneTap(),
      new Promise<void>((resolve) => {
        window.setTimeout(resolve, IDLE_FLUSH_GRACE_MS);
      }),
    ]).finally(() => logout());
  }, [logout, flushOneTap]);

  const { countdownSeconds } = useKioskIdleLogout({
    enabled: isAuthenticated,
    timeoutSeconds: idleLogoutSeconds,
    onTimeout: handleIdleLogout,
  });

  // --- Labor AI: open clocks at this station + clock prompts ---------------
  // Job clocks (never break / downtime) the operator still holds at THIS station's
  // work center — what a logout would leave running.
  const stationOpenJobs = useMemo(
    () =>
      openJobs.filter(
        (job) => job.work_center_id === workCenterId && job.entry_type !== 'break' && job.entry_type !== 'downtime'
      ),
    [openJobs, workCenterId]
  );
  /** "WO-1234 · Op 20 Bend · +1 more" for the logout confirm and the countdown. */
  const stationOpenJobsLabel = stationOpenJobs.length
    ? `${openJobLabel(stationOpenJobs[0])}${stationOpenJobs.length > 1 ? ` · +${stationOpenJobs.length - 1} more` : ''}`
    : '';

  const clockPromptState = useClockPrompts({
    prompts: clockPrompts,
    answer: (timeEntryId, answer) => api.answerClockPrompt(timeEntryId, answer),
    onError: (detail) => showToast('error', detail),
    onAnswered: () => {
      void refresh();
    },
  });
  /** The station's own running job: the only clock this screen's [Clock out] / [Report pieces] may act on. */
  const isStationActiveJob = useCallback(
    (prompt: ClockPrompt) =>
      activeJob != null &&
      prompt.time_entry_id === activeJob.time_entry_id &&
      activeJob.work_center_id === workCenterId,
    [activeJob, workCenterId]
  );
  // A stale running job is not presented as the hero: its prompt takes the action bar's place.
  const staleHeroPrompt = useMemo(
    () =>
      activeJob
        ? clockPromptState.prompts.find((p) => p.stale && p.time_entry_id === activeJob.time_entry_id) ?? null
        : null,
    [activeJob, clockPromptState.prompts]
  );
  const bannerPrompts = useMemo(
    () => (staleHeroPrompt ? clockPromptState.prompts.filter((p) => p !== staleHeroPrompt) : clockPromptState.prompts),
    [clockPromptState.prompts, staleHeroPrompt]
  );

  const handleLogoutTap = useCallback(() => {
    if (stationOpenJobs.length > 0) {
      setLogoutConfirm(true);
      return;
    }
    handleIdleLogout();
  }, [stationOpenJobs.length, handleIdleLogout]);

  // A sign-out can also arrive from OUTSIDE the two explicit paths above (the
  // axios interceptor clears dead tokens without navigating on /kiosk). The
  // next operator must never inherit the previous operator's half-open flow,
  // so any authenticated->signed-out transition resets the station state.
  useEffect(() => {
    if (isAuthenticated) return;
    setView({ name: 'queue' });
    setQueue([]);
    setHeld([]);
    setHeldTruncated(false);
    setActiveJob(null);
    setOpenJobs([]);
    setClockPrompts([]);
    setLogoutConfirm(false);
    setClockInConflict(null);
    setSessionNcr(null);
    setCorrectError(null);
    setCompleteError(null);
    setSuggestError(null);
    setNoticeSources(NO_NOTICE_SOURCES);
  }, [isAuthenticated]);

  // Mutations are blocked while a request is in flight (busy) OR while the
  // station is offline. Firing a clock-in/out, complete, hold, or scrap against
  // a dead connection silently drops the record, so we hard-disable the buttons
  // rather than letting the tap no-op. The offline banner (id below) carries the
  // human-readable reason and is referenced via aria-describedby.
  const mutationsBlocked = busy || !online || !initialLoadDone;
  const OFFLINE_HINT_ID = 'kiosk-offline-hint';
  const CONFIRM_START_BLOCKED_ID = 'kiosk-confirm-start-blocked';

  // --- Mutations (all send source:"kiosk") ----------------------------------
  const handleClockIn = useCallback(
    async (item: KioskQueueItem) => {
      if (workCenterId == null) return;
      setBusy(true);
      try {
        await api.clockIn({
          work_order_id: item.work_order_id,
          operation_id: item.operation_id,
          work_center_id: workCenterId,
          entry_type: 'run',
          source: KIOSK_SOURCE,
        });
        showToast('success', `Clocked in to ${item.work_order_number}`);
        setView({ name: 'queue' });
        await refresh();
      } catch (err) {
        showToast('error', kioskErrorMessage(err, 'Could not clock in. Try again.'));
        // 409 = the WORK ORDER refused the start (not released, on hold, or
        // closed) — a state the confirm screen did not know about, e.g. a
        // supervisor held the job after the queue was read. Staying on a confirm
        // screen whose Clock in can never succeed is a dead end, so land on the
        // queue and re-read it: the card then carries the reason chip. Every
        // other refusal keeps today's behavior (stay put, retry).
        if ((err as { response?: { status?: number } } | null)?.response?.status === 409) {
          setView({ name: 'queue' });
          await refresh();
        }
      } finally {
        setBusy(false);
      }
    },
    [workCenterId, refresh, showToast]
  );

  /** Clock in, after asking first when it would share a single-job machine with an open clock. */
  const requestClockIn = useCallback(
    (item: KioskQueueItem) => {
      const conflict = findSingleJobConflict(openJobs, workCenterId, item.operation_id);
      if (conflict) {
        setClockInConflict({ item, job: conflict });
        return;
      }
      void handleClockIn(item);
    },
    [openJobs, workCenterId, handleClockIn]
  );

  /** GOOD-tab entry: additive good delta only. */
  const handleReportGood = useCallback(
    async (job: ActiveJob, good: number) => {
      if (!job.operation_id || !user) return;
      setBusy(true);
      try {
        await reportRequest.submit(user.id, job.operation_id, {
          quantity_complete_delta: good,
          quantity_scrapped_delta: 0,
          source: KIOSK_SOURCE,
        }, data => api.reportOperationProduction(job.operation_id!, data));
        showToast('success', `Saved ${good} good`);
        setView({ name: 'queue' });
        await refresh();
      } catch (err) {
        // Keep the report modal (and its entered quantity) on failure.
        showToast('error', kioskErrorMessage(err, 'Could not save production. Try again.'));
      } finally {
        setBusy(false);
      }
    },
    [refresh, showToast, user, reportRequest]
  );

  /** SCRAP-tab entry: scrap delta + required reason, optional NCR (decision 5). */
  const handleReportScrap = useCallback(
    async (
      job: ActiveJob,
      scrap: number,
      scrapReason: string | null,
      scrapReasonCodeId: number | null,
      openNcr: boolean,
      ncrDescription: string | null
    ) => {
      if (!job.operation_id || !user) return;
      setBusy(true);
      try {
        const res: unknown = await reportRequest.submit(user.id, job.operation_id, {
          quantity_complete_delta: 0,
          quantity_scrapped_delta: scrap,
          // Structured scrap reason (same TimeEntry.scrap_reason column clock-out
          // writes). Lean Phase 1: the company scrap CODE id rides along too.
          scrap_reason: scrapReason || undefined,
          scrap_reason_code_id: scrapReasonCodeId != null ? scrapReasonCodeId : undefined,
          ...(openNcr ? { open_ncr: true, ...(ncrDescription ? { ncr_description: ncrDescription } : {}) } : {}),
          source: KIOSK_SOURCE,
        }, data => api.reportOperationProduction(job.operation_id!, data));
        const ncrNumber = (res as { ncr?: { ncr_number?: string } | null })?.ncr?.ncr_number;
        if (ncrNumber) {
          setSessionNcr(job.operation_id != null ? { operationId: job.operation_id, ncrNumber } : null);
          showToast('success', `Saved ${scrap} scrap — ${ncrNumber} filed · Quality notified`);
        } else {
          showToast('success', `Saved ${scrap} scrap`);
        }
        setView({ name: 'queue' });
        await refresh();
      } catch (err) {
        // Keep the report modal (and everything entered) on failure.
        showToast('error', kioskErrorMessage(err, 'Could not save production. Try again.'));
      } finally {
        setBusy(false);
      }
    },
    [refresh, showToast, user, reportRequest]
  );

  const readOperationStatus = async (operationId: number) => {
    try {
      const details = await api.getOperationDetails(operationId);
      return operationStatusLabel(details?.operation?.status ?? details?.status);
    } catch {
      return 'no longer in progress';
    }
  };
  const retryProductionReport = async () => {
    if (!user || mutationsBlocked) return;
    setBusy(true);
    setTerminalClear(null);
    try {
      await reportRequest.retry(user.id, (operationId, body) => api.reportOperationProduction(operationId, body));
      setTerminalClear(null);
      showToast('success', 'Original production report confirmed. Counts refreshed.');
      setView({ name: 'queue' });
      await refresh();
    } catch (error) {
      showToast('error', kioskErrorMessage(error, 'Could not confirm the original report. Retry when connected.'));
      if (isTerminalProductionRefusal(error) && reportRequest.unconfirmed) {
        setTerminalClear({ kind: 'keyed', status: await readOperationStatus(reportRequest.unconfirmed.operationId) });
      }
    } finally { setBusy(false); }
  };
  const clearTerminalConfirmation = () => {
    if (!terminalClear || busy) return;
    if (terminalClear.kind === 'keyed') reportRequest.clear();
    else oneTap.dropUnconfirmed?.();
    setTerminalClear(null);
    showToast('success', 'Unconfirmed production cleared. No quantities were added.');
  };

  const handleCorrectProduction = useCallback(
    async (job: ActiveJob, quantity: number, reason: string) => {
      if (!job.operation_id) return;
      setBusy(true);
      setCorrectError(null);
      try {
        await api.reduceOperationProduction(job.operation_id, {
          quantity_delta: quantity,
          reason,
          source: KIOSK_SOURCE,
        });
        showToast('success', `Removed ${quantity} from ${job.work_order_number || 'this job'}`);
        setView({ name: 'queue' });
        await refresh();
      } catch (err) {
        // Non-optimistic: the count never moved locally. Keep the correction view
        // (entered quantity retained) and render the server's refusal verbatim
        // INLINE on the screen — the primary display (no toast; same pattern as
        // the crew station's badge-panel error).
        setCorrectError(kioskErrorMessage(err, 'Could not correct the count. Try again.'));
      } finally {
        setBusy(false);
      }
    },
    [refresh, showToast]
  );

  /**
   * COMPLETE and CLOCK OUT · KEEP OPEN — the overlay's two verbs (owner ruling 1).
   *
   * Both close the operator's own labor record FIRST (good, scrap and its reason land on
   * the TimeEntry). Then:
   *  (a) the clock-out COMPLETED the operation on its own (a full good count — the
   *      response's `operation_status` says so) → done. No `/complete`: it would be
   *      refused "already complete", which used to turn every full count into an
   *      error toast for a successful outcome;
   *  (b) the clock-out flagged missing required step records → the steps view;
   *  (c) KEEP OPEN → done, the operation stays open, and the toast says how much is
   *      still unaccounted for;
   *  (d) COMPLETE → `/complete` with NO quantity. The floor verb is a close: it books
   *      the good the floor recorded and refuses (writing nothing) while the count is
   *      short — the overlay only lets this through once scrap covers the short.
   *
   * Scrap that COVERS A SHORT at the close rides `/complete` (`quantity_scrapped` with its
   * reason), never the clock-out: the close re-checks it against what is still
   * unaccounted under the row lock and refuses an over-statement (a crewmate reported
   * pieces since the overlay opened), where the clock-out cannot tell replacement scrap
   * from a stale screen. Only an entry that is a full good count on its own carries its
   * scrap on the clock-out (that scrap was replaced, and no `/complete` follows). Which of
   * the two an entry is — `context.fullCount` — is the OVERLAY's own reading of the job it
   * renders, never recomputed here from an older snapshot.
   *
   * A refusal of the clock-out itself (nothing landed) renders INLINE in the overlay,
   * which stays open with the entry intact. Once the clock-out has landed a later
   * refusal can only be reported honestly: "Clocked out, but completing failed" — and,
   * when the covering scrap rode that refused close, that the scrap was not saved.
   */
  const handleComplete = useCallback(
    async (
      job: ActiveJob,
      mode: KioskCompleteMode,
      entry: { good: number; scrap: number; scrapReason: string | null; scrapReasonCodeId: number | null },
      context: {
        chainItem: KioskQueueItem | null;
        unaccountedAfter: number;
        fullCount: boolean;
        /**
         * The live queue row's `start_blocked_reason`: the work order is draft or on hold,
         * so the floor cannot clock back in to it — the recovery advice must not say to.
         */
        startBlockedReason?: string | null;
        /** That row's `work_order_status` — which refusal it is (draft vs held) decides the advice. */
        workOrderStatus?: string | null;
      }
    ) => {
      if (!job.operation_id) return;
      const { good, scrap, scrapReason, scrapReasonCodeId } = entry;
      const opLabel = formatOperationLabel(job.operation_number);
      // A FINISH that closes by covering a short with scrap sends that scrap on /complete.
      const scrapAtClose = mode === 'finish' && !context.fullCount && scrap > 0;
      const clockOutScrap = scrapAtClose ? 0 : scrap;
      setBusy(true);
      setCompleteError(null);
      let clockedOut = false;
      try {
        const clockOutRes: unknown = await api.clockOut(job.time_entry_id, {
          quantity_produced: good,
          quantity_scrapped: clockOutScrap,
          scrap_reason: clockOutScrap > 0 && scrapReason ? scrapReason : undefined,
          scrap_reason_code_id: clockOutScrap > 0 && scrapReasonCodeId != null ? scrapReasonCodeId : undefined,
          source: KIOSK_SOURCE,
        });
        clockedOut = true;
        if (clockOutOperationStatus(clockOutRes) === 'complete' && scrapAtClose) {
          // The clock-out completed the operation on its own: the floor recorded the full
          // count after this overlay opened, so the shortfall the scrap was meant to cover
          // no longer exists. Nothing was scrapped — say so rather than invent it.
          showToast(
            'error',
            `Completed ${job.work_order_number} with the pieces already recorded — the ${formatShortQuantity(scrap)} scrap you entered was not recorded. Tell a supervisor if pieces were scrapped.`
          );
          setSessionNcr(null);
          setView({ name: 'queue' });
          return;
        }
        if (clockOutOperationStatus(clockOutRes) !== 'complete') {
          // The clock-out itself succeeded but the server flagged missing required
          // step records (the operation deliberately stays IN_PROGRESS). NOT an
          // error — labor was recorded fine. Skip the completion call the server
          // just told us it would refuse, say so as info, and open the steps view
          // with the outstanding steps inline.
          const pendingSteps = extractClockOutStepsIncomplete(clockOutRes);
          if (pendingSteps && job.operation_id != null) {
            showToast('info', clockedOutStepsMessage(pendingSteps));
            setView({ name: 'steps', operationId: job.operation_id, jobLabel: jobLabel(job), missing: pendingSteps });
            return;
          }
          if (mode === 'leave_open') {
            const left = context.unaccountedAfter;
            showToast(
              'info',
              left > 0
                ? `Clocked out — ${opLabel} left open (${formatShortQuantity(left)} not yet accounted for)`
                : `Clocked out — ${opLabel} left open`
            );
            setView({ name: 'queue' });
            return;
          }
          await api.completeOperation(
            job.operation_id,
            scrapAtClose
              ? {
                  source: KIOSK_SOURCE,
                  quantity_scrapped: scrap,
                  ...(scrapReason ? { scrap_reason: scrapReason } : {}),
                  ...(scrapReasonCodeId != null ? { scrap_reason_code_id: scrapReasonCodeId } : {}),
                }
              : { source: KIOSK_SOURCE }
          );
        }
        showToast('success', `Completed ${job.work_order_number}`);
        setSessionNcr(null);
        // Chained next-job start (decision 6): NON-optimistic — attempted only after
        // the operation actually closed (by the clock-out or by /complete), refusal
        // surfaced verbatim, lands on queue. KEEP OPEN never chains: the operator
        // chose to walk away, not to start the next job.
        const chainItem = mode === 'finish' ? context.chainItem : null;
        if (chainItem && workCenterId != null) {
          try {
            await api.clockIn({
              work_order_id: chainItem.work_order_id,
              operation_id: chainItem.operation_id,
              work_center_id: workCenterId,
              entry_type: 'run',
              source: KIOSK_SOURCE,
            });
            showToast('success', `Clocked in to ${chainItem.work_order_number}`);
          } catch (err) {
            showToast(
              'error',
              kioskErrorMessage(err, `Could not start ${chainItem.work_order_number}. Pick it from the queue.`)
            );
          }
        }
        setView({ name: 'queue' });
      } catch (err) {
        // STEPS_INCOMPLETE (409): required process steps lack conforming
        // records — render the missing steps INLINE in the steps view (with
        // jump-to-step), not just a toast.
        const missing = extractStepsIncomplete(err);
        const message = missing
          ? stepsIncompleteMessage(missing)
          : kioskErrorMessage(err, 'Could not complete. Try again.');
        // Two-step verb: if the clock-out landed but completion was refused, say so
        // honestly AND keep the backend's gating detail verbatim.
        if (clockedOut) {
          // Scrap that covered the short rode the refused `/complete` (the clock-out
          // carried 0), so it — and its reason — were NOT saved. Said plainly, as the crew
          // station does, so nobody walks away believing the loss is on record.
          const failedPrefix = scrapAtClose
            ? `Clocked out, but completing failed (the ${formatShortQuantity(scrap)} scrap was not saved)`
            : 'Clocked out, but completing failed';
          // Name the next step (the steps view below is its own next step). On a draft or
          // held work order the floor cannot clock back in, so "clock in and Complete
          // again" is impossible there, and the two need DIFFERENT advice:
          //  - HELD: the running operation is closable as it stands — from the work order
          //    page. Never advise resuming the job just to close it.
          //  - DRAFT: no office surface offers Complete on a draft (the Work Order page
          //    hides it; the operations popup says to release first), so "the work order
          //    page" would dead-end. The supervisor releases first; then the step can be
          //    completed on the floor or from the work order page. No new completion door
          //    on drafts — whether one may be completed that way is an open owner question.
          //  - anything else the row refuses on: generic supervisor advice, no button named.
          const blockKind = startBlockKind(context.workOrderStatus, context.startBlockedReason);
          const nextStep =
            blockKind === 'on_hold'
              ? `${opLabel} is still open; ask a supervisor to complete it from the work order page.`
              : blockKind === 'draft'
                ? `${opLabel} is still open; ask a supervisor to release the work order first — then it can be completed here or from the work order page.`
                : blockKind === 'other'
                  ? `${opLabel} is still open; ask a supervisor.`
                  : `${opLabel} is still open; clock in and Complete again, or ask a supervisor.`;
          showToast(
            'error',
            missing ? `${failedPrefix}: ${message}` : `${failedPrefix}: ${message} — ${nextStep}`
          );
          if (missing && job.operation_id != null) {
            setView({ name: 'steps', operationId: job.operation_id, jobLabel: jobLabel(job), missing });
          } else {
            setView({ name: 'queue' });
          }
        } else {
          // Nothing landed: keep the overlay (and the entry) up, refusal inline and
          // verbatim — e.g. "Op 20 is already complete; clock out with 0 pieces…",
          // which the operator answers by setting GOOD to 0 and keeping it open.
          setCompleteError(message);
        }
      } finally {
        setBusy(false);
        await refresh();
      }
    },
    [refresh, showToast, workCenterId]
  );

  const handleHold = useCallback(
    async (job: ActiveJob, category: string, note: string) => {
      if (!job.operation_id) return;
      setBusy(true);
      try {
        await api.holdOperation(job.operation_id, {
          category,
          severity: 'medium',
          // The optional note is SENT whenever non-empty (any category). The
          // backend only files a WorkOrderBlocker when the hold carries a note
          // OR a non-OTHER category, so a note-less "Other" still sends the
          // stub note — every kiosk hold files a blocker.
          ...(note ? { note } : category === 'other' ? { note: 'Other (reported at kiosk)' } : {}),
          source: KIOSK_SOURCE,
        });
        showToast('info', 'Operation placed on hold');
        setView({ name: 'queue' });
        await refresh();
      } catch (err) {
        showToast('error', kioskErrorMessage(err, 'Could not place on hold. Try again.'));
      } finally {
        setBusy(false);
      }
    },
    [refresh, showToast]
  );

  /**
   * SUGGEST — a floor suggestion on the running job (Unit Change Log PR 5a).
   *
   * The signed-in session is the author; the server derives every link from the
   * operation. Unlike HOLD nothing about production changes, so there is no
   * refresh. A refusal (a part-less job's 409, a 403) stays in the overlay
   * verbatim with the operator's text intact.
   *
   * PR 5c: an optional photo is uploaded FIRST (in-fence route) and its id sent
   * as `photo_document_id`; a retry reuses that upload instead of a second one.
   */
  const handleSuggest = useCallback(
    async (job: ActiveJob, payload: FloorSuggestionPayload, photo: File | null) => {
      if (!job.operation_id) return;
      const operationId = job.operation_id;
      setBusy(true);
      setSuggestError(null);
      try {
        const photoDocumentId = await resolveSuggestionPhoto(suggestPhotoRef, photo, 'session', operationId, file =>
          api.uploadFloorSuggestionPhoto(operationId, file)
        );
        const entry = await api.suggestPartChangeFromOperation(
          operationId,
          photoDocumentId ? { ...payload, photo_document_id: photoDocumentId } : payload
        );
        suggestPhotoRef.current = null;
        showToast('success', entry?.label ? `Suggestion ${entry.label} sent to engineering` : 'Suggestion sent to engineering');
        setView({ name: 'queue' });
      } catch (err) {
        setSuggestError(kioskErrorMessage(err, 'Could not send the suggestion. Try again.'));
      } finally {
        setBusy(false);
      }
    },
    [showToast]
  );

  /**
   * RESUME — lift a hold from the queue.
   *
   * Server-gated (400 "Operation is not on hold" when a supervisor beat us to
   * it), so it is NON-optimistic: nothing moves in the UI until the server
   * answers, and a refusal renders the detail verbatim and LEAVES the confirm
   * up so the operator can read it against the job they picked.
   *
   * On success the still-open blockers get their own screen — resuming does not
   * resolve them, and a toast that ages out in 3s would let a live quality stop
   * read as cleared.
   */
  const handleResume = useCallback(
    async (item: KioskQueueItem) => {
      setBusy(true);
      try {
        const result = await api.resumeOperation(item.operation_id);
        const open = stillOpenBlockers(result);
        const label = `${item.work_order_number} · ${formatOperationLabel(item.operation_number)} ${
          item.operation_name || ''
        }`.trim();
        if (open.length > 0) {
          setView({
            name: 'blockerStillOpen',
            blockers: open,
            jobLabel: label,
            startBlockedReason: item.start_blocked_reason ?? null,
            workOrderStatus: item.work_order_status ?? null,
          });
        } else {
          // Not always "resumed": a hold lifted off a PENDING operation lands
          // back on PENDING and the job does not rejoin the queue, and a job
          // whose WORK ORDER is on hold (or unreleased) comes back still refused.
          // resumeToast says which happened — the second from the held row's own
          // start_blocked_reason, since the resume response does not carry it.
          const toast = resumeToast(result, item.work_order_number, item.start_blocked_reason);
          showToast(toast.type, toast.message);
          setView({ name: 'queue' });
        }
        await refresh();
      } catch (err) {
        // Verbatim, and the confirm stays open — see the non-optimistic rule.
        showToast('error', kioskErrorMessage(err, 'Could not resume. Try again.'));
      } finally {
        setBusy(false);
      }
    },
    [refresh, showToast]
  );

  // --- Station identity guards ----------------------------------------------
  const machineCode = workCenter?.code || workCenterCode || (workCenterId != null ? `WC ${workCenterId}` : 'Station');
  const machineDetail = [workCenter?.name, workCenter?.description].filter(Boolean).join(' · ');

  // The active job's queue row carries the server-derived steps chip counts.
  const activeQueueItem =
    activeJob?.operation_id != null ? queue.find((q) => q.operation_id === activeJob.operation_id) : undefined;

  // Next queued (non-active) job on this machine, in server (run) order — the
  // target of the chained clock-in after a complete. An OPERATION-level hold
  // cannot appear here (the server keeps those off `queue`, on `held`). A
  // WORK-ORDER refusal can: a READY operation of a draft or on-hold job stays on
  // `queue` carrying `start_blocked_reason`, so it is skipped explicitly — the
  // chain must never aim at a job the server will refuse.
  const nextQueueItem = useMemo(
    () => queue.find((q) => q.operation_id !== activeJob?.operation_id && !q.start_blocked_reason) ?? null,
    [queue, activeJob?.operation_id]
  );

  // Why the WORK ORDER refuses the job on the confirm screen, if it does. Read
  // from the LIVE queue row when there is one (the confirm keeps the row it was
  // opened with, and a poll can land a supervisor's hold while it is up), else
  // from that snapshot. Null = no work-order refusal — never "startable".
  const confirmItem = view.name === 'confirm' ? view.item : null;
  const confirmStartBlock = useMemo(() => {
    if (!confirmItem) return null;
    const live = queue.find((q) => q.operation_id === confirmItem.operation_id) ?? confirmItem;
    return live.start_blocked_reason
      ? { reason: live.start_blocked_reason, status: live.work_order_status ?? null }
      : null;
  }, [confirmItem, queue]);

  // The held row behind the RESUME confirm, read LIVE from `held` when it is
  // still there (the confirm keeps the row it was opened with, and a poll can
  // land a supervisor's Hold Work Order — or Resume Work Order — while it is up),
  // else that snapshot. It feeds both the overlay's work-order refusal panel and
  // the post-resume toast, so the two read the same row.
  const resumeConfirmItem = useMemo(() => {
    if (view.name !== 'resumeConfirm') return null;
    return held.find((h) => h.operation_id === view.item.operation_id) ?? view.item;
  }, [view, held]);

  const operatorInitials = `${(user?.first_name || ' ')[0] || ''}${(user?.last_name || ' ')[0] || ''}`
    .trim()
    .toUpperCase();

  const canChangeWorkstation = view.name === 'queue' && !busy && initialLoadDone &&
    oneTap.unbanked === 0 && !reportRequest.unconfirmed && !writeOff && !dismissing;

  const selectWorkstation = (id: number) => {
    if (workCenterId != null && !canChangeWorkstation) return;
    const center = availableWorkCenters.find((option) => option.id === id);
    if (!center) return;
    saveKioskWorkstation(companyId, center.id);
    setChoosingWorkstation(false);
    if (center.id === workCenterId) return;
    const search = new URLSearchParams(location.search);
    search.set('work_center_id', String(center.id));
    search.set('work_center_code', center.code);
    navigate({ pathname: location.pathname, search: `?${search.toString()}`, hash: location.hash }, { replace: true });
  };

  if (isLoading || (isAuthenticated && !companyReady)) {
    return (
      <div className="fd-scope-kiosk flex min-h-screen items-center justify-center bg-fd-canvas">
        <p className="font-mono text-xl uppercase tracking-[0.14em] text-fd-mute">Starting kiosk…</p>
      </div>
    );
  }

  if (!isAuthenticated) {
    return <KioskBadgeLogin stationLabel={urlWorkCenterId != null ? getKioskWorkCenterCode(location.search) || `Work center #${urlWorkCenterId}` : 'Operator kiosk'} onLogin={loginWithEmployeeId} />;
  }

  if (workCenterId == null || choosingWorkstation) {
    return (
      <div className="fd-scope-kiosk min-h-screen bg-fd-canvas">
        <KioskWorkstationPicker
          workCenters={availableWorkCenters}
          selectedId={workCenterId}
          loading={workCentersLoading}
          error={workCentersError}
          onSelect={selectWorkstation}
          onRetry={() => void loadWorkCenters()}
          onCancel={workCenterId != null ? () => setChoosingWorkstation(false) : undefined}
        />
      </div>
    );
  }

  const overlayOpen =
    view.name === 'production' ||
    view.name === 'complete' ||
    view.name === 'hold' ||
    view.name === 'suggest' ||
    view.name === 'mySuggestions' ||
    // The queue must stay rendered behind the resume confirm: the operator is
    // checking the overlay against the held card they just tapped.
    view.name === 'resumeConfirm';
  const showChrome = view.name !== 'viewer';
  // The newest answered suggestion (the server sorts new responses first).
  const newResponseItem = mySuggestions.items.find((item) => item.has_new_response) ?? null;

  /**
   * The one-tap lane renders ONLY when a real server ceiling can be worked out,
   * which here means `activeQueueItem` resolved: its `quantity_ordered` is the
   * OPERATION target (`operation_target_quantity(op, wo)`) — the very number the
   * server measures its 400 "Quantity (N) cannot exceed quantity ordered (T)"
   * against. An operator clocked onto a job at ANOTHER work center resolves it
   * undefined; then there is no ceiling, so no lane, and the modal renders
   * exactly as it does today. That is the `quantityQuickAdds.ts` convention —
   * the opt-in IS the ceiling: a caller that cannot bound the field gets no
   * self-posting control rather than an unbounded one.
   *
   * `unbanked` comes out of the remaining because the pending taps are already
   * promised to the server; leaving them in would let the lane count past the
   * target and key a guaranteed refusal.
   *
   * The ceiling is `quantity_good_ceiling` when the row carries it (owner ruling 1:
   * units an upstream close declared short can never reach this operation, and
   * `/production` refuses past them), else the target as before.
   */
  const oneTapRemaining = activeQueueItem
    ? Math.max(
        0,
        resolveGoodCeiling(activeQueueItem.quantity_ordered, activeQueueItem.quantity_good_ceiling) -
          Number(activeQueueItem.quantity_complete || 0)
      )
    : null;
  const oneTapLane =
    oneTapRemaining == null ? undefined : (
      <KioskOneTapLane
        oneTap={oneTap}
        operatorName={operatorName}
        atCeiling={oneTapRemaining - oneTap.unbanked <= 0}
        blocked={busy}
        online={online}
        offlineHintId={OFFLINE_HINT_ID}
        // Without a way off `orphaned`, the only exit is reloading the tablet —
        // which is the teardown that used to destroy the count. Confirmed, and
        // never silent: the write-off leaves a notice behind.
        onWriteOff={() => setWriteOff({ pieces: oneTap.pending, label: oneTap.pendingLabel })}
      />
    );

  // --- Authenticated kiosk ----------------------------------------------------
  return (
    <div className="fd-scope-kiosk flex min-h-screen flex-col bg-fd-canvas [background-image:linear-gradient(rgba(36,48,68,0.18)_1px,transparent_1px),linear-gradient(90deg,rgba(36,48,68,0.18)_1px,transparent_1px)] [background-size:28px_28px]">
      {/* Top bar — all signed-in views except the doc viewer (which brings its own) */}
      {showChrome && (
        <header
          className={`sticky top-0 z-30 flex min-h-14 shrink-0 flex-wrap items-center gap-3 border-b border-fd-line bg-fd-panel px-4 py-2 transition-opacity duration-150 min-[1100px]:min-h-[60px] min-[1100px]:flex-nowrap min-[1100px]:px-6 min-[1100px]:py-0 ${
            overlayOpen ? 'opacity-35' : ''
          }`}
        >
          <span className="shrink-0 font-mono text-sm font-bold uppercase tracking-[0.04em] text-fd-ink">
            {machineCode}
          </span>
          {machineDetail && (
            <span className="hidden max-w-56 truncate font-mono text-[11px] uppercase tracking-[0.08em] text-fd-mute sm:block">
              {machineDetail}
            </span>
          )}
          {view.name === 'queue' && (
            <button
              type="button"
              onClick={() => { if (canChangeWorkstation) { setChoosingWorkstation(true); void loadWorkCenters(); } }}
              disabled={!canChangeWorkstation}
              title={!canChangeWorkstation ? 'Finish or confirm pending production before changing workstations.' : undefined}
              className="inline-flex min-h-11 items-center rounded-[3px] border border-fd-line px-3 font-mono text-xs font-semibold text-fd-body disabled:cursor-not-allowed disabled:opacity-40"
            >
              Change workstation
            </button>
          )}
          <span
            data-testid="kiosk-connection"
            className={`inline-flex items-center gap-1.5 rounded-[3px] border px-2 py-1 font-mono text-[11px] font-semibold uppercase tracking-[0.08em] ${
              online ? 'border-fd-green/40 bg-fd-green/10 text-fd-green' : 'border-fd-red/50 bg-fd-red/10 text-fd-red'
            }`}
          >
            <span
              aria-hidden="true"
              className={`h-1.5 w-1.5 rounded-full ${online ? 'bg-fd-green shadow-[0_0_6px_var(--fd-green)]' : 'bg-fd-red'}`}
            />
            {online ? 'Online' : 'Offline'}
          </span>
          <div className="flex-1" />
          <HelpButton compact guideId="refusals" />
          <span className="font-mono text-[13px] tabular-nums text-fd-ink">
            {formatCentralTime(correctedNowMs, CLOCK_OPTIONS)}
          </span>
          <div className="hidden h-6 w-px bg-fd-line sm:block" aria-hidden="true" />
          <div className="flex min-w-0 items-center gap-2.5">
            <span
              aria-hidden="true"
              className="flex h-8 w-8 shrink-0 items-center justify-center rounded-[3px] border border-fd-line-bright bg-fd-raised font-mono text-xs font-bold text-fd-blue"
            >
              {operatorInitials || '—'}
            </span>
            <span className="hidden min-w-0 flex-col min-[1100px]:flex">
              <span className="truncate text-[13px] font-semibold text-fd-ink">
                {user?.first_name} {user?.last_name}
              </span>
              <span className="font-mono text-[10px] uppercase tracking-[0.06em] text-fd-mute">
                Employee ID {user?.employee_id || '—'}
              </span>
            </span>
            <span className="font-mono text-[11px] text-fd-body min-[1100px]:hidden">{user?.employee_id || '—'}</span>
          </div>
          {mySuggestions.items.length > 0 && (
            <button
              type="button"
              data-testid="kiosk-my-suggestions-chip"
              aria-label={`My suggestions, ${mySuggestions.openCount} open${
                mySuggestions.newResponseCount > 0 ? ', new response' : ''
              }`}
              onClick={() => {
                setView({ name: 'mySuggestions' });
                void mySuggestions.refetch();
              }}
              className="inline-flex h-11 items-center gap-2 rounded-[3px] border border-fd-cyan/50 bg-fd-cyan/10 px-3 font-mono text-xs font-semibold uppercase tracking-[0.08em] text-fd-cyan transition-transform duration-150 ease-out active:scale-[0.98]"
            >
              <span className="hidden min-[900px]:inline">My suggestions ·</span>
              <span className="min-[900px]:hidden">Suggestions ·</span>
              <span className="tabular-nums">{mySuggestions.openCount}</span>
              {mySuggestions.newResponseCount > 0 && (
                <span
                  aria-hidden="true"
                  data-testid="kiosk-my-suggestions-new-dot"
                  className="h-2 w-2 rounded-full bg-fd-amber shadow-[0_0_6px_var(--fd-amber)]"
                />
              )}
            </button>
          )}
          <button
            type="button"
            onClick={handleLogoutTap}
            // Disabled mid-mutation: logging out while a clock-in/out is in flight
            // 401s the retry path and bounces the tablet off /kiosk.
            disabled={busy}
            className="inline-flex h-11 items-center rounded-[3px] border border-fd-line px-3.5 font-mono text-xs font-semibold uppercase tracking-[0.08em] text-fd-body transition-transform duration-150 ease-out active:scale-[0.98] disabled:cursor-not-allowed disabled:opacity-40"
          >
            Log out
          </button>
        </header>
      )}

      {/* Offline banner — also the accessible explanation for the disabled
          mutation buttons (referenced via aria-describedby). */}
      {!online && (
        <div
          role="alert"
          id={OFFLINE_HINT_ID}
          className="border-b border-fd-red bg-fd-red/15 px-5 py-3.5 text-center font-mono text-base font-bold uppercase tracking-[0.06em] text-fd-red"
        >
          Offline — actions are disabled until the connection is restored. Reconnecting…
        </div>
      )}

      {/* Pieces that were tapped but could never be sent (page torn down while a
          delta was un-bankable). Surfaced here, on the signed-in station, because
          this is where a person who can act about them stands — and the store
          lives in sessionStorage beside the token, so a notice and the session
          that made it die together.

          It POSTS NOTHING. The count, the operator and the job are named so the
          pieces can be entered in the office under the right operator; clearing
          it is the only control, because re-sending a delta whose request may
          already have landed is how one part becomes two rows. */}
      {strandedNotices.length > 0 && (
        <div
          role="alert"
          data-testid="kiosk-onetap-stranded"
          className="border-b border-fd-amber bg-fd-amber/10 px-4 py-3 min-[1100px]:px-6"
        >
          <p className="font-mono text-[11px] font-bold uppercase tracking-[0.14em] text-fd-amber">
            Tapped pieces that were never recorded
          </p>
          <ul className="mt-2 space-y-2.5">
            {strandedNotices.map((notice) => (
              <li
                key={notice.key}
                className="flex flex-wrap items-center gap-x-3 gap-y-2 rounded-[3px] border border-fd-amber/40 bg-fd-panel px-3.5 py-2.5"
              >
                <span className="font-mono text-3xl font-bold tabular-nums text-fd-amber">{notice.pieces}</span>
                <span className="min-w-0 flex-1 text-base text-fd-body">
                  <span className="font-mono text-[11px] font-bold uppercase tracking-[0.14em] text-fd-amber">
                    pcs not saved
                  </span>{' '}
                  · tapped by{' '}
                  <span className="font-semibold text-fd-ink">{notice.label || 'an unrecorded operator'}</span> ·{' '}
                  {formatCentralDateTime(notice.at)}. Nothing was posted — have these entered in the office under that
                  operator.
                </span>
                <button
                  type="button"
                  data-testid="kiosk-onetap-stranded-dismiss"
                  aria-label={`Clear unsaved-pieces notice for ${notice.label || 'an unrecorded operator'}`}
                  onClick={() => setDismissing(notice)}
                  className="min-h-11 shrink-0 rounded-[3px] border border-fd-line px-4 font-mono text-xs font-semibold uppercase tracking-[0.08em] text-fd-body transition-transform duration-150 ease-out active:scale-[0.98]"
                >
                  Clear
                </button>
              </li>
            ))}
          </ul>
        </div>
      )}

      {/* Idle-logout countdown toast */}
      {countdownSeconds != null && (
        <div
          role="alert"
          data-testid="kiosk-idle-countdown"
          className="border-b border-fd-amber bg-fd-amber/15 px-5 py-3.5 text-center font-mono text-base font-bold uppercase tracking-[0.06em] text-fd-amber"
        >
          {stationOpenJobs.length > 0
            ? `Logging out in ${countdownSeconds}s. You are still clocked in to ${stationOpenJobsLabel}. Tap anywhere to stay logged in.`
            : `Logging out in ${countdownSeconds}s — tap anywhere to stay logged in`}
        </div>
      )}

      {/* Dispatch notice — BELOW the offline / unsaved-pieces / idle strips, never
          in place of them. Hidden only behind the full-height doc viewer; it is
          back the moment the operator returns. my-active-job brings notices for
          EVERY machine the operator holds open labor at, so a strip that is not
          for this station's own machine is always named — an untagged RUN NEXT
          reads as this station's next job. */}
      {/* Labor AI clock prompts — below the offline / unsaved-pieces / idle strips,
          above the dispatch notice. [Clock out] / [Report pieces] act only on this
          station's own running job; any other clock reads "Clock out at …". */}
      {view.name !== 'viewer' && (
        <ClockPromptBanner
          variant="kiosk"
          prompts={bannerPrompts}
          onAnswer={(timeEntryId, answer) => {
            void clockPromptState.answer(timeEntryId, answer);
          }}
          isPending={clockPromptState.isPending}
          canClockOut={isStationActiveJob}
          onClockOut={() => {
            if (!activeJob) return;
            setCompleteError(null);
            setView({ name: 'complete', job: activeJob, mode: 'leave_open' });
          }}
          canReportPieces={isStationActiveJob}
          onReportPieces={() => {
            if (activeJob) setView({ name: 'production', job: activeJob, tab: 'good' });
          }}
        />
      )}

      {view.name !== 'viewer' && (
        <DispatchNoticeBanner
          variant="kiosk"
          notices={dispatchNotice.active}
          onAcknowledge={dispatchNotice.acknowledge}
          showWorkCenter={dispatchNotice.active.some(entry => entry.notice.work_center_id !== workCenterId)}
        />
      )}

      {/* PR 8: the office answered one of this operator's suggestions. BELOW every other strip,
          never in place of one; hidden behind the doc viewer. Names the entry only — the
          response text is read in the modal, never on the shared screen's strip. */}
      {view.name !== 'viewer' && newResponseItem && responseStripDismissedFor !== sessionKey && (
        <div
          data-testid="kiosk-my-suggestions-strip"
          className="flex flex-wrap items-center gap-x-4 gap-y-2 border-b border-fd-cyan/60 bg-fd-cyan/10 px-5 py-3.5 text-fd-cyan min-[1100px]:px-6"
        >
          <p role="status" className="min-w-0 flex-1 text-lg leading-snug">
            Engineering responded to{' '}
            <span className="font-mono font-bold text-fd-ink">{newResponseItem.label}</span>
            {mySuggestions.newResponseCount > 1 && (
              <span className="text-fd-body"> and {mySuggestions.newResponseCount - 1} more</span>
            )}
          </p>
          <button
            type="button"
            data-testid="kiosk-my-suggestions-strip-view"
            onClick={() => {
              setView({ name: 'mySuggestions' });
              void mySuggestions.refetch();
            }}
            className="min-h-11 shrink-0 rounded-[3px] border border-fd-cyan/60 px-4 font-mono text-xs font-semibold uppercase tracking-[0.08em] text-fd-cyan transition-transform duration-150 ease-out active:scale-[0.98]"
          >
            View
          </button>
          <button
            type="button"
            data-testid="kiosk-my-suggestions-strip-dismiss"
            aria-label="Dismiss the engineering response notice"
            onClick={() => setResponseStripDismissedFor(sessionKey)}
            className="flex h-11 w-11 shrink-0 items-center justify-center rounded-[3px] border border-fd-line font-mono text-lg text-fd-body transition-transform duration-150 ease-out active:scale-[0.98]"
          >
            <span aria-hidden="true">×</span>
          </button>
        </div>
      )}

      {/* Toasts — full width, plain language, above overlays */}
      <div className="fixed inset-x-0 bottom-0 z-[70] space-y-2 p-3">
        {toasts.map((toast) => (
          <div
            key={toast.id}
            role={toast.type === 'error' ? 'alert' : 'status'}
            className={`fd-scope-kiosk flex w-full items-center gap-3 rounded-[4px] border px-5 py-3.5 text-lg font-semibold shadow-[0_12px_40px_rgba(0,0,0,0.5)] ${
              toast.type === 'success'
                ? 'border-fd-green/60 bg-fd-panel text-fd-green'
                : toast.type === 'error'
                  ? 'border-fd-red bg-fd-panel text-fd-red'
                  : 'border-fd-blue/60 bg-fd-panel text-fd-blue'
            }`}
          >
            <span
              aria-hidden="true"
              className={`h-2 w-2 shrink-0 rounded-full ${
                toast.type === 'success' ? 'bg-fd-green' : toast.type === 'error' ? 'bg-fd-red' : 'bg-fd-blue'
              }`}
            />
            <span>{toast.message}</span>
          </div>
        ))}
      </div>

      {verifyChange && (
        <VerifyChangeOnWorkOrderDialog
          entryId={verifyChange.entryId}
          workOrder={verifyChange.workOrder}
          user={user}
          onClose={() => setVerifyChange(null)}
          onDone={() => {
            setVerifyChange(null);
            void refresh();
          }}
        />
      )}

      {view.name === 'viewer' ? (
        <KioskDocViewer
          operationId={view.operationId}
          initialTab={view.initialTab}
          transport={OPERATOR_DOC_TRANSPORT}
          onBack={() => setView({ name: 'queue' })}
        />
      ) : (
        <main
          className={`flex w-full flex-1 flex-col transition-opacity duration-150 ${overlayOpen ? 'opacity-35' : ''}`}
        >
          {(view.name === 'queue' || overlayOpen) && (
            <div className="flex flex-1 flex-col gap-3.5 p-3.5 min-[1100px]:flex-row">
              {/* Running-job panel (or the quiet no-job panel) */}
              <section
                aria-label="Active job"
                className="flex min-w-0 flex-col rounded-[4px] border border-fd-line bg-fd-panel min-[1100px]:flex-[1.55]"
              >
                {activeJob ? (
                  <>
                    {/* Header row */}
                    <div className="flex items-center gap-3 border-b border-fd-line px-4 py-3 min-[1100px]:px-[18px]">
                      <span className="inline-flex items-center gap-1.5 rounded-[3px] border border-fd-green/40 bg-fd-green/10 px-2 py-1 font-mono text-[11px] font-semibold uppercase tracking-[0.08em] text-fd-green">
                        <span
                          aria-hidden="true"
                          className="h-1.5 w-1.5 rounded-full bg-fd-green shadow-[0_0_6px_var(--fd-green)]"
                        />
                        Running
                      </span>
                      <span className="truncate font-mono text-[11px] uppercase tracking-[0.14em] text-fd-mute">
                        {formatOperationLabel(activeJob.operation_number)} ·{' '}
                        {activeJob.operation_name || 'Operation'}
                      </span>
                      <div className="flex-1" />
                      <span className="hidden font-mono text-[10px] uppercase tracking-[0.14em] text-fd-mute min-[1100px]:block">
                        Cycle
                      </span>
                      <span
                        data-testid="kiosk-active-timer"
                        className="font-mono text-[22px] font-bold tabular-nums text-fd-green [text-shadow:0_0_14px_rgba(63,185,80,0.35)] min-[1100px]:text-[26px]"
                      >
                        {formatElapsed(activeJob.clock_in, correctedNowMs)}
                      </span>
                    </div>

                    {/* Job row */}
                    <div className="flex items-start gap-4 px-4 pt-4 min-[1100px]:px-[18px]">
                      <div className="min-w-0 flex-1">
                        <div className="flex flex-wrap items-center gap-2">
                          <div className="font-mono text-[30px] font-bold leading-none tracking-[-0.01em] text-fd-ink min-[1100px]:text-[38px]">
                            {activeJob.work_order_number || '—'}
                          </div>
                          <QualificationJobChip show={activeQueueItem?.has_qualification_exception} tone="kiosk" />
                        </div>
                        {/* The unit on the bench — the operator stares at this hero for
                            hours, so it sits directly under the WO number rather than
                            inside the notes block below. */}
                        <UnitBadge unitNumber={activeJob.unit_number} size="lg" className="mt-2" />
                        <div className="mt-2 flex flex-wrap items-center gap-x-1.5 gap-y-1 text-sm text-fd-body min-[1100px]:text-base">
                          <span className="font-mono font-semibold text-fd-ink">{activeJob.part_number || '—'}</span>
                          {activeJob.part_name ? <span>· {activeJob.part_name}</span> : null}
                          {activeJob.part_revision ? (
                            <span className="rounded-[3px] border border-fd-line px-1.5 py-0.5 font-mono text-xs uppercase text-fd-mute">
                              Rev {activeJob.part_revision}
                            </span>
                          ) : null}
                        </div>
                      </div>
                      <div className="shrink-0 text-right">
                        <div className="font-mono text-[26px] font-bold leading-none tabular-nums text-fd-ink min-[1100px]:text-[34px]">
                          {Number(activeJob.quantity_complete || 0)}
                          <span className="text-[17px] font-medium text-fd-mute min-[1100px]:text-[22px]">
                            {' '}
                            / {Number(activeJob.quantity_ordered || 0)}
                          </span>
                        </div>
                        <div className="mt-1.5 font-mono text-[10px] uppercase tracking-[0.14em] text-fd-mute">
                          Pcs good ·{' '}
                          {Number(activeJob.quantity_ordered || 0) > 0
                            ? Math.min(
                                100,
                                Math.round(
                                  (Number(activeJob.quantity_complete || 0) /
                                    Number(activeJob.quantity_ordered || 1)) *
                                    100
                                )
                              )
                            : 0}
                          %
                        </div>
                      </div>
                    </div>

                    {/* Progress bar */}
                    <div className="px-4 pt-3.5 min-[1100px]:px-[18px]">
                      <div className="h-2 overflow-hidden rounded-[2px] border border-fd-line bg-fd-sunken min-[1100px]:h-2.5">
                        <div
                          className="h-full bg-fd-green shadow-[0_0_10px_rgba(63,185,80,0.4)]"
                          style={{
                            width: `${
                              Number(activeJob.quantity_ordered || 0) > 0
                                ? Math.min(
                                    100,
                                    (Number(activeJob.quantity_complete || 0) /
                                      Number(activeJob.quantity_ordered || 1)) *
                                      100
                                  )
                                : 0
                            }%`,
                          }}
                        />
                      </div>
                    </div>

                    {/* Nest strip */}
                    {activeJob.laser_nest && (
                      <div className="mx-4 mt-4 flex items-center gap-3 rounded-[4px] border border-fd-line bg-fd-raised px-3.5 py-3 min-[1100px]:mx-[18px]">
                        <div className="min-w-0 flex-1">
                          <div className="truncate font-mono text-sm font-semibold uppercase text-fd-ink">
                            {activeJob.laser_nest.cnc_number
                              ? `CNC# ${activeJob.laser_nest.cnc_number}`
                              : activeJob.laser_nest.nest_name}
                            <NestRevisionChip revision={activeJob.laser_nest.revision} className="mx-1.5 align-middle" />
                            {activeJob.laser_nest.cnc_number &&
                            activeJob.laser_nest.nest_name &&
                            activeJob.laser_nest.nest_name !== activeJob.laser_nest.cnc_number ? (
                              <span className="font-normal text-fd-mute"> · {activeJob.laser_nest.nest_name}</span>
                            ) : null}
                          </div>
                          {(activeJob.laser_nest.material ||
                            activeJob.laser_nest.thickness ||
                            activeJob.laser_nest.sheet_size) && (
                            <div className="mt-1 truncate font-mono text-xs uppercase text-fd-body">
                              {[
                                activeJob.laser_nest.material,
                                activeJob.laser_nest.thickness,
                                activeJob.laser_nest.sheet_size ? `Sheet ${activeJob.laser_nest.sheet_size}` : null,
                              ]
                                .filter(Boolean)
                                .join(' · ')}
                            </div>
                          )}
                        </div>
                        <div className="shrink-0 text-right">
                          <div className="font-mono text-xl font-bold tabular-nums text-fd-ink">
                            {Number(activeJob.laser_nest.completed_runs)}
                            <span className="font-normal text-fd-mute"> / {Number(activeJob.laser_nest.planned_runs)}</span>
                          </div>
                          <div className="font-mono text-[10px] uppercase tracking-[0.14em] text-fd-mute">
                            Sheet runs
                          </div>
                        </div>
                        {activeJob.operation_id != null && (
                          <button
                            type="button"
                            onClick={() =>
                              setView({
                                name: 'viewer',
                                operationId: activeJob.operation_id as number,
                                initialTab: 'nest',
                              })
                            }
                            className="inline-flex h-11 shrink-0 items-center rounded-[3px] border border-fd-blue/40 bg-fd-blue/10 px-3.5 font-mono text-xs font-semibold uppercase tracking-[0.08em] text-fd-blue transition-transform duration-150 ease-out active:scale-[0.98]"
                          >
                            View nest
                          </button>
                        )}
                      </div>
                    )}

                    {/* Written guidance, still on screen AFTER clock-in — a note
                        that vanishes the moment work starts is useless. `sm`
                        because this column shares its height with the telemetry
                        tiles and the action bar; the block caps and scrolls
                        internally so REPORT PRODUCTION / COMPLETE / HOLD can
                        never be pushed off the bottom. */}
                    {/* Unverified engineering changes on this job (PR 5b, D19): label + title
                        only. A Supervisor / Quality / Admin / Manager signed in here may verify on
                        the running unit; everyone else is told who does. */}
                    <KioskChangeList
                      changes={activeJob.engineering_changes}
                      onVerify={
                        canVerifyPartChange(user) && activeJob.work_order_id != null
                          ? (flag: FloorChangeFlag) =>
                              setVerifyChange({
                                entryId: flag.entry_id,
                                workOrder: {
                                  id: activeJob.work_order_id as number,
                                  work_order_number: activeJob.work_order_number || '',
                                  unit_number: activeJob.unit_number ?? null,
                                },
                              })
                          : undefined
                      }
                      className="mx-4 mt-3 min-[1100px]:mx-[18px]"
                    />

                    <KioskJobNotes job={activeJob} size="sm" className="mx-4 mt-3 min-[1100px]:mx-[18px]" />

                    {/* Process-steps row + SCRAP/NCR */}
                    <div className="mx-4 mt-3 flex gap-3 min-[1100px]:mx-[18px]">
                      {activeJob.operation_id != null && Number(activeQueueItem?.steps_total || 0) > 0 && (
                        <button
                          type="button"
                          data-testid="kiosk-active-steps"
                          disabled={busy}
                          onClick={() =>
                            setView({
                              name: 'steps',
                              operationId: activeJob.operation_id as number,
                              jobLabel: jobLabel(activeJob),
                            })
                          }
                          className="flex min-h-11 min-w-0 flex-1 items-center gap-3 rounded-[4px] border border-fd-cyan/30 bg-fd-cyan/5 px-3.5 py-3 text-left transition-transform duration-150 ease-out active:scale-[0.98] disabled:opacity-40"
                        >
                          {Number(activeQueueItem?.steps_total || 0) <= 10 && (
                            <span className="flex shrink-0 gap-1" aria-hidden="true">
                              {Array.from({ length: Number(activeQueueItem?.steps_total || 0) }).map((_, i) => {
                                const recorded = Number(activeQueueItem?.steps_recorded || 0);
                                return (
                                  <span
                                    key={i}
                                    className={`h-3.5 w-3.5 rounded-[2px] ${
                                      i < recorded
                                        ? 'bg-fd-cyan'
                                        : i === recorded
                                          ? 'border border-fd-cyan bg-fd-sunken'
                                          : 'border border-fd-line-bright bg-fd-sunken'
                                    }`}
                                  />
                                );
                              })}
                            </span>
                          )}
                          <span className="truncate font-mono text-xs font-semibold uppercase tracking-[0.08em] text-fd-cyan">
                            Process steps · {Number(activeQueueItem?.steps_recorded || 0)}/
                            {Number(activeQueueItem?.steps_total || 0)} recorded
                          </span>
                        </button>
                      )}
                      <button
                        type="button"
                        data-testid="kiosk-active-scrap"
                        disabled={mutationsBlocked}
                        aria-describedby={!online ? OFFLINE_HINT_ID : undefined}
                        onClick={() => setView({ name: 'production', job: activeJob, tab: 'scrap' })}
                        className="min-h-11 shrink-0 rounded-[4px] border border-fd-red/35 bg-fd-red/5 px-4 font-mono text-xs font-semibold uppercase tracking-[0.08em] text-fd-red transition-transform duration-150 ease-out active:scale-[0.98] disabled:cursor-not-allowed disabled:opacity-40 min-[1100px]:w-[190px]"
                      >
                        Scrap / NCR
                      </button>
                    </div>

                    <div className="min-h-3 flex-1" />

                    {/* Telemetry tiles */}
                    <div className="mx-4 mb-3.5 grid grid-cols-3 gap-2.5 min-[1100px]:mx-[18px] min-[1100px]:grid-cols-4 min-[1100px]:gap-3">
                      <div className="rounded-[4px] border border-fd-line bg-fd-sunken px-3 py-2.5">
                        <div className="font-mono text-[19px] font-bold tabular-nums text-fd-ink">
                          {activeJob.last_report?.at
                            ? formatCentralTime(activeJob.last_report.at, TIME_HM_OPTIONS)
                            : '—'}
                        </div>
                        <div className="mt-1 truncate font-mono text-[9.5px] uppercase tracking-[0.14em] text-fd-mute">
                          Last report{activeJob.last_report ? ` +${Number(activeJob.last_report.good || 0)}` : ''}
                        </div>
                      </div>
                      {(() => {
                        const produced = Number(activeJob.quantity_produced || 0);
                        const elapsedSec = Math.max(0, (correctedNowMs - Date.parse(activeJob.clock_in)) / 1000);
                        const avgSec = produced > 0 && elapsedSec > 0 ? elapsedSec / produced : null;
                        const remaining = Math.max(
                          0,
                          Number(activeJob.quantity_ordered || 0) - Number(activeJob.quantity_complete || 0)
                        );
                        const estFinish =
                          avgSec != null && remaining > 0
                            ? formatCentralTime(correctedNowMs + remaining * avgSec * 1000, TIME_HM_OPTIONS)
                            : null;
                        return (
                          <>
                            <div className="hidden rounded-[4px] border border-fd-line bg-fd-sunken px-3 py-2.5 min-[1100px]:block">
                              <div className="font-mono text-[19px] font-bold tabular-nums text-fd-ink">
                                {avgSec != null ? formatAvgPerPc(avgSec) : '—'}
                              </div>
                              <div className="mt-1 font-mono text-[9.5px] uppercase tracking-[0.14em] text-fd-mute">
                                Avg per pc
                              </div>
                            </div>
                            <div className="rounded-[4px] border border-fd-line bg-fd-sunken px-3 py-2.5">
                              <div className="font-mono text-[19px] font-bold tabular-nums text-fd-ink">
                                {estFinish ?? '—'}
                              </div>
                              <div className="mt-1 font-mono text-[9.5px] uppercase tracking-[0.14em] text-fd-mute">
                                Est op finish
                              </div>
                            </div>
                          </>
                        );
                      })()}
                      <div className="rounded-[4px] border border-fd-line bg-fd-sunken px-3 py-2.5">
                        <div
                          className={`font-mono text-[19px] font-bold tabular-nums ${
                            Number(activeJob.downtime_minutes || 0) > 0 ? 'text-fd-amber' : 'text-fd-ink'
                          }`}
                        >
                          {activeJob.downtime_minutes != null ? formatDowntime(activeJob.downtime_minutes) : '—'}
                        </div>
                        <div className="mt-1 font-mono text-[9.5px] uppercase tracking-[0.14em] text-fd-mute">
                          Downtime
                        </div>
                      </div>
                    </div>

                    {/* Action bar — or, when this clock is stale (open well past its
                        shift), the stale prompt in its place: a clock-out now would
                        stamp the wrong time, so Complete / Clock out are not offered. */}
                    {staleHeroPrompt ? (
                      <div className="border-t border-fd-line" data-testid="kiosk-active-stale">
                        <ClockPromptBanner
                          variant="kiosk"
                          prompts={[staleHeroPrompt]}
                          onAnswer={(timeEntryId, answer) => {
                            void clockPromptState.answer(timeEntryId, answer);
                          }}
                          isPending={clockPromptState.isPending}
                          canReportPieces={isStationActiveJob}
                          onReportPieces={() => setView({ name: 'production', job: activeJob, tab: 'good' })}
                        />
                      </div>
                    ) : (
                      <div className="flex flex-col gap-2.5 border-t border-fd-line px-4 py-3.5 min-[1100px]:px-[18px]">
                        <button
                          type="button"
                          disabled={mutationsBlocked}
                          aria-describedby={!online ? OFFLINE_HINT_ID : undefined}
                          onClick={() => setView({ name: 'production', job: activeJob, tab: 'good' })}
                          className="flex h-[60px] items-center justify-center gap-2.5 rounded-[4px] bg-fd-blue font-mono text-[15px] font-bold uppercase tracking-[0.1em] text-[#04101f] shadow-[0_0_24px_rgba(47,129,247,0.25)] transition-transform duration-150 ease-out active:scale-[0.98] disabled:cursor-not-allowed disabled:opacity-40 min-[1100px]:h-[68px] min-[1100px]:text-[17px]"
                        >
                          <PlusIcon className="h-5 w-5" strokeWidth={2} aria-hidden="true" />
                          Report production
                        </button>
                        {activeQueueItem && floorCompleteRefusal(activeQueueItem) && (
                          <div id="kiosk-complete-blocked">
                            <FloorRefusalReason
                              copy={floorCompleteRefusal(activeQueueItem)}
                              tone="kiosk"
                              testId="kiosk-complete-reason"
                            />
                          </div>
                        )}
                        <div className="flex gap-2.5">
                          <button
                            type="button"
                            disabled={mutationsBlocked || Boolean(activeQueueItem && floorCompleteRefusal(activeQueueItem))}
                            aria-describedby={
                              !online
                                ? OFFLINE_HINT_ID
                                : activeQueueItem && floorCompleteRefusal(activeQueueItem)
                                  ? 'kiosk-complete-blocked'
                                  : undefined
                            }
                            onClick={() => {
                              setCompleteError(null);
                              setView({ name: 'complete', job: activeJob, mode: 'finish' });
                            }}
                            className="h-[50px] flex-1 rounded-[4px] border border-fd-green/45 bg-fd-green/10 font-mono text-[13px] font-bold uppercase tracking-[0.1em] text-fd-green transition-transform duration-150 ease-out active:scale-[0.98] disabled:cursor-not-allowed disabled:opacity-40 min-[1100px]:h-14"
                          >
                            Complete op
                          </button>
                          <button
                            type="button"
                            disabled={mutationsBlocked}
                            aria-describedby={!online ? OFFLINE_HINT_ID : undefined}
                            onClick={() => setView({ name: 'hold', job: activeJob })}
                            className="h-[50px] flex-1 rounded-[4px] border border-fd-amber/45 bg-fd-amber/8 font-mono text-[13px] font-bold uppercase tracking-[0.1em] text-fd-amber transition-transform duration-150 ease-out active:scale-[0.98] disabled:cursor-not-allowed disabled:opacity-40 min-[1100px]:h-14"
                          >
                            Hold
                          </button>
                          <button
                            type="button"
                            data-testid="kiosk-active-suggest"
                            disabled={mutationsBlocked}
                            aria-describedby={!online ? OFFLINE_HINT_ID : undefined}
                            onClick={() => {
                              setSuggestError(null);
                              setView({ name: 'suggest', job: activeJob });
                            }}
                            className="h-[50px] flex-1 rounded-[4px] border border-fd-cyan/45 bg-fd-cyan/8 font-mono text-[13px] font-bold uppercase tracking-[0.1em] text-fd-cyan transition-transform duration-150 ease-out active:scale-[0.98] disabled:cursor-not-allowed disabled:opacity-40 min-[1100px]:h-14"
                          >
                            Suggest
                          </button>
                          <button
                            type="button"
                            data-testid="kiosk-active-correct"
                            disabled={mutationsBlocked}
                            aria-describedby={!online ? OFFLINE_HINT_ID : undefined}
                            onClick={() => {
                              setCorrectError(null);
                              setView({ name: 'correct', job: activeJob });
                            }}
                            className="h-[50px] flex-1 rounded-[4px] border border-fd-line font-mono text-[13px] font-semibold uppercase tracking-[0.1em] text-fd-body transition-transform duration-150 ease-out active:scale-[0.98] disabled:cursor-not-allowed disabled:opacity-40 min-[1100px]:h-14"
                          >
                            Correct count
                          </button>
                        </div>
                        {/* CLOCK OUT · KEEP OPEN (owner ruling 1): end this session with
                            the pieces finished so far and leave the operation open for
                            the next shift. Lower emphasis than COMPLETE on purpose, but
                            always here — walking away must never require claiming the
                            operation is finished. GOOD starts at 0 in this mode. */}
                        <button
                          type="button"
                          data-testid="kiosk-active-keep-open"
                          disabled={mutationsBlocked}
                          aria-describedby={!online ? OFFLINE_HINT_ID : undefined}
                          onClick={() => {
                            setCompleteError(null);
                            setView({ name: 'complete', job: activeJob, mode: 'leave_open' });
                          }}
                          className="h-12 rounded-[4px] border border-fd-line font-mono text-[12px] font-semibold uppercase tracking-[0.1em] text-fd-body transition-transform duration-150 ease-out active:scale-[0.98] disabled:cursor-not-allowed disabled:opacity-40"
                        >
                          Clock out · keep open
                        </button>
                      </div>
                    )}
                  </>
                ) : (
                  <div className="flex min-h-32 flex-1 flex-col items-center justify-center gap-2 px-6 py-10 text-center">
                    <p className="font-mono text-sm font-bold uppercase tracking-[0.18em] text-fd-mute">
                      No active job
                    </p>
                    <p className="text-base text-fd-body">Tap a queued job to clock in.</p>
                  </div>
                )}
              </section>

              {/* Queue column */}
              <section aria-label="Work queue" className="flex min-w-0 flex-1 flex-col gap-2.5">
                <div className="flex items-center gap-2.5 px-1">
                  <h2 className="font-mono text-[11px] font-bold uppercase tracking-[0.18em] text-fd-mute">
                    My queue{' '}
                    <span className="font-normal text-fd-faint">
                      · {queue.length} job{queue.length === 1 ? '' : 's'}
                    </span>
                  </h2>
                  <div className="flex-1" />
                  <span className="font-mono text-[10px] uppercase tracking-[0.1em] text-fd-faint">
                    Sorted by run order
                  </span>
                </div>
                {!initialLoadDone ? (
                  <p className="py-10 text-center font-mono text-sm uppercase tracking-[0.14em] text-fd-mute">
                    Loading queue…
                  </p>
                ) : queue.length === 0 ? (
                  <p className="rounded-[4px] border border-fd-line bg-fd-panel py-10 text-center text-lg text-fd-mute">
                    No jobs in this station&apos;s queue.
                  </p>
                ) : (
                  <div className="space-y-2.5">
                    {queue.map((item) => (
                      <KioskQueueCard
                        key={item.operation_id}
                        item={item}
                        active={item.operation_id === activeJob?.operation_id}
                        movedUp={dispatchNotice.movedUpOperationIds.has(item.operation_id)}
                        disabled={mutationsBlocked}
                        onSelect={(it) => setView({ name: 'confirm', item: it })}
                        onOpenPdf={(it) =>
                          setView({ name: 'viewer', operationId: it.operation_id, initialTab: 'nest' })
                        }
                      />
                    ))}
                  </div>
                )}

                {/* ON HOLD — visible but NOT startable. A held operation used to
                    disappear from every kiosk screen, so an accidental hold
                    looked like the job was gone and only a desktop could undo
                    it. Each card carries why it stopped and a Resume verb. */}
                {initialLoadDone && held.length > 0 && (
                  <div data-testid="kiosk-held-section" className="mt-4 space-y-2.5">
                    <div className="flex items-center gap-2.5 px-1">
                      <h3 className="font-mono text-[11px] font-bold uppercase tracking-[0.18em] text-fd-amber">
                        On hold{' '}
                        <span className="font-normal text-fd-amber/70">
                          · {held.length} job{held.length === 1 ? '' : 's'}
                        </span>
                      </h3>
                      <div className="flex-1" />
                      <span className="font-mono text-[10px] uppercase tracking-[0.1em] text-fd-faint">
                        Resume before starting
                      </span>
                    </div>
                    {/* The server caps the held list; say so rather than showing
                        a silent subset. */}
                    {heldTruncated && (
                      <p
                        data-testid="kiosk-held-truncated"
                        className="rounded-[3px] border border-fd-line bg-fd-sunken px-2.5 py-2 font-mono text-[11px] text-fd-mute"
                      >
                        Showing the most recent holds only — more are on hold at this station.
                      </p>
                    )}
                    {held.map((item) => (
                      <KioskHeldCard
                        key={item.operation_id}
                        item={item}
                        disabled={mutationsBlocked}
                        offlineHintId={!online ? OFFLINE_HINT_ID : undefined}
                        onResume={(it) => setView({ name: 'resumeConfirm', item: it })}
                      />
                    ))}
                  </div>
                )}
                <div className="flex-1" />
                <p className="flex items-center justify-center gap-2 py-1.5 font-mono text-[10px] uppercase tracking-[0.14em] text-fd-faint">
                  AS9100D · ISO 9001 · ITAR · Sync{' '}
                  <span className={online ? 'text-fd-green' : 'text-fd-red'}>{online ? 'OK' : '—'}</span>
                </p>
              </section>
            </div>
          )}

          {view.name === 'confirm' && (
            <section aria-label="Confirm clock in" className="mx-auto w-full max-w-2xl px-4 py-5">
              <h2 className="text-3xl font-bold text-fd-ink">Clock in?</h2>
              <div className="mt-2 rounded-[4px] border border-fd-line bg-fd-panel p-3">
                <p className="font-mono text-3xl font-bold text-fd-ink">{view.item.work_order_number}</p>
                <UnitBadge unitNumber={view.item.unit_number} size="lg" className="mt-3" />
                <p className="mt-3 text-2xl text-fd-body">
                  <span className="font-mono font-semibold text-fd-ink">{view.item.part_number || '—'}</span>
                  {view.item.part_name ? <span className="text-fd-mute"> · {view.item.part_name}</span> : null}
                  {view.item.part_revision ? (
                    <span className="ml-2 rounded-[3px] border border-fd-line px-1.5 py-0.5 align-middle font-mono text-sm uppercase text-fd-mute">
                      Rev {view.item.part_revision}
                    </span>
                  ) : null}
                </p>
                <p className="mt-1 text-xl text-fd-mute">
                  {formatOperationLabel(view.item.operation_number)} · {view.item.operation_name || 'Operation'}
                </p>
                <p className="mt-3 font-mono text-2xl tabular-nums text-fd-body">
                  {Number(view.item.quantity_complete || 0)} / {Number(view.item.quantity_ordered || 0)} pcs
                </p>
                {/* Read it BEFORE clocking in — and it stays on the running-job
                    hero afterwards, so nothing is lost at the transition. */}
                <KioskChangeList changes={view.item.engineering_changes} className="mt-2" />
                <KioskJobNotes job={view.item} className="mt-2" />
                {view.item.laser_nest && (
                  <div className="mt-2">
                    <LaserNestOperatorPanel
                      nest={view.item.laser_nest}
                      size="kiosk"
                      fetchNestPdf={operatorNestPdfFetcher(view.item.laser_nest)}
                    />
                  </div>
                )}
              </div>
              {Number(view.item.steps_total || 0) > 0 && (
                <button
                  type="button"
                  data-testid="kiosk-confirm-steps"
                  disabled={busy}
                  onClick={() =>
                    setView({
                      name: 'steps',
                      operationId: view.item.operation_id,
                      jobLabel: `${view.item.work_order_number || '—'} · ${formatOperationLabel(
                        view.item.operation_number
                      )} ${view.item.operation_name || ''}`.trim(),
                    })
                  }
                  className="mt-3 flex min-h-14 w-full items-center justify-center gap-3 rounded-[4px] border border-fd-cyan/40 bg-fd-cyan/5 px-4 font-mono text-base font-bold uppercase tracking-[0.08em] text-fd-cyan transition-transform duration-150 ease-out active:scale-[0.98] disabled:opacity-40"
                >
                  Review {formatStepsChip(view.item).toLowerCase()}
                </button>
              )}
              {confirmStartBlock && (
                <div
                  role="status"
                  id={CONFIRM_START_BLOCKED_ID}
                  data-testid="kiosk-confirm-start-blocked"
                  className="mt-3 rounded-[4px] border border-fd-amber/60 bg-fd-amber/10 px-4 py-3"
                >
                  <p className="font-mono text-sm font-bold uppercase tracking-[0.08em] text-fd-amber">
                    {startBlockedLabel(confirmStartBlock.status)}
                  </p>
                  {/* The server's text, verbatim — the same string the clock-in
                      would refuse with. Never reworded here. */}
                  <p className="mt-1 text-lg text-fd-body">{confirmStartBlock.reason}</p>
                  <p className="mt-1 text-base text-fd-mute">
                    {nextStepForReason(confirmStartBlock.reason, confirmStartBlock.status)}
                  </p>
                </div>
              )}
              {!confirmStartBlock && floorCheckInRefusal(view.item) && (
                <FloorRefusalReason
                  copy={floorCheckInRefusal(view.item)}
                  tone="kiosk"
                  testId="kiosk-confirm-check-in-reason"
                />
              )}
              <div className="mt-5 grid grid-cols-2 gap-3">
                <button
                  type="button"
                  disabled={busy}
                  onClick={() => setView({ name: 'queue' })}
                  className="flex min-h-16 items-center justify-center gap-2 rounded-[4px] border border-fd-line bg-fd-sunken font-mono text-lg font-bold uppercase tracking-[0.08em] text-fd-body transition-transform duration-150 ease-out active:scale-[0.98] disabled:opacity-40"
                >
                  <ArrowLeftIcon className="h-5 w-5" aria-hidden="true" />
                  Back
                </button>
                <button
                  type="button"
                  disabled={mutationsBlocked || confirmStartBlock !== null || floorCheckInRefusal(view.item) !== null}
                  aria-describedby={
                    !online ? OFFLINE_HINT_ID : confirmStartBlock ? CONFIRM_START_BLOCKED_ID : undefined
                  }
                  title={
                    !online
                      ? 'Offline — clock in is disabled until reconnected'
                      : confirmStartBlock
                        ? confirmStartBlock.reason
                        : undefined
                  }
                  onClick={() => requestClockIn(view.item)}
                  className="min-h-16 rounded-[4px] bg-fd-green font-mono text-xl font-bold uppercase tracking-[0.08em] text-[#04140b] transition-transform duration-150 ease-out active:scale-[0.98] disabled:cursor-not-allowed disabled:opacity-40"
                >
                  {!online
                    ? 'Offline'
                    : confirmStartBlock
                      ? startBlockedLabel(confirmStartBlock.status)
                      : busy
                        ? 'Clocking in…'
                        : 'Clock in'}
                </button>
              </div>
            </section>
          )}

          {view.name === 'correct' && (
            <div className="px-4 py-5">
              <KioskCorrectionScreen
                jobLabel={jobLabel(view.job)}
                busy={mutationsBlocked}
                error={correctError}
                onConfirm={(quantity, reason) => void handleCorrectProduction(view.job, quantity, reason)}
                onCancel={() => setView({ name: 'queue' })}
              />
            </div>
          )}

          {view.name === 'steps' && (
            <div className="px-4 py-5">
              <KioskStepsPanel
                operationId={view.operationId}
                jobLabel={view.jobLabel}
                transport={OPERATOR_STEPS_TRANSPORT}
                blocked={mutationsBlocked}
                online={online}
                offlineHintId={!online ? OFFLINE_HINT_ID : undefined}
                missing={view.missing ?? null}
                showToast={showToast}
                onBack={() => setView({ name: 'queue' })}
                onRecorded={refresh}
                onBusyChange={setBusy}
                onQualityHeld={(result) => {
                  // The hold already landed server-side (op ON_HOLD, entries
                  // closed): show the NCR number on a dedicated screen, refresh
                  // the queue underneath — same exit target as the HOLD verb.
                  setView({ name: 'ncrFiled', result, jobLabel: view.jobLabel });
                  void refresh();
                }}
              />
            </div>
          )}

          {view.name === 'ncrFiled' && (
            <div className="px-4 py-5">
              <KioskNcrFiledScreen
                result={view.result}
                jobLabel={view.jobLabel}
                doneLabel="Back to queue"
                onDone={() => setView({ name: 'queue' })}
              />
            </div>
          )}

          {view.name === 'blockerStillOpen' && (
            <div className="px-4 py-5">
              <KioskBlockerStillOpenScreen
                blockers={view.blockers}
                jobLabel={view.jobLabel}
                doneLabel="Back to queue"
                startBlockedReason={view.startBlockedReason}
                workOrderStatus={view.workOrderStatus}
                onDone={() => setView({ name: 'queue' })}
              />
            </div>
          )}
        </main>
      )}

      {oneTap.recovery && (oneTap.uncertain || oneTap.phase === 'orphaned') && <div role="alert" className="rounded border border-fd-amber p-4"><p>{oneTap.pendingLabel} · {oneTap.recovery.pieces} pieces need confirmation.</p>{terminalClear?.kind === 'one-tap' && <p className="mt-2 text-sm">Operation {oneTap.recovery.operationId} is {terminalClear.status}. These pieces were not saved. Clearing them does not add quantities.</p>}<div className="mt-2 flex flex-wrap gap-2"><button type="button" className="btn-secondary" disabled={mutationsBlocked} onClick={async () => {
        if (!user || busy) return;
        setBusy(true);
        setTerminalClear(null);
        try { await oneTap.recover?.(user.id, (operationId, pieces, requestId) => api.reportOperationProduction(operationId, { request_id: requestId, quantity_complete_delta: pieces, quantity_scrapped_delta: 0, source: KIOSK_SOURCE })); showToast('success', 'Original pieces confirmed. Refreshing counts.'); await refresh(); }
        catch (err) { showToast('error', kioskErrorMessage(err, 'Could not confirm the original pieces. Try again.')); if (isTerminalProductionRefusal(err) && oneTap.recovery) setTerminalClear({ kind: 'one-tap', status: await readOperationStatus(oneTap.recovery.operationId) }); }
        finally { setBusy(false); }
      }}>Check original pieces</button>{terminalClear?.kind === 'one-tap' && <button type="button" className="btn-secondary" disabled={mutationsBlocked} onClick={clearTerminalConfirmation}>Clear unconfirmed pieces</button>}</div></div>}
      {view.name !== 'production' && <ProductionRecoveryNotice report={reportRequest.unconfirmed} busy={mutationsBlocked} terminalStatus={terminalClear?.kind === 'keyed' ? terminalClear.status : null} onClear={clearTerminalConfirmation} onRetry={() => void retryProductionReport()} />}

      {/* Overlays (1c/1d, 1f, 1g) — the state machine still owns which is open */}
      {view.name === 'production' && (
        <KioskReportModal
          workOrderNumber={view.job.work_order_number || '—'}
          operationNumber={view.job.operation_number ?? null}
          reportedGood={Number(view.job.quantity_complete || 0)}
          quantityOrdered={Number(view.job.quantity_ordered || 0)}
          fullNestQuantity={view.job.component_quantity}
          scrapCodes={scrapCodes}
          oneTapLane={oneTapLane}
          // The lane always commits first, so exactly one mechanism owns the
          // count at a time and CONFIRM can never race a pending auto-post into
          // two reports for one run of parts.
          //
          // Locked only while it is actually mid-commit. NOT in `failed` or
          // `orphaned`: nothing is racing then, "Recording N pcs…" would be a
          // lie, and locking there takes BOTH tabs of this overlay — including
          // SCRAP, which is a quality record — off the kiosk until someone
          // reloads the tablet.
          confirmLockedLabel={
            oneTap.phase === 'pending' || oneTap.phase === 'saving' ? `Recording ${oneTap.unbanked} pcs…` : null
          }
          busy={mutationsBlocked}
          online={online}
          offlineHintId={OFFLINE_HINT_ID}
          recoveryNotice={<ProductionRecoveryNotice report={reportRequest.unconfirmed} busy={mutationsBlocked} terminalStatus={terminalClear?.kind === 'keyed' ? terminalClear.status : null} onClear={clearTerminalConfirmation} onRetry={() => void retryProductionReport()} />}
          initialTab={view.tab}
          onCancel={() => setView({ name: 'queue' })}
          onConfirmGood={(good) => void handleReportGood(view.job, good)}
          onConfirmScrap={(scrap, reason, codeId, openNcr, ncrDescription) =>
            void handleReportScrap(view.job, scrap, reason, codeId, openNcr, ncrDescription)
          }
        />
      )}

      {view.name === 'hold' && (
        <KioskHoldModal
          workOrderNumber={view.job.work_order_number || '—'}
          operationNumber={view.job.operation_number ?? null}
          busy={mutationsBlocked}
          online={online}
          offlineHintId={OFFLINE_HINT_ID}
          onCancel={() => setView({ name: 'queue' })}
          onConfirm={(category, note) => void handleHold(view.job, category, note)}
        />
      )}

      {view.name === 'suggest' && (
        <KioskSuggestModal
          jobLabel={jobLabel(view.job)}
          busy={busy}
          online={online && initialLoadDone}
          offlineHintId={OFFLINE_HINT_ID}
          error={suggestError}
          onCancel={() => {
            setSuggestError(null);
            suggestPhotoRef.current = null;
            setView({ name: 'queue' });
          }}
          onSubmit={(payload, photo) => void handleSuggest(view.job, payload, photo)}
        />
      )}

      {view.name === 'mySuggestions' && (
        <KioskModal
          onClose={() => setView({ name: 'queue' })}
          widthClassName="max-w-[720px]"
          topEdgeClassName="border-t-2 border-t-fd-cyan"
          ariaLabelledBy="kiosk-my-suggestions-title"
        >
          <div className="flex items-center gap-3 border-b border-fd-line px-5 py-4">
            <h2
              id="kiosk-my-suggestions-title"
              className="font-mono text-[13px] font-bold uppercase tracking-[0.1em] text-fd-cyan"
            >
              My suggestions
            </h2>
            <span className="font-mono text-[11px] uppercase text-fd-mute">{mySuggestions.openCount} open</span>
            <div className="flex-1" />
            <KioskModalClose onClose={() => setView({ name: 'queue' })} />
          </div>
          <div className="p-5">
            <KioskMySuggestionsList items={mySuggestions.items} withheldMessage={RESPONSE_WITHHELD_DESK} />
          </div>
        </KioskModal>
      )}

      {resumeConfirmItem && (
        <KioskResumeConfirmModal
          item={resumeConfirmItem}
          busy={busy}
          online={online}
          offlineHintId={OFFLINE_HINT_ID}
          onCancel={() => setView({ name: 'queue' })}
          onConfirm={() => void handleResume(resumeConfirmItem)}
        />
      )}

      {view.name === 'complete' && (
        <KioskCompleteModal
          // Keyed by mode: the overlay holds its own entry state, and switching verbs
          // from the running panel must start a fresh entry, not inherit the other's.
          key={`${view.job.time_entry_id}-${view.mode}`}
          // The LIVE active job while it is still this entry, so the SHORT readout follows a
          // crewmate's report (or an office close) instead of the snapshot the overlay
          // opened on; the snapshot only when the poll has nothing for this entry.
          job={activeJob && activeJob.time_entry_id === view.job.time_entry_id ? activeJob : view.job}
          mode={view.mode}
          nowMs={correctedNowMs}
          stepsTotal={activeQueueItem?.steps_total}
          stepsRecorded={activeQueueItem?.steps_recorded}
          // Material ties + the OPERATION's scrap total ride the queue row that
          // this kiosk already polls — no extra fetch, no office tie API (which
          // would 403 on the scope-fenced crew station twin).
          //
          // `activeQueueItem.quantity_scrapped` is the OPERATION total, which is
          // what the consumption target is computed from. `view.job
          // .quantity_scrapped` is THIS TIME ENTRY's session count (rendered as
          // `sessionScrap` in the modal's scrap tile) and must never feed the
          // prediction — it would under-state a multi-session operation.
          // The queue row is preferred, but it is matched against the kiosk's
          // SELECTED machine: an operator clocked onto a job at another work
          // center resolves `activeQueueItem` undefined and would silently lose
          // the notice entirely. `my-active-job` carries the same two facts for
          // exactly that case, so fall back to it rather than render nothing.
          materialTies={activeQueueItem?.material_ties ?? view.job.material_ties}
          operationScrapped={activeQueueItem?.quantity_scrapped ?? view.job.operation_quantity_scrapped}
          // Owner ruling 1: what reached this operation, the server's good ceiling,
          // and who else is clocked in — same queue-row-then-my-active-job fallback.
          // The roster only rides the queue row; off-machine it is unknown and the
          // server stays the arbiter of the others-clocked-in refusal.
          upstreamShort={activeQueueItem?.upstream_quantity_short ?? view.job.upstream_quantity_short}
          goodCeiling={activeQueueItem?.quantity_good_ceiling ?? view.job.quantity_good_ceiling}
          uncreditedUpstream={activeQueueItem?.upstream_short_uncredited ?? view.job.upstream_short_uncredited}
          roster={activeQueueItem?.roster}
          currentUserId={user?.id ?? null}
          error={completeError}
          nextQueueItem={nextQueueItem}
          machineCode={machineCode}
          sessionNcrNumber={
            sessionNcr != null && sessionNcr.operationId === view.job.operation_id ? sessionNcr.ncrNumber : null
          }
          scrapCodes={scrapCodes}
          busy={mutationsBlocked}
          online={online}
          offlineHintId={OFFLINE_HINT_ID}
          onCancel={() => {
            // A scrim tap / Escape mid-flight must not close the overlay under the request:
            // a refusal would then be written to a closed overlay and never shown.
            if (busy) return;
            setCompleteError(null);
            setView({ name: 'queue' });
          }}
          onSteps={
            view.job.operation_id != null
              ? () =>
                  setView({
                    name: 'steps',
                    operationId: view.job.operation_id as number,
                    jobLabel: jobLabel(view.job),
                  })
              : undefined
          }
          // The decision figures come FROM the overlay (`figures`), computed off the very
          // job it renders — the live poll. Recomputing them here off `view.job` (the
          // snapshot the overlay opened on) let the two disagree once a crewmate reported:
          // the overlay showed a full count, the handler treated it as a covered short, and
          // a real replacement scrap was parked on a `/complete` that never ran.
          onConfirm={(good, scrap, reason, codeId, figures) =>
            void handleComplete(
              view.job,
              'finish',
              { good, scrap, scrapReason: reason, scrapReasonCodeId: codeId },
              {
                chainItem: nextQueueItem,
                unaccountedAfter: figures.unaccountedAfter,
                fullCount: figures.fullCount,
                startBlockedReason: activeQueueItem?.start_blocked_reason ?? null,
                workOrderStatus: activeQueueItem?.work_order_status ?? null,
              }
            )
          }
          onLeaveOpen={(good, scrap, reason, codeId, figures) =>
            void handleComplete(
              view.job,
              'leave_open',
              { good, scrap, scrapReason: reason, scrapReasonCodeId: codeId },
              {
                chainItem: null,
                fullCount: figures.fullCount,
                unaccountedAfter: figures.unaccountedAfter,
                startBlockedReason: activeQueueItem?.start_blocked_reason ?? null,
                workOrderStatus: activeQueueItem?.work_order_status ?? null,
              }
            )
          }
        />
      )}

      {/* Writing pieces off is a decision about production that was actually
          made, so both routes to it restate exactly what is being lost first.
          Built on KioskModal rather than the app's shared <ConfirmDialog>: that
          one portals to document.body OUTSIDE `.fd-scope-kiosk`, so its fd-*
          tokens would resolve to the office palette and it would render as app
          chrome floating over a shop tablet. */}
      {writeOff && (
        <KioskModal
          onClose={() => setWriteOff(null)}
          widthClassName="max-w-[560px]"
          ariaLabelledBy="kiosk-writeoff-title"
        >
          <div className="p-6">
            <h2
              id="kiosk-writeoff-title"
              className="font-mono text-xl font-bold uppercase tracking-[0.1em] text-fd-amber"
            >
              Write off {writeOff.pieces} pc{writeOff.pieces === 1 ? '' : 's'}?
            </h2>
            <p className="mt-3 text-lg text-fd-body">
              These pieces were tapped by <b>{writeOff.label || 'an operator'}</b> and have never been saved to the
              job. Writing them off does <b>not</b> record them — a supervisor must enter them in the office, or they
              are lost.
            </p>
            <div className="mt-6 grid grid-cols-2 gap-3">
              <button
                type="button"
                onClick={() => setWriteOff(null)}
                className="min-h-16 rounded-[4px] border border-fd-line bg-fd-sunken font-mono text-lg font-bold uppercase tracking-[0.08em] text-fd-body transition-transform duration-150 ease-out active:scale-[0.98]"
              >
                Keep waiting
              </button>
              <button
                type="button"
                data-testid="kiosk-writeoff-confirm"
                onClick={() => {
                  // `discard()` routes the count through `onStranded`, so the
                  // write-off leaves the same record any other way of losing
                  // these pieces would.
                  oneTap.discard();
                  setWriteOff(null);
                }}
                className="min-h-16 rounded-[4px] border border-fd-amber bg-fd-amber/15 font-mono text-lg font-bold uppercase tracking-[0.08em] text-fd-amber transition-transform duration-150 ease-out active:scale-[0.98]"
              >
                Write off
              </button>
            </div>
          </div>
        </KioskModal>
      )}

      {logoutConfirm && (
        <KioskChoiceDialog
          id="kiosk-logout-confirm"
          title="Still clocked in"
          message={`You are still clocked in to ${stationOpenJobsLabel}.\n\nLogging out does not clock you out.`}
          first={{
            label: 'Clock out first',
            testId: 'kiosk-logout-clock-out-first',
            onSelect: () => {
              const job = stationOpenJobs[0];
              setLogoutConfirm(false);
              if (!job) return;
              setCompleteError(null);
              setView({ name: 'complete', job, mode: 'leave_open' });
            },
          }}
          second={{
            label: 'Stay clocked in & log out',
            testId: 'kiosk-logout-stay-clocked-in',
            onSelect: () => {
              setLogoutConfirm(false);
              handleIdleLogout();
            },
          }}
          onClose={() => setLogoutConfirm(false)}
        />
      )}

      {clockInConflict && (
        <KioskChoiceDialog
          id="kiosk-single-job-confirm"
          title={singleJobConflictDialog(clockInConflict.job).title}
          message={singleJobConflictDialog(clockInConflict.job).message}
          disabled={mutationsBlocked}
          first={{
            label: 'Clock out first',
            testId: 'kiosk-single-job-clock-out-first',
            onSelect: () => {
              const { job } = clockInConflict;
              setClockInConflict(null);
              setCompleteError(null);
              setView({ name: 'complete', job, mode: 'leave_open' });
            },
          }}
          second={{
            label: 'Keep both',
            testId: 'kiosk-single-job-keep-both',
            onSelect: () => {
              const { item } = clockInConflict;
              setClockInConflict(null);
              void handleClockIn(item);
            },
          }}
          onClose={() => setClockInConflict(null)}
        />
      )}

      {dismissing && (
        <KioskModal
          onClose={() => setDismissing(null)}
          widthClassName="max-w-[560px]"
          ariaLabelledBy="kiosk-dismiss-title"
        >
          <div className="p-6">
            <h2
              id="kiosk-dismiss-title"
              className="font-mono text-xl font-bold uppercase tracking-[0.1em] text-fd-amber"
            >
              Clear this notice?
            </h2>
            <p className="mt-3 text-lg text-fd-body">
              <b>
                {dismissing.pieces} pc{dismissing.pieces === 1 ? '' : 's'}
              </b>{' '}
              tapped by <b>{dismissing.label || 'an operator'}</b> were never saved to the job. Clearing this removes
              the only remaining record that they exist.
            </p>
            <div className="mt-6 grid grid-cols-2 gap-3">
              <button
                type="button"
                onClick={() => setDismissing(null)}
                className="min-h-16 rounded-[4px] border border-fd-line bg-fd-sunken font-mono text-lg font-bold uppercase tracking-[0.08em] text-fd-body transition-transform duration-150 ease-out active:scale-[0.98]"
              >
                Keep it
              </button>
              <button
                type="button"
                data-testid="kiosk-dismiss-confirm"
                onClick={() => {
                  dismissStranded(dismissing.id);
                  setDismissing(null);
                }}
                className="min-h-16 rounded-[4px] border border-fd-amber bg-fd-amber/15 font-mono text-lg font-bold uppercase tracking-[0.08em] text-fd-amber transition-transform duration-150 ease-out active:scale-[0.98]"
              >
                Clear notice
              </button>
            </div>
          </div>
        </KioskModal>
      )}
    </div>
  );
}
