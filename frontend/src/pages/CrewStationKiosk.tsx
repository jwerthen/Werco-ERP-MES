/**
 * /kiosk?kiosk=1&station=<id> — crew-station kiosk (multi-operator terminal).
 *
 * Coexists with the single-operator OperatorKiosk (?work_center_id=N). Auth is
 * two-tier, mirroring the visitor tablet + wallboard precedents:
 *  - STATION tier: shared PIN unlocks a scoped `type="kiosk"` token (24h,
 *    sessionStorage via the isolated kioskStationClient — NEVER the global
 *    axios client, whose 401 interceptor would bounce the terminal to /login).
 *  - OPERATOR tier: every badge scan mints a 5-minute `scope="kiosk"` access
 *    token (memory only, never persisted). Labor mutations hit the EXISTING
 *    shop-floor endpoints with that token, so the badge-identified operator —
 *    never the station — is the audit actor.
 *
 * Every verb is server-gated ⇒ NON-optimistic: loading state, reflect only
 * what the server returns, surface rejection `detail` VERBATIM. Idle resets
 * half-entered flows back to the crew board (never locks the station); the
 * station locks only explicitly or on a 401 from a station-authed read.
 *
 * Every badge mint runs through `signOnWithBadge` (services/badgeSignOn.ts): a
 * badge with a floor PIN (AS9100D 8.5.2) draws the PIN pad over the station for
 * that one scan. Cancel leaves the operator on the scan screen; the idle flow
 * reset and a station lock clear the pad.
 */

