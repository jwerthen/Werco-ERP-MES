import React, { useEffect, useState, useCallback, useMemo, useRef } from 'react';
import { useParams, useNavigate, useSearchParams } from 'react-router-dom';
import api from '../services/api';
import { Part } from '../types';
import { BOM, BOMItem, BOMRevisionCopyResult, CustomerRevisionResult, Routing } from '../types/engineering';
import { Breadcrumbs } from '../components/ui/Breadcrumbs';
import { PageHeader } from '../components/ui/PageHeader';
import { SkeletonDetail } from '../components/ui/Skeleton';
import { getBreadcrumbParent } from '../utils/routeMeta';
import { Tabs, Tab } from '../components/ui/Tabs';
import { StatusBadge } from '../components/ui/StatusBadge';
import { Button, statusVariant, type StatusVariant } from '../components/ui';
import { useToast } from '../components/ui/Toast';
import { PartOverviewTab } from '../components/parts/PartOverviewTab';
import { PartBackflushCard, showsBackflushCard } from '../components/parts/PartBackflushCard';
import { PartBOMTab } from '../components/parts/PartBOMTab';
import { BOMRevisionBar } from '../components/parts/BOMRevisionBar';
import { BOMRevisionsPanel } from '../components/parts/BOMRevisionsPanel';
import { PartRoutingTab } from '../components/parts/PartRoutingTab';
import { PartRevisionDialog } from '../components/parts/PartRevisionDialog';
import { PartDocumentsTab } from '../components/parts/PartDocumentsTab';
import { PartRevisionsTab } from '../components/parts/PartRevisionsTab';
import { PartRelatedTab } from '../components/parts/PartRelatedTab';
import { PartChangeLogTab } from '../components/parts/PartChangeLogTab';
import { PartNestsTab } from '../components/parts/PartNestsTab';
import { PartChangeSummaryCard } from '../components/parts/PartChangeSummaryCard';
import { ChangeEntryDetail } from '../components/parts/changeLog/ChangeEntryDetail';
import { RecordChangeDialog } from '../components/parts/changeLog/RecordChangeDialog';
import type { PartChangeEntryDetail, PartChangeStatus } from '../types/partChange';
import { OPEN_SUGGESTION_STATUSES, UNVERIFIED_CHANGE_STATUSES, countStatuses } from '../utils/partChangeLabels';
import { PartHistoryTab } from '../components/parts/PartHistoryTab';
import type { PartSameAsGroup } from '../types/partSameAs';
import { changeLogScopeParams, readSameAsFlag, sameAsSiblingCount } from '../utils/partSameAs';
import DocumentDetail from '../components/operations/DocumentDetail';
import { usePermissions } from '../hooks/usePermissions';
import { canAccessPath } from '../utils/routeAccess';
import { useAuth } from '../context/AuthContext';
import { hasPermission } from '../utils/permissions';
import {
  canActivateBomRevision,
  canCopyBomRevision,
  canEngineer,
  canExportRecords,
  canRecordPartChange,
  canUploadDocuments,
} from '../utils/recordWriteAccess';
import { partTypeColors } from '../types/engineering';
import { MiniStat, MiniStatStrip } from '../components/cockpit';
import { ContextualAIStrip } from '../components/ai';
import {
  CubeIcon,
  ListBulletIcon,
  WrenchScrewdriverIcon,
  PencilIcon,
  CheckCircleIcon,
  ExclamationTriangleIcon,
  CurrencyDollarIcon,
  ClipboardDocumentCheckIcon,
  ArrowPathRoundedSquareIcon,
  DocumentTextIcon,
  ClockIcon,
  ArrowsRightLeftIcon,
  ClipboardDocumentListIcon,
  Square3Stack3DIcon,
  ScissorsIcon,
} from '@heroicons/react/24/outline';

