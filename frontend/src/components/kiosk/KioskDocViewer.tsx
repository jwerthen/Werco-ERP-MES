import React, { useCallback, useEffect, useRef, useState } from 'react';
import { ArrowLeftIcon } from '@heroicons/react/24/outline';
import { formatCentralDate } from '../../utils/centralTime';
import type { OperationCriticalDim, OperationDocumentsResponse } from '../../types';
import { kioskErrorMessage } from './kioskConstants';
import NestRevisionChip from '../laser/NestRevisionChip';
import { KioskChangeList, changeFlags } from './KioskChangedChip';
import InlinePdfViewer from '../ui/InlinePdfViewer';

/**
 * Transport seam (the StepsTransport pattern) so BOTH kiosks share one viewer:
 *  - OperatorKiosk binds api.getOperationDocuments / api.fetchShopFloorDocumentBlob
 *    (logged-in session; the /kiosk interceptor guard means a dead session
 *    rejects instead of navigating).
 *  - CrewStationKiosk binds kioskStationClient with a badge-minted operator
 *    token. Neither transport EVER navigates — errors render inline here.
 */
export interface KioskDocTransport {
  fetchOperationDocuments(operationId: number): Promise<OperationDocumentsResponse>;
  /** Resolves the document PDF to an object URL. The viewer revokes it. */
  fetchDocumentBlob(documentId: number): Promise<string>;
}

export type KioskDocTab = 'drawing' | 'nest';

interface KioskDocViewerProps {
  operationId: number;
  initialTab: KioskDocTab;
  transport: KioskDocTransport;
  onBack: () => void;
  /** Crew override for 401-ish failures ("Employee ID session expired — enter it again to view"). */
  sessionExpiredMessage?: string;
}

const GENERIC_ERROR = 'Could not load the document.';
// The document routes answer 404 for a document this operator may not view (restricted or
// export-controlled), never 403, so the viewer cannot tell that from "removed" and says neither.
const DOCUMENT_NOT_AVAILABLE = 'This document is not available.';

function errorStatus(err: unknown): unknown {
  return (err as { status?: unknown })?.status ?? (err as { response?: { status?: unknown } })?.response?.status;
}

function isAuthExpiry(err: unknown): boolean {
  return errorStatus(err) === 401;
}

/** "0.498 – 0.502 in" / "≥ 0.498 in" / "0.5 in" — honest limits from SPC fields. */
function dimSpec(dim: OperationCriticalDim): string {
  const unit = dim.unit_of_measure ? ` ${dim.unit_of_measure}` : '';
  if (dim.lsl != null && dim.usl != null) return `${dim.lsl} – ${dim.usl}${unit}`;
  if (dim.lsl != null) return `≥ ${dim.lsl}${unit}`;
  if (dim.usl != null) return `≤ ${dim.usl}${unit}`;
  if (dim.nominal != null) return `${dim.nominal}${unit}`;
  return '—';
}

/** The "changed" marker inside a document tab — the change list itself sits in the right rail. */
function ChangedTabMarker() {
  return (
    <span
      data-testid="kiosk-viewer-tab-changed"
      className="ml-2 rounded-[2px] border border-fd-cyan/60 bg-fd-cyan/10 px-1 py-px text-[9px] font-bold text-fd-cyan"
    >
      Changed
    </span>
  );
}

/**
 * Full-screen drawing / nest viewer (Foundry 1h). Renders the released part
 * drawing and/or the live nest PDF through the in-app canvas viewer (every
 * page, fit width, zoom, pager). The DOCUMENT / CRITICAL DIMS right rail stays
 * (no ECO, no invented material — decision 3). All failures render INLINE;
 * the component never navigates and never hands the PDF to a browser plugin.
 */