import React, { useCallback, useEffect, useMemo, useRef, useState } from 'react';
import { useLocation } from 'react-router-dom';
import {
  ArrowLeftCircleIcon,
  CheckCircleIcon,
  ExclamationTriangleIcon,
  FireIcon,
  IdentificationIcon,
  LockClosedIcon,
  SignalIcon,
  SignalSlashIcon,
} from '@heroicons/react/24/solid';
import * as kioskClient from '../services/kioskStationClient';
import ProductionRecoveryNotice from '../components/kiosk/ProductionRecoveryNotice';
import HelpButton from '../components/help/HelpButton';
import { useProductionReportRequest } from '../components/kiosk/useProductionReportRequest';
import { isTerminalProductionRefusal, operationStatusLabel } from '../components/kiosk/productionRecovery';
import { KioskApiError } from '../services/kioskStationClient';
import { getKioskStationId } from '../utils/kiosk';
import { startBlockKind, startBlockedLabel } from '../utils/startBlock';
import { floorCompleteRefusal } from '../utils/floorRefusal';
import { useKioskIdleLogout } from '../hooks/useKioskIdleLogout';
import { usePageTitle } from '../hooks/usePageTitle';
import { useWakeLock } from '../hooks/useWakeLock';
import { UnitBadge } from '../components/ui';
import KioskKeypad from '../components/kiosk/KioskKeypad';
import KioskWorkstationPicker, { KioskWorkstationOption } from '../components/kiosk/KioskWorkstationPicker';
import KioskCrewJobCard from '../components/kiosk/KioskCrewJobCard';
import KioskBatchStatus from '../components/kiosk/KioskBatchStatus';
import KioskHeldCard from '../components/kiosk/KioskHeldCard';
import KioskResumeConfirmModal from '../components/kiosk/KioskResumeConfirmModal';
import KioskBlockerStillOpenScreen from '../components/kiosk/KioskBlockerStillOpenScreen';
import KioskQuantityScreen from '../components/kiosk/KioskQuantityScreen';
import KioskCorrectionScreen from '../components/kiosk/KioskCorrectionScreen';
import KioskModal from '../components/kiosk/KioskModal';
import KioskReasonGrid from '../components/kiosk/KioskReasonGrid';
import KioskCompleteConfirmModal from '../components/kiosk/KioskCompleteConfirmModal';
import KioskSuggestModal from '../components/kiosk/KioskSuggestModal';
import KioskMySuggestionsList, { RESPONSE_WITHHELD_CREW } from '../components/kiosk/KioskMySuggestionsList';
import { resolveSuggestionPhoto, type UploadedSuggestionPhoto } from '../components/kiosk/suggestionPhoto';
import KioskNcrFiledScreen from '../components/kiosk/KioskNcrFiledScreen';
import KioskStepsPanel, { StepsTransport } from '../components/kiosk/KioskStepsPanel';
import KioskDocViewer, { KioskDocTransport } from '../components/kiosk/KioskDocViewer';
import { useBadgeCapture } from '../components/kiosk/useBadgeCapture';
import KioskFloorPinOverlay from '../components/kiosk/KioskFloorPinOverlay';
import { useFloorPinPrompt } from '../hooks/useFloorPinPrompt';
import { isBadgeSignOnCancelled, signOnWithBadge } from '../services/badgeSignOn';
import KioskOneTapLane from '../components/kiosk/KioskOneTapLane';
import { useOneTapPieces } from '../components/kiosk/useOneTapPieces';
import { isDefinitiveHttpRefusal } from '../components/kiosk/useOneTapPieces';
import type { OneTapBinding } from '../components/kiosk/useOneTapPieces';
import { addStranded, clearStranded, clearStrandedByKey, readStranded } from '../components/kiosk/oneTapStrandedStore';
import type { StrandedOneTapRecord } from '../components/kiosk/oneTapStrandedStore';
import KioskJobNotes from '../components/kiosk/KioskJobNotes';
import NestRevisionChip from '../components/laser/NestRevisionChip';
import { KioskChangeList } from '../components/kiosk/KioskChangedChip';
import DispatchNoticeBanner from '../components/kiosk/DispatchNoticeBanner';
import ClockPromptBanner from '../components/kiosk/ClockPromptBanner';
import KioskChoiceDialog from '../components/kiosk/KioskChoiceDialog';
import { useClockPrompts } from '../hooks/useClockPrompts';
import type { ClockPrompt } from '../types/laborAi';
import { findSingleJobConflict, singleJobConflictDialog } from '../utils/singleJobConflict';
import { useDispatchNotice } from '../hooks/useDispatchNotice';
import type { ActiveDispatchNotice, DispatchNoticeSource } from '../hooks/useDispatchNotice';
import {
  HOLD_REASONS,
  KIOSK_SOURCE,
  KioskCrewQueueItem,
  UNKNOWN_OPERATOR_LABEL,
  formatCrewTally,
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
import { formatCentralTime } from '../utils/centralTime';
import {
  clockOutOperationStatus,
  closingShortAfterEntry,
  formatShortQuantity,
  goodCeiling as resolveGoodCeiling,
  operationUnaccounted,
} from '../utils/shortCount';
import type { DispatchNotice, ResumeOpenBlocker } from '../types';
import type { KioskStationSummary } from '../types/kioskStation';
import type { ScrapReasonCodeOption } from '../types/scrapReason';
import type { MissingStepInfo, QualityHoldResult } from '../types/processSheet';
import type { FloorSuggestionPayload, MySuggestionItem } from '../types/partChange';

function CrewAlertStrips({
  online,
  stranded,
  unbankedPieces,
  showUnbanked,
  pendingLabel,
  onWriteOff,
  onDismiss,
  dispatchNotices,
  onAcknowledgeDispatch,
}: {
  online: boolean;
  stranded: StrandedOneTapRecord[];
  unbankedPieces: number;
  showUnbanked: boolean;
  pendingLabel: string | null;
  onWriteOff: () => void;
  onDismiss: (record: StrandedOneTapRecord) => void;
  /** Null hides the dispatch strip (the full-bleed document viewer). */
  dispatchNotices: ReadonlyArray<ActiveDispatchNotice> | null;
  onAcknowledgeDispatch: (notice: DispatchNotice) => void;
}) {
  return (
    <>
      {!online && (
        <div
          role="alert"
          id={OFFLINE_HINT_ID}
          className="border-b border-fd-red bg-fd-red/15 px-5 py-4 text-center text-xl font-bold text-fd-red"
        >
          OFFLINE — actions are disabled until the connection is restored. Reconnecting…
        </div>
      )}
      {(stranded.length > 0 || showUnbanked) && (
        <div className="border-b border-fd-amber bg-fd-amber/10 px-5 py-4" role="alert">
          <div className="mx-auto max-w-5xl space-y-3">
            {showUnbanked && (
              <div className="flex flex-wrap items-center justify-between gap-3" data-testid="crew-held-delta">
                <p className="min-w-0 font-mono text-lg font-bold text-fd-amber">
                  {unbankedPieces} pc{unbankedPieces === 1 ? '' : 's'} tapped but not saved
                  <span className="ml-2 font-semibold text-fd-body">
                    — {pendingLabel || 'an operator'}. Only that operator, on that job, can save them.
                  </span>
                </p>
                <button
                  type="button"
                  data-testid="crew-held-writeoff"
                  onClick={onWriteOff}
                  className="min-h-12 shrink-0 rounded border border-fd-line bg-fd-sunken px-4 font-mono text-sm font-bold uppercase tracking-wide text-fd-body transition-colors hover:border-fd-line-bright"
                >
                  Write off
                </button>
              </div>
            )}
            {stranded.map((record) => (
              <div key={record.key} className="flex flex-wrap items-center justify-between gap-3">
                <p className="min-w-0 font-mono text-lg font-bold text-fd-amber">
                  {record.pieces} pc{record.pieces === 1 ? '' : 's'} were never saved
                  <span className="ml-2 font-semibold text-fd-body">
                    — tapped by {record.label || 'an operator'} at {formatCentralTime(record.at)}. Record them in the
                    office; they are not on the job.
                  </span>
                </p>
                <button
                  type="button"
                  onClick={() => onDismiss(record)}
                  className="min-h-12 shrink-0 rounded border border-fd-line bg-fd-sunken px-4 font-mono text-sm font-bold uppercase tracking-wide text-fd-body transition-colors hover:border-fd-line-bright"
                >
                  Dismiss
                </button>
              </div>
            ))}
          </div>
        </div>
      )}
      {dispatchNotices && (
        <DispatchNoticeBanner variant="kiosk" notices={dispatchNotices} onAcknowledge={onAcknowledgeDispatch} />
      )}
    </>
  );
}

const POLL_INTERVAL_MS = 10_000;
/** The crew station's acknowledgement is per DEVICE per work center (one shared terminal). */
const CREW_NOTICE_SCOPE = { kind: 'device' } as const;
const PIN_MIN = 4;
const PIN_MAX = 8;
// Idle abandons a half-entered flow back to the crew board (flow reset, NOT a
// station logout) — short because a walked-away verb screen blocks the crew.
const IDLE_FLOW_RESET_S = 90;
const OFFLINE_HINT_ID = 'crew-kiosk-offline-hint';

/** What a crew one-tap delta needs to address its own request. */
interface CrewOneTapTarget {
  /** null once the credential has been released; the pair survives it. */
  token: string | null;
  operationId: number;
}

interface OperatorSession {
  /** 5-minute scope:"kiosk" access token — memory only. */
  token: string;
  user: { id: number; full_name: string; employee_id: string | null };
}

interface OperatorOpenJob {
  time_entry_id: number;
  operation_id?: number;
  work_order_number?: string;
  operation_name?: string;
  operation_number?: string;
  work_center_id?: number;
  work_center_name?: string;
  entry_type?: string;
  /** The server's flag: this job's work center runs one job at a time (Labor AI). */
  single_job_work_center?: boolean;
  clock_in?: string;
}

type CrewView =
  | { name: 'board' }
  | { name: 'badgeFirst' }
  | { name: 'job'; operationId: number }
  | { name: 'joinLeave'; operationId: number }
  | {
      name: 'leaveQty';
      jobLabel: string;
      timeEntryId: number;
      operationId: number | null;
      operator: OperatorSession;
    }
  // REPORT PRODUCTION is BADGE-FIRST: the scan gates entry to the quantity
  // screen, and every report made there posts under that operator's token.
  //
  // It used to be the other way round (quantities, then a scan to sign them),
  // which cannot deliver one tap per finished part — a signature after the fact
  // is a second action per piece by construction. The precedent for the flip is
  // already in this file: `stepsSign`→`steps` and `docsSign`→`docs` both
  // badge-gate ENTRY and then write N records under the token, and process-step
  // records are quality records. Attribution is unchanged (nothing is written
  // without a badge-minted operator token); what changes is that the operator
  // learns who they are recording as BEFORE they enter numbers, not after.
  //
  // `resume` carries an entry whose post was refused for a dead token, so the
  // re-scan saves it rather than making the operator key it again.
  | { name: 'productionQty'; operationId: number; operator: OperatorSession }
  | {
      name: 'productionSign';
      operationId: number;
      resume?: { good: number; scrap: number; reason: string | null; reasonCodeId: number | null };
    }
  // Over-count correction (reduce-production): quantity + reason, then a badge
  // signature. The signing operator must have an open clock-in on the op — the
  // server bounds the walk-back to THEIR own recorded evidence (crew-safe).
  | { name: 'correctQty'; operationId: number }
  | { name: 'correctSign'; operationId: number; quantity: number; reason: string }
  | { name: 'completeQty'; operationId: number }
  | { name: 'completeConfirm'; operationId: number; good: number; scrap: number; reason: string | null; reasonCodeId: number | null }
  | { name: 'hold'; operationId: number }
  // SUGGEST (Unit Change Log PR 5a): text first, then a badge scan inside the overlay —
  // HOLD's reason-first → badge → mint → call order, so the badge holder is the author.
  // NOT HOLD's effect: production keeps running (no status flip, no clock-out).
  | { name: 'suggest'; operationId: number }
  // RESUME — lifting a hold placed here (or anywhere). Two steps, matching the
  // correctQty→correctSign shape: a short confirm modal that restates the job
  // and warns the blocker stays open, then the badge signature that makes the
  // resuming operator the audit actor (the station token cannot mutate).
  | { name: 'resumeConfirm'; operationId: number }
  | { name: 'resumeSign'; operationId: number }
  // Resume landed but left blockers OPEN. NO operationId on purpose — same as
  // ncrFiled: the ghost-guard must not yank this off the screen mid-read.
  | {
      name: 'blockerStillOpen';
      blockers: ResumeOpenBlocker[];
      jobLabel: string;
      // The held row's work-order start refusal (verbatim) and status, frozen
      // at the resume: only the operation's hold came off.
      startBlockedReason?: string | null;
      workOrderStatus?: string | null;
    }
  | {
      name: 'operatorSheet';
      operator: OperatorSession;
      openJobs: OperatorOpenJob[];
      clockPrompts: ClockPrompt[];
      /**
       * PR 8: the badge holder's own suggestions, read once per scan with the same minted token.
       * Carried ON the view so the 90 s idle reset discards it. null = the read failed (or an
       * older API): the section is simply not shown.
       */
      suggestions: MySuggestionItem[] | null;
    }
  // Process steps: a badge scan gates entry so every record is attributed to
  // the badge-identified operator (5-minute token; a 401 mid-flow re-scans).
  | { name: 'stepsSign'; operationId: number; missing?: MissingStepInfo[] | null }
  | { name: 'steps'; operationId: number; operator: OperatorSession; missing?: MissingStepInfo[] | null }
  // Drawing/nest viewer: the doc reads live inside the shop-floor fence and
  // need an OPERATOR (badge) token — the station token is honored only by the
  // queue read + badge mint — so entry is badge-gated exactly like steps.
  | { name: 'docsSign'; operationId: number }
  | { name: 'docs'; operationId: number; operator: OperatorSession }
  // One-tap OOT hold succeeded: NO operationId on purpose — the held op leaves
  // the queue and the ghost-guard must not yank the NCR number off the screen.
  | { name: 'ncrFiled'; result: QualityHoldResult; jobLabel: string };

interface KioskToast {
  id: number;
  type: 'success' | 'error' | 'info';
  message: string;
}

let toastSeq = 0;

function crewJobLabel(item: KioskCrewQueueItem): string {
  return `${item.work_order_number || '—'} · ${formatOperationLabel(item.operation_number)} ${
    item.operation_name || ''
  }`.trim();
}

/**
 * Steps transport bound to a badge-minted OPERATOR token: the station token is
 * honored only by the queue read + badge mint, so even the steps READ needs
 * the operator credential — which is also what attributes every record.
 */
function crewStepsTransport(operatorToken: string): StepsTransport {
  return {
    fetchView: (operationId) => kioskClient.getOperationSteps(operatorToken, operationId),
    createRecord: (operationId, stepId, data) =>
      kioskClient.recordOperationStep(operatorToken, operationId, stepId, data),
    supersedeRecord: (operationId, stepId, recordId, data) =>
      kioskClient.supersedeOperationStepRecord(operatorToken, operationId, stepId, recordId, data),
    uploadAttachment: (operationId, stepId, file) =>
      kioskClient.uploadOperationStepAttachment(operatorToken, operationId, stepId, file),
    // No `source` hint anywhere on this transport: the badge-minted kiosk
    // token is authoritative — the server records "kiosk" regardless.
    qualityHold: (operationId, stepId, data) =>
      kioskClient.raiseStepQualityHold(operatorToken, operationId, stepId, data),
  };
}

/** Doc-viewer transport bound to a badge-minted operator token (never navigates). */
function crewDocTransport(operatorToken: string): KioskDocTransport {
  return {
    fetchOperationDocuments: (operationId) => kioskClient.getOperationDocuments(operatorToken, operationId),
    fetchDocumentBlob: (documentId) => kioskClient.fetchDocumentBlob(operatorToken, documentId),
  };
}

export default function CrewStationKiosk() {
  // Renders outside Layout, so the tab title is set here; keep the screen awake.
  usePageTitle('Crew Station · Werco ERP');
  useWakeLock();

  const location = useLocation();
  const stationId = getKioskStationId(location.search);

  // --- Station session --------------------------------------------------------
  const [hasToken, setHasToken] = useState<boolean>(() =>
    kioskClient.getStationToken() != null && kioskClient.getStoredStation()?.id === stationId);
  const [station, setStation] = useState<KioskStationSummary | null>(() => {
    const stored = kioskClient.getStoredStation();
    return stored?.id === stationId ? stored : null;
  });
  const [choosingWorkstation, setChoosingWorkstation] = useState(false);
  const [workstations, setWorkstations] = useState<KioskWorkstationOption[]>([]);
  const [workstationsLoading, setWorkstationsLoading] = useState(false);
  const [workstationError, setWorkstationError] = useState<string | null>(null);
  const [workstationSaving, setWorkstationSaving] = useState(false);
  const workstationRequestRef = useRef(0);
  const generationRef = useRef(0);

  // PIN keypad state.
  const [pin, setPin] = useState('');
  const [pinSubmitting, setPinSubmitting] = useState(false);
  const [pinError, setPinError] = useState<string | null>(null);

  // --- Live queue state ---------------------------------------------------------
  const [queue, setQueue] = useState<KioskCrewQueueItem[]>([]);
  // Held work arrives on its OWN list — `queue` never contains an ON_HOLD row.
  // The list boundary is the safety property, so these stay separate in state
  // too: nothing that renders a joinable job card can reach them.
  const [held, setHeld] = useState<KioskCrewQueueItem[]>([]);
  const [heldTruncated, setHeldTruncated] = useState(false);
  // Lean Phase 1: ACTIVE scrap reason codes, delivered ON the queue payload
  // (the station/badge tokens cannot reach /quality/scrap-reason-codes — path
  // fence). [] -> the legacy SCRAP_REASONS fallback inside KioskQuantityScreen.
  const [scrapCodes, setScrapCodes] = useState<ScrapReasonCodeOption[]>([]);
  // This machine's newest dispatch notice + the payload clock it is aged against.
  // Rides the station-token queue poll; absent on an older backend → no banner.
  const [noticeSource, setNoticeSource] = useState<DispatchNoticeSource>({});
  const [serverSkewMs, setServerSkewMs] = useState(0);
  const [online, setOnline] = useState(true);
  const [initialLoadDone, setInitialLoadDone] = useState(false);
  const [view, setView] = useState<CrewView>({ name: 'board' });
  const [busy, setBusy] = useState(false);
  const reportRequest = useProductionReportRequest('kiosk_production_unconfirmed_crew');
  const [recoveryTarget, setRecoveryTarget] = useState<{
    kind: 'keyed' | 'one-tap';
    operationId: number;
    operatorId: number;
    label: string;
  } | null>(null);
  const recoveryTargetRef = useRef(recoveryTarget);
  recoveryTargetRef.current = recoveryTarget;
  const [terminalClear, setTerminalClear] = useState<{ kind: 'keyed' | 'one-tap'; status: string } | null>(null);
  const [holdReason, setHoldReason] = useState<string | null>(null);
  const [joinEntryType, setJoinEntryType] = useState<'run' | 'setup'>('run');
  const [badgeError, setBadgeError] = useState<string | null>(null);
  // PR 5c: the suggestion photo already uploaded (per badge) for this open overlay, reused on a retry.
  const suggestPhotoRef = useRef<UploadedSuggestionPhoto | null>(null);
  // JOIN on a single-job machine where the badge's operator still has a clock open: the question is up.
  const [joinConflict, setJoinConflict] = useState<{
    operator: OperatorSession;
    item: KioskCrewQueueItem;
    entryType: 'run' | 'setup';
    job: OperatorOpenJob;
  } | null>(null);
  // Floor-PIN challenge for the scan in flight (one at a time — every scan path is busy-gated).
  const {
    prompt: floorPinPrompt,
    prompter: floorPinPrompter,
    submit: submitFloorPin,
    cancel: cancelFloorPin,
  } = useFloorPinPrompt();
  const [floorPinBadge, setFloorPinBadge] = useState<string | null>(null);
  // Buffer for the board-level scanner (a badge scanned straight at the crew
  // board opens the operator sheet). Cleared on every flow reset so a stray
  // keystroke can't pollute the next scan.
  const [boardBadgeBuffer, setBoardBadgeBuffer] = useState('');
  const [toasts, setToasts] = useState<KioskToast[]>([]);
  const [nowMs, setNowMs] = useState(() => Date.now());

  // Honest timers: server_time anchors the clock so a fast/slow tablet doesn't lie.
  const skewedNowMs = nowMs + serverSkewMs;

  const showToast = useCallback((type: KioskToast['type'], message: string) => {
    const id = ++toastSeq;
    setToasts((prev) => [...prev.slice(-2), { id, type, message }]);
    // Errors must stay readable from arm's length: linger 4x longer.
    window.setTimeout(() => setToasts((prev) => prev.filter((t) => t.id !== id)), type === 'error' ? 12_000 : 3_000);
  }, []);

  const lockStation = useCallback((reason?: string) => {
    cancelFloorPin();
    generationRef.current += 1;
    workstationRequestRef.current += 1;
    kioskClient.clearStationToken();
    setHasToken(false);
    setStation(null);
    setQueue([]);
    setHeld([]);
    setHeldTruncated(false);
    setScrapCodes([]);
    setNoticeSource({});
    setInitialLoadDone(false);
    setView({ name: 'board' });
    setPin('');
    setPinError(reason ?? null);
    setChoosingWorkstation(false);
    setWorkstations([]);
    setWorkstationError(null);
  }, [cancelFloorPin]);

  // --- Queue refresh (10s poll + refetch-after-mutate, stale polls discarded) --
  // The generation counter guards against a stale in-flight poll overwriting the
  // fresher state a mutation just refetched: every mutation bumps the counter,
  // and any response minted under an older generation is discarded.
  const workCenterId = station?.work_center_id ?? null;

  const refreshQueue = useCallback(async () => {
    if (workCenterId == null) return;
    const gen = generationRef.current;
    try {
      const res = await kioskClient.getQueue(workCenterId);
      if (gen !== generationRef.current) return; // stale poll — a mutation superseded it
      setQueue(res.queue || []);
      setHeld(res.held || []);
      setHeldTruncated(Boolean(res.held_truncated));
      // Active scrap codes ride every poll (absent on a pre-Lean backend -> []
      // -> the legacy fallback grid, never a crash).
      setScrapCodes(Array.isArray(res.scrap_reason_codes) ? res.scrap_reason_codes : []);
      setNoticeSource({ notices: [res.dispatch_notice], serverTime: res.server_time ?? null });
      const serverMs = res.server_time ? Date.parse(res.server_time) : NaN;
      if (Number.isFinite(serverMs)) setServerSkewMs(serverMs - Date.now());
      setOnline(true);
      setInitialLoadDone(true);
    } catch (err) {
      if (gen !== generationRef.current) return;
      if (err instanceof KioskApiError && err.status === 401) {
        // Station revoked/expired: the client already dropped the token — back
        // to the PIN screen, never a /login redirect.
        lockStation('Station session expired or revoked. Enter the PIN to unlock.');
        return;
      }
      // Transient failure: keep last-known data and all form state; show OFFLINE.
      setOnline(false);
      setInitialLoadDone(true);
    }
  }, [workCenterId, lockStation]);

  /** Bump the generation (invalidating in-flight polls) and refetch NOW. */
  const bumpAndRefresh = useCallback(async () => {
    generationRef.current += 1;
    await refreshQueue();
  }, [refreshQueue]);

  useEffect(() => {
    if (!hasToken || workCenterId == null || choosingWorkstation) return undefined;
    void refreshQueue();
    const interval = window.setInterval(() => void refreshQueue(), POLL_INTERVAL_MS);
    return () => {
      window.clearInterval(interval);
      generationRef.current += 1;
    };
  }, [hasToken, workCenterId, choosingWorkstation, refreshQueue]);

  const loadWorkstations = useCallback(async () => {
    const request = ++workstationRequestRef.current;
    setWorkstationsLoading(true);
    setWorkstationError(null);
    try {
      const response = await kioskClient.getWorkCenters();
      if (request === workstationRequestRef.current) {
        setWorkstations(response.work_centers);
        // Another terminal using this station, or a lost selection response,
        // may have changed its assignment since the cached login identity.
        if (response.station) {
          kioskClient.setStoredStation(response.station);
          setStation(response.station);
        }
      }
    } catch (error) {
      if (request !== workstationRequestRef.current) return;
      if (error instanceof KioskApiError && error.status === 401) {
        lockStation('Station session expired or revoked. Enter the PIN to unlock.');
      } else {
        setWorkstationError(kioskErrorMessage(error, 'Could not load workstations. Check the connection and try again.'));
      }
    } finally {
      if (request === workstationRequestRef.current) setWorkstationsLoading(false);
    }
  }, [lockStation]);

  useEffect(() => {
    if (!choosingWorkstation || !hasToken) return undefined;
    void loadWorkstations();
    return () => { workstationRequestRef.current += 1; };
  }, [choosingWorkstation, hasToken, loadWorkstations]);

  // Single 1s ticker drives every visible timer.
  useEffect(() => {
    if (!hasToken) return undefined;
    const interval = window.setInterval(() => setNowMs(Date.now()), 1000);
    return () => window.clearInterval(interval);
  }, [hasToken]);

  // --- Idle = flow reset, not logout ------------------------------------------
  const resetToBoard = useCallback(() => {
    // An open PIN pad goes with the flow: its scan resolves as cancelled, writes nothing.
    cancelFloorPin();
    setView({ name: 'board' });
    setBadgeError(null);
    setHoldReason(null);
    setJoinEntryType('run');
    setBoardBadgeBuffer('');
    setJoinConflict(null);
  }, [cancelFloorPin]);

  useKioskIdleLogout({
    // Only armed off the board and never mid-request: an in-flight verb must
    // not have its screen yanked away underneath the response. A PIN pad waiting
    // on the operator is not a request in flight — a walked-away pad resets too
    // (from the board as well), but never while a PIN is with the server.
    enabled:
      hasToken &&
      ((view.name !== 'board' && !busy) || (floorPinPrompt !== null && !floorPinPrompt.verifying)),
    timeoutSeconds: IDLE_FLOW_RESET_S,
    onTimeout: resetToBoard,
  });

  // If the operation a sub-view points at leaves BOTH lists (completed, or moved
  // off this work center), fall back to the board rather than acting on a ghost.
  // Held counts as present: the resume views legitimately point at a held row,
  // and an operation moving queue<->held is a state change, not a disappearance.
  useEffect(() => {
    if (!initialLoadDone || busy) return;
    const opId = 'operationId' in view ? view.operationId : null;
    if (
      opId != null &&
      !queue.some((q) => q.operation_id === opId) &&
      !held.some((q) => q.operation_id === opId)
    ) {
      resetToBoard();
    }
  }, [queue, held, view, busy, initialLoadDone, resetToBoard]);

  const mutationsBlocked = busy || !online;

  // Labor AI clock prompts for the badge-identified operator (operator sheet only).
  // Answers post under that operator's badge token — never the station token.
  const sheetOperatorToken = view.name === 'operatorSheet' ? view.operator.token : null;
  const clockPromptState = useClockPrompts({
    prompts: view.name === 'operatorSheet' ? view.clockPrompts : null,
    answer: (timeEntryId, answer) => {
      if (!sheetOperatorToken) return Promise.reject(new Error('Enter your Employee ID again to answer.'));
      return kioskClient.answerClockPrompt(sheetOperatorToken, timeEntryId, answer);
    },
    onError: (detail) => showToast('error', detail),
  });

  /** The LEAVE flow for one of the badge operator's open clocks (the sheet's "Tap to clock out"). */
  const openLeaveFor = useCallback(
    (operator: OperatorSession, job: OperatorOpenJob) => {
      setView({
        name: 'leaveQty',
        jobLabel: `${job.work_order_number || '—'} · ${job.operation_name || 'Operation'}${
          job.work_center_name ? ` @ ${job.work_center_name}` : ''
        }`,
        timeEntryId: job.time_entry_id,
        operationId:
          job.operation_id != null && queue.some((q) => q.operation_id === job.operation_id) ? job.operation_id : null,
        operator,
      });
    },
    [queue]
  );

  // "The planner changed this machine's order." Acknowledged per DEVICE per work
  // center. Deliberately NOT a view: a view carries an operationId the ghost-guard
  // above acts on, and the banner must survive the idle reset back to the board.
  // Pure display — it never navigates and never touches the idle timer.
  const dispatchNotice = useDispatchNotice({
    sources: [noticeSource],
    scope: hasToken ? CREW_NOTICE_SCOPE : null,
  });

  // --- One-tap +1 on REPORT PRODUCTION -----------------------------------------
  // TWO refs, and the split is the whole attribution guarantee.
  //
  // The CREDENTIAL is a live 5-minute `scope="kiosk"` bearer. It is cleared
  // aggressively — on Lock station and on every flow reset — so an unattended
  // terminal is never sitting on one, and clearing it only ever PARKS a delta
  // (the pieces stay, they just cannot be sent until that operator scans again).
  //
  // The BINDING is who + which operation, and it is NOT a credential. It has to
  // outlive the token, because it is what a queued flush is checked against: the
  // hook stamps it onto the delta at tap time and refuses to post under any
  // other pair. Without that check, a count parked by a 401 and hidden by the
  // 90s idle reset would post under whoever scanned next, on whatever job they
  // opened — crediting another operator's TimeEntry and moving stock on another
  // work order's operation. Both live in refs rather than `view` because a flush
  // fires from teardown paths where the view is already gone.
  const [oneTapBinding, setOneTapBinding] = useState<OneTapBinding<CrewOneTapTarget> | null>(null);
  // Read ONLY for labelling a toast and for routing a 401 — never to address a
  // request. The request is addressed by the binding the hook hands to `post`.
  const oneTapBindingRef = useRef<OneTapBinding<CrewOneTapTarget> | null>(null);
  oneTapBindingRef.current = oneTapBinding;
  // A badge token is good for 5 minutes; a long run outlives it. The first 401
  // PARKS the lane and asks for a re-scan rather than burning the operator's
  // count against a dead credential.
  const [operatorStale, setOperatorStale] = useState(false);

  const oneTap = useOneTapPieces({
    storageKey: 'kiosk_onetap_pending_crew',
    binding: oneTapBinding,
    canPost: online && !operatorStale,
    // Addressed by the delta's OWN binding — the object the hook's guard just
    // validated — never by a page ref. Reading a live ref here reopens the whole
    // defect from the other side: between a ref assignment and the render that
    // follows it, a due timer can flush with the old key satisfying the guard
    // while the new token and operation do the sending.
    post: (pieces, { keepalive, binding: sending, requestId }) => {
      const { token, operationId } = sending.target;
      if (!token) {
        return Promise.reject(
          new KioskApiError(401, null, 'Employee ID session ended — enter your Employee ID to save these pieces.')
        );
      }
      return kioskClient
        .reportProduction(
          token,
          operationId,
          { request_id: requestId, quantity_complete_delta: pieces, quantity_scrapped_delta: 0, source: KIOSK_SOURCE },
          { keepalive }
        )
        .then(() => undefined);
    },
    toMessage: (err) => kioskErrorMessage(err, 'Could not save production. Try again.'),
    // NOT "it has a status, so the server refused". The kiosk client wraps EVERY
    // non-OK response in a KioskApiError, and a 502/503/504 from a proxy means
    // the app may never have been reached — or, for a 504, may have committed
    // the row and only lost the answer. Definitive means 4xx, excluding the two
    // that describe a request of unknown fate.
    isAmbiguousFailure: (err) =>
      !isDefinitiveHttpRefusal(err instanceof KioskApiError ? err.status : undefined),
    onRecorded: (pieces) => {
      showToast(
        'success',
        `${pieces} pc${pieces === 1 ? '' : 's'} recorded${
          oneTapBindingRef.current ? ` by ${oneTapBindingRef.current.label}` : ''
        }`
      );
      // `pagehide` writes a notice defensively while the delta may still be
      // recoverable in memory. Banking it under its own pair is the reconcile.
      const banked = oneTapBindingRef.current;
      if (banked) {
        clearStrandedByKey('crew', banked.key);
        setStranded(readStranded('crew'));
      }
      void bumpAndRefresh();
    },
    onFailed: (pieces, message, err) => {
      if (err instanceof KioskApiError && err.status === 401) {
        // The badge token died mid-run. RETRY on the lane cannot fix this — it
        // would post against the same expired credential — so take the operator
        // to the one screen that CAN, carrying the count with them (the scan
        // screen shows what is still waiting). Parking without moving them would
        // leave a count on screen with no working way to bank it.
        setOperatorStale(true);
        const bound = oneTapBindingRef.current;
        // Only steer the screen when the operator is still ON it. A 401 from an
        // EXIT flush would otherwise drop a fresh PIN session onto somebody
        // else's scan screen; the board notice is the right channel there.
        if (bound && onReportScreenRef.current) {
          setBadgeError(null);
          setView({ name: 'productionSign', operationId: bound.target.operationId });
        }
        showToast('error', `Employee ID session timed out — enter it again to save ${pieces} pc${pieces === 1 ? '' : 's'}`);
        return;
      }
      showToast('error', `${pieces} pc${pieces === 1 ? '' : 's'} NOT saved — ${message}`);
    },
    // The kiosk is going away holding pieces it can never send. Write them down
    // — this is their last chance to exist anywhere at all.
    onStranded: (delta) => {
      addStranded('crew', delta);
      setStranded(readStranded('crew'));
    },
    blockedMessage: online
      ? 'Enter your Employee ID again to save these pieces.'
      : 'Not saved yet — waiting for the connection.',
  });

  const { flush: flushOneTap, unbanked: oneTapUnbanked } = oneTap;
  const oneTapUnbankedRef = useRef(0);
  oneTapUnbankedRef.current = oneTapUnbanked;

  /**
   * Drop the live bearer token, keeping the binding so a parked delta can still
   * be named and still be banked by the operator it belongs to. Never called
   * with an un-banked delta before a flush has been attempted.
   */
  const releaseOneTapCredential = useCallback(() => {
    // Drop the bearer, KEEP the key and label. The pair is what a held delta is
    // checked and named by; the token is only what would let it be sent, and an
    // unattended terminal has no business holding one.
    setOneTapBinding((current) => (current ? { ...current, target: { ...current.target, token: null } } : current));
    setOperatorStale(true);
  }, []);

  // Pieces a previous session tapped and could never send. Read once on mount:
  // this is a NOTICE, not a retry queue — nothing here posts, because the
  // operator who made them is usually gone and the endpoint cannot dedupe a
  // request that may already have landed.
  const [stranded, setStranded] = useState<StrandedOneTapRecord[]>(() => readStranded('crew'));
  const dismissStranded = useCallback((id: string) => {
    clearStranded('crew', id);
    setStranded(readStranded('crew'));
  }, []);

  const workstationChangeBlocked = busy ||
    oneTapUnbanked > 0 || reportRequest.unconfirmed != null || recoveryTarget != null;

  const selectWorkstation = async (id: number) => {
    if (workstationSaving || workstationChangeBlocked) return;
    setWorkstationSaving(true);
    setWorkstationError(null);
    generationRef.current += 1;
    try {
      const updated = await kioskClient.selectWorkCenter(id);
      setQueue([]);
      setHeld([]);
      setHeldTruncated(false);
      setScrapCodes([]);
      setNoticeSource({});
      setInitialLoadDone(false);
      setBoardBadgeBuffer('');
      setBadgeError(null);
      setStation(updated);
      setChoosingWorkstation(false);
      resetToBoard();
      releaseOneTapCredential();
      showToast('success', `Workstation changed to ${updated.work_center_code || updated.work_center_name}.`);
    } catch (error) {
      if (error instanceof KioskApiError && error.status === 401) {
        lockStation('Station session expired or revoked. Enter the PIN to unlock.');
      } else {
        setWorkstationError(kioskErrorMessage(error, 'Could not change workstation. Try again.'));
        // A dropped response can follow a committed assignment. Refresh the
        // remembered identity before the operator retries or cancels.
        try {
          const current = await kioskClient.getWorkCenters();
          setWorkstations(current.work_centers);
          if (current.station) {
            kioskClient.setStoredStation(current.station);
            setStation(current.station);
          }
        } catch (refreshError) {
          if (refreshError instanceof KioskApiError && refreshError.status === 401) {
            lockStation('Station session expired or revoked. Enter the PIN to unlock.');
          }
        }
      }
    } finally {
      setWorkstationSaving(false);
    }
  };

  /**
   * Pending confirmation for writing pieces off. Losing production is allowed to
   * happen; losing it on ONE tap, with nothing restated and nothing recorded, is
   * the silent drop again with a button attached. `null` = no dialog open.
   */
  const [writeOff, setWriteOff] = useState<{ pieces: number; label: string | null } | null>(null);
  const [dismissing, setDismissing] = useState<StrandedOneTapRecord | null>(null);

  // Leaving the report screen BANKS whatever is still inside the undo window.
  // The tap was the commit; the window is only a way out of it, and walking away
  // is not one — so Cancel, the idle flow-reset, the ghost-guard and the station
  // lock (which all funnel through a view change) post rather than discard.
  const onReportScreen = view.name === 'productionQty';
  // Read inside the hook's callbacks, which outlive the screen.
  const onReportScreenRef = useRef(false);
  onReportScreenRef.current = onReportScreen;
  const wasOnReportScreen = useRef(false);
  useEffect(() => {
    if (wasOnReportScreen.current && !onReportScreen) {
      // Bank first, then drop the live bearer. Releasing on EVERY exit — Cancel,
      // the idle flow-reset, the ghost-guard, Lock station — is safe precisely
      // because the flow is badge-first: the screen cannot be re-entered without
      // another scan, so the credential has no reason to outlive it, and an
      // unattended terminal is never holding one. A delta the flush could not
      // send simply parks, still named, still its operator's to come back for.
      void flushOneTap();
      releaseOneTapCredential();
    }
    wasOnReportScreen.current = onReportScreen;
  }, [onReportScreen, flushOneTap, releaseOneTapCredential]);

  // --- PIN login ----------------------------------------------------------------
  const submitPin = useCallback(async () => {
    if (stationId == null || pinSubmitting) return;
    if (pin.length < PIN_MIN || pin.length > PIN_MAX) {
      setPinError(`Enter the ${PIN_MIN}–${PIN_MAX} digit station PIN.`);
      return;
    }
    setPinSubmitting(true);
    setPinError(null);
    try {
      const res = await kioskClient.stationLogin(stationId, pin);
      setStation(res.station);
      setHasToken(true);
      setPin('');
      setView({ name: 'board' });
    } catch (err) {
      const message =
        err instanceof KioskApiError ? err.message : 'Could not reach the server. Check the connection and try again.';
      setPinError(message);
      setPin('');
    } finally {
      setPinSubmitting(false);
    }
  }, [stationId, pin, pinSubmitting]);

  // --- Badge flows ----------------------------------------------------------------
  /**
   * Every crew-station badge mint. A badge with a floor PIN answers 401
   * `floor_pin_required`; the pad opens over the station, and the mint is resent
   * with badge + PIN. Throws `BadgeSignOnCancelledError` when the pad is cancelled
   * (or cleared by the idle reset / a station lock) — callers return quietly then.
   */
  const mintBadge = useCallback(
    (badgeId: string) => {
      setFloorPinBadge(badgeId);
      return signOnWithBadge((...pin) => kioskClient.mintBadgeToken(badgeId, ...pin), floorPinPrompter);
    },
    [floorPinPrompter]
  );

  /**
   * Resolve a view's operation across BOTH lists.
   *
   * The resume views point at a HELD operation, which the server keeps off
   * `queue` entirely. Searching only `queue` would leave every resume view
   * itemless — and the ghost-guard below would bounce it straight to the board.
   */
  const findItem = useCallback(
    (operationId: number | null): KioskCrewQueueItem | null => {
      if (operationId == null) return null;
      return (
        queue.find((q) => q.operation_id === operationId) ||
        held.find((q) => q.operation_id === operationId) ||
        null
      );
    },
    [queue, held]
  );

  /** The JOIN itself: clock the badge-identified operator in, no questions asked. */
  const performJoin = useCallback(
    async (operator: OperatorSession, item: KioskCrewQueueItem, entryType: 'run' | 'setup') => {
      try {
        await kioskClient.clockIn(operator.token, {
          work_order_id: item.work_order_id,
          operation_id: item.operation_id,
          work_center_id: item.work_center_id,
          entry_type: entryType,
          source: KIOSK_SOURCE,
        });
        showToast('success', `${operator.user.full_name} joined ${item.work_order_number}`);
        setView({ name: 'job', operationId: item.operation_id });
      } catch (err) {
        // 400 only. A WORK-ORDER refusal (not released / on hold / closed) is a
        // 409 on purpose so it never lands here and reads as "already clocked
        // in": it is re-thrown, and the callers render it verbatim — inline on
        // the badge-scan screen (setBadgeError) or as an error toast from the
        // operator sheet. The job-first scan path does not pre-block a blocked
        // job, so a roster on a just-held job can still badge out (LEAVE).
        if (err instanceof KioskApiError && err.status === 400) {
          // e.g. "already clocked in" — roster was stale; refresh sorts it out.
          showToast('info', kioskErrorMessage(err, 'Already clocked in.'));
          setView({ name: 'job', operationId: item.operation_id });
        } else {
          throw err;
        }
      } finally {
        await bumpAndRefresh();
      }
    },
    [bumpAndRefresh, showToast]
  );

  /**
   * JOIN as the freshly badge-identified operator. On a SINGLE-JOB machine where this
   * operator already has a clock open, ask first ("Clock out of … first?"); elsewhere the
   * elsewhere-check stays informational, never blocking: multi-job clock-in is allowed.
   */
  const joinJob = useCallback(
    async (operator: OperatorSession, item: KioskCrewQueueItem, entryType: 'run' | 'setup') => {
      try {
        const active = await kioskClient.getMyActiveJob(operator.token, 'crew');
        const conflict = findSingleJobConflict(active.active_jobs || [], item.work_center_id, item.operation_id);
        if (conflict) {
          setJoinConflict({ operator, item, entryType, job: conflict });
          return;
        }
        const elsewhere = (active.active_jobs || []).filter((j) => j.operation_id !== item.operation_id);
        if (elsewhere.length > 0) {
          const first = elsewhere[0];
          showToast(
            'info',
            `${operator.user.full_name} is also clocked in at ${first.work_order_number || 'another job'}${
              first.work_center_name ? ` (${first.work_center_name})` : ''
            } — that job keeps running.`
          );
        }
      } catch {
        // best effort — the banner is informational
      }
      await performJoin(operator, item, entryType);
    },
    [performJoin, showToast]
  );

  /** Job-first badge scan: roster match decides JOIN vs LEAVE. */
  const handleJoinLeaveBadge = useCallback(
    async (badgeId: string) => {
      const item = view.name === 'joinLeave' ? findItem(view.operationId) : null;
      if (!item || mutationsBlocked) return;
      setBusy(true);
      setBadgeError(null);
      try {
        const minted = await mintBadge(badgeId);
        const operator: OperatorSession = { token: minted.access_token, user: minted.user };
        const rosterEntry = (item.roster || []).find((r) => r.user_id === minted.user.id);
        if (rosterEntry) {
          // LEAVE — close their OWN entry, quantities first (0/0 allowed).
          setView({
            name: 'leaveQty',
            jobLabel: crewJobLabel(item),
            timeEntryId: rosterEntry.time_entry_id,
            operationId: item.operation_id,
            operator,
          });
        } else {
          await joinJob(operator, item, joinEntryType);
        }
      } catch (err) {
        // PIN pad cancelled (or cleared by an idle reset): back to the scan, nothing to show.
        if (isBadgeSignOnCancelled(err)) return;
        // Bad badge / gating rejection — verbatim, stay on the scan screen.
        setBadgeError(kioskErrorMessage(err, 'Could not read that Employee ID. Try again.'));
      } finally {
        setBusy(false);
      }
    },
    [mintBadge, view, findItem, mutationsBlocked, joinJob, joinEntryType]
  );

  /** Badge-first (from the board): open the operator sheet. */
  const handleBoardBadge = useCallback(
    async (badgeId: string) => {
      const id = badgeId.trim();
      if (!id || mutationsBlocked) return;
      setBusy(true);
      setBadgeError(null);
      try {
        const minted = await mintBadge(id);
        const operator: OperatorSession = { token: minted.access_token, user: minted.user };
        let openJobs: OperatorOpenJob[] = [];
        let clockPrompts: ClockPrompt[] = [];
        let suggestions: MySuggestionItem[] | null = null;
        // The SAME minted operator token for both reads, in parallel, each fail-soft on its own:
        // the sheet still opens for joining when either one fails. The suggestions read is wrapped
        // in an async lambda so an older client module without the function rejects instead of
        // throwing synchronously.
        const [activeResult, suggestionsResult] = await Promise.allSettled([
          kioskClient.getMyActiveJob(operator.token, 'crew'),
          (async () => {
            const fetchSuggestions = (kioskClient as Partial<typeof kioskClient>).getMyChangeSuggestions;
            if (typeof fetchSuggestions !== 'function') throw new Error('unavailable');
            return fetchSuggestions(operator.token);
          })(),
        ]);
        if (activeResult.status === 'fulfilled' && activeResult.value) {
          openJobs = activeResult.value.active_jobs || [];
          clockPrompts = activeResult.value.clock_prompts ?? [];
        }
        if (suggestionsResult.status === 'fulfilled' && suggestionsResult.value) {
          suggestions = Array.isArray(suggestionsResult.value.items) ? suggestionsResult.value.items : [];
        }
        setView({ name: 'operatorSheet', operator, openJobs, clockPrompts, suggestions });
      } catch (err) {
        // PIN pad cancelled (or cleared by an idle reset): back to the scan, nothing to show.
        if (isBadgeSignOnCancelled(err)) return;
        setBadgeError(kioskErrorMessage(err, 'Could not read that Employee ID. Try again.'));
        setView({ name: 'badgeFirst' });
      } finally {
        setBusy(false);
      }
    },
    [mintBadge, mutationsBlocked]
  );

  // Board-level scanner: a badge scanned at the crew board opens the operator
  // sheet directly. Exactly one enabled capture exists at a time — this one is
  // only live on the board (sub-views and the complete modal own it otherwise).
  useBadgeCapture({
    enabled: hasToken && view.name === 'board' && !busy && !recoveryTarget && !choosingWorkstation,
    value: boardBadgeBuffer,
    onValueChange: setBoardBadgeBuffer,
    onSubmit: (raw) => {
      setBoardBadgeBuffer('');
      void handleBoardBadge(raw);
    },
  });

  /** LEAVE — clock out the operator's own entry with quantities. */
  const handleLeaveConfirm = useCallback(
    async (good: number, scrap: number, scrapReason: string | null, scrapReasonCodeId: number | null) => {
      if (view.name !== 'leaveQty' || mutationsBlocked) return;
      setBusy(true);
      try {
        const clockOutRes: unknown = await kioskClient.clockOut(view.operator.token, view.timeEntryId, {
          quantity_produced: good,
          quantity_scrapped: scrap,
          scrap_reason: scrap > 0 && scrapReason ? scrapReason : undefined,
          scrap_reason_code_id: scrap > 0 && scrapReasonCodeId != null ? scrapReasonCodeId : undefined,
          source: KIOSK_SOURCE,
        });
        // The clock-out succeeded but the server flagged missing required step
        // records (the operation deliberately stays IN_PROGRESS). NOT an error —
        // labor was recorded fine. Say so as info and take the just-identified
        // operator straight into the steps view (their badge token is fresh).
        const pendingSteps = extractClockOutStepsIncomplete(clockOutRes);
        if (pendingSteps && view.operationId != null) {
          showToast('info', clockedOutStepsMessage(pendingSteps));
          setView({
            name: 'steps',
            operationId: view.operationId,
            operator: view.operator,
            missing: pendingSteps,
          });
        } else if (pendingSteps) {
          // Clock-out from the operator sheet for a job outside this station's
          // queue: no steps view to open here, but still say what's outstanding.
          showToast('info', clockedOutStepsMessage(pendingSteps));
          setView({ name: 'board' });
        } else {
          // A full good count completes the operation at clock-out (and deducts its tied
          // material) — say so instead of a bare "clocked out" the operator would read as
          // "still open".
          const leftItem = view.operationId != null ? findItem(view.operationId) : null;
          const completedIt = clockOutOperationStatus(clockOutRes) === 'complete';
          showToast(
            'success',
            completedIt
              ? `${view.operator.user.full_name} clocked out — ${
                  leftItem ? formatOperationLabel(leftItem.operation_number) : 'the operation'
                } completed`
              : `${view.operator.user.full_name} clocked out`
          );
          setView(
            view.operationId != null && !completedIt ? { name: 'job', operationId: view.operationId } : { name: 'board' }
          );
        }
        await bumpAndRefresh();
      } catch (err) {
        // Keep the quantity screen (and its entered quantities) on failure.
        showToast('error', kioskErrorMessage(err, 'Could not clock out. Try again.'));
      } finally {
        setBusy(false);
      }
    },
    [view, mutationsBlocked, showToast, bumpAndRefresh, findItem]
  );

  /**
   * REPORT PRODUCTION — the badge scan that OPENS the quantity screen (and, on a
   * `resume`, saves the entry whose post found the previous token expired).
   *
   * Binding the operator here rather than at the end is what makes one tap per
   * finished part possible at all: the screen behind this scan can post on its
   * own, so `+1` records a piece instead of filling a field that still needs a
   * signature. Every write it makes still carries a badge-minted operator token.
   */
  const handleProductionBadge = useCallback(
    async (badgeId: string) => {
      const item = view.name === 'productionSign' ? findItem(view.operationId) : null;
      if (view.name !== 'productionSign' || !item || mutationsBlocked) return;
      const { operationId, resume } = view;
      setBusy(true);
      setBadgeError(null);
      try {
        const minted = await mintBadge(badgeId);
        const operator: OperatorSession = { token: minted.access_token, user: minted.user };
        if (resume) {
          const { good, scrap, reason, reasonCodeId } = resume;
          const reportResult = await reportRequest.submit(operator.user.id, operationId, {
            quantity_complete_delta: good,
            quantity_scrapped_delta: scrap,
            scrap_reason: scrap > 0 && reason ? reason : undefined,
            scrap_reason_code_id: scrap > 0 && reasonCodeId != null ? reasonCodeId : undefined,
            source: KIOSK_SOURCE,
          }, data => kioskClient.reportProduction(operator.token, operationId, data));
          const newTally = formatCrewTally({
            quantity_complete: Number(item.quantity_complete || 0) + good,
            quantity_ordered: item.quantity_ordered,
            quantity_scrapped: Number(item.quantity_scrapped || 0) + scrap,
          });
          showToast('success', (reportResult as { replayed?: boolean })?.replayed ? 'Original report confirmed. Refreshing the crew count.' : `Saved by ${minted.user.full_name} — crew total now ${newTally}`);
        }
        // Bind the lane LAST, and only once the token has proved itself on the
        // resume post: a parked one-tap delta un-parks the moment `operatorStale`
        // clears, and it must not do that against a credential that just failed.
        //
        // NOTE what this scan does and does not authorise. It proves the
        // credential is VALID; it says nothing about whose the held pieces are.
        // A delta already stamped with a different (operator, operation) pair is
        // refused by the hook and goes to `orphaned` — un-parking is not
        // adoption, and this scan cannot consent on another operator's behalf.
        setOneTapBinding({
          key: `user:${minted.user.id}|op:${operationId}`,
          identity: { operatorId: minted.user.id, operationId },
          label: `${minted.user.full_name} · ${crewJobLabel(item)}`,
          target: { token: operator.token, operationId },
        });
        setOperatorStale(false);
        setView({ name: 'productionQty', operationId, operator });
        if (resume) await bumpAndRefresh();
      } catch (err) {
        // PIN pad cancelled (or cleared by an idle reset): back to the scan, nothing to show.
        if (isBadgeSignOnCancelled(err)) return;
        // Verbatim rejection; a `resume` entry stays in the view state for
        // another scan, and any parked one-tap delta stays parked.
        setBadgeError(kioskErrorMessage(err, 'Could not save production. Try again.'));
      } finally {
        setBusy(false);
      }
    },
    [mintBadge, view, findItem, mutationsBlocked, reportRequest, showToast, bumpAndRefresh]
  );

  /**
   * REPORT PRODUCTION — the KEYED entry (keypad / `+5` / `+25` / full nest),
   * posted directly under the screen's already-scanned operator. No second
   * signature screen: the badge that opened the screen is the signature.
   */
  const handleProductionConfirm = useCallback(
    async (good: number, scrap: number, reason: string | null, reasonCodeId: number | null) => {
      const item = view.name === 'productionQty' ? findItem(view.operationId) : null;
      if (view.name !== 'productionQty' || !item || mutationsBlocked) return;
      const { operator, operationId } = view;
      setBusy(true);
      try {
        const reportResult = await reportRequest.submit(operator.user.id, operationId, {
          quantity_complete_delta: good,
          quantity_scrapped_delta: scrap,
          scrap_reason: scrap > 0 && reason ? reason : undefined,
          scrap_reason_code_id: scrap > 0 && reasonCodeId != null ? reasonCodeId : undefined,
          source: KIOSK_SOURCE,
        }, data => kioskClient.reportProduction(operator.token, operationId, data));
        const newTally = formatCrewTally({
          quantity_complete: Number(item.quantity_complete || 0) + good,
          quantity_ordered: item.quantity_ordered,
          quantity_scrapped: Number(item.quantity_scrapped || 0) + scrap,
        });
        showToast('success', (reportResult as { replayed?: boolean })?.replayed ? 'Original report confirmed. Refreshing the crew count.' : `Saved by ${operator.user.full_name} — crew total now ${newTally}`);
        setView({ name: 'job', operationId });
        await bumpAndRefresh();
      } catch (err) {
        if (err instanceof KioskApiError && err.status === 401) {
          // The 5-minute badge token expired mid-shift. Carry the entry to the
          // re-scan rather than making the operator key it a second time.
          setBadgeError(null);
          setOperatorStale(true);
          showToast('info', 'Employee ID session timed out — enter it again to save this entry.');
          setView({
            name: 'productionSign',
            operationId,
            resume: { good, scrap, reason, reasonCodeId },
          });
          return;
        }
        // Everything entered stays on screen for another attempt.
        showToast('error', kioskErrorMessage(err, 'Could not save production. Try again.'));
      } finally {
        setBusy(false);
      }
    },
    [view, findItem, mutationsBlocked, reportRequest, showToast, bumpAndRefresh]
  );

  /** CORRECT OVER-COUNT — badge-signature scan walks back the entered quantity. */
  const handleCorrectBadge = useCallback(
    async (badgeId: string) => {
      const item = view.name === 'correctSign' ? findItem(view.operationId) : null;
      if (view.name !== 'correctSign' || !item || mutationsBlocked) return;
      const { quantity, reason } = view;
      setBusy(true);
      setBadgeError(null);
      try {
        const minted = await mintBadge(badgeId);
        await kioskClient.reduceProduction(minted.access_token, item.operation_id, {
          quantity_delta: quantity,
          reason,
          source: KIOSK_SOURCE,
        });
        const newTally = formatCrewTally({
          quantity_complete: Math.max(0, Number(item.quantity_complete || 0) - quantity),
          quantity_ordered: item.quantity_ordered,
          quantity_scrapped: item.quantity_scrapped,
        });
        showToast('success', `${minted.user.full_name} removed ${quantity} — crew total now ${newTally}`);
        setView({ name: 'job', operationId: item.operation_id });
        await bumpAndRefresh();
      } catch (err) {
        // PIN pad cancelled (or cleared by an idle reset): back to the scan, nothing to show.
        if (isBadgeSignOnCancelled(err)) return;
        // Verbatim rejection (e.g. "You can only remove up to the N piece(s)…");
        // quantity + reason stay in the view state for a re-scan by the right badge.
        setBadgeError(kioskErrorMessage(err, 'Could not correct the count. Try again.'));
      } finally {
        setBusy(false);
      }
    },
    [mintBadge, view, findItem, mutationsBlocked, showToast, bumpAndRefresh]
  );

  /**
   * COMPLETE — badge-signed, crew-wide (owner ruling 1).
   *
   * WHERE the final pieces ride depends on the signer:
   *  - the signer holds an entry on this operation (is on the roster) → good AND scrap
   *    ride `/production` as that operator (the idempotent, request-id'd report), then
   *    `/complete` closes with nothing but the acknowledgement;
   *  - the signer holds NO entry (a lead closing out a crew's job) → `/production` would
   *    refuse them, so good cannot be recorded under this badge at all: with good > 0
   *    nothing is sent and the screen says which badge to scan; with only scrap, the
   *    scrap rides `/complete` itself (declared at the close, with its reason).
   *
   * `acknowledge_open_entries` is sent because the confirm modal listed everyone who
   * will be clocked out ("pieces they have not reported are not counted") — that list
   * on screen is the acknowledgement. A `/complete` refusal writes nothing, so when the
   * scrap rode it the operator is told "Nothing was saved"; when it rode `/production`
   * the report stands and the toast says the completion failed.
   */
  const handleCompleteBadge = useCallback(
    async (badgeId: string) => {
      const item = view.name === 'completeConfirm' ? findItem(view.operationId) : null;
      if (view.name !== 'completeConfirm' || !item || mutationsBlocked) return;
      const { good, scrap, reason, reasonCodeId } = view;
      setBusy(true);
      setBadgeError(null);
      let produced = false;
      let scrapOnComplete = false;
      let minted: Awaited<ReturnType<typeof kioskClient.mintBadgeToken>> | null = null;
      try {
        minted = await mintBadge(badgeId);
        const signerId = minted.user.id;
        const signerOnRoster = (item.roster || []).some((entry) => entry.user_id === signerId);
        const scrapFields =
          scrap > 0
            ? {
                scrap_reason: reason || undefined,
                scrap_reason_code_id: reasonCodeId != null ? reasonCodeId : undefined,
              }
            : {};
        // Scrap that COVERS A SHORT (the good alone leaves units unaccounted) rides the close,
        // where the server re-checks it against what is still unaccounted under the row lock
        // and refuses an over-statement from a stale board; replacement scrap on a full good
        // count rides /production with the pieces.
        const closingShort = closingShortAfterEntry({
          target: item.quantity_ordered,
          upstreamShort: item.upstream_quantity_short,
          complete: item.quantity_complete,
          scrapped: item.quantity_scrapped,
          good,
        });
        const scrapCoversShort = scrap > 0 && closingShort > 0;
        let completeBody: kioskClient.CompleteOperationBody;
        if (signerOnRoster) {
          const productionScrap = scrapCoversShort ? 0 : scrap;
          if (good > 0 || productionScrap > 0) {
            const productionToken = minted.access_token;
            await reportRequest.submit(signerId, item.operation_id, {
              quantity_complete_delta: good,
              quantity_scrapped_delta: productionScrap,
              ...(productionScrap > 0 ? scrapFields : {}),
              source: KIOSK_SOURCE,
            }, data => kioskClient.reportProduction(productionToken, item.operation_id, data));
            produced = true;
          }
          completeBody = {
            source: KIOSK_SOURCE,
            acknowledge_open_entries: true,
            ...(scrapCoversShort ? { quantity_scrapped: scrap, ...scrapFields } : {}),
          };
          scrapOnComplete = scrapCoversShort;
        } else {
          if (good > 0) {
            // Nothing sent: this badge has no entry to record good against. On a job
            // the work order refuses to start (draft / on hold) JOIN is refused too,
            // so the way out is only a badge that is already clocked in — and when
            // nobody is, there is no floor way out at all: say so, not "scan a badge",
            // and name the office way out that actually exists:
            //  - HELD: the office books the pieces on the held job as it stands (the
            //    running operation is closable on the Work Order page). Never "once a
            //    supervisor resumes it" — a hold is not lifted just to close running work.
            //  - DRAFT: no office surface offers Complete on a draft, so the supervisor
            //    releases first; then the crew can JOIN, or the office records them. No
            //    new completion door on drafts (an open owner question).
            //  - a refusal startBlockKind does not recognise: generic, no button named.
            // Scrap entered alongside the good is named too: nothing is sent, so when the
            // supervisor has to record it, the scrap and its reason have to be given again.
            const qty =
              scrap > 0
                ? `${formatShortQuantity(good)} good and ${formatShortQuantity(scrap)} scrap`
                : `${formatShortQuantity(good)} good`;
            const nothingSaved = scrap > 0 ? ' Nothing was saved, including the scrap reason.' : '';
            const nobodyClockedIn = (item.roster || []).length === 0;
            const blockKind = startBlockKind(item.work_order_status, item.start_blocked_reason);
            setBadgeError(
              blockKind === null
                ? `This Employee ID is not clocked in to this job — enter an Employee ID that is, or JOIN first, to record the ${qty}.`
                : !nobodyClockedIn
                  ? `This Employee ID is not clocked in to this job — enter an Employee ID that is clocked in to this job to record the ${qty}.`
                  : blockKind === 'on_hold'
                    ? `No one is clocked in to this job, and it can't be joined while it is on hold. Ask a supervisor to record the ${qty} from the work order page.${nothingSaved}`
                    : blockKind === 'draft'
                      ? `No one is clocked in to this job, and it can't be joined while it is in draft. Ask a supervisor to release the work order first — then the ${qty} can be recorded here or from the work order page.${nothingSaved}`
                      : `No one is clocked in to this job, and it can't be joined right now. Ask a supervisor how to record the ${qty}.${nothingSaved}`
            );
            return;
          }
          completeBody = {
            source: KIOSK_SOURCE,
            acknowledge_open_entries: true,
            ...(scrap > 0 ? { quantity_scrapped: scrap, ...scrapFields } : {}),
          };
          scrapOnComplete = scrap > 0;
        }
        const res = await kioskClient.completeOperation(minted.access_token, item.operation_id, completeBody);
        const closed = res.closed_time_entries || [];
        showToast(
          'success',
          closed.length > 0
            ? `Completed ${item.work_order_number} — clocked out ${closed
                .map((c) => c.operator_name ?? UNKNOWN_OPERATOR_LABEL)
                .join(', ')}`
            : `Completed ${item.work_order_number}`
        );
        resetToBoard();
        await bumpAndRefresh();
      } catch (err) {
        // PIN pad cancelled (or cleared by an idle reset): back to the scan, nothing to show.
        if (isBadgeSignOnCancelled(err)) return;
        // STEPS_INCOMPLETE (409): required process steps lack conforming
        // records — jump into the steps view (the badge that signed the
        // completion attempt carries the recording identity) and render the
        // missing steps inline, not just a toast.
        const missing = extractStepsIncomplete(err);
        if (missing && minted) {
          const stepsMessage = stepsIncompleteMessage(missing);
          showToast(
            'error',
            produced
              ? `Saved production, but completing failed: ${stepsMessage}`
              : scrapOnComplete
                ? `Nothing was saved — ${stepsMessage}`
                : stepsMessage
          );
          setView({
            name: 'steps',
            operationId: item.operation_id,
            operator: { token: minted.access_token, user: minted.user },
            missing,
          });
          await bumpAndRefresh();
          return;
        }
        const detail = kioskErrorMessage(err, 'Could not complete. Try again.');
        // A /complete refusal writes nothing — so when the scrap rode it, say so
        // plainly rather than let "Saved…" or a bare detail imply it was kept.
        const message = scrapOnComplete ? `Nothing was saved — ${detail}` : detail;
        if (produced) {
          // Two-step verb: the production report landed but completion was
          // refused — say so honestly AND keep the gating detail verbatim. Scrap that
          // was to cover the short rode the refused close, so it was NOT saved.
          showToast(
            'error',
            scrapOnComplete
              ? `Saved production, but completing failed (the ${formatShortQuantity(scrap)} scrap was not saved): ${detail}`
              : `Saved production, but completing failed: ${detail}`
          );
          setView({ name: 'job', operationId: item.operation_id });
          await bumpAndRefresh();
        } else if (err instanceof KioskApiError && err.status === 409) {
          // Refused on state (someone completed/changed it first, still short, a
          // crewmate still clocked in) — verbatim + refresh.
          showToast('error', message);
          setView({ name: 'job', operationId: item.operation_id });
          await bumpAndRefresh();
        } else {
          setBadgeError(message);
        }
      } finally {
        setBusy(false);
      }
    },
    [mintBadge, view, findItem, mutationsBlocked, reportRequest, showToast, bumpAndRefresh, resetToBoard]
  );

  /** STEPS — badge scan gates entry; records are made in the scanned operator's name. */
  const handleStepsBadge = useCallback(
    async (badgeId: string) => {
      if (view.name !== 'stepsSign' || mutationsBlocked) return;
      const { operationId, missing } = view;
      setBusy(true);
      setBadgeError(null);
      try {
        const minted = await mintBadge(badgeId);
        setView({
          name: 'steps',
          operationId,
          operator: { token: minted.access_token, user: minted.user },
          missing: missing ?? null,
        });
      } catch (err) {
        // PIN pad cancelled (or cleared by an idle reset): back to the scan, nothing to show.
        if (isBadgeSignOnCancelled(err)) return;
        setBadgeError(kioskErrorMessage(err, 'Could not read that Employee ID. Try again.'));
      } finally {
        setBusy(false);
      }
    },
    [mintBadge, view, mutationsBlocked]
  );

  /** DOCS — badge scan gates the viewer (the doc reads need an operator token). */
  const handleDocsBadge = useCallback(
    async (badgeId: string) => {
      if (view.name !== 'docsSign' || mutationsBlocked) return;
      const { operationId } = view;
      setBusy(true);
      setBadgeError(null);
      try {
        const minted = await mintBadge(badgeId);
        setView({ name: 'docs', operationId, operator: { token: minted.access_token, user: minted.user } });
      } catch (err) {
        // PIN pad cancelled (or cleared by an idle reset): back to the scan, nothing to show.
        if (isBadgeSignOnCancelled(err)) return;
        setBadgeError(kioskErrorMessage(err, 'Could not read that Employee ID. Try again.'));
      } finally {
        setBusy(false);
      }
    },
    [mintBadge, view, mutationsBlocked]
  );

  /** HOLD — reason first, then badge signature. */
  const handleHoldBadge = useCallback(
    async (badgeId: string) => {
      const item = view.name === 'hold' ? findItem(view.operationId) : null;
      if (!item || !holdReason || mutationsBlocked) return;
      setBusy(true);
      setBadgeError(null);
      try {
        const minted = await mintBadge(badgeId);
        await kioskClient.holdOperation(minted.access_token, item.operation_id, {
          category: holdReason,
          severity: 'medium',
          // The backend only files a WorkOrderBlocker when the hold carries a note
          // OR a non-OTHER category; the kiosk's "Other" tile is category-only, so
          // send a stub note to make sure every kiosk hold files a blocker.
          ...(holdReason === 'other' ? { note: 'Other (reported at kiosk)' } : {}),
          source: KIOSK_SOURCE,
        });
        showToast('info', 'Operation placed on hold');
        setHoldReason(null);
        resetToBoard();
        await bumpAndRefresh();
      } catch (err) {
        // PIN pad cancelled (or cleared by an idle reset): back to the scan, nothing to show.
        if (isBadgeSignOnCancelled(err)) return;
        setBadgeError(kioskErrorMessage(err, 'Could not place on hold. Try again.'));
      } finally {
        setBusy(false);
      }
    },
    [mintBadge, view, findItem, holdReason, mutationsBlocked, showToast, bumpAndRefresh, resetToBoard]
  );

  /**
   * SUGGEST — a floor suggestion on this job, signed by the badge scanned at submit
   * (Unit Change Log PR 5a). One badge per suggestion, minted at submit: never the
   * previous operator's token. Non-optimistic: a refusal (bad badge, a part-less
   * job's 409) stays in the overlay verbatim with the text intact. Nothing about
   * production changes, so there is no queue refresh and the job view returns.
   */
  const handleSuggestBadge = useCallback(
    async (badgeId: string, payload: FloorSuggestionPayload, photo: File | null) => {
      const item = view.name === 'suggest' ? findItem(view.operationId) : null;
      if (!item || mutationsBlocked) return;
      setBusy(true);
      setBadgeError(null);
      try {
        const minted = await mintBadge(badgeId);
        // PR 5c: the optional photo goes up under the SAME badge token first (the server links only
        // that person's photo from this job); a retry by the same badge reuses the upload.
        const photoDocumentId = await resolveSuggestionPhoto(suggestPhotoRef, photo, badgeId, item.operation_id, file =>
          kioskClient.uploadSuggestionPhoto(minted.access_token, item.operation_id, file)
        );
        const entry = await kioskClient.suggestPartChange(
          minted.access_token,
          item.operation_id,
          photoDocumentId ? { ...payload, photo_document_id: photoDocumentId } : payload
        );
        suggestPhotoRef.current = null;
        showToast('success', entry?.label ? `Suggestion ${entry.label} sent to engineering` : 'Suggestion sent to engineering');
        setView({ name: 'job', operationId: item.operation_id });
      } catch (err) {
        // PIN pad cancelled (or cleared by an idle reset): back to the scan, nothing to show.
        if (isBadgeSignOnCancelled(err)) return;
        setBadgeError(kioskErrorMessage(err, 'Could not send the suggestion. Try again.'));
      } finally {
        setBusy(false);
      }
    },
    [mintBadge, view, findItem, mutationsBlocked, showToast]
  );

  /**
   * RESUME — badge signature lifts the hold.
   *
   * The badge is not ceremony: the station token is honored only by the queue
   * read and the badge mint, so the resuming OPERATOR has to be the credential
   * behind the mutation, and that is who the audit row names.
   *
   * Server-gated ⇒ non-optimistic. A refusal ("Operation is not on hold", i.e.
   * a supervisor got there first) renders VERBATIM and inline on the sign
   * screen — the crew station's badgeError pattern, because a toast alone
   * proved unreadable on the floor.
   *
   * Success with still-open blockers hands off to a queue-INDEPENDENT view
   * BEFORE refreshing, the same way the OOT hold hands off the NCR number:
   * resume does not resolve the blocker, and the ghost-guard would otherwise
   * bounce the warning back to the board on the next poll.
   */
  const handleResumeBadge = useCallback(
    async (badgeId: string) => {
      const item = view.name === 'resumeSign' ? findItem(view.operationId) : null;
      if (!item || mutationsBlocked) return;
      setBusy(true);
      setBadgeError(null);
      try {
        const minted = await mintBadge(badgeId);
        const result = await kioskClient.resumeOperation(minted.access_token, item.operation_id);
        const open = stillOpenBlockers(result);
        if (open.length > 0) {
          setView({
            name: 'blockerStillOpen',
            blockers: open,
            jobLabel: crewJobLabel(item),
            startBlockedReason: item.start_blocked_reason ?? null,
            workOrderStatus: item.work_order_status ?? null,
          });
        } else {
          // Not always "resumed": a hold lifted off a PENDING operation lands
          // back on PENDING and the job does not rejoin the queue, and a job
          // whose WORK ORDER is on hold (or unreleased) comes back still refused.
          // resumeToast says which happened — the second from the held row's own
          // start_blocked_reason (read live by findItem), since the resume
          // response does not carry it.
          const toast = resumeToast(result, item.work_order_number, item.start_blocked_reason);
          showToast(toast.type, toast.message);
          resetToBoard();
        }
        await bumpAndRefresh();
      } catch (err) {
        // PIN pad cancelled (or cleared by an idle reset): back to the scan, nothing to show.
        if (isBadgeSignOnCancelled(err)) return;
        setBadgeError(kioskErrorMessage(err, 'Could not resume. Try again.'));
      } finally {
        setBusy(false);
      }
    },
    [mintBadge, view, findItem, mutationsBlocked, showToast, bumpAndRefresh, resetToBoard]
  );

  // --- Derived render state ---------------------------------------------------
  const stationLabel = useMemo(() => {
    if (station) {
      const wc = station.work_center_code || station.work_center_name;
      return wc ? `${station.label} · ${wc}` : station.label;
    }
    return stationId != null ? `Station #${stationId}` : 'Crew station';
  }, [station, stationId]);

  const viewItem = 'operationId' in view ? findItem(view.operationId) : null;


  /**
   * The most GOOD quantity the server will accept for one more entry: the operation's
   * good ceiling less what is already recorded. All three quantity screens bound their
   * quick-add row by it, off this one expression.
   *
   * `quantity_ordered` on a queue row is already the OPERATION target — the server
   * sends `operation_target_quantity(op, wo)`, i.e. `component_quantity` when the
   * operation carries one, else the work order's quantity — and `quantity_good_ceiling`
   * is that target less anything an upstream close declared short (owner ruling 1), the
   * figure both writers behind the quantity screen measure their refusal against
   * (`/production` and clock-out, 400). An older payload without the ceiling reads as
   * the target. It bounds the quick-add row only; the keypad and the confirm are
   * unchanged, and the server stays the enforcement — the queue is polled, so this
   * figure can be one crewmate's report out of date.
   */
  const remainingOnOperation = (item: KioskCrewQueueItem): number =>
    Math.max(
      0,
      resolveGoodCeiling(item.quantity_ordered, item.quantity_good_ceiling) - Number(item.quantity_complete || 0)
    );

  /**
   * What COMPLETE must still account for: received units recorded neither good nor
   * scrapped (owner ruling 1). The COMPLETE screen pre-fills its final GOOD at this —
   * a one-tap honest finish for a crew that reports at the end — and goes SHORT the
   * moment the entry leaves any of it unaccounted for.
   */
  const shortBaselineFor = (item: KioskCrewQueueItem) => ({
    target: item.quantity_ordered,
    upstreamShort: item.upstream_quantity_short,
    complete: item.quantity_complete,
    scrapped: item.quantity_scrapped,
  });

  // --- Guard: no station id in the URL -----------------------------------------
  if (stationId == null) {
    return (
      <div className="fd-scope-kiosk flex min-h-screen flex-col items-center justify-center bg-fd-canvas px-6 text-center">
        <ExclamationTriangleIcon className="h-16 w-16 text-fd-amber" />
        <h1 className="mt-4 text-3xl font-bold text-fd-ink">Station not configured</h1>
        <p className="mt-3 max-w-xl text-lg text-fd-body">
          Open this kiosk with a crew-station URL, e.g.{' '}
          <code className="rounded bg-fd-sunken px-2 py-1 font-mono text-fd-cyan">/kiosk?kiosk=1&amp;station=3</code>
        </p>
        <p className="mt-3 max-w-xl text-sm text-fd-mute">
          Create a station and copy its link from Work Centers → Kiosk stations.
        </p>
      </div>
    );
  }

  // --- PIN unlock screen --------------------------------------------------------
  if (!hasToken || station == null) {
    return (
      <div className="fd-scope-kiosk flex min-h-screen flex-col items-center justify-center bg-fd-canvas px-6 py-10">
        <div className="w-full max-w-md">
          <div className="mb-8 text-center">
            <p className="font-mono text-sm uppercase tracking-[0.3em] text-fd-mute">{stationLabel}</p>
            <h1 className="mt-3 flex items-center justify-center gap-3 text-4xl font-bold text-fd-ink">
              <LockClosedIcon className="h-8 w-8 text-fd-blue" aria-hidden="true" />
              Enter station PIN
            </h1>
            <p className="mt-2 text-lg text-fd-body">
              Ask your supervisor for the {PIN_MIN}–{PIN_MAX} digit PIN
            </p>
            <div className="mt-4 flex justify-center">
              <HelpButton compact guideId="refusals" />
            </div>
          </div>

          <div
            data-testid="crew-pin-display"
            className="mb-4 flex min-h-20 items-center justify-center rounded border border-fd-line-bright bg-fd-sunken px-4"
          >
            {pin ? (
              <span className="font-mono text-5xl font-semibold tracking-[0.4em] text-fd-ink">
                {'•'.repeat(pin.length)}
              </span>
            ) : (
              <span className="text-xl text-fd-faint">Enter PIN…</span>
            )}
          </div>

          {pinError && (
            <div
              role="alert"
              className="mb-4 w-full rounded border border-fd-red bg-fd-red/10 px-4 py-4 text-center text-xl font-semibold text-fd-red"
            >
              {pinError}
            </div>
          )}

          <KioskKeypad value={pin} onChange={setPin} maxLength={PIN_MAX} disabled={pinSubmitting} idPrefix="crew-pin-key" />

          <button
            type="button"
            onClick={() => void submitPin()}
            disabled={pinSubmitting || pin.length < PIN_MIN}
            className="mt-4 flex min-h-20 w-full items-center justify-center gap-3 rounded-[4px] bg-fd-blue font-mono text-2xl font-bold uppercase tracking-wider text-[#04101f] transition-transform duration-150 ease-out active:scale-[0.98] disabled:cursor-not-allowed disabled:opacity-40"
          >
            {pinSubmitting ? 'Unlocking…' : 'Unlock'}
          </button>
        </div>
      </div>
    );
  }

  if (choosingWorkstation) {
    return (
      <main className="fd-scope-kiosk min-h-screen bg-fd-canvas">
        <KioskWorkstationPicker
          workCenters={workstations}
          selectedId={workCenterId}
          loading={workstationsLoading}
          error={workstationError}
          saving={workstationSaving}
          onSelect={(id) => void selectWorkstation(id)}
          onRetry={() => void loadWorkstations()}
          onCancel={() => { if (!workstationSaving) setChoosingWorkstation(false); }}
        />
      </main>
    );
  }

  // --- Unlocked crew station ------------------------------------------------------
  const openRecovery = (target: {
    kind: 'keyed' | 'one-tap';
    operationId: number;
    operatorId: number;
    label: string;
  }) => {
    if (busy || recoveryTargetRef.current) return;
    recoveryTargetRef.current = target;
    setRecoveryTarget(target);
    setBadgeError(null);
    setTerminalClear(null);
  };
  const closeRecovery = () => {
    recoveryTargetRef.current = null;
    setRecoveryTarget(null);
    setBadgeError(null);
  };
  const readOperationStatus = async (token: string, operationId: number) => {
    try {
      const details = await kioskClient.getOperation(token, operationId);
      return operationStatusLabel(details.operation?.status);
    } catch {
      return 'no longer in progress';
    }
  };
  const confirmRecoveryBadge = async (badgeId: string) => {
    const target = recoveryTargetRef.current;
    if (!target || busy) return;
    setBusy(true);
    setBadgeError(null);
    // A new check makes the previous terminal refusal stale. Clear stays hidden
    // unless THIS attempt is refused after the receipt lookup.
    setTerminalClear(null);
    let operatorToken: string | null = null;
    try {
      const minted = await mintBadge(badgeId);
      operatorToken = minted.access_token;
      if (target.kind === 'keyed') {
        await reportRequest.retry(minted.user.id, (operationId, body) =>
          kioskClient.reportProduction(minted.access_token, operationId, body)
        );
      } else {
        await oneTap.recover?.(minted.user.id, (operationId, pieces, requestId) =>
          kioskClient.reportProduction(minted.access_token, operationId, {
            request_id: requestId,
            quantity_complete_delta: pieces,
            quantity_scrapped_delta: 0,
            source: KIOSK_SOURCE,
          })
        );
      }
      closeRecovery();
      setTerminalClear(null);
      showToast('success', 'Original production report confirmed. Refreshing crew counts.');
      await bumpAndRefresh();
    } catch (err) {
      if (isBadgeSignOnCancelled(err)) return;
      setBadgeError(kioskErrorMessage(err, 'Could not confirm the original report. Try again.'));
      if (isTerminalProductionRefusal(err)) {
        const status = operatorToken
          ? await readOperationStatus(operatorToken, target.operationId)
          : 'no longer in progress';
        setTerminalClear({ kind: target.kind, status });
      }
    } finally {
      setBusy(false);
    }
  };
  const clearTerminalConfirmation = () => {
    if (!terminalClear || busy) return;
    if (terminalClear.kind === 'keyed') reportRequest.clear();
    else oneTap.dropUnconfirmed?.();
    setTerminalClear(null);
    closeRecovery();
    showToast('success', 'Unconfirmed production cleared. No quantities were added.');
  };
  const recoveryNotices = (
    <>
      <ProductionRecoveryNotice
        report={reportRequest.unconfirmed}
        busy={mutationsBlocked}
        retryDisabled={recoveryTarget != null}
        terminalStatus={terminalClear?.kind === 'keyed' ? terminalClear.status : null}
        onClear={clearTerminalConfirmation}
        onRetry={() => {
          const report = reportRequest.unconfirmed;
          if (!report) return;
          openRecovery({
            kind: 'keyed',
            operationId: report.operationId,
            operatorId: report.operatorId,
            label: `${report.body.quantity_complete_delta || 0} good · ${report.body.quantity_scrapped_delta || 0} scrap · operation ${report.operationId}`,
          });
        }}
      />
      {oneTap.recovery && (oneTap.uncertain || oneTap.phase === 'orphaned') && (
        <div role="alert" className="rounded border border-fd-amber p-4">
          <p>
            {oneTap.pendingLabel} · {oneTap.recovery.pieces} pieces need confirmation.
          </p>
          {terminalClear?.kind === 'one-tap' && (
            <p className="mt-2 text-sm">
              Operation {oneTap.recovery.operationId} is {terminalClear.status}. These pieces were not saved. Clearing
              them does not add quantities.
            </p>
          )}
          <div className="mt-2 flex flex-wrap gap-2">
            <button
              type="button"
              className="btn-secondary"
              disabled={mutationsBlocked || recoveryTarget != null}
              onClick={() => {
                const recovery = oneTap.recovery;
                if (!recovery) return;
                openRecovery({
                  kind: 'one-tap',
                  operationId: recovery.operationId,
                  operatorId: recovery.operatorId,
                  label: `${oneTap.pendingLabel || 'Original pieces'} · ${recovery.pieces} piece${recovery.pieces === 1 ? '' : 's'} · operation ${recovery.operationId}`,
                });
              }}
            >
              Check original pieces
            </button>
            {terminalClear?.kind === 'one-tap' && (
              <button type="button" className="btn-secondary" disabled={mutationsBlocked} onClick={clearTerminalConfirmation}>
                Clear unconfirmed pieces
              </button>
            )}
          </div>
        </div>
      )}
      {recoveryTarget && (
        <section aria-label="Confirm original production report" className="rounded border border-fd-line p-4">
          <p className="text-center text-sm text-fd-body">{recoveryTarget.label}</p>
          <BadgeScanPanel
            busy={busy}
            blocked={mutationsBlocked}
            error={badgeError}
            idPrefix="crew-production-recovery"
            prompt="Original operator: enter Employee ID to check report"
            onCancel={closeRecovery}
            onBadge={(badgeId) => void confirmRecoveryBadge(badgeId)}
          />
        </section>
      )}
    </>
  );
  const alertStrips = (
    <CrewAlertStrips
      online={online}
      stranded={stranded}
      unbankedPieces={oneTapUnbanked}
      showUnbanked={oneTapUnbanked > 0 && !onReportScreen}
      pendingLabel={oneTap.pendingLabel}
      onWriteOff={() => setWriteOff({ pieces: oneTap.pending, label: oneTap.pendingLabel })}
      onDismiss={setDismissing}
      dispatchNotices={view.name === 'docs' ? null : dispatchNotice.active}
      onAcknowledgeDispatch={dispatchNotice.acknowledge}
    />
  );

  return (
    <div
      className={`fd-scope-kiosk flex flex-col bg-fd-canvas ${
        view.name === 'job' ? 'h-dvh overflow-hidden' : 'min-h-screen'
      }`}
    >
      {/* Floor-PIN pad for the scan that drew the challenge (portals over everything). */}
      <KioskFloorPinOverlay
        prompt={floorPinPrompt}
        onSubmit={submitFloorPin}
        onCancel={cancelFloorPin}
        badgeLabel={floorPinBadge}
      />
      {/* JOIN pre-check on a single-job machine (answers under the badge's operator). */}
      {joinConflict && (
        <KioskChoiceDialog
          id="crew-single-job-confirm"
          title={singleJobConflictDialog(joinConflict.job).title}
          message={`${joinConflict.operator.user.full_name}: ${singleJobConflictDialog(joinConflict.job).message}`}
          disabled={mutationsBlocked}
          first={{
            label: 'Clock out first',
            testId: 'crew-single-job-clock-out-first',
            onSelect: () => {
              const { operator, job } = joinConflict;
              setJoinConflict(null);
              openLeaveFor(operator, job);
            },
          }}
          second={{
            label: 'Keep both',
            testId: 'crew-single-job-keep-both',
            onSelect: async () => {
              const { operator, item, entryType } = joinConflict;
              setJoinConflict(null);
              setBusy(true);
              try {
                await performJoin(operator, item, entryType);
              } catch (err) {
                showToast('error', kioskErrorMessage(err, 'Could not clock in. Try again.'));
              } finally {
                setBusy(false);
              }
            },
          }}
          onClose={() => setJoinConflict(null)}
        />
      )}
      {/* Station header — always visible */}
      <header
        className={`sticky top-0 z-30 shrink-0 border-b border-fd-line bg-fd-panel ${
          view.name === 'job' ? 'px-3 py-1.5' : 'px-5 py-3'
        }`}
      >
        <div className="mx-auto flex max-w-5xl flex-wrap items-center justify-between gap-2">
          <div className="min-w-0">
            <p className={`truncate font-mono font-bold tracking-tight text-fd-ink ${view.name === 'job' ? 'text-base' : 'text-xl'}`}>
              {stationLabel}
            </p>
            {view.name !== 'job' && (
              <p className="truncate text-sm text-fd-mute">Crew station — enter your Employee ID to join or leave a job</p>
            )}
          </div>
          <div className="flex flex-wrap items-center gap-3">
            <HelpButton compact guideId="refusals" />
            {view.name === 'board' && (
              <button type="button" disabled={workstationChangeBlocked}
                title={oneTapUnbanked > 0 || reportRequest.unconfirmed ? 'Resolve pending production before changing workstation.' : undefined}
                onClick={() => {
                  generationRef.current += 1;
                  setQueue([]);
                  setHeld([]);
                  setHeldTruncated(false);
                  setNoticeSource({});
                  setInitialLoadDone(false);
                  setBoardBadgeBuffer('');
                  setChoosingWorkstation(true);
                }}
                className="min-h-16 rounded border border-fd-line bg-fd-sunken px-4 text-lg font-bold text-fd-body hover:border-fd-blue disabled:cursor-not-allowed disabled:opacity-40">
                Change workstation
              </button>
            )}
            <span
              data-testid="kiosk-connection"
              className={`flex items-center gap-2 rounded border px-3 py-2 font-mono text-sm font-bold uppercase tracking-widest ${
                online ? 'border-fd-green/50 text-fd-green' : 'border-fd-red bg-fd-red/10 text-fd-red'
              }`}
            >
              {online ? <SignalIcon className="h-5 w-5" /> : <SignalSlashIcon className="h-5 w-5" />}
              {online ? 'Online' : 'Offline'}
            </span>
            <button
              type="button"
              onClick={() => lockStation()}
              // Disabled mid-mutation: locking while a clock-in/out is in flight
              // 401s the retry path and strands the record.
              disabled={busy}
              className={`flex items-center gap-2 rounded border border-fd-line bg-fd-sunken font-bold uppercase tracking-wide text-fd-body transition-colors hover:border-fd-line-bright disabled:cursor-not-allowed disabled:opacity-40 ${
                view.name === 'job' ? 'min-h-12 px-3 text-base' : 'min-h-16 px-4 text-lg'
              }`}
            >
              <LockClosedIcon className="h-6 w-6" aria-hidden="true" />
              Lock station
            </button>
          </div>
        </div>
      </header>

      {/* Offline, unsaved-piece, and dispatch strips. On an open job they move
          into the job scroller so they cannot push the pinned verbs off a
          locked portrait screen. The doc viewer stays full-bleed and skips the
          dispatch strip only. The offline strip is also the accessible
          explanation for disabled mutation buttons (aria-describedby). */}
      {view.name !== 'job' && alertStrips}

      {/* Writing pieces off is a decision about production that was actually
          made, so both routes to it restate exactly what is being lost first.
          Built on KioskModal rather than the app's shared <ConfirmDialog>: that
          one portals to document.body, OUTSIDE `.fd-scope-kiosk`, so its fd-*
          tokens would resolve to the office palette and it would render as app
          chrome floating over a shop tablet. */}
      {writeOff && (
        <KioskModal onClose={() => setWriteOff(null)} widthClassName="max-w-[560px]" ariaLabelledBy="crew-writeoff-title">
          <div className="p-6">
            <h2 id="crew-writeoff-title" className="font-mono text-xl font-bold uppercase tracking-[0.1em] text-fd-amber">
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
                className="min-h-16 rounded border border-fd-line bg-fd-sunken text-lg font-bold uppercase tracking-wide text-fd-body"
              >
                Keep waiting
              </button>
              <button
                type="button"
                data-testid="crew-writeoff-confirm"
                onClick={() => {
                  oneTap.discard();
                  setWriteOff(null);
                }}
                className="min-h-16 rounded border border-fd-amber bg-fd-amber/15 text-lg font-bold uppercase tracking-wide text-fd-amber"
              >
                Write off
              </button>
            </div>
          </div>
        </KioskModal>
      )}

      {dismissing && (
        <KioskModal onClose={() => setDismissing(null)} widthClassName="max-w-[560px]" ariaLabelledBy="crew-dismiss-title">
          <div className="p-6">
            <h2 id="crew-dismiss-title" className="font-mono text-xl font-bold uppercase tracking-[0.1em] text-fd-amber">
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
                className="min-h-16 rounded border border-fd-line bg-fd-sunken text-lg font-bold uppercase tracking-wide text-fd-body"
              >
                Keep it
              </button>
              <button
                type="button"
                data-testid="crew-dismiss-confirm"
                onClick={() => {
                  dismissStranded(dismissing.id);
                  setDismissing(null);
                }}
                className="min-h-16 rounded border border-fd-amber bg-fd-amber/15 text-lg font-bold uppercase tracking-wide text-fd-amber"
              >
                Clear notice
              </button>
            </div>
          </div>
        </KioskModal>
      )}

      {/* Toasts — full width, plain language */}
      <div className="fixed inset-x-0 bottom-0 z-[70] space-y-2 p-3">
        {toasts.map((toast) => (
          <div
            key={toast.id}
            role={toast.type === 'error' ? 'alert' : 'status'}
            className={`flex w-full items-center gap-3 rounded-[4px] border px-5 py-4 text-xl font-semibold shadow-[0_12px_40px_rgba(0,0,0,0.5)] ${
              toast.type === 'success'
                ? 'border-fd-green/60 bg-fd-panel text-fd-green'
                : toast.type === 'error'
                  ? 'border-fd-red bg-fd-panel text-fd-red'
                  : 'border-fd-blue/60 bg-fd-panel text-fd-blue'
            }`}
          >
            {toast.type === 'success' ? (
              <CheckCircleIcon className="h-7 w-7 shrink-0" />
            ) : (
              <ExclamationTriangleIcon className="h-7 w-7 shrink-0" />
            )}
            <span>{toast.message}</span>
          </div>
        ))}
      </div>

      {/* DOCS viewer renders full-bleed (it brings its own top bar); everything
          else lives in the standard centered main column. */}
      {view.name === 'docs' && viewItem ? (
        <KioskDocViewer
          operationId={view.operationId}
          initialTab="nest"
          transport={crewDocTransport(view.operator.token)}
          sessionExpiredMessage="Employee ID session expired — enter it again to view"
          onBack={() => setView({ name: 'job', operationId: view.operationId })}
        />
      ) : (
      <main
        className={
          view.name === 'job'
            ? 'mx-auto flex min-h-0 w-full max-w-5xl flex-1 flex-col overflow-hidden px-3 py-2'
            : 'mx-auto w-full max-w-5xl flex-1 space-y-5 px-4 py-5'
        }
      >
        {!(view.name === 'job' && viewItem) && recoveryNotices}
        {/* CREW BOARD — kept mounted behind the resume confirm so the operator
            can check the overlay against the held card they just tapped. */}
        {(view.name === 'board' || view.name === 'resumeConfirm') && (
          <>
            <div className="flex flex-wrap items-center justify-between gap-3">
              <h2 className="font-mono text-sm font-bold uppercase tracking-[0.25em] text-fd-mute">
                {station.work_center_name || station.work_center_code || 'Work center'} queue ·{' '}
                {queue.length} job
                {queue.length === 1 ? '' : 's'}
              </h2>
              <button
                type="button"
                disabled={mutationsBlocked}
                aria-describedby={!online ? OFFLINE_HINT_ID : undefined}
                onClick={() => {
                  setBadgeError(null);
                  setView({ name: 'badgeFirst' });
                }}
                className="flex min-h-16 items-center gap-2 rounded border border-fd-blue bg-fd-blue/15 px-4 text-lg font-bold uppercase tracking-wide text-fd-blue transition-colors hover:bg-fd-blue/25 disabled:cursor-not-allowed disabled:opacity-40"
              >
                <IdentificationIcon className="h-6 w-6" aria-hidden="true" />
                My jobs — scan or type ID
              </button>
            </div>
            {!initialLoadDone ? (
              <p className="py-10 text-center text-xl text-fd-mute">Loading queue…</p>
            ) : queue.length === 0 ? (
              <p className="rounded border border-fd-line bg-fd-panel py-10 text-center text-xl text-fd-mute">
                No jobs in this station&apos;s queue.
              </p>
            ) : (
              <div className="space-y-3">
                {queue.map((item) => (
                  <KioskCrewJobCard
                    key={item.operation_id}
                    item={item}
                    nowMs={skewedNowMs}
                    disabled={busy}
                    movedUp={dispatchNotice.movedUpOperationIds.has(item.operation_id)}
                    onSelect={(it) => {
                      setBadgeError(null);
                      setView({ name: 'job', operationId: it.operation_id });
                    }}
                  />
                ))}
              </div>
            )}

            {/* ON HOLD — visible but NOT joinable. A held operation used to drop
                off the board entirely, so a mis-tapped hold looked like the job
                had vanished and only a desktop could put it back. */}
            {initialLoadDone && held.length > 0 && (
              <div data-testid="crew-held-section" className="space-y-3">
                <h3 className="font-mono text-sm font-bold uppercase tracking-[0.25em] text-fd-amber">
                  On hold · {held.length} job{held.length === 1 ? '' : 's'}
                  <span className="ml-3 font-normal tracking-[0.1em] text-fd-faint">Resume before starting</span>
                </h3>
                {/* The server caps the held list; say so rather than showing a
                    silent subset. */}
                {heldTruncated && (
                  <p
                    data-testid="crew-held-truncated"
                    className="rounded border border-fd-line bg-fd-sunken px-4 py-3 text-lg text-fd-mute"
                  >
                    Showing the most recent holds only — more are on hold at this station.
                  </p>
                )}
                {held.map((item) => (
                  <KioskHeldCard
                    key={item.operation_id}
                    item={item}
                    size="crew"
                    disabled={mutationsBlocked}
                    offlineHintId={!online ? OFFLINE_HINT_ID : undefined}
                    onResume={(it) => {
                      setBadgeError(null);
                      setView({ name: 'resumeConfirm', operationId: it.operation_id });
                    }}
                  />
                ))}
              </div>
            )}

            <p className="text-center text-sm text-fd-faint">
              Tip: enter your Employee ID from this screen at any time to see your jobs.
            </p>
          </>
        )}

        {/* JOB DETAIL — giant tally + roster + verb grid */}
        {view.name === 'job' && viewItem && (
          <section aria-label="Job detail" className="mx-auto flex min-h-0 w-full max-w-3xl flex-1 flex-col">
            <div data-testid="crew-job-scroll" className="min-h-0 flex-1 overflow-y-auto overscroll-contain">
              {alertStrips}
              {recoveryNotices}
              <div className="min-h-full rounded border border-fd-line bg-fd-panel p-3">
              <div className="flex items-start justify-between gap-3">
                <div className="min-w-0">
                  <p className="truncate font-mono text-2xl font-bold text-fd-ink">{viewItem.work_order_number}</p>
                  {/* The unit this job builds — above the part line and the notes
                      block, because it is the first thing the welder checks. */}
                  <UnitBadge unitNumber={viewItem.unit_number} size="md" className="mt-1" />
                  <KioskBatchStatus batch={viewItem.batch} />
                  <p className="mt-1 truncate text-lg text-fd-body">
                    <span className="font-mono font-semibold text-fd-ink">{viewItem.part_number || '—'}</span>
                    {viewItem.part_name ? <span className="text-fd-mute"> · {viewItem.part_name}</span> : null}
                  </p>
                  <p className="truncate text-base text-fd-mute">
                    {formatOperationLabel(viewItem.operation_number)} · {viewItem.operation_name || 'Operation'}
                  </p>
                </div>
                <div className="shrink-0 text-right">
                  <p data-testid="kiosk-job-tally" className="font-mono text-3xl font-bold tabular-nums text-fd-ink">
                    {formatCrewTally(viewItem)}
                  </p>
                  <p className="text-xs uppercase tracking-widest text-fd-faint">crew total</p>
                </div>
              </div>

              {/* Written guidance for this job — work-order Notes / Special
                  Instructions and the operation's own Detail / Setup / Run text.
                  Above the roster because it is what the operator opened the job
                  to read; renders nothing at all when the job carries none. */}
              {/* Unverified engineering changes (PR 5b): label + title only. Never a verify
                  control here — a crew badge cannot verify (owner decision Q2). */}
              <KioskChangeList
                changes={viewItem.engineering_changes}
                hint="Ask a Supervisor or Quality to verify it on this unit, in the office or at the operator kiosk."
                className="mt-2"
              />
              <KioskJobNotes job={viewItem} className="mt-2" />

              {/* Live roster with per-person timers */}
              <div className="mt-2">
                <p className="font-mono text-xs font-bold uppercase tracking-[0.18em] text-fd-mute">
                  Clocked in · {(viewItem.roster || []).length}
                  {(viewItem.roster || []).length === 0 ? (
                    <span className="ml-2 font-normal normal-case tracking-normal text-fd-body">
                      No one yet — enter an Employee ID to join.
                    </span>
                  ) : null}
                </p>
                {(viewItem.roster || []).length === 0 ? null : (
                  <ul aria-label="Crew clocked in" className="mt-1 space-y-1">
                    {(viewItem.roster || []).map((entry) => (
                      <li
                        key={entry.time_entry_id}
                        className="flex min-h-11 items-center justify-between gap-3 rounded border border-fd-green/50 bg-fd-green/10 px-3"
                      >
                        <span className="flex items-center gap-2 text-base font-semibold text-fd-ink">
                          {entry.operator_name ?? UNKNOWN_OPERATOR_LABEL}
                          {entry.entry_type === 'setup' && (
                            <span className="rounded border border-fd-amber/60 px-1.5 py-0.5 font-mono text-xs font-bold uppercase tracking-widest text-fd-amber">
                              Setup
                            </span>
                          )}
                        </span>
                        <span className="font-mono text-lg font-bold tabular-nums text-fd-green">
                          {formatElapsed(entry.clock_in, skewedNowMs)}
                        </span>
                      </li>
                    ))}
                  </ul>
                )}
              </div>

              {viewItem.laser_nest && (
                <div className="mt-2 flex min-h-12 min-w-0 items-center gap-2 overflow-hidden rounded border border-fd-red bg-fd-sunken px-3">
                  {/* One strip. The operation line already names the step, so a
                      second CNC card would push the verbs below the fold. The
                      view control stays on this row and still badge-gates the
                      PDF — a preview here would fetch with no operator token.
                      The CNC title truncates first. The sheet keeps its own
                      width, so an ordinary size stays readable, and only a
                      sheet wider than about 40% of the row ellipsizes. View
                      nest stays full size on the row. A replaced nest keeps
                      its revision chip here. */}
                  <FireIcon className="h-5 w-5 shrink-0 text-fd-red" aria-hidden="true" />
                  <span
                    data-testid="crew-nest-title"
                    title={viewItem.laser_nest.cnc_number ? `CNC# ${viewItem.laser_nest.cnc_number}` : viewItem.laser_nest.nest_name}
                    className="min-w-0 truncate font-mono text-lg font-bold text-fd-ink"
                  >
                    {viewItem.laser_nest.cnc_number ? `CNC# ${viewItem.laser_nest.cnc_number}` : viewItem.laser_nest.nest_name}
                  </span>
                  <NestRevisionChip
                    revision={viewItem.laser_nest.revision}
                    size="kiosk"
                    nestLabel={
                      viewItem.laser_nest.cnc_number
                        ? `CNC# ${viewItem.laser_nest.cnc_number}`
                        : viewItem.laser_nest.nest_name
                    }
                  />
                  <span data-testid="crew-nest-details" className="min-w-0 flex-1 truncate text-base text-fd-body">
                    {[
                      viewItem.laser_nest.nest_name !== viewItem.laser_nest.cnc_number ? viewItem.laser_nest.nest_name : null,
                      [viewItem.laser_nest.material, viewItem.laser_nest.thickness].filter(Boolean).join(' · '),
                    ]
                      .filter(Boolean)
                      .join(' · ')}
                  </span>
                  {viewItem.laser_nest.sheet_size ? (
                    <span
                      data-testid="crew-nest-sheet"
                      title={`Sheet ${viewItem.laser_nest.sheet_size}`}
                      className="w-max min-w-0 max-w-[40%] shrink-0 truncate text-base text-fd-body"
                    >
                      Sheet {viewItem.laser_nest.sheet_size}
                    </span>
                  ) : null}
                  {viewItem.laser_nest.has_document && (
                    <button
                      type="button"
                      data-testid="crew-view-nest"
                      disabled={mutationsBlocked}
                      aria-describedby={!online ? OFFLINE_HINT_ID : undefined}
                      onClick={() => {
                        setBadgeError(null);
                        setView({ name: 'docsSign', operationId: viewItem.operation_id });
                      }}
                      className="min-h-12 shrink-0 rounded border border-fd-blue bg-fd-blue/10 px-3 font-mono text-sm font-bold uppercase tracking-wide text-fd-blue disabled:cursor-not-allowed disabled:opacity-40"
                    >
                      View nest
                    </button>
                  )}
                </div>
              )}
              </div>
            </div>

            {/* Verb grid */}
            <div data-testid="crew-job-actions" className="mt-2 grid shrink-0 grid-cols-2 gap-2">
              <button
                type="button"
                disabled={mutationsBlocked}
                aria-describedby={!online ? OFFLINE_HINT_ID : undefined}
                onClick={() => {
                  setBadgeError(null);
                  setJoinEntryType('run');
                  setView({ name: 'joinLeave', operationId: viewItem.operation_id });
                }}
                className="flex min-h-12 items-center justify-center gap-3 rounded border border-fd-green bg-fd-green/15 px-4 text-xl font-bold uppercase tracking-wide text-fd-green transition-colors hover:bg-fd-green/25 disabled:cursor-not-allowed disabled:opacity-40"
              >
                <IdentificationIcon className="h-8 w-8 shrink-0" aria-hidden="true" />
                Join / Leave
              </button>
              <button
                type="button"
                disabled={mutationsBlocked}
                aria-describedby={!online ? OFFLINE_HINT_ID : undefined}
                onClick={() => {
                  setBadgeError(null);
                  setView({ name: 'productionSign', operationId: viewItem.operation_id });
                }}
                className="min-h-12 rounded border border-fd-blue bg-fd-blue/15 px-4 text-xl font-bold uppercase tracking-wide text-fd-blue transition-colors hover:bg-fd-blue/25 disabled:cursor-not-allowed disabled:opacity-40"
              >
                Report production
              </button>
              <button
                type="button"
                data-testid="crew-correct-verb"
                disabled={mutationsBlocked}
                aria-describedby={!online ? OFFLINE_HINT_ID : undefined}
                onClick={() => {
                  setBadgeError(null);
                  setView({ name: 'correctQty', operationId: viewItem.operation_id });
                }}
                className="min-h-12 rounded border border-fd-line bg-fd-sunken px-4 text-xl font-bold uppercase tracking-wide text-fd-mute transition-colors hover:border-fd-line-bright hover:text-fd-body disabled:cursor-not-allowed disabled:opacity-40"
              >
                Correct over-count
              </button>
              {Number(viewItem.steps_total || 0) > 0 && (
                <button
                  type="button"
                  data-testid="crew-steps-verb"
                  disabled={mutationsBlocked}
                  aria-describedby={!online ? OFFLINE_HINT_ID : undefined}
                  onClick={() => {
                    setBadgeError(null);
                    setView({ name: 'stepsSign', operationId: viewItem.operation_id });
                  }}
                  className="min-h-12 rounded border border-fd-cyan bg-fd-cyan/10 px-4 text-xl font-bold uppercase tracking-wide text-fd-cyan transition-colors hover:bg-fd-cyan/20 disabled:cursor-not-allowed disabled:opacity-40"
                >
                  {formatStepsChip(viewItem)}
                </button>
              )}
              {/* Completing a READY operation STARTS it, which the server refuses on a draft /
                  held job (the gates' 409) — so the verb is disabled there with the reason,
                  instead of walking the lead through a quantity screen to a refusal. */}
              {(() => {
                const completeCopy = floorCompleteRefusal(viewItem);
                const completeBlocked = completeCopy?.reason
                  || (viewItem.status === 'ready' && viewItem.start_blocked_reason ? viewItem.start_blocked_reason : null);
                return (
                  <>
                    <button
                      type="button"
                      data-testid="crew-complete-verb"
                      disabled={mutationsBlocked || completeBlocked !== null}
                      aria-describedby={
                        !online ? OFFLINE_HINT_ID : completeBlocked ? 'crew-complete-blocked' : undefined
                      }
                      onClick={() => setView({ name: 'completeQty', operationId: viewItem.operation_id })}
                      className="min-h-12 rounded border border-fd-green bg-fd-green/15 px-4 text-xl font-bold uppercase tracking-wide text-fd-green transition-colors hover:bg-fd-green/25 disabled:cursor-not-allowed disabled:opacity-40"
                    >
                      Complete
                    </button>
                    {completeBlocked && (
                      <div className="col-span-full">
                        <p id="crew-complete-blocked" className="text-sm text-fd-amber">
                          {completeBlocked}
                        </p>
                        {completeCopy?.nextStep && (
                          <p className="mt-1 text-sm text-fd-mute">{completeCopy.nextStep}</p>
                        )}
                      </div>
                    )}
                  </>
                );
              })()}
              <button
                type="button"
                disabled={mutationsBlocked}
                aria-describedby={!online ? OFFLINE_HINT_ID : undefined}
                onClick={() => {
                  setHoldReason(null);
                  setBadgeError(null);
                  setView({ name: 'hold', operationId: viewItem.operation_id });
                }}
                className="min-h-12 rounded border border-fd-amber bg-fd-amber/15 px-4 text-xl font-bold uppercase tracking-wide text-fd-amber transition-colors hover:bg-fd-amber/25 disabled:cursor-not-allowed disabled:opacity-40"
              >
                Hold
              </button>
              <button
                type="button"
                data-testid="crew-suggest-verb"
                disabled={mutationsBlocked}
                aria-describedby={!online ? OFFLINE_HINT_ID : undefined}
                onClick={() => {
                  setBadgeError(null);
                  setView({ name: 'suggest', operationId: viewItem.operation_id });
                }}
                className="min-h-12 rounded border border-fd-cyan bg-fd-cyan/10 px-4 text-xl font-bold uppercase tracking-wide text-fd-cyan transition-colors hover:bg-fd-cyan/20 disabled:cursor-not-allowed disabled:opacity-40"
              >
                Suggest
              </button>
            </div>

            <button
              type="button"
              onClick={resetToBoard}
              disabled={busy}
              className="mt-2 flex min-h-12 w-full shrink-0 items-center justify-center gap-2 rounded border border-fd-line bg-fd-sunken text-lg font-bold uppercase tracking-wide text-fd-body transition-colors hover:border-fd-line-bright disabled:opacity-40"
            >
              <ArrowLeftCircleIcon className="h-7 w-7" aria-hidden="true" />
              Back to jobs
            </button>
          </section>
        )}

        {/* JOIN / LEAVE — badge scan (roster match decides) */}
        {view.name === 'joinLeave' && viewItem && (
          <section aria-label="Join or leave" className="mx-auto w-full max-w-2xl">
            <h2 className="text-3xl font-bold text-fd-ink">Enter Employee ID to join or leave</h2>
            <p className="mt-1 font-mono text-lg text-fd-mute">{crewJobLabel(viewItem)}</p>

            {/* Entry type applies only when JOINing. */}
            <div className="mt-4">
              <p className="mb-2 font-mono text-xs font-bold uppercase tracking-[0.25em] text-fd-mute">
                If joining, clock in as
              </p>
              <div className="grid grid-cols-2 gap-3" role="group" aria-label="Entry type">
                <button
                  type="button"
                  aria-pressed={joinEntryType === 'run'}
                  onClick={() => setJoinEntryType('run')}
                  disabled={busy}
                  className={`min-h-16 rounded border text-xl font-bold uppercase tracking-wide transition-colors disabled:opacity-40 ${
                    joinEntryType === 'run'
                      ? 'border-fd-green bg-fd-green/20 text-fd-green'
                      : 'border-fd-line bg-fd-sunken text-fd-body hover:border-fd-line-bright'
                  }`}
                >
                  Run
                </button>
                <button
                  type="button"
                  aria-pressed={joinEntryType === 'setup'}
                  onClick={() => setJoinEntryType('setup')}
                  disabled={busy}
                  className={`min-h-16 rounded border text-xl font-bold uppercase tracking-wide transition-colors disabled:opacity-40 ${
                    joinEntryType === 'setup'
                      ? 'border-fd-amber bg-fd-amber/20 text-fd-amber'
                      : 'border-fd-line bg-fd-sunken text-fd-body hover:border-fd-line-bright'
                  }`}
                >
                  Setup
                </button>
              </div>
            </div>

            <BadgeScanPanel
              busy={busy}
              blocked={mutationsBlocked}
              offlineHintId={!online ? OFFLINE_HINT_ID : undefined}
              error={badgeError}
              idPrefix="crew-joinleave"
              onBadge={(id) => void handleJoinLeaveBadge(id)}
              onCancel={() => setView({ name: 'job', operationId: viewItem.operation_id })}
            />
          </section>
        )}

        {/* LEAVE — quantities (0/0 allowed). scrapCodes come off the queue
            payload (the scoped tokens can't reach /quality, so the server
            rides the active codes on the station-authed poll); [] falls back
            to the legacy SCRAP_REASONS grid.

            Good counts up from zero here and clock-out measures its refusal
            against the same operation target /production does, so the quick-add
            row is offered — but ONLY when the queue row resolves. LEAVE is also
            reachable from the operator sheet for a job outside this station's
            queue, where there is no row and so no ceiling to bound the taps
            with (the tally banner is absent for exactly the same reason). No
            ceiling, no row. */}
        {view.name === 'leaveQty' && (
          <KioskQuantityScreen
            title={`Clock out — ${view.operator.user.full_name}`}
            jobLabel={view.jobLabel}
            confirmLabel="Clock out"
            requireTotalPositive={false}
            tallyBanner={
              view.operationId != null && findItem(view.operationId)
                ? `CREW TOTAL SO FAR: ${formatCrewTally(findItem(view.operationId) as KioskCrewQueueItem)} — enter only NEW pieces`
                : undefined
            }
            scrapCodes={scrapCodes}
            quickAddCeiling={viewItem ? remainingOnOperation(viewItem) : undefined}
            fullNestQuantity={viewItem?.component_quantity}
            busy={mutationsBlocked}
            onConfirm={(good, scrap, reason, codeId) => void handleLeaveConfirm(good, scrap, reason, codeId)}
            onCancel={() =>
              setView(view.operationId != null ? { name: 'job', operationId: view.operationId } : { name: 'board' })
            }
          />
        )}

        {/* REPORT PRODUCTION, step 1 — the badge that opens the screen.
            Also the recovery point: a `resume` entry is one whose post found the
            5-minute token expired, and a parked one-tap delta un-parks here. */}
        {view.name === 'productionSign' && viewItem && (
          <section aria-label="Enter Employee ID to report production" className="mx-auto w-full max-w-2xl">
            <h2 className="text-3xl font-bold text-fd-ink">
              {view.resume ? 'Enter Employee ID to save' : 'Enter Employee ID to report'}
            </h2>
            <p className="mt-1 font-mono text-lg text-fd-mute">{crewJobLabel(viewItem)}</p>
            {view.resume && (
              <p className="mt-4 rounded border border-fd-blue/50 bg-fd-blue/10 px-4 py-3 font-mono text-xl font-bold text-fd-blue">
                Saving: {view.resume.good} good
                {view.resume.scrap > 0 ? ` · ${view.resume.scrap} scrap (${view.resume.reason})` : ''}
              </p>
            )}
            {/* NAME the pair. An unlabelled "N pcs still waiting to be saved"
                under a heading reading "Enter Employee ID to save" invites whoever is
                standing there to absorb someone else's pieces — and only that
                operator, on that job, can actually bank them. */}
            {oneTapUnbanked > 0 && (
              <p
                data-testid="crew-production-parked"
                className="mt-4 rounded border border-fd-amber/60 bg-fd-amber/10 px-4 py-3 font-mono text-lg font-bold text-fd-amber"
              >
                {oneTapUnbanked} tapped pc{oneTapUnbanked === 1 ? '' : 's'} not yet saved
                {oneTap.pendingLabel ? ` — ${oneTap.pendingLabel}` : ''}.
                <span className="mt-1 block font-sans text-base font-normal text-fd-body">
                  Only that operator, on that job, can save them.
                </span>
              </p>
            )}
            {!view.resume && oneTapUnbanked === 0 && (
              <p className="mt-3 text-base text-fd-body">
                Every piece you report is recorded in your name. Scan once, then tap <b>+1 piece</b> as each part comes
                off.
              </p>
            )}
            <BadgeScanPanel
              busy={busy}
              blocked={mutationsBlocked}
              offlineHintId={!online ? OFFLINE_HINT_ID : undefined}
              error={badgeError}
              idPrefix="crew-production"
              onBadge={(id) => void handleProductionBadge(id)}
              onCancel={() => setView({ name: 'job', operationId: viewItem.operation_id })}
            />
          </section>
        )}

        {/* REPORT PRODUCTION, step 2 — the quantity screen, bound to the operator
            who just scanned. Two ways to record, deliberately unalike:

              +1 PIECE  posts itself after a short undo window (one tap per
                        finished part — the whole point of the screen).
              keypad /  fills the GOOD field and posts on RECORD, exactly as
              +5 / +25  before.

            The ceiling both of them clamp to is the operation target less what is
            recorded less what this lane has tapped but not yet banked — otherwise
            a pending delta plus a keyed entry could together key a 400. */}
        {view.name === 'productionQty' && viewItem && (
          <KioskQuantityScreen
            title={`Report production — ${view.operator.user.full_name}`}
            jobLabel={crewJobLabel(viewItem)}
            confirmLabel="Record"
            requireTotalPositive
            tallyBanner={`CREW TOTAL SO FAR: ${formatCrewTally(viewItem)} — enter only NEW pieces`}
            scrapCodes={scrapCodes}
            quickAddCeiling={Math.max(0, remainingOnOperation(viewItem) - oneTapUnbanked)}
            fullNestQuantity={viewItem.component_quantity}
            oneTapLane={
              <KioskOneTapLane
                oneTap={oneTap}
                operatorName={view.operator.user.full_name}
                onWriteOff={() => setWriteOff({ pieces: oneTap.pending, label: oneTap.pendingLabel })}
                atCeiling={remainingOnOperation(viewItem) - oneTapUnbanked <= 0}
                blocked={busy}
                online={online}
                offlineHintId={OFFLINE_HINT_ID}
              />
            }
            // Locked only while the lane is actually mid-commit, so exactly one
            // mechanism owns the count at a time. NOT while it is `failed` or
            // `orphaned`: nothing is racing then, the label would be a lie, and
            // locking there takes the keypad — and with it SCRAP, which is a
            // quality record — off the whole station until someone reloads.
            confirmLockedLabel={
              oneTap.phase === 'pending' || oneTap.phase === 'saving'
                ? `Recording ${oneTapUnbanked} pcs…`
                : null
            }
            busy={mutationsBlocked}
            onConfirm={(good, scrap, reason, codeId) => void handleProductionConfirm(good, scrap, reason, codeId)}
            onCancel={() => setView({ name: 'job', operationId: viewItem.operation_id })}
          />
        )}

        {/* CORRECT OVER-COUNT — quantity + reason, then badge signature. The
            badge that signs must have an open clock-in on this op; the server
            bounds the walk-back to THAT operator's recorded evidence. */}
        {view.name === 'correctQty' && viewItem && (
          <KioskCorrectionScreen
            jobLabel={crewJobLabel(viewItem)}
            tallyBanner={`CREW TOTAL SO FAR: ${formatCrewTally(viewItem)}`}
            busy={mutationsBlocked}
            onConfirm={(quantity, reason) => {
              setBadgeError(null);
              setView({ name: 'correctSign', operationId: viewItem.operation_id, quantity, reason });
            }}
            onCancel={() => setView({ name: 'job', operationId: viewItem.operation_id })}
          />
        )}

        {view.name === 'correctSign' && viewItem && (
          <section aria-label="Sign over-count correction" className="mx-auto w-full max-w-2xl">
            <h2 className="text-3xl font-bold text-fd-ink">Enter Employee ID to correct</h2>
            <p className="mt-1 font-mono text-lg text-fd-mute">{crewJobLabel(viewItem)}</p>
            <p className="mt-4 rounded border border-fd-amber/50 bg-fd-amber/10 px-4 py-3 font-mono text-xl font-bold text-fd-amber">
              Removing: {view.quantity} good ({view.reason})
            </p>
            <p className="mt-3 text-base text-fd-body">
              Enter the Employee ID of the operator whose count this corrects — you can only remove what you recorded.
            </p>
            <BadgeScanPanel
              busy={busy}
              blocked={mutationsBlocked}
              offlineHintId={!online ? OFFLINE_HINT_ID : undefined}
              error={badgeError}
              idPrefix="crew-correct"
              prompt="Enter Employee ID to correct"
              onBadge={(id) => void handleCorrectBadge(id)}
              onCancel={() => setView({ name: 'correctQty', operationId: viewItem.operation_id })}
            />
          </section>
        )}

        {/* COMPLETE — final quantities, then the crew-wide confirm modal.
            Owner ruling 1: final-entry good PRE-FILLS at what is still
            unaccounted for, and the screen goes SHORT (Continue disabled, "Report
            n as scrap" offered) whenever the entry leaves any of it unaccounted —
            a short count is reported as scrap with a reason, or the job stays
            open. The quick-add row is bounded by the server's good ceiling;
            recording MORE than that is an office over-count, not a tap here. */}
        {view.name === 'completeQty' && viewItem && (
          <KioskQuantityScreen
            title="Complete job"
            jobLabel={crewJobLabel(viewItem)}
            confirmLabel="Continue"
            initialGood={operationUnaccounted(shortBaselineFor(viewItem))}
            shortBaseline={shortBaselineFor(viewItem)}
            shortInRuns={viewItem.laser_nest != null}
            // Pooled job whose earlier operation already declared a loss: those units
            // are not credited here, so the one-tap scrap fill is withheld (it would
            // scrap pieces this operation never received) — same rule as the kiosk.
            uncreditedUpstream={viewItem.upstream_short_uncredited}
            requireTotalPositive={false}
            tallyBanner={`CREW TOTAL SO FAR: ${formatCrewTally(viewItem)} — enter only NEW pieces`}
            scrapCodes={scrapCodes}
            quickAddCeiling={remainingOnOperation(viewItem)}
            fullNestQuantity={viewItem.component_quantity}
            busy={mutationsBlocked}
            onConfirm={(good, scrap, reason, codeId) => {
              setBadgeError(null);
              setView({ name: 'completeConfirm', operationId: viewItem.operation_id, good, scrap, reason, reasonCodeId: codeId });
            }}
            onCancel={() => setView({ name: 'job', operationId: viewItem.operation_id })}
          />
        )}

        {/* HOLD — reason grid + badge signature on one screen */}
        {view.name === 'hold' && viewItem && (
          <section aria-label="Hold job" className="mx-auto w-full max-w-2xl">
            <h2 className="text-3xl font-bold text-fd-ink">Hold job</h2>
            <p className="mt-1 font-mono text-lg text-fd-mute">{crewJobLabel(viewItem)}</p>
            <p className="mt-4 mb-2 text-lg font-semibold text-fd-amber">Why is this job stopping? — required</p>
            <KioskReasonGrid reasons={HOLD_REASONS} selected={holdReason} onSelect={setHoldReason} disabled={mutationsBlocked} tone="amber" />
            {holdReason ? (
              <BadgeScanPanel
                busy={busy}
                blocked={mutationsBlocked}
                offlineHintId={!online ? OFFLINE_HINT_ID : undefined}
                error={badgeError}
                idPrefix="crew-hold"
                prompt="Enter Employee ID to hold"
                onBadge={(id) => void handleHoldBadge(id)}
                onCancel={() => {
                  setHoldReason(null);
                  setView({ name: 'job', operationId: viewItem.operation_id });
                }}
              />
            ) : (
              <button
                type="button"
                onClick={() => setView({ name: 'job', operationId: viewItem.operation_id })}
                disabled={busy}
                className="mt-6 min-h-16 w-full rounded border border-fd-line bg-fd-sunken text-xl font-bold uppercase tracking-wide text-fd-body transition-colors hover:border-fd-line-bright disabled:opacity-40"
              >
                Cancel
              </button>
            )}
          </section>
        )}

        {/* STEPS — badge scan gates entry (records carry the badge identity) */}
        {view.name === 'stepsSign' && viewItem && (
          <section aria-label="Open process steps" className="mx-auto w-full max-w-2xl">
            <h2 className="text-3xl font-bold text-fd-ink">Enter Employee ID to open steps</h2>
            <p className="mt-1 font-mono text-lg text-fd-mute">{crewJobLabel(viewItem)}</p>
            <p className="mt-3 text-lg text-fd-body">
              Step records are made in your name — enter your Employee ID first.
            </p>
            <BadgeScanPanel
              busy={busy}
              blocked={mutationsBlocked}
              offlineHintId={!online ? OFFLINE_HINT_ID : undefined}
              error={badgeError}
              idPrefix="crew-steps"
              onBadge={(id) => void handleStepsBadge(id)}
              onCancel={() => setView({ name: 'job', operationId: view.operationId })}
            />
          </section>
        )}

        {/* DOCS — badge scan gates the drawing/nest viewer (operator-token reads) */}
        {view.name === 'docsSign' && viewItem && (
          <section aria-label="Open documents" className="mx-auto w-full max-w-2xl">
            <h2 className="text-3xl font-bold text-fd-ink">Enter Employee ID to view documents</h2>
            <p className="mt-1 font-mono text-lg text-fd-mute">{crewJobLabel(viewItem)}</p>
            <p className="mt-3 text-lg text-fd-body">
              Drawings and nests are controlled documents — enter your Employee ID to open them.
            </p>
            <BadgeScanPanel
              busy={busy}
              blocked={mutationsBlocked}
              offlineHintId={!online ? OFFLINE_HINT_ID : undefined}
              error={badgeError}
              idPrefix="crew-docs"
              prompt="Enter Employee ID to view"
              onBadge={(id) => void handleDocsBadge(id)}
              onCancel={() => setView({ name: 'job', operationId: view.operationId })}
            />
          </section>
        )}

        {/* STEPS — the shared panel bound to the badge-minted operator token */}
        {view.name === 'steps' && viewItem && (
          <KioskStepsPanel
            key={view.operator.token}
            operationId={view.operationId}
            jobLabel={crewJobLabel(viewItem)}
            transport={crewStepsTransport(view.operator.token)}
            blocked={mutationsBlocked}
            online={online}
            offlineHintId={!online ? OFFLINE_HINT_ID : undefined}
            recordingAs={view.operator.user.full_name}
            missing={view.missing ?? null}
            showToast={showToast}
            onBack={() => setView({ name: 'job', operationId: view.operationId })}
            onRecorded={bumpAndRefresh}
            onBusyChange={setBusy}
            onAuthExpired={(message) => {
              setBadgeError(message);
              setView({ name: 'stepsSign', operationId: view.operationId });
            }}
            onQualityHeld={(result) => {
              // The held op leaves the queue on the next refresh, so hand the
              // NCR number to a queue-independent view BEFORE refreshing.
              setView({ name: 'ncrFiled', result, jobLabel: crewJobLabel(viewItem) });
              void bumpAndRefresh();
            }}
          />
        )}

        {/* RESUME — badge signature lifts the hold (the station token cannot
            mutate, so the badge is what names the actor on the audit row). */}
        {view.name === 'resumeSign' && viewItem && (
          <section aria-label="Resume job" className="mx-auto w-full max-w-2xl">
            <h2 className="text-3xl font-bold text-fd-ink">Resume job</h2>
            <p className="mt-1 font-mono text-lg text-fd-mute">{crewJobLabel(viewItem)}</p>
            <BadgeScanPanel
              busy={busy}
              blocked={mutationsBlocked}
              offlineHintId={!online ? OFFLINE_HINT_ID : undefined}
              error={badgeError}
              idPrefix="crew-resume"
              prompt="Enter Employee ID to resume"
              onBadge={(id) => void handleResumeBadge(id)}
              onCancel={() => setView({ name: 'resumeConfirm', operationId: viewItem.operation_id })}
            />
          </section>
        )}

        {/* NCR FILED — one-tap OOT hold confirmation; Done follows the HOLD exit (board) */}
        {view.name === 'ncrFiled' && (
          <KioskNcrFiledScreen
            result={view.result}
            jobLabel={view.jobLabel}
            doneLabel="Back to board"
            onDone={resetToBoard}
          />
        )}

        {/* RESUMED, HOLD STILL OPEN — resume does not resolve the blocker. */}
        {view.name === 'blockerStillOpen' && (
          <KioskBlockerStillOpenScreen
            blockers={view.blockers}
            jobLabel={view.jobLabel}
            doneLabel="Back to board"
            startBlockedReason={view.startBlockedReason}
            workOrderStatus={view.workOrderStatus}
            onDone={resetToBoard}
          />
        )}

        {/* BADGE-FIRST — typed/scanned from the board */}
        {view.name === 'badgeFirst' && (
          <section aria-label="Enter Employee ID" className="mx-auto w-full max-w-2xl">
            <h2 className="text-3xl font-bold text-fd-ink">Enter Employee ID</h2>
            <p className="mt-1 text-lg text-fd-body">See your open jobs, then join or leave from here.</p>
            <BadgeScanPanel
              busy={busy}
              blocked={mutationsBlocked}
              offlineHintId={!online ? OFFLINE_HINT_ID : undefined}
              error={badgeError}
              idPrefix="crew-badgefirst"
              onBadge={(id) => void handleBoardBadge(id)}
              onCancel={resetToBoard}
            />
          </section>
        )}

        {/* OPERATOR SHEET — badge-first: their open entries + joinable jobs */}
        {view.name === 'operatorSheet' && (
          <section aria-label="Your jobs" className="mx-auto w-full max-w-3xl">
            <h2 className="text-3xl font-bold text-fd-ink">{view.operator.user.full_name}</h2>
            <p className="mt-1 text-lg text-fd-mute">
              Employee ID {view.operator.user.employee_id || '—'} · actions below are recorded in your name
            </p>

            {clockPromptState.prompts.length > 0 && (
              <div className="mt-4 overflow-hidden rounded border border-fd-line" data-testid="crew-clock-prompts">
                <ClockPromptBanner
                  variant="kiosk"
                  prompts={clockPromptState.prompts}
                  onAnswer={(timeEntryId, answer) => {
                    void clockPromptState.answer(timeEntryId, answer);
                  }}
                  isPending={clockPromptState.isPending}
                  canClockOut={(prompt) => view.openJobs.some((job) => job.time_entry_id === prompt.time_entry_id)}
                  onClockOut={(prompt) => {
                    const job = view.openJobs.find((j) => j.time_entry_id === prompt.time_entry_id);
                    if (job) openLeaveFor(view.operator, job);
                  }}
                />
              </div>
            )}

            <div className="mt-5">
              <p className="mb-2 font-mono text-xs font-bold uppercase tracking-[0.25em] text-fd-mute">
                Your open jobs · {view.openJobs.length}
              </p>
              {view.openJobs.length === 0 ? (
                <p className="rounded border border-fd-line bg-fd-sunken px-4 py-3 text-lg text-fd-mute">
                  You are not clocked in anywhere.
                </p>
              ) : (
                <ul className="space-y-2">
                  {view.openJobs.map((job) => (
                    <li key={job.time_entry_id}>
                      <button
                        type="button"
                        disabled={mutationsBlocked}
                        aria-describedby={!online ? OFFLINE_HINT_ID : undefined}
                        onClick={() => openLeaveFor(view.operator, job)}
                        className="flex w-full items-center justify-between gap-4 rounded border border-fd-green/50 bg-fd-green/10 px-5 py-4 text-left transition-colors hover:bg-fd-green/20 disabled:cursor-not-allowed disabled:opacity-40"
                      >
                        <span className="min-w-0">
                          <span className="block font-mono text-2xl font-bold text-fd-ink">
                            {job.work_order_number || '—'}
                          </span>
                          <span className="block truncate text-lg text-fd-body">
                            {job.operation_name || 'Operation'}
                            {job.work_center_name ? ` · ${job.work_center_name}` : ''}
                          </span>
                        </span>
                        <span className="shrink-0 text-right">
                          {job.clock_in && (
                            <span className="block font-mono text-xl font-bold tabular-nums text-fd-green">
                              {formatElapsed(job.clock_in, skewedNowMs)}
                            </span>
                          )}
                          <span className="block text-sm font-bold uppercase tracking-wider text-fd-green">
                            Tap to clock out
                          </span>
                        </span>
                      </button>
                    </li>
                  ))}
                </ul>
              )}
            </div>

            {view.suggestions && view.suggestions.length > 0 && (
              <div className="mt-6" data-testid="crew-my-suggestions">
                <p className="mb-2 font-mono text-xs font-bold uppercase tracking-[0.25em] text-fd-mute">
                  Your suggestions · {view.suggestions.length}
                </p>
                {/* Response text appears only when the badge was minted with a floor PIN: the
                    server withholds it otherwise (owner decision Q1), and the list then says
                    where it can be read. Never the description. */}
                <KioskMySuggestionsList
                  items={view.suggestions}
                  withheldMessage={RESPONSE_WITHHELD_CREW}
                />
              </div>
            )}

            <div className="mt-6">
              <p className="mb-2 font-mono text-xs font-bold uppercase tracking-[0.25em] text-fd-mute">
                Join a job at this station
              </p>
              {/* `queue` only — never `held`. A held operation is not joinable:
                  the server refuses the clock-in, and offering it here would put
                  back the "tap it and get a refusal" hole the ON HOLD section
                  exists to close. Resume it from the board first. The server
                  keeps held rows off `queue`, so this holds by construction —
                  but the invariant is worth stating where it could be broken. */}
              {queue.filter((q) => !(q.roster || []).some((r) => r.user_id === view.operator.user.id))
                .length === 0 ? (
                <p className="rounded border border-fd-line bg-fd-sunken px-4 py-3 text-lg text-fd-mute">
                  No other jobs to join here.
                </p>
              ) : (
                <ul className="space-y-2">
                  {queue
                    .filter((q) => !(q.roster || []).some((r) => r.user_id === view.operator.user.id))
                    .map((item) => {
                      // A WORK-ORDER refusal (not released / on hold) stays on
                      // `queue` — unlike an operation hold — so the row is listed
                      // with the server's reason but cannot be tapped: JOIN would
                      // only come back 409 with that same text.
                      const startBlockedReason = item.start_blocked_reason || null;
                      const reasonId = `crew-join-blocked-${item.operation_id}`;
                      return (
                      <li key={item.operation_id}>
                        <button
                          type="button"
                          disabled={mutationsBlocked || startBlockedReason !== null}
                          aria-describedby={
                            !online ? OFFLINE_HINT_ID : startBlockedReason ? reasonId : undefined
                          }
                          data-testid={`crew-join-row-${item.operation_id}`}
                          onClick={async () => {
                            setBusy(true);
                            try {
                              await joinJob(view.operator, item, 'run');
                            } catch (err) {
                              showToast('error', kioskErrorMessage(err, 'Could not clock in. Try again.'));
                            } finally {
                              setBusy(false);
                            }
                          }}
                          className="flex w-full items-center justify-between gap-4 rounded border border-fd-line-bright bg-fd-raised px-5 py-4 text-left transition-colors hover:bg-fd-panel disabled:cursor-not-allowed disabled:opacity-40"
                        >
                          <span className="min-w-0">
                            <span className="block font-mono text-2xl font-bold text-fd-ink">
                              {item.work_order_number}
                            </span>
                            <span className="block truncate text-lg text-fd-body">
                              {formatOperationLabel(item.operation_number)} ·{' '}
                              {item.operation_name || 'Operation'}
                            </span>
                            {startBlockedReason && (
                              <span id={reasonId} className="mt-1 block text-base text-fd-amber">
                                {startBlockedReason}
                              </span>
                            )}
                          </span>
                          {startBlockedReason ? (
                            <span className="shrink-0 text-sm font-bold uppercase tracking-wider text-fd-amber">
                              {startBlockedLabel(item.work_order_status)}
                            </span>
                          ) : (
                            <span className="shrink-0 text-sm font-bold uppercase tracking-wider text-fd-blue">
                              Tap to join (run)
                            </span>
                          )}
                        </button>
                      </li>
                      );
                    })}
                </ul>
              )}
            </div>

            <button
              type="button"
              onClick={resetToBoard}
              disabled={busy}
              className="mt-6 flex min-h-16 w-full items-center justify-center gap-2 rounded border border-fd-line bg-fd-sunken text-xl font-bold uppercase tracking-wide text-fd-body transition-colors hover:border-fd-line-bright disabled:opacity-40"
            >
              <ArrowLeftCircleIcon className="h-7 w-7" aria-hidden="true" />
              Done
            </button>
          </section>
        )}
      </main>
      )}

      {/* SUGGEST — text, then the badge that signs it (Unit Change Log PR 5a). */}
      {view.name === 'suggest' && viewItem && (
        <KioskSuggestModal
          jobLabel={crewJobLabel(viewItem)}
          busy={busy}
          online={online}
          offlineHintId={OFFLINE_HINT_ID}
          error={badgeError}
          onCancel={() => {
            setBadgeError(null);
            suggestPhotoRef.current = null;
            setView({ name: 'job', operationId: viewItem.operation_id });
          }}
          onBadge={(id, payload, photo) => void handleSuggestBadge(id, payload, photo)}
        />
      )}

      {/* COMPLETE confirm — crew-wide, badge-signed, roster re-derived live. */}
      {view.name === 'completeConfirm' && viewItem && (
        <KioskCompleteConfirmModal
          open
          jobLabel={crewJobLabel(viewItem)}
          roster={viewItem.roster || []}
          nowMs={skewedNowMs}
          pendingGood={view.good}
          pendingScrap={view.scrap}
          // Straight off the station-authed queue poll — no new fetch and no
          // operator token. The crew station is path-fenced to shop-floor, so
          // the office tie API (/work-orders/...) is never reachable from here.
          materialTies={viewItem.material_ties}
          operationScrapped={viewItem.quantity_scrapped}
          quantityCompleteSoFar={viewItem.quantity_complete}
          workOrderNumber={viewItem.work_order_number}
          busy={mutationsBlocked}
          error={badgeError}
          onCancel={() => {
            setBadgeError(null);
            setView({ name: 'job', operationId: viewItem.operation_id });
          }}
          onBadge={(id) => void handleCompleteBadge(id)}
        />
      )}

      {/* RESUME confirm — restates the job and warns the hold stays recorded,
          then hands off to the badge signature (the station token cannot
          mutate). Two steps rather than a badge-in-modal like COMPLETE above:
          a keypad inside the overlay pushes its own bottom row under the fold
          at 768x1024, and the full-screen BadgeScanPanel is already sized for
          both tablet orientations. */}
      {view.name === 'resumeConfirm' && viewItem && (
        <KioskResumeConfirmModal
          item={viewItem}
          busy={busy}
          online={online}
          offlineHintId={OFFLINE_HINT_ID}
          confirmLabel="Continue — enter Employee ID"
          onCancel={resetToBoard}
          onConfirm={() => {
            setBadgeError(null);
            setView({ name: 'resumeSign', operationId: viewItem.operation_id });
          }}
        />
      )}
    </div>
  );
}

// ---------------------------------------------------------------------------
// Badge-signature panel: window-level scan capture + keypad fallback. Only one
// instance is mounted at a time (views are exclusive), so it always owns the
// scanner while visible.
// ---------------------------------------------------------------------------

interface BadgeScanPanelProps {
  busy: boolean;
  /** busy || offline — hard-disables submission (scan or button). */
  blocked: boolean;
  /** id of the offline banner for aria-describedby, when offline. */
  offlineHintId?: string;
  error: string | null;
  idPrefix: string;
  prompt?: string;
  onBadge: (badgeId: string) => void;
  onCancel: () => void;
}

function BadgeScanPanel({
  busy,
  blocked,
  offlineHintId,
  error,
  idPrefix,
  prompt = 'Enter Employee ID',
  onBadge,
  onCancel,
}: BadgeScanPanelProps) {
  const [badge, setBadge] = useState('');

  const submit = useCallback(
    (raw: string) => {
      const id = raw.trim();
      if (!id || blocked) return;
      setBadge('');
      onBadge(id);
    },
    [blocked, onBadge]
  );

  useBadgeCapture({
    enabled: !blocked,
    value: badge,
    onValueChange: setBadge,
    onSubmit: submit,
  });

  return (
    <div className="mt-5">
      <p className="text-center font-mono text-sm font-bold uppercase tracking-[0.25em] text-fd-mute">{prompt}</p>

      <div
        data-testid={`${idPrefix}-badge-display`}
        className="mt-2 flex min-h-16 items-center justify-center rounded border border-fd-line-bright bg-fd-sunken px-4"
      >
        {badge ? (
          <span className="font-mono text-3xl font-semibold tracking-[0.2em] text-fd-ink">{badge}</span>
        ) : (
          <span className="flex items-center gap-3 text-fd-faint">
            <IdentificationIcon className="h-7 w-7" aria-hidden="true" />
            <span className="text-lg">{busy ? 'Working…' : 'Waiting for Employee ID…'}</span>
          </span>
        )}
      </div>

      {error && (
        <div
          role="alert"
          className="mt-3 w-full rounded border border-fd-red bg-fd-red/10 px-4 py-3 text-center text-xl font-semibold text-fd-red"
        >
          {error}
        </div>
      )}

      <div className="mt-3">
        <KioskKeypad value={badge} onChange={setBadge} maxLength={32} disabled={blocked} idPrefix={`${idPrefix}-key`} />
      </div>

      <div className="mt-4 grid grid-cols-2 gap-3">
        <button
          type="button"
          onClick={onCancel}
          disabled={busy}
          className="min-h-16 rounded border border-fd-line bg-fd-sunken text-xl font-bold uppercase tracking-wide text-fd-body transition-colors hover:border-fd-line-bright disabled:opacity-40"
        >
          Cancel
        </button>
        <button
          type="button"
          onClick={() => submit(badge)}
          disabled={blocked || !badge.trim()}
          aria-describedby={offlineHintId}
          className="min-h-16 rounded border border-fd-green bg-fd-green/15 text-xl font-bold uppercase tracking-wide text-fd-green transition-colors hover:bg-fd-green/25 disabled:cursor-not-allowed disabled:opacity-40"
        >
          {busy ? 'Working…' : 'Confirm'}
        </button>
      </div>
    </div>
  );
}
