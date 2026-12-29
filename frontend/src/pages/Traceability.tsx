import React, { useEffect, useRef, useState } from 'react';
import { Link, useSearchParams } from 'react-router-dom';
import api from '../services/api';
import { ErrorState } from '../components/ui';
import { PageHeader } from '../components/ui/PageHeader';
import MockRecallPanel from '../components/traceability/MockRecallPanel';
import type { RecallQueryType } from '../types/genealogyRecall';
import { CertificateDownload } from '../components/receiving/ReceiptCertificateField';
import { usePermissions } from '../hooks/usePermissions';
import { canAccessPath } from '../utils/routeAccess';
import { formatCentralDate, formatCentralDateTime } from '../utils/centralTime';
import type { TraceHistoryItem, TraceSearchResult } from '../types/traceability';
import {
  MagnifyingGlassIcon,
  DocumentMagnifyingGlassIcon,
  CubeIcon,
  TruckIcon,
  ClipboardDocumentListIcon,
  ExclamationTriangleIcon,
  CheckCircleIcon,
  ArrowRightIcon,
} from '@heroicons/react/24/outline';

interface LotHistoryItem extends TraceHistoryItem {
  description: string;
}

/**
 * What the page renders: a lot trace, or a serial trace normalized onto the same
 * shape (a serial trace carries no supplier, PO, heat or certificate document).
 */
interface LotTrace {
  lot_number?: string | null;
  serial_number?: string | null;
  part_id?: number | null;
  part_number?: string | null;
  part_name?: string | null;
  supplier_name?: string | null;
  po_number?: string | null;
  received_date?: string | null;
  cert_number?: string | null;
  heat_lot?: string | null;
  certificate_document_id?: number | null;
  current_quantity: number;
  current_location?: string | null;
  status: string;
  work_orders_used: string[];
  shipments: string[];
  ncrs: string[];
  history: LotHistoryItem[];
}

/** Either API response, before the page fills the lists it may leave out. */
type TraceSource = Omit<LotTrace, 'current_quantity' | 'work_orders_used' | 'shipments' | 'ncrs' | 'history'> & {
  current_quantity?: number;
  work_orders_used?: string[];
  shipments?: string[];
  ncrs?: string[];
  history?: TraceHistoryItem[];
};

type SearchResult = Pick<TraceSearchResult, 'type' | 'number'> & Partial<TraceSearchResult>;

/** A `received` history event's details carry the receipt's heat / cert as plain strings. */
const detailText = (details: TraceHistoryItem['details'], key: string): string | null => {
  const value = details?.[key];
  return typeof value === 'string' && value.trim() ? value : null;
};

function HeatCertLine({ details }: { details: TraceHistoryItem['details'] }) {
  const parts = [
    detailText(details, 'heat_number') && `Heat ${detailText(details, 'heat_number')}`,
    detailText(details, 'cert_number') && `Cert ${detailText(details, 'cert_number')}`,
  ].filter(Boolean);
  if (parts.length === 0) return null;
  return <p className="text-xs text-slate-400 mt-1 font-mono truncate">{parts.join(' · ')}</p>;
}

const eventTypeIcons: Record<string, React.ReactNode> = {
  received: <TruckIcon className="h-4 w-4 text-fd-green" />,
  receive: <TruckIcon className="h-4 w-4 text-fd-green" />,
  issue: <ArrowRightIcon className="h-4 w-4 text-fd-blue" />,
  transfer: <ArrowRightIcon className="h-4 w-4 text-fd-cyan" />,
  adjust: <ClipboardDocumentListIcon className="h-4 w-4 text-fd-amber" />,
  scrap: <ExclamationTriangleIcon className="h-4 w-4 text-fd-red" />,
  ncr: <ExclamationTriangleIcon className="h-4 w-4 text-fd-amber" />,
  ship: <TruckIcon className="h-4 w-4 text-fd-blue" />,
};