// Owner decision 2026-12-10: Overview, BOM, Routing, Documents, Revisions, Change Log (PR 4a, Q6:
// right after Revisions), History (PR 3c), Related. History is visible to anyone who can open the
// part (no role gate); the server decides what it lists. Where Used, Work Orders and ECOs are
// sections of the one Related tab. PR 6b adds Nests (the laser nests that cut the part) right after
// Change Log; like History it is visible to anyone who can open the part, and the server withholds
// what the caller may not see (a restricted nest PDF).
const HISTORY_PANEL_ID = 'part-history-panel';
const TABS: Tab[] = [
  { id: 'overview', label: 'Overview', icon: CubeIcon },
  { id: 'bom', label: 'Bill of Materials', icon: ListBulletIcon },
  { id: 'routing', label: 'Routing', icon: WrenchScrewdriverIcon },
  { id: 'documents', label: 'Documents', icon: DocumentTextIcon },
  { id: 'revisions', label: 'Revisions', icon: Square3Stack3DIcon },
  { id: 'changes', label: 'Change Log', icon: ClipboardDocumentListIcon },
  { id: 'nests', label: 'Nests', icon: ScissorsIcon },
  { id: 'history', label: 'History', icon: ClockIcon, panelId: HISTORY_PANEL_ID },
  { id: 'related', label: 'Related', icon: ArrowsRightLeftIcon },
];

/** Tabs whose data is read on first activation (and then kept for this part), never eagerly. */
type LazyTab = 'documents' | 'revisions' | 'changes' | 'nests' | 'history' | 'related';
const NO_TABS: ReadonlySet<string> = new Set();

interface PartReadiness {
  ready: boolean;
  blockers: string[];
  warnings: string[];
  checks: Record<string, string>;
}

// Map a BOM/Routing status to an instrument-panel value color (text-only, for
// MiniStat values). Derived from the central status variant so it can't drift
// from the canonical status coloring used by StatusBadge.
const variantValueColor: Record<StatusVariant, string> = {
  green: 'text-fd-green',
  blue: 'text-fd-blue',
  amber: 'text-fd-amber',
  red: 'text-fd-red',
  slate: 'text-slate-400',
};

function statusAlarm(status: string): 'red' | 'amber' | null {
  const variant = statusVariant(status);
  return variant === 'red' || variant === 'amber' ? variant : null;
}

function alarmChrome(status: string | undefined): { iconBg: string; iconColor: string; valueColor?: string } {
  const alarm = status ? statusAlarm(status) : null;
  if (alarm === 'red') {
    return { iconBg: 'bg-fd-red/15', iconColor: 'text-fd-red', valueColor: variantValueColor.red };
  }
  if (alarm === 'amber') {
    return { iconBg: 'bg-fd-amber/15', iconColor: 'text-fd-amber', valueColor: variantValueColor.amber };
  }
  return { iconBg: 'bg-fd-raised', iconColor: 'text-fd-mute' };
}