export default function KioskDocViewer({
  operationId,
  initialTab,
  transport,
  onBack,
  sessionExpiredMessage,
}: KioskDocViewerProps) {
  const transportRef = useRef(transport);
  transportRef.current = transport;

  const [docs, setDocs] = useState<OperationDocumentsResponse | null>(null);
  const [docsError, setDocsError] = useState<string | null>(null);
  const [docsLoading, setDocsLoading] = useState(true);
  const [tab, setTab] = useState<KioskDocTab>(initialTab);

  const [blobUrl, setBlobUrl] = useState<string | null>(null);
  const [blobError, setBlobError] = useState<string | null>(null);
  /** Bumped by the retry button to re-run a failed blob fetch. */
  const [blobAttempt, setBlobAttempt] = useState(0);
  // Object URLs by document id — revoked in one sweep on unmount/op change.
  const blobCacheRef = useRef<Map<number, string>>(new Map());

  const errorFor = useCallback(
    (err: unknown) => (isAuthExpiry(err) && sessionExpiredMessage ? sessionExpiredMessage : kioskErrorMessage(err, GENERIC_ERROR)),
    [sessionExpiredMessage]
  );
  /** True when the open document's PDF answered 404: not available, so no Retry. */
  const [blobNotAvailable, setBlobNotAvailable] = useState(false);

  // --- Discovery read ---------------------------------------------------------
  const loadDocs = useCallback(async () => {
    setDocsLoading(true);
    setDocsError(null);
    try {
      const res = await transportRef.current.fetchOperationDocuments(operationId);
      setDocs(res);
    } catch (err) {
      setDocsError(errorFor(err));
    } finally {
      setDocsLoading(false);
    }
  }, [operationId, errorFor]);

  useEffect(() => {
    setDocs(null);
    setTab(initialTab);
    void loadDocs();
    const cache = blobCacheRef.current;
    return () => {
      cache.forEach((url) => window.URL.revokeObjectURL(url));
      cache.clear();
    };
    // initialTab is deliberately NOT a dependency — it is the OPENING tab only,
    // and re-running on its change would reset the operator's in-viewer choice.
  }, [operationId, loadDocs]);

  const hasDrawing = docs?.drawing != null;
  const hasNestDoc = docs?.nest?.document_id != null;

  // Settle onto a tab that actually exists once discovery lands.
  useEffect(() => {
    if (!docs) return;
    if (tab === 'nest' && !hasNestDoc && hasDrawing) setTab('drawing');
    if (tab === 'drawing' && !hasDrawing && hasNestDoc) setTab('nest');
  }, [docs, tab, hasDrawing, hasNestDoc]);

  const currentDocumentId = tab === 'drawing' ? (docs?.drawing?.document_id ?? null) : (docs?.nest?.document_id ?? null);

  // --- Blob fetch (cached per document id) ------------------------------------
  useEffect(() => {
    setBlobNotAvailable(false);
    if (currentDocumentId == null) {
      setBlobUrl(null);
      return undefined;
    }
    let cancelled = false;
    const cached = blobCacheRef.current.get(currentDocumentId);
    if (cached) {
      setBlobUrl(cached);
      setBlobError(null);
      return undefined;
    }
    setBlobUrl(null);
    setBlobError(null);
    (async () => {
      try {
        const url = await transportRef.current.fetchDocumentBlob(currentDocumentId);
        if (cancelled) {
          window.URL.revokeObjectURL(url);
          return;
        }
        blobCacheRef.current.set(currentDocumentId, url);
        setBlobUrl(url);
      } catch (err) {
        if (cancelled) return;
        if (errorStatus(err) === 404) setBlobNotAvailable(true);
        else setBlobError(errorFor(err));
      }
    })();
    return () => {
      cancelled = true;
    };
  }, [currentDocumentId, errorFor, blobAttempt]);

  const partNumber = docs?.part?.part_number ?? null;
  const revision = docs?.part?.revision ?? docs?.drawing?.revision ?? null;
  const rawNestLabel = docs?.nest ? docs.nest.nest_name || docs.nest.cnc_number || 'Nest' : null;
  // Nest names commonly already start with "NEST" (e.g. "NEST 2231-A") — strip
  // it so the tab / open-nest button never read "NEST NEST 2231-A".
  const nestLabel = rawNestLabel ? rawNestLabel.replace(/^nest\s+/i, '') : rawNestLabel;
  const criticalDims = docs?.critical_dims ?? [];
  const noDocuments = docs != null && !hasDrawing && !hasNestDoc;
  // Unverified engineering changes (PR 5b): unit / component changes belong on the drawing, nest
  // changes on the nest. A change whose tab has no document shows on whichever tab is open.
  const drawingChanges = changeFlags(docs?.changes?.drawing);
  const nestChanges = changeFlags(docs?.changes?.nest);
  const railChanges =
    tab === 'drawing'
      ? [...drawingChanges, ...(hasNestDoc ? [] : nestChanges)]
      : [...nestChanges, ...(hasDrawing ? [] : drawingChanges)];

  const barButton =
    'inline-flex h-12 min-w-12 items-center gap-2 rounded-[3px] border border-fd-line px-3.5 font-mono text-xs font-semibold uppercase tracking-[0.08em] text-fd-body transition-transform duration-150 ease-out active:scale-[0.98] disabled:opacity-40';
  const pdfFileName =
    (tab === 'drawing' ? docs?.drawing?.file_name : docs?.nest?.file_name) || 'document.pdf';

  return (
    // Height-capped (not min-h): the canvas pans inside its own overflow area
    // so the rail's pinned button and the watermark stay on-screen.
    <div className="flex h-screen flex-col overflow-hidden bg-fd-canvas" data-testid="kiosk-doc-viewer">
      {/* Top bar */}
      <div className="flex min-h-16 shrink-0 flex-wrap items-center gap-3 border-b border-fd-line bg-fd-panel px-4 py-2">
        <button type="button" onClick={onBack} className={barButton} data-testid="kiosk-viewer-back">
          <ArrowLeftIcon className="h-[15px] w-[15px]" aria-hidden="true" />
          Back
        </button>
        <span className="font-mono text-sm font-bold uppercase text-fd-ink">
          {partNumber || docs?.nest?.cnc_number || '—'}
          {revision ? <span className="font-normal text-fd-mute"> Rev {revision}</span> : null}
        </span>
        {(hasDrawing || hasNestDoc) && (
          <div className="flex overflow-hidden rounded-[3px] border border-fd-line" role="tablist" aria-label="Document">
            {hasDrawing && (
              <button
                type="button"
                role="tab"
                aria-selected={tab === 'drawing'}
                data-testid="kiosk-viewer-tab-drawing"
                onClick={() => setTab('drawing')}
                className={`flex h-12 items-center px-4 font-mono text-[11px] uppercase tracking-[0.08em] transition-colors duration-150 ease-out ${
                  tab === 'drawing'
                    ? 'bg-fd-blue/12 font-bold text-fd-blue shadow-[inset_0_-2px_0_var(--fd-blue)]'
                    : 'font-semibold text-fd-mute'
                }`}
              >
                Drawing
                {drawingChanges.length > 0 && <ChangedTabMarker />}
              </button>
            )}
            {hasDrawing && hasNestDoc && <div className="w-px bg-fd-line" aria-hidden="true" />}
            {hasNestDoc && (
              <button
                type="button"
                role="tab"
                aria-selected={tab === 'nest'}
                data-testid="kiosk-viewer-tab-nest"
                onClick={() => setTab('nest')}
                className={`flex h-12 items-center px-4 font-mono text-[11px] uppercase tracking-[0.08em] transition-colors duration-150 ease-out ${
                  tab === 'nest'
                    ? 'bg-fd-blue/12 font-bold text-fd-blue shadow-[inset_0_-2px_0_var(--fd-blue)]'
                    : 'font-semibold text-fd-mute'
                }`}
              >
                Nest {nestLabel}
                {nestChanges.length > 0 && <ChangedTabMarker />}
              </button>
            )}
          </div>
        )}
      </div>

      {/* Body */}
      <div className="flex min-h-0 flex-1 flex-col min-[1100px]:flex-row">
        {/* Viewer area */}
        <div className="relative min-h-[320px] flex-1 overflow-hidden bg-fd-sunken [background-image:linear-gradient(rgba(36,48,68,0.14)_1px,transparent_1px),linear-gradient(90deg,rgba(36,48,68,0.14)_1px,transparent_1px)] [background-size:28px_28px]">
          {docsLoading ? (
            <p className="flex h-full items-center justify-center py-16 font-mono text-sm uppercase tracking-[0.14em] text-fd-mute">
              Loading document…
            </p>
          ) : docsError ? (
            <div role="alert" className="flex h-full flex-col items-center justify-center gap-4 px-6 py-16 text-center">
              <p className="text-xl font-semibold text-fd-red">{docsError}</p>
              <button type="button" onClick={() => void loadDocs()} className={barButton}>
                Retry
              </button>
            </div>
          ) : noDocuments ? (
            <p className="flex h-full items-center justify-center px-6 py-16 text-center text-xl text-fd-mute">
              No released drawing or nest PDF is available for this operation.
            </p>
          ) : blobNotAvailable ? (
            <p role="status" className="flex h-full items-center justify-center px-6 py-16 text-center text-xl text-fd-mute">
              {DOCUMENT_NOT_AVAILABLE}
            </p>
          ) : blobError ? (
            <div role="alert" className="flex h-full flex-col items-center justify-center gap-4 px-6 py-16 text-center">
              <p className="text-xl font-semibold text-fd-red">{blobError}</p>
              <button type="button" onClick={() => setBlobAttempt((n) => n + 1)} className={barButton}>
                Retry
              </button>
            </div>
          ) : !blobUrl ? (
            <p className="flex h-full items-center justify-center py-16 font-mono text-sm uppercase tracking-[0.14em] text-fd-mute">
              Loading PDF…
            </p>
          ) : (
            <InlinePdfViewer
              url={blobUrl}
              title={tab === 'drawing' ? 'Drawing PDF' : 'Nest PDF'}
              fileName={pdfFileName}
              className="absolute inset-0"
            />
          )}
          <p className="pointer-events-none absolute bottom-3.5 left-4 font-mono text-[10px] uppercase tracking-[0.12em] text-fd-faint">
            Controlled copy · uncontrolled if printed · ITAR
          </p>
        </div>

        {/* Right rail */}
        <div className="flex w-full shrink-0 flex-col gap-3 border-t border-fd-line bg-fd-panel p-4 min-[1100px]:w-[280px] min-[1100px]:border-l min-[1100px]:border-t-0">
          <p className="font-mono text-[10px] uppercase tracking-[0.16em] text-fd-mute">Document</p>
          <dl className="flex flex-col gap-2 font-mono text-xs">
            <div className="flex justify-between gap-3">
              <dt className="uppercase text-fd-mute">Part</dt>
              <dd className="font-semibold text-fd-ink">{partNumber || '—'}</dd>
            </div>
            <div className="flex justify-between gap-3">
              <dt className="uppercase text-fd-mute">Rev</dt>
              <dd className="font-semibold text-fd-ink">{revision || '—'}</dd>
            </div>
            {docs?.drawing?.released_at && (
              <div className="flex justify-between gap-3">
                <dt className="uppercase text-fd-mute">Released</dt>
                <dd className="text-fd-ink">{formatCentralDate(docs.drawing.released_at)}</dd>
              </div>
            )}
            {docs?.material && (
              <div className="flex justify-between gap-3">
                <dt className="uppercase text-fd-mute">Material</dt>
                <dd className="text-fd-ink">{docs.material}</dd>
              </div>
            )}
            {docs?.nest?.cnc_number && (
              <div className="flex justify-between gap-3">
                <dt className="uppercase text-fd-mute">CNC#</dt>
                <dd className="flex items-center gap-1.5 text-fd-ink">
                  {docs.nest.cnc_number}
                  <NestRevisionChip revision={docs.nest.revision} />
                </dd>
              </div>
            )}
          </dl>

          {criticalDims.length > 0 && (
            <>
              <div className="h-px bg-fd-line" aria-hidden="true" />
              <p className="font-mono text-[10px] uppercase tracking-[0.16em] text-fd-mute">Critical dims</p>
              <ul className="flex flex-col gap-2 font-mono text-xs">
                {criticalDims.map((dim) => (
                  <li key={dim.id} className="flex justify-between gap-3">
                    <span className="min-w-0 truncate text-fd-body">{dim.name}</span>
                    <span className="shrink-0 text-fd-cyan">{dimSpec(dim)}</span>
                  </li>
                ))}
              </ul>
            </>
          )}

          {railChanges.length > 0 && (
            <KioskChangeList
              changes={railChanges}
              hint="Ask a Supervisor or Quality to verify it on this unit."
              className="mt-1"
            />
          )}

          <div className="flex-1" />
          {hasDrawing && hasNestDoc && (
            <button
              type="button"
              data-testid="kiosk-viewer-open-other"
              onClick={() => setTab(tab === 'drawing' ? 'nest' : 'drawing')}
              className="h-[52px] rounded-[3px] border border-fd-blue/40 bg-fd-blue/10 font-mono text-xs font-bold uppercase tracking-[0.08em] text-fd-blue transition-transform duration-150 ease-out active:scale-[0.98]"
            >
              {tab === 'drawing' ? `Open nest ${nestLabel}` : 'Open drawing'}
            </button>
          )}
        </div>
      </div>
    </div>
  );
}