export default function Traceability() {
  const [searchParams, setSearchParams] = useSearchParams();
  const [searchQuery, setSearchQuery] = useState(searchParams.get('q') || '');
  const [searchResults, setSearchResults] = useState<SearchResult[]>([]);
  const [lotTrace, setLotTrace] = useState<LotTrace | null>(null);
  const [loading, setLoading] = useState(false);
  const [error, setError] = useState('');
  const [searched, setSearched] = useState(false);
  const [showMockRecall, setShowMockRecall] = useState(false);
  const [recallSeed, setRecallSeed] = useState<{ type: RecallQueryType; value: string }>({
    type: 'heat',
    value: '',
  });
  const requestId = useRef(0);
  const [retry, setRetry] = useState(0);
  const { can } = usePermissions();
  const canOpenDocuments = canAccessPath('/documents', can);
  const query = searchParams.get('q') || '';
  const selectedNumber = searchParams.get('number');
  const selectedType = searchParams.get('type') || 'lot';
  useEffect(() => {
    setSearchQuery(query);
    const id = ++requestId.current;
    if (!query && !selectedNumber) {
      setSearched(false);
      setLotTrace(null);
      setSearchResults([]);
      return;
    }
    setLoading(true);
    setError('');
    setLotTrace(null);
    setSearched(true);
    const run = async () => {
      const results: SearchResult[] = query ? await api.searchLots(query) : [];
      if (id !== requestId.current) return;
      setSearchResults(results);
      const result: SearchResult | null = selectedNumber
        ? { number: selectedNumber, type: selectedType === 'serial' ? 'serial' : 'lot' }
        : results.length === 1
          ? results[0]
          : null;
      if (result) {
        const trace: TraceSource =
          result.type === 'serial' ? await api.traceSerial(result.number) : await api.traceLot(result.number);
        if (id !== requestId.current) return;
        setLotTrace({
          ...trace,
          current_quantity: trace.current_quantity ?? (result.type === 'serial' ? 1 : 0),
          work_orders_used: trace.work_orders_used || [],
          shipments: trace.shipments || [],
          ncrs: trace.ncrs || [],
          history: (trace.history || []).map(item => ({
            ...item,
            description: item.description || item.event_type.replace(/_/g, ' '),
          })),
        });
      }
    };
    run()
      .catch(err => {
        if (id === requestId.current) setError(err.response?.data?.detail || 'Failed to load traceability');
      })
      .finally(() => {
        if (id === requestId.current) setLoading(false);
      });
    return () => {
      requestId.current++;
    };
  }, [query, selectedNumber, selectedType, retry]);
  const handleSearch = () => {
    if (!searchQuery.trim()) return;
    const next = new URLSearchParams(searchParams);
    next.set('q', searchQuery.trim());
    next.delete('number');
    next.delete('type');
    if (next.toString() === searchParams.toString()) setRetry(n => n + 1);
    else setSearchParams(next);
  };
  const loadLotTrace = (result: SearchResult) => {
    const next = new URLSearchParams(searchParams);
    next.set('number', result.number);
    next.set('type', result.type);
    setSearchParams(next);
  };
  const handleKeyDown = (e: React.KeyboardEvent) => {
    if (e.key === 'Enter') handleSearch();
  };
  const relatedLink = (kind: string, number: string) =>
    kind === 'workOrder'
      ? `/work-orders?search=${encodeURIComponent(number)}`
      : kind === 'shipment'
        ? `/warehouse?tab=shipping&shippingSearch=${encodeURIComponent(number)}`
        : kind === 'ncr'
          ? `/quality?tab=ncr&search=${encodeURIComponent(number)}`
          : `/purchasing?search=${encodeURIComponent(number)}`;

  return (
    <div className="space-y-4">
      <PageHeader
        title="Lot / Serial Traceability"
        description="AS9100D lot, serial, and cert tracking across the full production lifecycle — receiving through shipment."
        actions={
          <button
            type="button"
            onClick={() => {
              if (!showMockRecall && lotTrace) {
                if (lotTrace.heat_lot) setRecallSeed({ type: 'heat', value: lotTrace.heat_lot });
                else if (lotTrace.lot_number) setRecallSeed({ type: 'lot', value: lotTrace.lot_number });
                else if (lotTrace.serial_number) setRecallSeed({ type: 'serial', value: lotTrace.serial_number });
              }
              setShowMockRecall(v => !v);
            }}
            className="btn-secondary flex items-center"
          >
            <ExclamationTriangleIcon className="h-4 w-4 mr-1.5 text-fd-amber" />
            {showMockRecall ? 'Hide Mock Recall' : 'Mock Recall'}
          </button>
        }
      />

      {showMockRecall && (
        <MockRecallPanel
          initialQueryType={recallSeed.type}
          initialQuery={recallSeed.value}
          onClose={() => setShowMockRecall(false)}
        />
      )}

      {/* Search */}
      <div className="bg-fd-panel border border-fd-line rounded-sm p-3" data-tour="qa-traceability">
        <h2 className="text-sm font-semibold uppercase tracking-wide text-slate-400 mb-2">Search</h2>
        <div className="flex gap-3">
          <div className="relative flex-1">
            <MagnifyingGlassIcon className="h-5 w-5 absolute left-3 top-1/2 -translate-y-1/2 text-slate-400" />
            <input
              type="text"
              value={searchQuery}
              onChange={e => setSearchQuery(e.target.value)}
              onKeyDown={handleKeyDown}
              className="input pl-10"
              placeholder="Enter lot number, serial number, cert number, or heat lot..."
              aria-label="Search by lot, serial, cert, or heat lot number"
            />
          </div>
          <button onClick={handleSearch} disabled={loading} className="btn-primary flex items-center">
            <DocumentMagnifyingGlassIcon className="h-5 w-5 mr-2" />
            {loading ? 'Searching...' : 'Trace'}
          </button>
        </div>
      </div>

      {/* Error: shared ErrorState with a Retry that re-runs the search. */}
      {error && <ErrorState message={error} onRetry={() => setRetry(n => n + 1)} />}
      {loading && (
        <p role="status" className="text-slate-400">
          Loading trace and related history…
        </p>
      )}
      {!loading && !error && searched && searchResults.length === 0 && !lotTrace && (
        <p role="status" className="bg-fd-panel border border-fd-line p-4">
          No matching lot or serial records. Check the number or search a shorter part of it.
        </p>
      )}
      {lotTrace && searchResults.length > 1 && (
        <button
          className="text-werco-primary underline"
          onClick={() => {
            const next = new URLSearchParams(searchParams);
            next.delete('number');
            next.delete('type');
            setSearchParams(next);
          }}
        >
          Back to {searchResults.length} search results
        </button>
      )}

      {/* Search Results */}
      {searchResults.length > 1 && !lotTrace && (
        <div className="bg-fd-panel border border-fd-line rounded-sm p-3">
          <h3 className="text-sm font-semibold uppercase tracking-wide text-slate-400 mb-2">
            Search Results ({searchResults.length})
          </h3>
          <div className="space-y-1.5">
            {searchResults.map((r, idx) => (
              <button
                key={idx}
                onClick={() => loadLotTrace(r)}
                className="w-full text-left p-2.5 border border-fd-line rounded-sm hover:bg-fd-sunken flex items-center justify-between gap-3 min-w-0"
              >
                <div className="flex items-center min-w-0">
                  <span
                    className={`px-1.5 py-0.5 rounded-sm text-[10px] font-medium mr-3 flex-shrink-0 ${
                      r.type === 'lot' ? 'bg-fd-blue/15 text-fd-blue' : 'bg-fd-cyan/15 text-fd-cyan'
                    }`}
                  >
                    {r.type.toUpperCase()}
                  </span>
                  <div className="min-w-0">
                    <span className="font-mono font-medium tabular-nums">{r.number}</span>
                    {r.part_number && <span className="text-slate-400 ml-2 truncate">- {r.part_number}</span>}
                    {(r.heat_lot || r.cert_number) && (
                      <span className="block text-xs text-slate-400 font-mono truncate">
                        {[r.heat_lot && `Heat ${r.heat_lot}`, r.cert_number && `Cert ${r.cert_number}`]
                          .filter(Boolean)
                          .join(' · ')}
                      </span>
                    )}
                  </div>
                </div>
                <div className="text-sm text-slate-400 flex-shrink-0 tabular-nums">
                  {r.quantity !== undefined && r.quantity !== null && <span>Qty: {r.quantity}</span>}
                  {r.location && <span className="ml-4">@ {r.location}</span>}
                </div>
              </button>
            ))}
          </div>
        </div>
      )}

      {/* Lot Trace Result */}
      {lotTrace && (
        <div className="space-y-3">
          {lotTrace.serial_number && lotTrace.lot_number && (
            <Link
              className="text-fd-link underline"
              to={`/traceability?number=${encodeURIComponent(lotTrace.lot_number)}&type=lot`}
            >
              Trace parent lot {lotTrace.lot_number}
            </Link>
          )}
          {/* Summary Card */}
          <div className="bg-fd-panel border border-fd-line rounded-sm p-3">
            <div className="flex items-start justify-between gap-3">
              <div className="flex items-center min-w-0">
                <CubeIcon className="h-7 w-7 text-fd-link mr-3 flex-shrink-0" />
                <div className="min-w-0">
                  <h2 className="text-lg font-bold truncate">
                    {lotTrace.serial_number ? 'Serial' : 'Lot'}:{' '}
                    <span className="tabular-nums">{lotTrace.serial_number || lotTrace.lot_number}</span>
                  </h2>
                  {lotTrace.part_number && (
                    <p className="text-sm text-slate-400 truncate">
                      {lotTrace.part_id ? (
                        <Link className="underline text-fd-link" to={`/parts/${lotTrace.part_id}`}>
                          {lotTrace.part_number} - {lotTrace.part_name}
                        </Link>
                      ) : (
                        `${lotTrace.part_number} - ${lotTrace.part_name}`
                      )}
                    </p>
                  )}
                </div>
              </div>
              <span
                className={`px-2 py-0.5 rounded-sm text-xs font-medium flex-shrink-0 ${
                  lotTrace.status === 'available'
                    ? 'bg-fd-green/15 text-fd-green'
                    : lotTrace.status === 'quarantine'
                      ? 'bg-fd-amber/15 text-fd-amber'
                      : lotTrace.status === 'rejected'
                        ? 'bg-fd-red/15 text-fd-red'
                        : 'bg-fd-sunken text-slate-300'
                }`}
              >
                {lotTrace.status}
              </span>
            </div>

            <div className="grid grid-cols-2 md:grid-cols-4 gap-3 mt-3 pt-3 border-t border-fd-line">
              <div className="min-w-0">
                <span className="block text-[10px] uppercase tracking-wide text-slate-500">Current Quantity</span>
                <p className="font-bold text-base tabular-nums">{lotTrace.current_quantity}</p>
              </div>
              <div className="min-w-0">
                <span className="block text-[10px] uppercase tracking-wide text-slate-500">Location</span>
                <p className="font-medium text-sm truncate">{lotTrace.current_location || '-'}</p>
              </div>
              <div className="min-w-0">
                <span className="block text-[10px] uppercase tracking-wide text-slate-500">Supplier</span>
                <p className="font-medium text-sm truncate">{lotTrace.supplier_name || '-'}</p>
              </div>
              <div className="min-w-0">
                <span className="block text-[10px] uppercase tracking-wide text-slate-500">PO Number</span>
                <p className="font-medium text-sm tabular-nums truncate">
                  {lotTrace.po_number ? (
                    <Link className="text-werco-primary underline" to={relatedLink('po', lotTrace.po_number)}>
                      {lotTrace.po_number}
                    </Link>
                  ) : (
                    '-'
                  )}
                </p>
              </div>
              <div className="min-w-0">
                <span className="block text-[10px] uppercase tracking-wide text-slate-500">Cert Number</span>
                <p className="font-mono text-sm tabular-nums truncate">{lotTrace.cert_number || '-'}</p>
              </div>
              <div className="min-w-0">
                <span className="block text-[10px] uppercase tracking-wide text-slate-500">Heat Lot</span>
                <p className="font-mono text-sm tabular-nums truncate">{lotTrace.heat_lot || '-'}</p>
              </div>
              <div className="min-w-0">
                <span className="block text-[10px] uppercase tracking-wide text-slate-500">Certificate File</span>
                {lotTrace.certificate_document_id ? (
                  <div className="flex flex-wrap items-center gap-2 mt-0.5">
                    <CertificateDownload documentId={lotTrace.certificate_document_id} />
                    {canOpenDocuments && (
                      <Link
                        className="text-sm underline text-fd-link"
                        to={`/documents?document=${lotTrace.certificate_document_id}`}
                      >
                        Open document record
                      </Link>
                    )}
                  </div>
                ) : (
                  <p className="font-medium text-sm">-</p>
                )}
              </div>
              <div className="min-w-0">
                <span className="block text-[10px] uppercase tracking-wide text-slate-500">Received Date</span>
                <p className="font-medium text-sm tabular-nums">
                  {lotTrace.received_date
                    ? formatCentralDate(lotTrace.received_date, { month: '2-digit', day: '2-digit', year: 'numeric' })
                    : '-'}
                </p>
              </div>
            </div>
          </div>

          <div className="grid grid-cols-1 lg:grid-cols-2 gap-3">
            {/* Usage Summary */}
            <div className="grid grid-cols-1 md:grid-cols-3 lg:grid-cols-1 gap-3">
              <div className="bg-fd-panel border border-fd-line rounded-sm p-3">
                <div className="flex items-center mb-2">
                  <ClipboardDocumentListIcon className="h-5 w-5 text-fd-blue mr-2" />
                  <h3 className="text-sm font-semibold">Work Orders</h3>
                </div>
                {lotTrace.work_orders_used.length > 0 ? (
                  <ul className="text-sm space-y-1">
                    {lotTrace.work_orders_used.map((wo, idx) => (
                      <li key={idx} className="font-mono tabular-nums text-fd-blue truncate">
                        <Link className="underline" to={relatedLink('workOrder', wo)}>
                          {wo}
                        </Link>
                      </li>
                    ))}
                  </ul>
                ) : (
                  <p className="text-sm text-slate-400">Not used in any work orders</p>
                )}
              </div>

              <div className="bg-fd-panel border border-fd-line rounded-sm p-3">
                <div className="flex items-center mb-2">
                  <TruckIcon className="h-5 w-5 text-fd-green mr-2" />
                  <h3 className="text-sm font-semibold">Shipments</h3>
                </div>
                {lotTrace.shipments.length > 0 ? (
                  <ul className="text-sm space-y-1">
                    {lotTrace.shipments.map((s, idx) => (
                      <li key={idx} className="font-mono tabular-nums text-fd-green truncate">
                        <Link className="underline" to={relatedLink('shipment', s)}>
                          {s}
                        </Link>
                      </li>
                    ))}
                  </ul>
                ) : (
                  <p className="text-sm text-slate-400">Not shipped</p>
                )}
              </div>

              <div className="bg-fd-panel border border-fd-line rounded-sm p-3">
                <div className="flex items-center mb-2">
                  <ExclamationTriangleIcon className="h-5 w-5 text-fd-red mr-2" />
                  <h3 className="text-sm font-semibold">NCRs</h3>
                </div>
                {lotTrace.ncrs.length > 0 ? (
                  <ul className="text-sm space-y-1">
                    {lotTrace.ncrs.map((ncr, idx) => (
                      <li key={idx} className="font-mono tabular-nums text-fd-red truncate">
                        <Link className="underline" to={relatedLink('ncr', ncr)}>
                          {ncr}
                        </Link>
                      </li>
                    ))}
                  </ul>
                ) : (
                  <div className="flex items-center text-sm text-fd-green">
                    <CheckCircleIcon className="h-4 w-4 mr-1" />
                    No quality issues
                  </div>
                )}
              </div>
            </div>

            {/* Timeline */}
            <div className="bg-fd-panel border border-fd-line rounded-sm p-3">
              <h3 className="text-sm font-semibold uppercase tracking-wide text-slate-400 mb-3">History Timeline</h3>
              <div className="relative max-h-[28rem] overflow-y-auto">
                <div className="absolute left-3.5 top-0 bottom-0 w-px bg-fd-line"></div>
                <div className="space-y-3">
                  {lotTrace.history.map((item, idx) => (
                    <div key={idx} className="relative flex items-start pl-9">
                      <div className="absolute left-1.5 p-1 bg-fd-sunken rounded-sm border border-fd-line">
                        {eventTypeIcons[item.event_type] || <CubeIcon className="h-4 w-4 text-slate-400" />}
                      </div>
                      <div className="flex-1 min-w-0 bg-fd-sunken border border-fd-line rounded-sm p-2.5">
                        <div className="flex justify-between items-start gap-2">
                          <div className="min-w-0">
                            <span className="font-medium text-sm">{item.description}</span>
                            {item.reference && (
                              <span className="ml-2 text-xs text-slate-400 tabular-nums">Ref: {item.reference}</span>
                            )}
                          </div>
                          <span className="text-xs text-slate-400 tabular-nums flex-shrink-0">
                            {formatCentralDateTime(item.timestamp, {
                              month: '2-digit',
                              day: '2-digit',
                              year: 'numeric',
                            })}
                          </span>
                        </div>
                        {item.event_type === 'received' && <HeatCertLine details={item.details} />}
                        {item.user && <p className="text-xs text-slate-400 mt-1 truncate">By: {item.user}</p>}
                        {item.location && <p className="text-xs text-slate-400 truncate">Location: {item.location}</p>}
                      </div>
                    </div>
                  ))}
                </div>
              </div>
              {lotTrace.history.length === 0 && (
                <p className="text-center text-sm text-slate-400 py-4">No history recorded</p>
              )}
            </div>
          </div>
        </div>
      )}
    </div>
  );
}