export default function PartDetail() {
  const { id } = useParams<{ id: string }>();
  const [searchParams, setSearchParams] = useSearchParams();
  const navigate = useNavigate();
  const { showToast } = useToast();
  const { user } = useAuth();
  // `parts:edit` maps to exactly admin / manager / supervisor (+ platform_admin),
  // which is the same trio `PUT /parts/{id}` enforces server-side. This only
  // keeps the UI honest about what the server will allow — the gate is there.
  const canEditPart = hasPermission(user?.role, 'parts:edit') || !!user?.is_superuser;
  // POST /parts/{id}/revision is require_role_or_engineering([ADMIN, MANAGER]): admin / manager
  // (+ platform_admin / superuser), or any role holding the per-user Engineering grant. Narrower
  // than parts:edit (supervisor) unless the grant is held.
  const canRevisePart = canEngineer(user);
  // The Documents tab mirrors the /documents route gate (work_orders:view), which differs from
  // /parts (parts:view): without it the tab would offer what the route refuses. What a visible
  // tab LISTS is still the server's visibility rule.
  const { can } = usePermissions();
  const canViewDocuments = canAccessPath('/documents', can);
  const canUploadPartDocuments = canUploadDocuments(user ?? {});
  const [revisionDialogOpen, setRevisionDialogOpen] = useState(false);
  // PR 4c: "Record change" on a BOM row (role or the Engineering grant; the server gate decides).
  const canRecordChange = canRecordPartChange(user);
  const [recordFromItem, setRecordFromItem] = useState<BOMItem | null>(null);

  const [part, setPart] = useState<Part | null>(null);
  const [bom, setBom] = useState<BOM | null>(null);
  // PR 7b: every BOM revision of the part, and the one the BOM tab shows when it is not the
  // active one (`?bom=<id>`; absent = the active BOM).
  const [bomRevisions, setBomRevisions] = useState<BOM[] | null>(null);
  const [bomRevisionsError, setBomRevisionsError] = useState(false);
  const [viewedBom, setViewedBom] = useState<BOM | null>(null);
  const [viewedBomKey, setViewedBomKey] = useState(0);
  const canCopyRevision = canCopyBomRevision(user);
  const canActivateRevision = canActivateBomRevision(user);
  const [routing, setRouting] = useState<Routing | null>(null);
  const [readiness, setReadiness] = useState<PartReadiness | null>(null);
  const [loading, setLoading] = useState(true);
  const [documentsReloadKey, setDocumentsReloadKey] = useState(0);
  const [revisionsReloadKey, setRevisionsReloadKey] = useState(0);
  const [changesReloadKey, setChangesReloadKey] = useState(0);
  // Change-log counts for the Overview card and the tab badge — one cheap read on page open; the
  // tab itself stays lazy.
  const [changeCounts, setChangeCounts] = useState<Partial<Record<PartChangeStatus, number>> | null>(null);
  const [changeCountsError, setChangeCountsError] = useState(false);
  // PR 10a: the part's same-as group, read once here so the Change Log and Nests tabs know whether
  // to offer "Include same-as parts" and the change counts can send the SAME scope as the tab.
  const [sameAsGroup, setSameAsGroup] = useState<PartSameAsGroup | null>(null);

  const partId = Number(id);
  const sameAsSiblings = sameAsSiblingCount(sameAsGroup);
  const includeSameAs = readSameAsFlag(searchParams) && sameAsSiblings > 0;

  // The URL is the source of truth for the tab, so back/forward (and a where-used link to
  // another part's ?tab=related) always lands on the tab the URL names.
  const visibleTabs = useMemo(() => TABS.filter(tab => tab.id !== 'documents' || canViewDocuments), [canViewDocuments]);
  const requestedTab = searchParams.get('tab') || 'overview';
  const activeTab = visibleTabs.some(tab => tab.id === requestedTab) ? requestedTab : 'overview';

  // Lazy tabs mount on first activation and stay mounted (hidden) for this part, so switching
  // back does not re-read. A different part id starts with none visited.
  const [visited, setVisited] = useState<{ partId: number; tabs: ReadonlySet<string> }>(() => ({
    partId,
    tabs: new Set([activeTab]),
  }));
  useEffect(() => {
    setVisited(prev => {
      if (prev.partId !== partId) return { partId, tabs: new Set([activeTab]) };
      if (prev.tabs.has(activeTab)) return prev;
      const tabs = new Set(prev.tabs);
      tabs.add(activeTab);
      return { partId, tabs };
    });
  }, [partId, activeTab]);
  const visitedTabs = visited.partId === partId ? visited.tabs : NO_TABS;
  const isMounted = (tabId: LazyTab) => tabId === activeTab || visitedTabs.has(tabId);

  const detailDocumentId = canViewDocuments ? Number(searchParams.get('document') || 0) : 0;
  const selectDocument = useCallback(
    (documentId: number) => {
      const next = new URLSearchParams(searchParams);
      if (documentId) next.set('document', String(documentId));
      else next.delete('document');
      setSearchParams(next);
    },
    [searchParams, setSearchParams]
  );

  // `?entry=<id>` opens one change-log entry BY ID from any tab (a notification or a shared link).
  const detailEntryId = Number(searchParams.get('entry') || 0);
  const selectEntry = useCallback(
    (entryId: number) => {
      const next = new URLSearchParams(searchParams);
      if (entryId) next.set('entry', String(entryId));
      else next.delete('entry');
      setSearchParams(next);
    },
    [searchParams, setSearchParams]
  );
  // The Change Log row of the entry a deep link named (or the one last opened) stays highlighted
  // after its modal closes, so a notification lands the reader on that line. Remembered per part:
  // the "adjust state during render" pattern, so a by-id link highlights on its first paint.
  const [lastEntry, setLastEntry] = useState<{ partId: number; id: number } | null>(null);
  if (detailEntryId > 0 && (lastEntry?.partId !== partId || lastEntry.id !== detailEntryId)) {
    setLastEntry({ partId, id: detailEntryId });
  }
  const highlightEntryId = detailEntryId || (lastEntry?.partId === partId ? lastEntry.id : 0);

  // A change-log entry's laser nest opens on the Nests tab of the part the nest cuts: the entry's
  // component when it names one, else this part. Closes the entry so the tab is visible.
  const openEntryNest = useCallback(
    (entry: PartChangeEntryDetail) => {
      const nestId = entry.laser_nest_link?.laser_nest_id;
      if (nestId == null) return;
      const targetPartId = entry.component_part_id ?? entry.part_id;
      if (targetPartId !== partId) {
        navigate(`/parts/${targetPartId}?tab=nests&nest=${nestId}`);
        return;
      }
      const next = new URLSearchParams(searchParams);
      next.delete('entry');
      next.set('tab', 'nests');
      next.set('nest', String(nestId));
      setSearchParams(next);
    },
    [navigate, partId, searchParams, setSearchParams]
  );

  // PR 10b: a carried copy's source, or a source's copy, may live on another part's log.
  const openOtherEntry = useCallback(
    (targetPartId: number, entryId: number) => {
      if (targetPartId !== partId) {
        navigate(`/parts/${targetPartId}?tab=changes&entry=${entryId}`);
        return;
      }
      selectEntry(entryId);
    },
    [navigate, partId, selectEntry]
  );

  // Request-sequence guards: a slower, older response must never overwrite a newer one (a
  // ?same_as=1 deep link reads the counts twice -- before and after the group arrives -- and the
  // narrower first answer landing last would make the counters disagree with the tab).
  const sameAsSeq = useRef(0);
  const changeCountsSeq = useRef(0);

  const loadSameAs = useCallback(async () => {
    const seq = ++sameAsSeq.current;
    try {
      const read = await api.getPartSameAs(partId);
      if (seq === sameAsSeq.current) setSameAsGroup(read?.group ?? null);
    } catch {
      // Display only: without the group the tabs simply offer no same-as toggle.
      if (seq === sameAsSeq.current) setSameAsGroup(null);
    }
  }, [partId]);

  useEffect(() => {
    void loadSameAs();
  }, [loadSameAs]);

  // The SAME scope the Change Log tab sends (`changeLogScopeParams`), or the counters linking into
  // the tab would count different rows than the tab lists.
  const loadChangeCounts = useCallback(async () => {
    const seq = ++changeCountsSeq.current;
    try {
      const result = await api.getPartChangeLog(partId, { ...changeLogScopeParams(includeSameAs), limit: 1 });
      if (seq !== changeCountsSeq.current) return;
      setChangeCounts(result.status_counts ?? {});
      setChangeCountsError(false);
    } catch {
      if (seq !== changeCountsSeq.current) return;
      setChangeCounts(null);
      setChangeCountsError(true);
    }
  }, [partId, includeSameAs]);

  useEffect(() => {
    void loadChangeCounts();
  }, [loadChangeCounts, changesReloadKey]);

  const openChangeLog = (statuses: PartChangeStatus[]) => {
    const next = new URLSearchParams(searchParams);
    next.set('tab', 'changes');
    next.set('cl_rev', 'all');
    next.set('cl_status', statuses.join(','));
    next.delete('cl_item');
    next.delete('cl_kind');
    setSearchParams(next);
  };

  const loadPart = useCallback(async () => {
    try {
      const data = await api.getPart(partId);
      setPart(data);
    } catch {
      showToast('error', 'Failed to load part');
      navigate('/parts');
    }
  }, [partId, navigate, showToast]);

  // `bom` is always the ACTIVE BOM (what new work orders resolve); the revision the BOM tab shows
  // when it is not the active one is `viewedBom`, named by `?bom=<id>` (PR 7b + PR 7c).
  const loadBOM = useCallback(async () => {
    try {
      const data = await api.getBOMByPart(partId);
      setBom(data);
    } catch {
      setBom(null);
    }
  }, [partId]);

  const loadBomRevisions = useCallback(async () => {
    try {
      const rows = await api.getPartBOMs(partId);
      setBomRevisions(rows);
      setBomRevisionsError(false);
    } catch {
      setBomRevisions(null);
      setBomRevisionsError(true);
    }
  }, [partId]);

  const selectedBomId = Number(searchParams.get('bom') || 0);
  const selectBom = useCallback(
    (bomId: number | null) => {
      const next = new URLSearchParams(searchParams);
      if (bomId) next.set('bom', String(bomId));
      else next.delete('bom');
      setSearchParams(next, { replace: true });
    },
    [searchParams, setSearchParams]
  );

  // `?bom=<id>` names a non-active revision to show; the active one needs no extra read. An id
  // that is not this part's live BOM (deleted, another part, a stale link) falls back to active.
  useEffect(() => {
    if (!selectedBomId || selectedBomId === bom?.id) {
      setViewedBom(null);
      return;
    }
    let cancelled = false;
    api
      .getBOM(selectedBomId)
      .then((row: BOM) => {
        if (cancelled) return;
        if (row?.part_id === partId) setViewedBom(row);
        else {
          setViewedBom(null);
          selectBom(null);
        }
      })
      .catch(() => {
        if (cancelled) return;
        setViewedBom(null);
        selectBom(null);
      });
    return () => {
      cancelled = true;
    };
    // `selectBom` is left out on purpose: it changes with every search-param change, and the read
    // depends only on the ids.
  }, [selectedBomId, bom?.id, partId, viewedBomKey]);

  /** After any BOM write: the active BOM, the revision list and the viewed revision re-read. */
  const reloadBoms = useCallback(async () => {
    setViewedBomKey(n => n + 1);
    await Promise.all([loadBOM(), loadBomRevisions()]);
  }, [loadBOM, loadBomRevisions]);

  const handleCustomerRevision = (result: CustomerRevisionResult) => {
    setRevisionsReloadKey(n => n + 1);
    setChangesReloadKey(n => n + 1);
    void loadPart();
    void reloadBoms();
    // Land on the new draft so its lines can be edited, released and activated.
    if (result.new_bom_id) selectBom(result.new_bom_id);
  };

  const handleBomCopied = (result: BOMRevisionCopyResult) => {
    void reloadBoms();
    // Land on the new draft so its lines can be edited, released and activated.
    if (result.new_bom_id) selectBom(result.new_bom_id);
  };

  const handleBomActivated = () => {
    selectBom(null);
    void reloadBoms();
    void loadReadiness();
  };

  const loadRouting = useCallback(async () => {
    try {
      const data = await api.getRoutingByPart(partId);
      setRouting(data);
    } catch {
      setRouting(null);
    }
  }, [partId]);

  const loadReadiness = useCallback(async () => {
    try {
      const data = await api.getPartReadiness(partId);
      setReadiness(data);
    } catch {
      setReadiness(null);
    }
  }, [partId]);

  useEffect(() => {
    async function load() {
      setLoading(true);
      await Promise.all([loadPart(), loadBOM(), loadBomRevisions(), loadRouting(), loadReadiness()]);
      setLoading(false);
    }
    load();
  }, [loadPart, loadBOM, loadBomRevisions, loadRouting, loadReadiness]);

  const handleTabChange = (tabId: string) => {
    // Copy the current params: `?document=` (and anything else) must survive a tab switch.
    const next = new URLSearchParams(searchParams);
    next.set('tab', tabId);
    setSearchParams(next, { replace: true });
  };

  const handlePartUpdated = (updated: Part) => {
    setPart(updated);
    showToast('success', 'Part updated');
  };

  if (loading) {
    return (
      <div className="space-y-4">
        <p role="status" className="sr-only">Loading part</p>
        <SkeletonDetail />
      </div>
    );
  }

  if (!part) return null;

  const tabs: Tab[] = visibleTabs.map(tab => {
    if (tab.id === 'bom' && bom) return { ...tab, badge: bom.items.length };
    if (tab.id === 'routing' && routing) return { ...tab, badge: routing.operations.length };
    if (tab.id === 'changes') {
      const pending =
        countStatuses(changeCounts, OPEN_SUGGESTION_STATUSES) + countStatuses(changeCounts, UNVERIFIED_CHANGE_STATUSES);
      return pending > 0 ? { ...tab, badge: pending } : tab;
    }
    return tab;
  });

  return (
    <div className="space-y-4">
      {/* Breadcrumbs — Parts › {part number} */}
      <Breadcrumbs
        crumbs={[
          getBreadcrumbParent(`/parts/${part.id}`) ?? { label: 'Parts', href: '/parts' },
          { label: part.part_number },
        ]}
      />

      <PageHeader
        title={<span className="font-mono tabular-nums">{part.part_number}</span>}
        description={part.name}
        metadata={
          <>
            <span
              className={`inline-flex rounded-sm px-2 py-0.5 text-xs font-semibold ${partTypeColors[part.part_type] || 'bg-fd-sunken text-fd-body'}`}
            >
              {part.part_type.replace('_', ' ')}
            </span>
            <StatusBadge status={part.status} />
            {part.is_critical && (
              <span className="inline-flex rounded-sm bg-fd-red/15 px-2 py-0.5 text-xs font-medium text-fd-red">
                Critical
              </span>
            )}
            <span className="tabular-nums">Rev {part.revision}</span>
            {part.customer_name && <span className="min-w-0 truncate">Customer: {part.customer_name}</span>}
            {part.drawing_number && <span className="min-w-0 truncate tabular-nums">Dwg: {part.drawing_number}</span>}
          </>
        }
        actions={
          <>
            {canRevisePart && (
              <Button variant="secondary" size="sm" onClick={() => setRevisionDialogOpen(true)} className="flex items-center gap-2">
                <ArrowPathRoundedSquareIcon className="h-4 w-4" />
                New revision
              </Button>
            )}
            <Button
              variant="secondary"
              size="sm"
              onClick={() => navigate(`/parts/${part.id}/edit`)}
              className="flex items-center gap-2"
            >
              <PencilIcon className="h-4 w-4" />
              Edit Part
            </Button>
          </>
        }
      />

      {canRevisePart && (
        <PartRevisionDialog
          open={revisionDialogOpen}
          part={part}
          onClose={() => setRevisionDialogOpen(false)}
          onRevised={updated => {
            setRevisionDialogOpen(false);
            setPart(updated);
            setRevisionsReloadKey(n => n + 1);
            // Re-read so every field (version included) reflects the server after the bump.
            void loadPart();
          }}
        />
      )}

      {canRecordChange && (
        <RecordChangeDialog
          open={recordFromItem !== null}
          kind="engineering_change"
          part={part}
          bomItems={bom?.items ?? []}
          fromBomItem={recordFromItem}
          canCopyBomRevision={canCopyRevision}
          canViewDocuments={canViewDocuments}
          canUploadDocuments={canUploadPartDocuments}
          onClose={() => setRecordFromItem(null)}
          onSaved={() => {
            setRecordFromItem(null);
            setChangesReloadKey(n => n + 1);
            setRevisionsReloadKey(n => n + 1);
            setDocumentsReloadKey(n => n + 1);
            // A component bump moves the BOM line's component revision (the unit's own never moves);
            // re-read both so every tab reflects the server.
            void loadBOM();
            void loadPart();
          }}
        />
      )}

      {detailDocumentId > 0 && (
        <DocumentDetail
          id={detailDocumentId}
          onClose={() => selectDocument(0)}
          onSelect={selectDocument}
          onSaved={() => setDocumentsReloadKey(n => n + 1)}
        />
      )}

      {detailEntryId > 0 && (
        <ChangeEntryDetail
          key={detailEntryId}
          entryId={detailEntryId}
          user={user}
          onClose={() => selectEntry(0)}
          onChanged={() => setChangesReloadKey(n => n + 1)}
          onOpenDocument={canViewDocuments ? selectDocument : undefined}
          onOpenNest={openEntryNest}
          onOpenEntry={openOtherEntry}
        />
      )}

      <ContextualAIStrip entityType="part" entityId={part.id} title="AI for this part" onApplied={() => loadPart()} />

      {/* Quick Stats */}
      <MiniStatStrip className="grid grid-cols-2 sm:grid-cols-4 gap-2">
        <MiniStat
          icon={CurrencyDollarIcon}
          iconBg="bg-fd-raised"
          iconColor="text-fd-mute"
          label="Standard Cost"
          value={`$${Number(part.standard_cost || 0).toFixed(2)}`}
        />
        <MiniStat
          icon={ListBulletIcon}
          {...alarmChrome(bom?.status)}
          label="BOM Status"
          value={bom ? bom.status.replace(/_/g, ' ') : 'None'}
        />
        <MiniStat
          icon={WrenchScrewdriverIcon}
          {...alarmChrome(routing?.status)}
          label="Routing Status"
          value={routing ? routing.status.replace(/_/g, ' ') : 'None'}
        />
        <MiniStat
          icon={ClipboardDocumentCheckIcon}
          iconBg="bg-fd-raised"
          iconColor="text-fd-mute"
          label="Inspection"
          value={part.requires_inspection ? 'Required' : 'Not required'}
        />
      </MiniStatStrip>

      {/* Readiness — compact chip row */}
      {readiness && (readiness.blockers.length > 0 || readiness.warnings.length > 0) && (
        <div className="flex flex-wrap items-center gap-1.5">
          {[...readiness.blockers, ...readiness.warnings].map(message => (
            <span
              key={message}
              className="inline-flex items-center gap-1.5 rounded-sm border border-fd-amber/30 bg-fd-amber/10 px-2 py-1 text-xs text-fd-amber"
            >
              <ExclamationTriangleIcon className="h-3.5 w-3.5 flex-shrink-0" />
              <span className="min-w-0 max-w-xs truncate">{message}</span>
            </span>
          ))}
        </div>
      )}

      {readiness?.ready && readiness.warnings.length === 0 && (
        <div className="inline-flex items-center gap-1.5 rounded-sm border border-fd-green/30 bg-fd-green/10 px-2 py-1 text-xs text-fd-green">
          <CheckCircleIcon className="h-3.5 w-3.5 flex-shrink-0" />
          This part has the required active production data for its type.
        </div>
      )}

      {/* Tabs */}
      <Tabs tabs={tabs} activeTab={activeTab} onChange={handleTabChange} />

      {/* Tab Content */}
      <div className="mt-2">
        {activeTab === 'overview' && (
          <div className="space-y-4">
            <PartOverviewTab part={part} onPartUpdated={handlePartUpdated} />
            <PartChangeSummaryCard counts={changeCounts} error={changeCountsError} onOpen={openChangeLog} />
            {/* Automatic BOM backflush — a shop-wide policy switch on this part,
                not a preference. Its own card rather than an inline
                EditableField: that pattern PUTs `{field, version}` through
                `updatePart`, whose payload type deliberately does not carry the
                flag, and a switch that makes stock move by itself deserves a
                confirmation and the server's readiness verdict beside it.
                `setPart` directly — the card raises its own, specific toast.

                Gated on the part type (`showsBackflushCard`): a purchased part,
                raw material, hardware item or consumable can never carry a BOM,
                so readiness always answers `no_demand_source` and the card would
                stand permanently red on a page where the feature is meaningless.
                Gating here rather than inside the card also skips its readiness
                request entirely on those pages. */}
            {showsBackflushCard(part) && (
              <PartBackflushCard part={part} canEdit={canEditPart} onPartUpdated={setPart} />
            )}
          </div>
        )}
        {activeTab === 'bom' && (
          <div className="space-y-3">
            <BOMRevisionsPanel
              part={part}
              boms={bomRevisions}
              error={bomRevisionsError}
              onRetry={() => void loadBomRevisions()}
              viewedBomId={(viewedBom ?? bom)?.id ?? null}
              onView={bomId => selectBom(bomId === bom?.id ? null : bomId)}
              canCopy={canCopyRevision}
              canActivate={canActivateRevision}
              onCustomerRevision={handleCustomerRevision}
              onActivated={handleBomActivated}
              onBomCopied={handleBomCopied}
            />
            <BOMRevisionBar
              partId={part.id}
              currentBom={viewedBom ?? bom}
              onSelectBom={selectBom}
              canExport={canExportRecords(user)}
            />
            <PartBOMTab
              part={part}
              bom={viewedBom ?? bom}
              onBOMChanged={reloadBoms}
              canUpload={canUploadPartDocuments}
              onDocumentsUploaded={() => setDocumentsReloadKey(n => n + 1)}
              onRecordChange={canRecordChange ? setRecordFromItem : undefined}
            />
          </div>
        )}
        {activeTab === 'routing' && <PartRoutingTab part={part} routing={routing} onRoutingChanged={loadRouting} />}
        {canViewDocuments && isMounted('documents') && (
          <div hidden={activeTab !== 'documents'}>
            <PartDocumentsTab
              key={part.id}
              part={part}
              canUpload={canUploadPartDocuments}
              onOpenDocument={selectDocument}
              reloadKey={documentsReloadKey}
            />
          </div>
        )}
        {isMounted('revisions') && (
          <div hidden={activeTab !== 'revisions'}>
            <PartRevisionsTab
              key={part.id}
              partId={part.id}
              reloadKey={revisionsReloadKey}
              onOpenDocument={canViewDocuments ? selectDocument : undefined}
            />
          </div>
        )}
        {isMounted('changes') && (
          <div hidden={activeTab !== 'changes'}>
            <PartChangeLogTab
              key={part.id}
              part={part}
              bomItems={bom?.items ?? []}
              user={user}
              reloadKey={changesReloadKey}
              onOpenEntry={selectEntry}
              highlightEntryId={highlightEntryId || undefined}
              onChanged={() => void loadChangeCounts()}
              reconfirmCount={changeCounts?.needs_reconfirmation ?? 0}
              sameAsSiblingCount={sameAsSiblings}
            />
          </div>
        )}
        {isMounted('nests') && (
          <div hidden={activeTab !== 'nests'}>
            <PartNestsTab
              key={part.id}
              partId={part.id}
              highlightNestId={Number(searchParams.get('nest') || 0) || null}
              sameAsSiblingCount={sameAsSiblings}
            />
          </div>
        )}
        {isMounted('history') && (
          <div
            role="tabpanel"
            id={HISTORY_PANEL_ID}
            aria-labelledby={`${HISTORY_PANEL_ID}-tab`}
            hidden={activeTab !== 'history'}
          >
            <PartHistoryTab key={part.id} partId={part.id} />
          </div>
        )}
        {isMounted('related') && (
          <div hidden={activeTab !== 'related'}>
            <PartRelatedTab key={part.id} part={part} user={user} onSameAsChanged={() => void loadSameAs()} />
          </div>
        )}
      </div>
    </div>
  );
}
