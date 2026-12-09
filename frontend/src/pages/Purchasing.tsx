import { PageHeader } from '../components/ui/PageHeader';
import { DocumentDeliveryComposer } from '../components/DocumentDeliveryComposer';
import { useResumableDraft } from '../hooks/useResumableDraft';
import { DraftRecovery } from '../components/ui/DraftRecovery';
import { useTableWorkspace } from '../hooks/useTableWorkspace';
import { TableWorkspaceControls } from '../components/ui/TableWorkspaceControls';
import React, { useEffect, useRef, useState } from 'react';
import { tabKeyboard } from '../components/operations/tabKeyboard';
import api from '../services/api';
import PurchaseOrderDetail from '../components/operations/PurchaseOrderDetail';
import { Link, useSearchParams } from 'react-router-dom';
import { useAuth } from '../context/AuthContext';
import { canPublishDocuments, canDeleteDocuments } from '../utils/recordWriteAccess';
import { hasPermission } from '../utils/permissions';
import { useDebouncedValue } from '../hooks/useDebouncedValue';
import useUnsavedChanges from '../hooks/useUnsavedChanges';
import { formatCentralDate, formatCentralDateTime } from '../utils/centralTime';
import { Modal } from '../components/ui/Modal';
import {
  PlusIcon,
  CheckCircleIcon,
  BuildingOfficeIcon,
  ClipboardDocumentListIcon,
  ChartBarIcon,
  TrashIcon,
} from '@heroicons/react/24/outline';
import { MiniStat, MiniStatStrip } from '../components/cockpit';
import { AslStatusPill } from '../components/suppliers/AslStatusPill';
import { SupplierApprovalWarnings } from '../components/suppliers/SupplierApprovalWarnings';
import type { AslStatus, SupplierApprovalCheck, SupplierApprovalWarning } from '../types/supplierApproval';
import { aslStatusLabel, isOfferedForPurchaseOrders } from '../utils/supplierApproval';
import { QualityClauseChecklist } from '../components/purchasing/QualityClauseChecklist';
import { QualityFlowdownSettings } from '../components/purchasing/QualityFlowdownSettings';
import type { POQualityClause } from '../types/poFlowdown';
import { defaultQualityClauseCodes } from '../utils/qualityFlowdown';
import {
  Button,
  ConfirmDialog,
  EmptyState,
  ErrorState,
  FormField,
  LoadingButton,
  StatusBadge,
  useToast,
  DataTable,
  DataTableColumn,
  MobileDataCard,
} from '../components/ui';

interface Vendor {
  id: number;
  code: string;
  name: string;
  contact_name?: string;
  email?: string;
  phone?: string;
  address_line1?: string;
  address_line2?: string;
  city?: string;
  state?: string;
  postal_code?: string;
  country?: string;
  payment_terms?: string;
  is_approved: boolean;
  is_as9100_certified: boolean;
  is_iso9001_certified: boolean;
  is_active?: boolean;
  notes?: string;
  version?: number;
  updated_at?: string | null;
  // Approved Supplier List status (AS9100D 8.4). Read-only here: it is written only by
  // Supplier Scorecards → Approved Supplier List (Update approval / Import ASL). While it is
  // set, `is_approved` FOLLOWS it and the vendor PUT refuses a contradicting value (409).
  approval_status?: AslStatus | null;
  reevaluation_due?: string | null;
  // Soft-delete provenance. Populated ONLY by the deleted view
  // (GET /purchasing/vendors?deleted_only=true); undefined on every live row, which is
  // exactly how the two books stay tellable apart in one shared row shape. Same three
  // fields, same tri-state, as PurchaseOrder below — the two archives are one feature.
  is_deleted?: boolean;
  deleted_at?: string;
  deleted_by_name?: string;
  // What a restore will put `is_active` back to. Restore PRESERVES the pre-delete state
  // (a supplier the shop deliberately switched off comes back switched off), so this is
  // the only thing that can answer "what do I get if I click Restore?" BEFORE the click:
  // `is_active` itself is useless here — the delete forces it false on every deleted row.
  //
  //   false     -> comes back INACTIVE (the case the operator must be warned about)
  //   true      -> comes back active
  //   null      -> deleted before migration 082 existed, so the prior state was never
  //               recorded. Also comes back INACTIVE: restore_vendor resolves that unknown
  //               with COALESCE(is_active_before_delete, FALSE), on the AS9100D 8.4 ground
  //               that the safe answer for an unknown approved-supplier flag is OFF.
  //               Read that off the ENDPOINT, not this comment, if the two ever disagree.
  //   undefined -> THE SERVER DID NOT REPORT IT (see below)
  //
  // ON THE WIRE: VendorResponse carries it on the deleted view. `undefined` is kept
  // meaningful anyway, and the "Restores As" column hides itself when it is — the SPA and
  // the API deploy separately (Vercel / Railway), so this page can be live against a
  // backend that predates the field. Hiding the column then is the correct answer:
  // claiming "Active" for a vendor the server will hand back deactivated is the one thing
  // this field exists to prevent. Not dead code — a rolling-deploy window.
  is_active_before_delete?: boolean | null;
}

interface PurchaseOrder {
  id: number;
  po_number: string;
  vendor_id: number;
  vendor_name?: string;
  status: string;
  order_date?: string;
  required_date?: string;
  total: number;
  line_count: number;
  // Soft-delete provenance. Populated ONLY by the deleted view
  // (GET /purchasing/purchase-orders?deleted_only=true); undefined on every live row,
  // which is exactly how the two views stay tellable apart in one shared row shape.
  is_deleted?: boolean;
  deleted_at?: string;
  deleted_by_name?: string;
}

interface Part {
  id: number;
  part_number: string;
  name: string;
}

interface VendorDocument {
  id: number;
  document_number: string;
  revision: string;
  title: string;
  document_type: string;
  description?: string;
  file_name?: string;
  file_size?: number;
  mime_type?: string;
  created_at: string;
}

interface DocumentType {
  value: string;
  label: string;
}

type TabType = 'orders' | 'vendors' | 'flowdown';

// Which book of purchase orders the Orders tab is showing. Mutually exclusive on
// purpose (see the segmented control in the Orders tab): a deleted PO is a RECORD,
// not a workable order, so it must never sit in the same list as a live one where
// somebody could print it, send it, or receive against it by mistake.
type POView = 'active' | 'deleted';

// The vendor twin of POView, and mutually exclusive for the same reason: a deleted
// vendor is a RECORD, not a supplier anyone should be able to put on a purchase order.
// Three books, never merged into one table. 'active' is the selectable supplier list;
// 'inactive' is live records the shop has switched OFF (still real records, just not
// orderable); 'deleted' is the soft-delete archive. The middle one is not cosmetic: a
// vendor restored from the archive comes back with the is_active it had when it was
// deleted, and every pre-082 deletion comes back INACTIVE -- so without this view a
// restored vendor would land on NO screen in the app, and the deliberate, audited
// reactivation the restore semantics depend on could not be performed at all.
type VendorView = 'active' | 'inactive' | 'deleted';

// Blank form states for the create modals. Module-level constants so the
// unsaved-changes dirty checks can compare against the pristine shape.
const BLANK_PO = {
  vendor_id: 0,
  required_date: '',
  notes: '',
  lines: [] as Array<{ part_id: number; quantity_ordered: number; unit_price: number }>,
  // The buyer's quality flow-down clause choice. `null` = untouched, so the checklist shows
  // (and the create sends) the catalog's default clauses; a list once the buyer changes it.
  // Part of the draft so a resumed draft keeps the choice and the dirty check sees a change.
  quality_clause_codes: null as string[] | null,
};

const BLANK_VENDOR = {
  code: '',
  name: '',
  contact_name: '',
  email: '',
  phone: '',
  is_approved: false,
  payment_terms: '',
};

const BLANK_EDIT_VENDOR = {
  code: '',
  name: '',
  contact_name: '',
  email: '',
  phone: '',
  address_line1: '',
  address_line2: '',
  city: '',
  state: '',
  postal_code: '',
  country: 'US',
  payment_terms: '',
  is_approved: false,
  is_as9100_certified: false,
  is_iso9001_certified: false,
  is_active: true,
  notes: '',
};

export default function Purchasing() {
  const { showToast } = useToast();
  const [actionBusy, setActionBusy] = useState(false);
  const [actionError, setActionError] = useState('');
  const { user } = useAuth();
  const canPublish = canPublishDocuments(user);
  const canDeleteDocument = canDeleteDocuments(user);
  // Mirror the backend role gates so no button 403s:
  // - POST /purchasing/purchase-orders allows admin/manager/supervisor → purchasing:create
  // - PO send and vendor create are admin/manager only → purchasing:approve (same role set)
  const canCreatePO = hasPermission(user?.role, 'purchasing:create');
  const canSendPO = hasPermission(user?.role, 'purchasing:approve');
  const canCreateVendor = hasPermission(user?.role, 'purchasing:approve');
  // Soft-delete of POs and vendors is admin/manager only (DELETE endpoints use
  // require_role([ADMIN, MANAGER])); a superuser qualifies too.
  const canDeletePurchasing = user?.role === 'admin' || user?.role === 'manager' || !!user?.is_superuser;
  // History and reviewed attachments remain readable when approval is removed.
  const canViewEmail = canDeletePurchasing && hasPermission(user?.role, 'purchasing:view');
  // Restoring a soft-deleted PO tracks POST /purchasing/purchase-orders/{id}/restore
  // (require_role([ADMIN, MANAGER]); superuser qualifies) — today the same role set as
  // canDeletePurchasing, but a separate constant so a future change to either gate cannot
  // silently move the other. The deleted VIEW is deliberately not gated: the list endpoint
  // stays on get_current_user because it returns rows this reader could already see before
  // the delete. Only the verb is privileged, so only the button is hidden.
  //
  // PLATFORM_ADMIN is omitted, matching canDeletePurchasing and the house convention noted
  // at Receiving.tsx:364 — the UI does not surface purchasing write controls to it. That is
  // narrower than the server, which admits PLATFORM_ADMIN unconditionally (api/deps.py ::
  // require_role short-circuits on it before the role list is read), so this errs toward a
  // hidden control rather than a button that 403s. Deliberate, not a mismatch to "fix" on
  // its own — the two purchasing gates move together or not at all.
  const canRestorePO = user?.role === 'admin' || user?.role === 'manager' || !!user?.is_superuser;
  // POST /purchasing/vendors/{id}/restore carries the identical server gate
  // (require_role([ADMIN, MANAGER]); superuser qualifies; PLATFORM_ADMIN omitted here for
  // the same reason as above). Its own constant rather than reusing canRestorePO, on the
  // same principle: the two verbs are separate endpoints and a future change to one must
  // not silently move the other. The deleted VIEW is again ungated — `deleted_only` on
  // GET /purchasing/vendors stays on get_current_user.
  const canRestoreVendor = user?.role === 'admin' || user?.role === 'manager' || !!user?.is_superuser;
  // The quality flow-down settings (profile + clause catalog) are written by
  // PUT /purchasing/flowdown-profile and POST/PUT /purchasing/quality-clauses, all
  // require_role([ADMIN, MANAGER, QUALITY]); superuser qualifies. PLATFORM_ADMIN omitted for the
  // house reason given at canRestorePO. The tab is hidden from everyone else rather than shown
  // read-only: the profile and catalog are configuration, and a buyer sees their effect on the
  // PO form and the printed PO.
  const canManageFlowdown =
    user?.role === 'admin' || user?.role === 'manager' || user?.role === 'quality' || !!user?.is_superuser;
  const [searchParams, setSearchParams] = useSearchParams();
  const detailPOId = Number(searchParams.get('po') || 0);
  const openPODetail = (id: number) => {
    const next = new URLSearchParams(searchParams);
    next.set('po', String(id));
    setSearchParams(next);
  };
  const closePODetail = () => {
    const next = new URLSearchParams(searchParams);
    next.delete('po');
    setSearchParams(next);
  };
  const [activeTab, setActiveTab] = useState<TabType>('orders');
  // The Quality flow-down panel mounts on first entry (its reads stay off the default page
  // load) and then STAYS mounted, hidden, across tab switches: it holds an unsaved-changes
  // guarded form, and unmounting it on a tab click would drop an edit without asking.
  const [flowdownVisited, setFlowdownVisited] = useState(false);
  const [vendors, setVendors] = useState<Vendor[]>([]);
  const [purchaseOrders, setPurchaseOrders] = useState<PurchaseOrder[]>([]);
  const [parts, setParts] = useState<Part[]>([]);
  const [loading, setLoading] = useState(true);
  const [loadError, setLoadError] = useState(false);
  const [vendorDocsError, setVendorDocsError] = useState(false);
  const [poSearch, setPoSearch] = useState(searchParams.get('search') || '');
  const debouncedPoSearch = useDebouncedValue(poSearch, 250);
  // An explicit empty filter retains the all-status view (including saved views).
  const poStatusFilter = searchParams.get('poStatus') ?? (searchParams.has('po') ? '' : 'open');
  const hasSpecificPOStatus = !!poStatusFilter && poStatusFilter !== 'open';
  const [statusPOs, setStatusPOs] = useState<PurchaseOrder[]>([]);
  const [statusPOLoading, setStatusPOLoading] = useState(false);
  const [statusPOError, setStatusPOError] = useState(false);
  const [statusRetry, setStatusRetry] = useState(0);
  useEffect(() => {
    let active = true;
    if (!hasSpecificPOStatus) { setStatusPOLoading(false); setStatusPOError(false); return; }
    setStatusPOLoading(true);
    setStatusPOError(false);
    api
      .getPurchaseOrders({ status: poStatusFilter })
      .then(rows => {
        if (active) setStatusPOs(rows);
      })
      .catch(() => {
        if (active) setStatusPOError(true);
      })
      .finally(() => {
        if (active) setStatusPOLoading(false);
      });
    return () => {
      active = false;
    };
  }, [poStatusFilter, hasSpecificPOStatus, statusRetry]);

  // The deleted-PO book. Kept in its OWN state rather than merged into
  // `purchaseOrders`, and fetched LAZILY the first time the user switches into the
  // Deleted view — so the default page load emits exactly the requests it always did,
  // and no live-PO count (the KPI strip, the tab badge) can ever pick up a deleted row.
  const [poView, setPoView] = useState<POView>('active');
  const [deletedPOs, setDeletedPOs] = useState<PurchaseOrder[]>([]);
  const [deletedPOsLoading, setDeletedPOsLoading] = useState(false);
  const [deletedPOsError, setDeletedPOsError] = useState(false);
  // Restore is server-GATED (400 if the PO is not actually deleted, 403 below
  // admin/manager), so it stays NON-OPTIMISTIC: the row moves only after the server
  // says yes. Holding the in-flight PO's id rather than a bare boolean lets the one
  // row that was clicked show the spinner while the rest merely disable.
  const [restorePOPendingId, setRestorePOPendingId] = useState<number | null>(null);

  // The deleted-vendor book. Same shape and same reasoning as the deleted-PO block
  // above: its own state so no live-vendor count (the tab badge, the KPI strip) can pick
  // up a deleted row, and fetched lazily on entry into the Deleted view so the default
  // page load emits exactly the requests it always did.
  const [vendorView, setVendorView] = useState<VendorView>('active');
  const [deletedVendors, setDeletedVendors] = useState<Vendor[]>([]);
  const [deletedVendorsLoading, setDeletedVendorsLoading] = useState(false);
  const [deletedVendorsError, setDeletedVendorsError] = useState(false);
  const [restoreVendorPendingId, setRestoreVendorPendingId] = useState<number | null>(null);

  // The deactivated-vendor book. Same shape and same lazy-on-entry rule as the deleted
  // one above, and kept OUT of `vendors` for the same reason: `vendors` feeds the PO
  // vendor picker and the tab/KPI counts, and a deactivated supplier must not appear in
  // any of them -- POST /purchasing/purchase-orders refuses one outright.
  const [inactiveVendors, setInactiveVendors] = useState<Vendor[]>([]);
  const [inactiveVendorsLoading, setInactiveVendorsLoading] = useState(false);
  const [inactiveVendorsError, setInactiveVendorsError] = useState(false);

  const [showPOModal, setShowPOModal] = useState(false);
  const [showVendorModal, setShowVendorModal] = useState(false);
  const [showEditVendorModal, setShowEditVendorModal] = useState(false);
  const [showAddPartModal, setShowAddPartModal] = useState(false);
  const [addPartForLineIndex, setAddPartForLineIndex] = useState<number | null>(null);
  const [selectedVendor, setSelectedVendor] = useState<Vendor | null>(null);
  const [vendorDocuments, setVendorDocuments] = useState<VendorDocument[]>([]);
  const [documentTypes, setDocumentTypes] = useState<DocumentType[]>([]);
  const [vendorDocsLoading, setVendorDocsLoading] = useState(false);

  // Soft-delete confirm targets + in-flight guards. These deletes are
  // server-GATED (a PO with received material / a vendor with active POs is
  // refused with an actionable 400), so the flow stays non-optimistic: await
  // the call, then reflect only what the server returns.
  const [deletePOTarget, setDeletePOTarget] = useState<PurchaseOrder | null>(null);
  const [deletePOPending, setDeletePOPending] = useState(false);
  const [deleteVendorTarget, setDeleteVendorTarget] = useState<Vendor | null>(null);
  const [deleteVendorPending, setDeleteVendorPending] = useState(false);
  const [deleteVendorDocTarget, setDeleteVendorDocTarget] = useState<VendorDocument | null>(null);
  const [deleteVendorDocPending, setDeleteVendorDocPending] = useState(false);
  const [emailPOId, setEmailPOId] = useState<number | null>(null);
  const [sendPOTarget, setSendPOTarget] = useState<PurchaseOrder | null>(null);
  const [sendPOPending, setSendPOPending] = useState(false);

  const [newPO, setNewPO] = useState(BLANK_PO);

  // Active quality clauses for the Create PO checklist. Read LAZILY each time the modal opens,
  // so the default page load emits exactly the requests it always did and a clause Quality
  // just added or retired is reflected. `null` = loading. A failed read (an API that predates
  // the flow-down, a network blip) never blocks the create: the field is then left off the
  // request and the server applies the catalog defaults.
  const [poClauses, setPoClauses] = useState<POQualityClause[] | null>(null);
  const [poClausesError, setPoClausesError] = useState(false);
  useEffect(() => {
    if (!showPOModal) return;
    let active = true;
    setPoClauses(null);
    setPoClausesError(false);
    Promise.resolve()
      .then(() => api.getPOQualityClauses())
      .then(rows => {
        if (active) setPoClauses(Array.isArray(rows) ? rows : []);
      })
      .catch(() => {
        if (active) setPoClausesError(true);
      });
    return () => {
      active = false;
    };
  }, [showPOModal]);
  const poDefaultClauseCodes = poClauses ? defaultQualityClauseCodes(poClauses) : [];
  const poSelectedClauseCodes = newPO.quality_clause_codes ?? poDefaultClauseCodes;

  const [newVendor, setNewVendor] = useState(BLANK_VENDOR);

  const [editVendorForm, setEditVendorForm] = useState(BLANK_EDIT_VENDOR);
  // Snapshot captured when the edit-vendor modal opens; the dirty check
  // compares against it (Materials.tsx idiom).
  const [initialEditVendorForm, setInitialEditVendorForm] = useState(BLANK_EDIT_VENDOR);

  // Approved Supplier List check for the PO being drafted (POST /purchasing/supplier-approval-check,
  // a pure read). Advisory warnings show amber; a Disqualified vendor is the one hard stop —
  // the server refuses the create (409) and the form says so before the click. Keyed on the
  // vendor + the distinct line parts and debounced, so typing quantities never re-checks.
  const [aslCheck, setAslCheck] = useState<SupplierApprovalCheck | null>(null);
  const poPartIds = Array.from(new Set(newPO.lines.map(line => line.part_id).filter(id => id > 0))).sort(
    (a, b) => a - b
  );
  const aslCheckKey = showPOModal && newPO.vendor_id > 0 ? `${newPO.vendor_id}:${poPartIds.join(',')}` : '';
  const debouncedAslCheckKey = useDebouncedValue(aslCheckKey, 300);
  useEffect(() => {
    if (!debouncedAslCheckKey) {
      setAslCheck(null);
      return;
    }
    const [vendorPart, partsPart] = debouncedAslCheckKey.split(':');
    let active = true;
    // Advisory only: a failed check (older API, network) must never block the form, so any
    // failure — even a synchronous one — just clears the panel.
    Promise.resolve()
      .then(() =>
        api.checkSupplierApproval({
          vendor_id: Number(vendorPart),
          part_ids: partsPart ? partsPart.split(',').map(Number) : [],
        })
      )
      .then(result => {
        if (active) setAslCheck(result ?? null);
      })
      .catch(() => {
        if (active) setAslCheck(null);
      });
    return () => {
      active = false;
    };
  }, [debouncedAslCheckKey]);
  const currentAslCheck = aslCheck && aslCheck.vendor_id === newPO.vendor_id ? aslCheck : null;

  // Unsaved-changes guards: every Cancel/Close/backdrop path of the three form
  // modals is gated with confirmDiscard() so in-progress edits aren't silently
  // dropped; beforeunload is covered while dirty. The create modals reset to
  // their blank shape on every (confirmed) close, so their snapshot is the
  // blank constant itself.
  const isPODirty = showPOModal && JSON.stringify(newPO) !== JSON.stringify(BLANK_PO);
  const poDraft = useResumableDraft({ namespace: 'purchasing', value: newPO, dirty: isPODirty, enabled: showPOModal,
    valid: (data: unknown): data is typeof newPO => {
      const saved = data as typeof newPO | null;
      return !!saved && typeof saved.vendor_id === 'number' && Array.isArray(saved.lines)
        && saved.lines.every(line => !!line && typeof line.part_id === 'number' && typeof line.quantity_ordered === 'number' && typeof line.unit_price === 'number')
        // Drafts saved before the flow-down existed carry no key at all; restore fills in null.
        && (saved.quality_clause_codes == null
          || (Array.isArray(saved.quality_clause_codes) && saved.quality_clause_codes.every(code => typeof code === 'string')));
    }, restore: saved => setNewPO({ ...BLANK_PO, ...saved }),
  });
  const isVendorDirty = showVendorModal && JSON.stringify(newVendor) !== JSON.stringify(BLANK_VENDOR);
  const isEditVendorDirty =
    showEditVendorModal && JSON.stringify(editVendorForm) !== JSON.stringify(initialEditVendorForm);
  const { confirmDiscard: confirmDiscardPO } = useUnsavedChanges(isPODirty);
  const { confirmDiscard: confirmDiscardVendor } = useUnsavedChanges(isVendorDirty);
  const { confirmDiscard: confirmDiscardEditVendor } = useUnsavedChanges(isEditVendorDirty);

  // Cancel/Close gates. The successful submit paths close their modal directly
  // (never through these), so saving never prompts.
  const requestClosePOModal = () => {
    if (!confirmDiscardPO()) return;
    setShowPOModal(false);
    setNewPO(BLANK_PO);
  };

  const requestCloseVendorModal = () => {
    if (!confirmDiscardVendor()) return;
    setShowVendorModal(false);
    setNewVendor(BLANK_VENDOR);
  };

  const requestCloseEditVendorModal = () => {
    if (!confirmDiscardEditVendor()) return;
    setShowEditVendorModal(false);
  };

  const [newPart, setNewPart] = useState({
    part_number: '',
    name: '',
    description: '',
    part_type: 'purchased',
    unit_of_measure: 'EA',
    unit_cost: 0,
  });

  const [vendorDocForm, setVendorDocForm] = useState({
    title: '',
    document_type: 'certificate',
    description: '',
    revision: 'A',
    file: null as File | null,
  });

  // Once-per-id latch for the `?po=` deep-link fallback fetch below.
  const deepLinkedPoIdRef = useRef<number | null>(null);
  // Monotonic request id for the deleted-PO reads — see loadDeletedPOs.
  const deletedPOsRequestRef = useRef(0);
  // Monotonic request id for the deleted-vendor reads — see loadDeletedVendors.
  const deletedVendorsRequestRef = useRef(0);
  // Monotonic request id for the deactivated-vendor reads — see loadInactiveVendors.
  const inactiveVendorsRequestRef = useRef(0);
  // Once-per-id latch for the `?vendor=` deep-link fallback below.
  const deepLinkedVendorIdRef = useRef<number | null>(null);

  useEffect(() => {
    loadData();
  }, []);

  useEffect(() => {
    const vendorId = Number(searchParams.get('vendor') || 0);
    const poId = Number(searchParams.get('po') || 0);

    if (!vendorId) {
      // Allow a later click on the same deep link to re-attempt the fallback fetch.
      deepLinkedVendorIdRef.current = null;
    } else if (vendors.length > 0 && selectedVendor?.id !== vendorId) {
      const vendor = vendors.find(v => v.id === vendorId);
      if (vendor) {
        selectTab('vendors');
        openEditVendorModal(vendor);
      } else if (deepLinkedVendorIdRef.current !== vendorId) {
        // NOT on the active list. Overwhelmingly this is a DEACTIVATED vendor — including
        // every vendor just restored from the archive, since restore preserves the
        // pre-delete state and a pre-082 deletion comes back switched off. Silently doing
        // nothing here is worse than a 404: the link looks like it worked. The ref latch
        // is not optional — `vendors` is in this effect's dependency array, so an
        // unlatched miss path re-runs on every render.
        deepLinkedVendorIdRef.current = vendorId;
        void openDeepLinkedInactiveVendor(vendorId);
      }
    }

    if (!poId) {
      // Allow a later click on the same deep link to re-attempt the fetch.
      deepLinkedPoIdRef.current = null;
    } else if (!loading && !loadError) {
      const po = purchaseOrders.find(order => order.id === poId);
      if (po) {
        // Land on the ACTIVE book: the term below names a live PO, and against the
        // Deleted view it would render an empty table reading as "the PO is gone".
        setActiveTab('orders');
        setPoView('active');
        setPoSearch(po.po_number);
      } else if (deepLinkedPoIdRef.current !== poId) {
        // The PO is not in the loaded list — list_purchase_orders excludes
        // CLOSED/CANCELLED — so re-fetch it by id and merge the row in rather
        // than silently doing nothing (a silent miss looks like success, which
        // is worse than a 404).
        //
        // The ref guard is NOT optional: `purchaseOrders` is in this effect's
        // dependency array and the fetch WRITES it, so without a once-per-id
        // latch the miss path is an infinite fetch loop.
        deepLinkedPoIdRef.current = poId;
        setActiveTab('orders');
        setPoView('active');
      }
    }
  }, [searchParams, vendors, purchaseOrders, selectedVendor?.id, loading, loadError]);

  /**
   * Reload the page's live data.
   *
   * Returns the freshly-read ACTIVE vendors (null if the read failed) purely so
   * `handleRestoreVendor` can tell whether a just-restored vendor came back active. That
   * is not cosmetic: `api.getVendors()` sends no params, so the server's `active_only`
   * default applies and a vendor restored to INACTIVE is absent from this array — which
   * is precisely the "it worked, but it is not where you will look for it" case the
   * warning toast exists for. Reading it off the reload costs no extra request and, unlike
   * the row's own `is_active`, is available today.
   */
  const loadData = async (): Promise<Vendor[] | null> => {
    setLoading(true);
    setLoadError(false);
    try {
      const [vendorsRes, posRes, partsRes] = await Promise.all([
        api.getVendors(),
        api.getPurchaseOrders(),
        api.getParts({ active_only: true, item_group: 'all' }),
      ]);
      setVendors(vendorsRes);
      setPurchaseOrders(posRes);
      setParts(partsRes);
      return vendorsRes as Vendor[];
    } catch (err) {
      console.error('Failed to load purchasing data:', err);
      setLoadError(true);
      return null;
    } finally {
      setLoading(false);
    }
  };

  /**
   * Load the deleted-PO book.
   *
   * `deleted_only=true` is the ONLY way any caller sees a soft-deleted PO — every
   * other read of this endpoint hard-filters `is_deleted == False` — so without this
   * fetch the Restore control below would have nothing to act on. Kept out of
   * `loadData` deliberately: it runs only when the user asks for the Deleted view, and
   * carries its own loading/error state so a failure here degrades that one table
   * instead of blanking the whole page.
   */
  const loadDeletedPOs = async () => {
    // Request-sequence latch. Entering the view fires a read, so Deleted → Active →
    // Deleted can leave two in flight; without this the SLOWER (older) response wins and
    // paints a stale archive — the exact condition the re-fetch-on-every-entry rule above
    // exists to prevent. Same shape as `deepLinkedPoIdRef` below.
    const requestId = deletedPOsRequestRef.current + 1;
    deletedPOsRequestRef.current = requestId;
    setDeletedPOsLoading(true);
    setDeletedPOsError(false);
    try {
      const rows = await api.getPurchaseOrders({ deleted_only: true });
      if (deletedPOsRequestRef.current !== requestId) return;
      setDeletedPOs(rows);
    } catch (err) {
      console.error('Failed to load deleted purchase orders:', err);
      if (deletedPOsRequestRef.current !== requestId) return;
      setDeletedPOsError(true);
    } finally {
      if (deletedPOsRequestRef.current === requestId) setDeletedPOsLoading(false);
    }
  };

  const showPOView = (view: POView) => {
    setPoView(view);
    // Fetch on every entry into the Deleted view, not just the first: somebody else may
    // have deleted or restored a PO since, and a stale archive is how you end up clicking
    // Restore on a row the server will refuse.
    if (view === 'deleted') void loadDeletedPOs();
  };

  /**
   * Leave the Orders tab. `poView` is state nothing else resets, and every entry into the
   * Deleted view is supposed to re-read it — so a tab round-trip (Orders → Vendors →
   * Orders) would otherwise re-open the archive on rows fetched minutes ago, with no
   * fetch, which is precisely what `showPOView` re-reads to avoid. The `?po=` deep link
   * has the same problem from the other side: it selects the Orders tab and sets a search
   * term for a LIVE PO, which against the Deleted view renders an empty table that reads
   * as "the PO you were sent is gone". Both are fixed by landing on the active book.
   */
  const selectTab = (tab: TabType) => {
    setActiveTab(tab);
    if (tab === 'flowdown') setFlowdownVisited(true);
    if (tab !== 'orders') setPoView('active');
    // Same rule for the vendor archive, and for the same reason: every entry into a
    // Deleted view is supposed to re-read it, so a tab round-trip must not re-open one on
    // rows fetched minutes ago. It also keeps the `?vendor=` deep link landing on the
    // active book, where the vendor it opens the edit modal for actually is.
    if (tab !== 'vendors') setVendorView('active');
  };

  /**
   * Undo a soft delete (compliance invariant 3 — the record was never destroyed, only
   * hidden). Restore is server-GATED, so this is NON-OPTIMISTIC: nothing moves in the UI
   * until the call resolves. On success both books are re-read, which is what takes the
   * row out of the Deleted view and puts it back in the active one; on failure the row
   * stays where it is and the server's `detail` is surfaced verbatim.
   */
  const handleRestorePO = async (po: PurchaseOrder) => {
    if (restorePOPendingId !== null) return;
    setRestorePOPendingId(po.id);
    try {
      await api.restorePurchaseOrder(po.id);
      // The restore SUCCEEDED — but succeeding is not the same as being findable, and a
      // plain success toast here would send someone hunting for a record that is on no
      // list they can open. The active book is `getPurchaseOrders()` with no status, and
      // that endpoint excludes CLOSED and CANCELLED by default, so a restored PO in either
      // status leaves the Deleted view without appearing in the Active one. That is not an
      // edge case: the deleted view's whole status carve-out exists because a
      // cancelled-then-deleted PO is the likeliest thing anyone wants back. `warning` is
      // the house variant for "it worked, but not everything you expected" — success would
      // hide the shortfall, error would claim a failure that did not happen.
      const offActiveList = po.status === 'closed' || po.status === 'cancelled';
      if (offActiveList) {
        showToast(
          'warning',
          `Purchase order ${po.po_number} restored. It is ${po.status}, so it stays off the ` +
            'active list until its status changes.'
        );
      } else {
        showToast('success', `Purchase order ${po.po_number} restored`);
      }
      await Promise.all([loadData(), loadDeletedPOs()]);
    } catch (err: any) {
      showToast('error', err.response?.data?.detail || 'Failed to restore purchase order');
      // A 4xx means the SERVER disagrees with what this table is showing — overwhelmingly
      // "Purchase order is not deleted", i.e. somebody else restored it while this archive
      // sat open. Re-read so the phantom row goes away; otherwise every further click
      // reproduces the same refusal until the user leaves and re-enters the view. Still
      // non-optimistic: the row moves only because the server's next answer moved it.
      // Deliberately NOT on 5xx/offline — that tells us nothing about the row, and a
      // failing re-read would swap the archive for an error state over a transient blip.
      const statusCode = err.response?.status;
      if (typeof statusCode === 'number' && statusCode >= 400 && statusCode < 500) {
        await loadDeletedPOs();
      }
    } finally {
      setRestorePOPendingId(null);
    }
  };

  /**
   * Load the deleted-vendor book.
   *
   * `deleted_only=true` is the ONLY way any caller sees a soft-deleted vendor, and the
   * vendor-read tightening that shipped just before this made that gap sharp: a deleted
   * vendor is now unresolvable on five write paths, with nothing in the UI able to undo
   * the delete. This fetch is what gives the Restore control below something to act on.
   *
   * Deliberately sends `deleted_only` ALONE. `active_only` defaults to true server-side
   * and the delete forces `is_active = false`, so passing it would ask for rows that
   * cannot exist; the endpoint carves it out of this view for that exact reason.
   */
  const loadDeletedVendors = async () => {
    // Request-sequence latch, same as loadDeletedPOs: entering the view fires a read, so
    // Deleted -> Active -> Deleted can leave two in flight and without this the SLOWER
    // (older) response wins and paints a stale archive.
    const requestId = deletedVendorsRequestRef.current + 1;
    deletedVendorsRequestRef.current = requestId;
    setDeletedVendorsLoading(true);
    setDeletedVendorsError(false);
    try {
      const rows = await api.getVendors({ deleted_only: true });
      if (deletedVendorsRequestRef.current !== requestId) return;
      setDeletedVendors(rows);
    } catch (err) {
      console.error('Failed to load deleted vendors:', err);
      if (deletedVendorsRequestRef.current !== requestId) return;
      setDeletedVendorsError(true);
    } finally {
      if (deletedVendorsRequestRef.current === requestId) setDeletedVendorsLoading(false);
    }
  };

  /**
   * Load the deactivated-vendor book: LIVE vendors (not deleted) whose `is_active` is
   * false.
   *
   * This view is what makes the restore semantics workable. Restore puts `is_active` back
   * to the value it had at delete time, and every vendor deleted before migration 082
   * comes back INACTIVE — so on the existing production population, restoring lands the
   * vendor here 100% of the time. Every other surface filters it out (the Vendors list is
   * `active_only` server-side, global search filters `is_active`, the PO picker only
   * offers approved-and-active rows), so without this table the "deliberate, separately
   * audited reactivation" the whole design rests on could not be performed from the app
   * at all — only by hand-crafting a PUT.
   *
   * `active_only: false` is the only relevant knob the endpoint has: it returns ALL live
   * vendors, and the inactive half is picked out here. Deliberately `=== false` rather
   * than a falsy test — `is_active` is optional on the wire, and treating "absent" as
   * "inactive" would put live suppliers in a table whose whole message is "these are
   * switched off".
   */
  const loadInactiveVendors = async () => {
    // Request-sequence latch, same as loadDeletedVendors: entering the view fires a read,
    // so Inactive -> Active -> Inactive can leave two in flight and without this the
    // SLOWER (older) response wins and paints a stale list.
    const requestId = inactiveVendorsRequestRef.current + 1;
    inactiveVendorsRequestRef.current = requestId;
    setInactiveVendorsLoading(true);
    setInactiveVendorsError(false);
    try {
      const rows = await api.getVendors({ active_only: false });
      if (inactiveVendorsRequestRef.current !== requestId) return;
      setInactiveVendors((rows as Vendor[]).filter(v => v.is_active === false));
    } catch (err) {
      console.error('Failed to load inactive vendors:', err);
      if (inactiveVendorsRequestRef.current !== requestId) return;
      setInactiveVendorsError(true);
    } finally {
      if (inactiveVendorsRequestRef.current === requestId) setInactiveVendorsLoading(false);
    }
  };

  /**
   * `?vendor=<id>` fallback for a vendor that is not on the active list.
   *
   * Lands the user on the Inactive view with the edit modal already open, which is the
   * reactivation path. If the id is not live at all it is deleted (or another tenant's),
   * and the honest answer is an error toast — the Deleted view is deliberately NOT opened
   * for it, because that view offers Restore, and restoring a vendor is a decision
   * somebody must arrive at on purpose rather than be walked into by a link.
   */
  const openDeepLinkedInactiveVendor = async (vendorId: number) => {
    try {
      const rows = (await api.getVendors({ active_only: false })) as Vendor[];
      const vendor = rows.find(v => v.id === vendorId);
      if (!vendor) {
        showToast('error', 'Vendor not found — it may have been deleted.');
        return;
      }
      setInactiveVendors(rows.filter(v => v.is_active === false));
      selectTab('vendors');
      setVendorView('inactive');
      openEditVendorModal(vendor);
    } catch (err) {
      console.error('Failed to load deep-linked vendor:', err);
      showToast('error', 'Could not open that vendor.');
    }
  };

  const showVendorView = (view: VendorView) => {
    setVendorView(view);
    // Re-read on every entry, not just the first — somebody else may have deleted,
    // restored or reactivated a vendor since, and a stale list is how you end up clicking
    // Restore on a row the server will refuse.
    if (view === 'deleted') void loadDeletedVendors();
    if (view === 'inactive') void loadInactiveVendors();
  };

  /**
   * Undo a vendor soft delete (compliance invariant 3 — the record was never destroyed,
   * only hidden). Server-GATED, so NON-OPTIMISTIC: nothing moves until the call resolves.
   *
   * One deliberate difference from `handleRestorePO`: the reload happens BEFORE the
   * toast, because the reload is what tells us which toast to show. Restore preserves the
   * vendor's pre-delete `is_active`, so a supplier that had been switched off comes back
   * switched off — it leaves this archive without appearing on the Vendors tab, since
   * that list is `active_only` server-side. A plain success toast there would send
   * someone hunting for a supplier that is on no list they can open. `warning` is the
   * house variant for "it worked, but not everything you expected": success would hide
   * the shortfall, error would claim a failure that did not happen.
   *
   * The membership test is a proxy, and honestly so: a vendor deleted AGAIN by someone
   * else between the restore and the reload would also be missing, and would draw the
   * same message. That race is rarer than the case being described, and the row itself is
   * re-read either way, so the archive still ends up correct.
   */
  const handleRestoreVendor = async (vendor: Vendor) => {
    if (restoreVendorPendingId !== null) return;
    setRestoreVendorPendingId(vendor.id);
    try {
      await api.restoreVendor(vendor.id);
      const [freshVendors] = await Promise.all([loadData(), loadDeletedVendors()]);
      // `null` = the reload itself failed, so we know nothing about where the vendor
      // landed. Fall back to the plain success toast rather than guessing: the restore
      // genuinely did succeed, and the page is already showing its own load error.
      const offVendorList = freshVendors !== null && !freshVendors.some(v => v.id === vendor.id);
      if (offVendorList) {
        showToast(
          'warning',
          `Vendor ${vendor.name} restored as INACTIVE — restore puts back the state it had ` +
            'when it was deleted, or inactive when that was never recorded. It stays off the ' +
            'vendor list, and off purchase orders, until someone reactivates it under ' +
            'Vendors → Inactive.'
        );
      } else {
        showToast('success', `Vendor ${vendor.name} restored`);
      }
    } catch (err: any) {
      showToast('error', err.response?.data?.detail || 'Failed to restore vendor');
      // A 4xx means the SERVER disagrees with what this table is showing — overwhelmingly
      // "Vendor is not deleted", i.e. somebody else restored it while this archive sat
      // open. Re-read so the phantom row goes away. Deliberately NOT on 5xx/offline: that
      // tells us nothing about the row, and a failing re-read would swap the archive for
      // an error state over a transient blip.
      const statusCode = err.response?.status;
      if (typeof statusCode === 'number' && statusCode >= 400 && statusCode < 500) {
        await loadDeletedVendors();
      }
    } finally {
      setRestoreVendorPendingId(null);
    }
  };

  /**
   * `?po=<id>` deep-link fallback: fetch the PO by id and fold it into the
   * list so the search filter can actually match it. `GET /purchasing/purchase-orders/{id}`
   * returns POResponse (nested `vendor`, full `lines`) rather than the list's
   * flat summary shape, hence the explicit mapping.
   */
  const onPODetailLoaded = (detail: any) => {
    const summary: PurchaseOrder = {
      id: detail.id,
      po_number: detail.po_number,
      vendor_id: detail.vendor_id,
      vendor_name: detail.vendor?.name,
      status: detail.status,
      order_date: detail.order_date,
      required_date: detail.required_date,
      total: detail.total,
      line_count: Array.isArray(detail.lines) ? detail.lines.length : 0,
    };
    setPurchaseOrders(prev => (prev.some(p => p.id === summary.id) ? prev : [summary, ...prev]));
    setActiveTab('orders');
    setPoView('active');
    setPoSearch(summary.po_number);
  };

  const loadVendorDocuments = async (vendorId: number) => {
    setVendorDocsLoading(true);
    setVendorDocsError(false);
    try {
      const [docsRes, typesRes] = await Promise.all([
        api.getDocuments({ vendor_id: vendorId }),
        api.getDocumentTypes(),
      ]);
      setVendorDocuments(docsRes);
      setDocumentTypes(typesRes);
    } catch (err) {
      console.error('Failed to load vendor documents:', err);
      setVendorDocsError(true);
    } finally {
      setVendorDocsLoading(false);
    }
  };

  const openEditVendorModal = (vendor: Vendor) => {
    setSelectedVendor(vendor);
    const nextForm = {
      code: vendor.code || '',
      name: vendor.name || '',
      contact_name: vendor.contact_name || '',
      email: vendor.email || '',
      phone: vendor.phone || '',
      address_line1: vendor.address_line1 || '',
      address_line2: vendor.address_line2 || '',
      city: vendor.city || '',
      state: vendor.state || '',
      postal_code: vendor.postal_code || '',
      country: vendor.country || 'US',
      payment_terms: vendor.payment_terms || '',
      is_approved: vendor.is_approved,
      is_as9100_certified: vendor.is_as9100_certified,
      is_iso9001_certified: vendor.is_iso9001_certified,
      is_active: vendor.is_active ?? true,
      notes: vendor.notes || '',
    };
    setEditVendorForm(nextForm);
    setInitialEditVendorForm(nextForm);
    setVendorDocForm({
      title: '',
      document_type: 'certificate',
      description: '',
      revision: 'A',
      file: null,
    });
    setShowEditVendorModal(true);
    loadVendorDocuments(vendor.id);
  };

  const handleUpdateVendor = async (e: React.FormEvent) => {
    e.preventDefault();
    if (!selectedVendor) return;
    try {
      const cleanedForm = {
        ...editVendorForm,
        code: editVendorForm.code.trim() || undefined,
        contact_name: editVendorForm.contact_name.trim() || undefined,
        email: editVendorForm.email.trim() || undefined,
        phone: editVendorForm.phone.trim() || undefined,
        address_line1: editVendorForm.address_line1.trim() || undefined,
        address_line2: editVendorForm.address_line2.trim() || undefined,
        city: editVendorForm.city.trim() || undefined,
        state: editVendorForm.state.trim().toUpperCase() || undefined,
        postal_code: editVendorForm.postal_code.trim() || undefined,
        country: editVendorForm.country.trim().toUpperCase() || undefined,
        payment_terms: editVendorForm.payment_terms.trim() || undefined,
        notes: editVendorForm.notes.trim() || undefined,
      };
      // On the Approved Supplier List, `is_approved` follows the ASL status and the server
      // refuses (409) a PUT that contradicts it — so don't send it at all while a status is
      // set (the checkbox is locked below); the approval verb is the only way to move it.
      const { is_approved: isApproved, ...rest } = cleanedForm;
      await api.updateVendor(selectedVendor.id, {
        version: selectedVendor.version ?? 0,
        ...rest,
        ...(selectedVendor.approval_status ? {} : { is_approved: isApproved }),
      });
      setShowEditVendorModal(false);
      setSelectedVendor(null);
      showToast('success', 'Vendor updated');
      loadData();
      // The edit form carries `is_active`, so a save from the Inactive view is exactly how
      // a recovered supplier gets reactivated — and that takes the row OUT of this list.
      // Re-read it, or the row lingers on a table asserting it is switched off.
      if (vendorView === 'inactive') void loadInactiveVendors();
    } catch (err: any) {
      showToast('error', err.response?.data?.detail || 'Failed to update vendor');
    }
  };

  const handleVendorDocUpload = async (e: React.FormEvent) => {
    e.preventDefault();
    if (!canPublish) return;
    if (!selectedVendor || !vendorDocForm.file) {
      showToast('error', 'Please select a file');
      return;
    }
    const formData = new FormData();
    formData.append('file', vendorDocForm.file);
    formData.append('title', vendorDocForm.title || vendorDocForm.file.name);
    formData.append('document_type', vendorDocForm.document_type);
    formData.append('description', vendorDocForm.description || '');
    formData.append('revision', vendorDocForm.revision || 'A');
    formData.append('vendor_id', selectedVendor.id.toString());

    try {
      await api.uploadDocument(formData);
      setVendorDocForm({
        title: '',
        document_type: vendorDocForm.document_type,
        description: '',
        revision: 'A',
        file: null,
      });
      showToast('success', 'Document uploaded');
      loadVendorDocuments(selectedVendor.id);
    } catch (err: any) {
      showToast('error', err.response?.data?.detail || 'Failed to upload document');
    }
  };

  const handleVendorDocDownload = async (doc: VendorDocument) => {
    try {
      const response = await api.downloadDocument(doc.id);
      const url = window.URL.createObjectURL(new Blob([response]));
      const link = document.createElement('a');
      link.href = url;
      link.setAttribute('download', doc.file_name || 'document');
      document.body.appendChild(link);
      link.click();
      link.remove();
    } catch {
      showToast('error', 'Failed to download document');
    }
  };

  const handleVendorDocDelete = (doc: VendorDocument) => {
    setDeleteVendorDocTarget(doc);
  };

  const handleConfirmDeleteVendorDoc = async () => {
    if (!canDeleteDocument || !deleteVendorDocTarget || deleteVendorDocPending) return;
    setDeleteVendorDocPending(true);
    try {
      await api.deleteDocument(deleteVendorDocTarget.id);
      showToast('success', 'Document deleted');
      if (selectedVendor) {
        loadVendorDocuments(selectedVendor.id);
      }
    } catch (err: any) {
      showToast('error', err.response?.data?.detail || 'Failed to delete document');
    } finally {
      setDeleteVendorDocPending(false);
      setDeleteVendorDocTarget(null);
    }
  };

  const formatFileSize = (bytes?: number) => {
    if (!bytes) return '-';
    if (bytes < 1024) return `${bytes} B`;
    if (bytes < 1024 * 1024) return `${(bytes / 1024).toFixed(1)} KB`;
    return `${(bytes / (1024 * 1024)).toFixed(1)} MB`;
  };

  const handleCreatePO = async (e: React.FormEvent) => {
    e.preventDefault();
    if (poDraft.blocked) { showToast('error', 'Resume or remove your saved draft before creating a purchase order.'); return; }
    if (!newPO.vendor_id || newPO.vendor_id <= 0) {
      showToast('error', 'Please select a vendor');
      return;
    }
    if (newPO.lines.length === 0) {
      showToast('error', 'Please add at least one line item');
      return;
    }
    for (let i = 0; i < newPO.lines.length; i++) {
      const line = newPO.lines[i];
      if (!line.part_id || line.part_id <= 0) {
        showToast('error', `Line ${i + 1}: please select a part`);
        return;
      }
      if (!Number.isFinite(line.quantity_ordered) || line.quantity_ordered <= 0) {
        showToast('error', `Line ${i + 1}: quantity must be a number greater than 0`);
        return;
      }
      if (!Number.isFinite(line.unit_price) || line.unit_price < 0) {
        showToast('error', `Line ${i + 1}: unit price must be a number of 0 or more`);
        return;
      }
    }
    if (actionBusy) return;
    setActionBusy(true);
    setActionError('');
    try {
      // Quality flow-down: the buyer's explicit choice, else the pre-checked defaults they saw.
      // Left OFF the request (server default = the catalog's defaults, resolved at issue) when
      // the catalog could not be read or offers no active clause — sending [] then would pin
      // this PO to "no clauses" even after Quality sets the catalog up.
      const clauseCodes =
        newPO.quality_clause_codes ?? (poClauses && poClauses.length > 0 ? poDefaultClauseCodes : undefined);
      // An empty-string date 422s server-side — omit it when blank.
      const created = await api.createPurchaseOrder({
        vendor_id: newPO.vendor_id,
        required_date: newPO.required_date || undefined,
        notes: newPO.notes,
        lines: newPO.lines,
        ...(clauseCodes !== undefined ? { quality_clause_codes: clauseCodes } : {}),
      });
      if (!await poDraft.clear()) showToast('warning', 'Purchase order created, but the recovery draft could not be removed. Check the order list before resuming it.');
      setShowPOModal(false);
      setNewPO(BLANK_PO);
      // The server recomputes the ASL warnings on the PO it stored (and records them on the
      // create audit row) — a created PO that carries any is a partial success, not a clean one.
      const aslWarnings: SupplierApprovalWarning[] = Array.isArray(created?.supplier_approval_warnings)
        ? created.supplier_approval_warnings
        : [];
      if (aslWarnings.length > 0) {
        showToast(
          'warning',
          `Purchase order created with ${aslWarnings.length} Approved Supplier List warning${
            aslWarnings.length === 1 ? '' : 's'
          }: ${aslWarnings[0].message}`
        );
      } else {
        showToast('success', 'Purchase order created');
      }
      loadData();
    } catch (err: any) {
      const detail = err.response?.data?.detail;
      setActionError(
        typeof detail === 'string'
          ? detail
          : Array.isArray(detail)
            ? detail.map((item: any) => item.msg).join('; ')
            : 'Unable to save. Check your entries and try again.'
      );
      showToast('error', err.response?.data?.detail || 'Failed to create PO');
    } finally {
      setActionBusy(false);
    }
  };

  const handleSendPO = (po: PurchaseOrder) => {
    setSendPOTarget(po);
  };

  const handleConfirmSendPO = async () => {
    if (!sendPOTarget || sendPOPending) return;
    setSendPOPending(true);
    try {
      await api.sendPurchaseOrder(sendPOTarget.id);
      showToast('success', 'Purchase order marked as sent. Send the document to the supplier separately.');
      setSendPOTarget(null);
      loadData();
    } catch (err: any) {
      showToast('error', err.response?.data?.detail || 'Failed to send PO');
    } finally {
      setSendPOPending(false);
    }
  };

  const handlePrintPO = (poId: number) => {
    window.open(`/print/purchase-order/${poId}?autoprint=1`, '_blank');
  };

  // ConfirmDialog.onConfirm is synchronous, so it fires this async handler and
  // returns. The dialog closes only on success; a server refusal keeps the row
  // untouched and surfaces the verbatim detail as an error toast.
  const handleConfirmDeletePO = async () => {
    if (!deletePOTarget || deletePOPending) return;
    setDeletePOPending(true);
    try {
      await api.deletePurchaseOrder(deletePOTarget.id);
      showToast('success', `Purchase order ${deletePOTarget.po_number} deleted`);
      setDeletePOTarget(null);
      loadData();
    } catch (err: any) {
      showToast('error', err.response?.data?.detail || 'Failed to delete purchase order');
    } finally {
      setDeletePOPending(false);
    }
  };

  const handleConfirmDeleteVendor = async () => {
    if (!deleteVendorTarget || deleteVendorPending) return;
    setDeleteVendorPending(true);
    try {
      await api.deleteVendor(deleteVendorTarget.id);
      showToast('success', `Vendor ${deleteVendorTarget.name} deleted`);
      setDeleteVendorTarget(null);
      loadData();
    } catch (err: any) {
      showToast('error', err.response?.data?.detail || 'Failed to delete vendor');
    } finally {
      setDeleteVendorPending(false);
    }
  };

  const handleCreateVendor = async (e: React.FormEvent) => {
    e.preventDefault();
    try {
      await api.createVendor(newVendor);
      setShowVendorModal(false);
      setNewVendor(BLANK_VENDOR);
      showToast('success', 'Vendor created');
      loadData();
    } catch (err: any) {
      showToast('error', err.response?.data?.detail || 'Failed to create vendor');
    }
  };

  const openAddPartModal = (lineIndex: number) => {
    setAddPartForLineIndex(lineIndex);
    setNewPart({
      part_number: '',
      name: '',
      description: '',
      part_type: 'purchased',
      unit_of_measure: 'EA',
      unit_cost: 0,
    });
    setShowAddPartModal(true);
  };

  const handleCreatePart = async (e: React.FormEvent) => {
    e.preventDefault();
    try {
      const createdPart = await api.createPart(newPart);
      // Add to local parts list
      setParts([...parts, createdPart]);
      // Update the PO line with the new part
      if (addPartForLineIndex !== null) {
        const lines = [...newPO.lines];
        lines[addPartForLineIndex] = {
          ...lines[addPartForLineIndex],
          part_id: createdPart.id,
          unit_price: newPart.unit_cost,
        };
        setNewPO({ ...newPO, lines });
      }
      setShowAddPartModal(false);
      showToast('success', 'Part created');
    } catch (err: any) {
      showToast('error', err.response?.data?.detail || 'Failed to create part');
    }
  };

  const addPOLine = () => {
    setNewPO({
      ...newPO,
      lines: [...newPO.lines, { part_id: 0, quantity_ordered: 1, unit_price: 0 }],
    });
  };

  const updatePOLine = (index: number, field: string, value: any) => {
    const lines = [...newPO.lines];
    lines[index] = { ...lines[index], [field]: value };
    setNewPO({ ...newPO, lines });
  };

  const removePOLine = (index: number) => {
    setNewPO({ ...newPO, lines: newPO.lines.filter((_, i) => i !== index) });
  };

  // One search predicate, both books — the search box stays useful in the Deleted
  // view, which is where you arrive knowing the PO number you want back.
  const matchesPoSearch = (po: PurchaseOrder) => {
    const term = debouncedPoSearch.trim().toLowerCase();
    if (!term) return true;
    return po.po_number.toLowerCase().includes(term) || (po.vendor_name || '').toLowerCase().includes(term);
  };

  const openPOs = purchaseOrders.filter(po => ['draft', 'sent', 'acknowledged', 'partial'].includes(po.status));
  const filteredPOs = (poStatusFilter === 'open' ? openPOs : hasSpecificPOStatus ? statusPOs : purchaseOrders).filter(matchesPoSearch);
  const filteredDeletedPOs = deletedPOs.filter(matchesPoSearch);

  // Columns shared by both books. The two views then append DIFFERENT tails: the active
  // one gets Print / Send / Delete, the deleted one gets the delete provenance and a
  // lone Restore. Deliberately no Print and no Send on a deleted PO — a deleted order is
  // a record, and mailing one to a vendor is the worst thing this page could do.
  const poBaseColumns: Array<DataTableColumn<PurchaseOrder>> = [
    {
      key: 'po_number',
      header: 'PO #',
      sortable: true,
      accessor: po => po.po_number,
      render: po => <span className="font-medium text-werco-primary">{po.po_number}</span>,
    },
    {
      key: 'vendor_name',
      header: 'Vendor',
      sortable: true,
      accessor: po => po.vendor_name ?? '',
    },
    {
      key: 'status',
      header: 'Status',
      sortable: true,
      accessor: po => po.status,
      render: po => <StatusBadge status={po.status} />,
      csv: po => po.status.replace('_', ' '),
    },
    {
      key: 'order_date',
      header: 'Order Date',
      sortable: true,
      accessor: po => po.order_date ?? '',
      render: po => (po.order_date ? formatCentralDate(po.order_date) : '-'),
      csv: po => (po.order_date ? formatCentralDate(po.order_date) : ''),
    },
    {
      key: 'required_date',
      header: 'Due Date',
      sortable: true,
      accessor: po => po.required_date ?? '',
      render: po => (po.required_date ? formatCentralDate(po.required_date) : '-'),
      csv: po => (po.required_date ? formatCentralDate(po.required_date) : ''),
    },
    {
      key: 'total',
      header: 'Total',
      sortable: true,
      align: 'right',
      accessor: po => Number(po.total || 0),
      render: po => <span className="font-medium">${Number(po.total || 0).toFixed(2)}</span>,
      csv: po => Number(po.total || 0).toFixed(2),
    },
    {
      key: 'line_count',
      header: 'Lines',
      sortable: true,
      align: 'center',
      accessor: po => po.line_count,
    },
  ];

  const poColumns: Array<DataTableColumn<PurchaseOrder>> = [
    ...poBaseColumns,
    {
      key: 'actions',
      header: 'Actions',
      align: 'center',
      render: po => (
        <div className="flex items-center justify-center gap-3" role="presentation" onClick={e => e.stopPropagation()}>
          <button onClick={() => handlePrintPO(po.id)} className="btn-secondary btn-sm">
            Print
          </button>
          {canViewEmail && <button onClick={() => setEmailPOId(po.id)} className="btn-secondary btn-sm" aria-label={`Email ${po.po_number}`}>Email</button>}
          {canSendPO && po.status === 'draft' && (
            <button onClick={() => handleSendPO(po)} className="text-werco-primary hover:underline text-sm">
              Mark as sent
            </button>
          )}
          {canDeletePurchasing && (
            <button onClick={() => setDeletePOTarget(po)} className="ml-2 border-l border-slate-600 pl-3 text-red-300 hover:text-red-200 text-xs" title="Review and confirm deletion">
              Delete
            </button>
          )}
        </div>
      ),
    },
  ];

  // `deleted_at` is UTC over the wire and renders in shop-local Central, like every
  // other timestamp in the app. `deleted_by_name` comes back null when that user row is
  // gone; "Unknown" is honest there, and the audit log still holds the actor either way.
  const deletedPOColumns: Array<DataTableColumn<PurchaseOrder>> = [
    ...poBaseColumns,
    {
      key: 'deleted_at',
      header: 'Deleted',
      sortable: true,
      accessor: po => po.deleted_at ?? '',
      render: po => (po.deleted_at ? formatCentralDateTime(po.deleted_at) : '-'),
      csv: po => (po.deleted_at ? formatCentralDateTime(po.deleted_at) : ''),
    },
    {
      key: 'deleted_by_name',
      header: 'Deleted By',
      sortable: true,
      accessor: po => po.deleted_by_name ?? '',
      render: po => po.deleted_by_name || <span className="text-slate-500">Unknown</span>,
      csv: po => po.deleted_by_name ?? '',
    },
    {
      key: 'actions',
      header: 'Actions',
      align: 'center',
      render: po =>
        canRestorePO ? (
          // No confirm dialog on purpose: restore is non-destructive and one click from
          // being undone by the Delete control this row will have again the moment it is
          // back. A confirm here would be reflex-training, not a safeguard.
          <div role="presentation" onClick={e => e.stopPropagation()}>
            <LoadingButton
              variant="secondary"
              size="sm"
              loading={restorePOPendingId === po.id}
              loadingText="Restoring…"
              disabled={restorePOPendingId !== null}
              onClick={() => handleRestorePO(po)}
              aria-label={`Restore purchase order ${po.po_number}`}
            >
              Restore
            </LoadingButton>
          </div>
        ) : (
          <span className="text-sm text-slate-500">—</span>
        ),
    },
  ];

  const renderPOCard = (po: PurchaseOrder) => (
    <MobileDataCard
      title={po.po_number}
      subtitle={po.vendor_name || undefined}
      onClick={() => openPODetail(po.id)}
      badge={<StatusBadge status={po.status} />}
      fields={[
        { label: 'Order Date', value: po.order_date ? formatCentralDate(po.order_date) : '-' },
        { label: 'Due Date', value: po.required_date ? formatCentralDate(po.required_date) : '-' },
        {
          label: 'Total',
          value: <span className="tabular-nums">${Number(po.total || 0).toFixed(2)}</span>,
        },
        { label: 'Lines', value: <span className="tabular-nums">{po.line_count}</span> },
      ]}
      actions={
        <div className="flex flex-wrap gap-3 justify-end" role="presentation" onClick={e => e.stopPropagation()}>
          <button onClick={() => handlePrintPO(po.id)} className="btn-secondary btn-sm">
            Print
          </button>
          {canViewEmail && <button onClick={() => setEmailPOId(po.id)} className="btn-secondary btn-sm" aria-label={`Email ${po.po_number}`}>Email</button>}
          {canSendPO && po.status === 'draft' && (
            <button onClick={() => handleSendPO(po)} className="text-werco-primary hover:underline text-sm">
              Mark as sent
            </button>
          )}
          {canDeletePurchasing && (
            <button onClick={() => setDeletePOTarget(po)} className="ml-2 border-l border-slate-600 pl-3 text-red-300 hover:text-red-200 text-xs" title="Review and confirm deletion">
              Delete
            </button>
          )}
        </div>
      }
    />
  );

  // Mobile twin of the deleted row. No onClick (a deleted PO is not selectable work)
  // and no Print/Send/Delete — the only affordance is Restore, same as the table.
  const renderDeletedPOCard = (po: PurchaseOrder) => (
    <MobileDataCard
      title={po.po_number}
      subtitle={po.vendor_name || undefined}
      badge={<StatusBadge status={po.status} />}
      fields={[
        { label: 'Deleted', value: po.deleted_at ? formatCentralDateTime(po.deleted_at) : '-' },
        { label: 'Deleted By', value: po.deleted_by_name || 'Unknown' },
        {
          label: 'Total',
          value: <span className="tabular-nums">${Number(po.total || 0).toFixed(2)}</span>,
        },
        { label: 'Lines', value: <span className="tabular-nums">{po.line_count}</span> },
      ]}
      actions={
        canRestorePO ? (
          <div className="flex justify-end" role="presentation" onClick={e => e.stopPropagation()}>
            <LoadingButton
              variant="secondary"
              size="sm"
              loading={restorePOPendingId === po.id}
              loadingText="Restoring…"
              disabled={restorePOPendingId !== null}
              onClick={() => handleRestorePO(po)}
              aria-label={`Restore purchase order ${po.po_number}`}
            >
              Restore
            </LoadingButton>
          </div>
        ) : undefined
      }
    />
  );

  /**
   * What a Restore will put this vendor's `is_active` back to.
   *
   * 'unreported' is not a data problem to paper over — it means the server did not send
   * `is_active_before_delete` (an API older than this page; see the Vendor interface), so
   * the honest answer is that we do not know. The column is hidden entirely in that case
   * rather than rendered as "Active", because a vendor that comes back deactivated while
   * the screen said Active is the exact failure this is here to prevent.
   */
  const restoresAs = (vendor: Vendor): 'active' | 'inactive' | 'unreported' => {
    if (vendor.is_active_before_delete === undefined) return 'unreported';
    // Only an explicit `true` restores active. `null` — a vendor deleted before migration
    // 082 added the sidecar, so its prior state was never captured — restores INACTIVE,
    // because restore_vendor resolves that unknown with COALESCE(..., FALSE). Written as
    // "=== true" rather than "!== false" ON PURPOSE: the loose form silently lumps null in
    // with active, which is the single wrong answer here — it would paint "Active" on the
    // one class of row the server is guaranteed to hand back switched off.
    return vendor.is_active_before_delete === true ? 'active' : 'inactive';
  };

  // Show the column only when the server actually reports the prior state. All rows in one
  // response agree (the field is either in the schema or it is not), so this is a
  // whole-view switch, not a per-row one. Today's API always reports it; this stays for
  // the separate-deploy window described on the Vendor interface.
  const restoreStateReported = deletedVendors.some(v => v.is_active_before_delete !== undefined);

  const restoresAsBadge = (vendor: Vendor) => {
    const state = restoresAs(vendor);
    if (state === 'inactive') {
      return (
        <span className="inline-flex items-center px-2 py-0.5 rounded text-xs font-medium border border-amber-500/40 bg-amber-500/10 text-amber-200">
          Inactive
        </span>
      );
    }
    if (state === 'active') return <span className="text-sm text-slate-300">Active</span>;
    return <span className="text-sm text-slate-500">-</span>;
  };

  // The vendor archive's columns. Identity (Code / Name / Contact) and the one judgment
  // that matters for putting a supplier back (Approved), then the same provenance tail
  // and lone Restore the deleted-PO table carries.
  //
  // Deliberately NOT the full active-table column set: AS9100 / ISO9001 / Payment Terms
  // are dropped. The deleted-PO view reuses every base column because it literally shares
  // the array; this one is authored, and those three answer no question anyone asks while
  // deciding whether to undo a delete — they would only push the provenance columns off
  // the right edge, which is where the whole reason for the view lives.
  const deletedVendorColumns: Array<DataTableColumn<Vendor>> = [
    {
      key: 'code',
      header: 'Code',
      sortable: true,
      accessor: vendor => vendor.code,
      render: vendor => <span className="font-mono text-werco-primary">{vendor.code}</span>,
    },
    {
      key: 'name',
      header: 'Name',
      sortable: true,
      accessor: vendor => vendor.name,
      render: vendor => <span className="font-medium">{vendor.name}</span>,
    },
    {
      key: 'contact_name',
      header: 'Contact',
      sortable: true,
      accessor: vendor => vendor.contact_name ?? '',
      render: vendor => (
        <div>
          <div>{vendor.contact_name || '-'}</div>
          <div className="text-sm text-slate-400">{vendor.email}</div>
        </div>
      ),
      csv: vendor => vendor.contact_name ?? '',
    },
    {
      key: 'is_approved',
      header: 'Approved',
      sortable: true,
      align: 'center',
      accessor: vendor => (vendor.is_approved ? 1 : 0),
      render: vendor =>
        vendor.is_approved ? (
          <CheckCircleIcon className="h-5 w-5 text-green-500 mx-auto" aria-label="Approved" />
        ) : (
          <span className="text-slate-400">-</span>
        ),
      csv: vendor => (vendor.is_approved ? 'Yes' : 'No'),
    },
    // Only when the server reports it — see restoreStateReported.
    ...(restoreStateReported
      ? [
          {
            key: 'restores_as',
            header: 'Restores As',
            sortable: true,
            align: 'center' as const,
            accessor: (vendor: Vendor) => restoresAs(vendor),
            render: (vendor: Vendor) => restoresAsBadge(vendor),
            csv: (vendor: Vendor) => restoresAs(vendor),
          },
        ]
      : []),
    {
      key: 'deleted_at',
      header: 'Deleted',
      sortable: true,
      accessor: vendor => vendor.deleted_at ?? '',
      render: vendor => (vendor.deleted_at ? formatCentralDateTime(vendor.deleted_at) : '-'),
      csv: vendor => (vendor.deleted_at ? formatCentralDateTime(vendor.deleted_at) : ''),
    },
    {
      key: 'deleted_by_name',
      header: 'Deleted By',
      sortable: true,
      accessor: vendor => vendor.deleted_by_name ?? '',
      render: vendor => vendor.deleted_by_name || <span className="text-slate-500">Unknown</span>,
      csv: vendor => vendor.deleted_by_name ?? '',
    },
    {
      key: 'actions',
      header: 'Actions',
      align: 'center',
      render: vendor =>
        canRestoreVendor ? (
          // No confirm dialog, matching the deleted-PO table: restore is non-destructive
          // and one click from being undone by the Delete control this row gets back the
          // moment it is live again. A confirm here would be reflex-training, not a
          // safeguard — and the outcome that IS surprising (coming back deactivated) is
          // answered by the Restores As column beside it, before the click, which is
          // where that belongs rather than in a dialog nobody reads.
          <div role="presentation" onClick={e => e.stopPropagation()}>
            <LoadingButton
              variant="secondary"
              size="sm"
              loading={restoreVendorPendingId === vendor.id}
              loadingText="Restoring…"
              disabled={restoreVendorPendingId !== null}
              onClick={() => handleRestoreVendor(vendor)}
              aria-label={`Restore vendor ${vendor.name}`}
            >
              Restore
            </LoadingButton>
          </div>
        ) : (
          <span className="text-sm text-slate-500">—</span>
        ),
    },
  ];

  // The deactivated-vendor table. Identity + Approved, then the one affordance that
  // matters: Edit, which opens the SAME edit modal the active table uses — the modal
  // carrying the `is_active` checkbox. That is deliberately the whole reactivation path:
  // PUT /purchasing/vendors/{id} is already role-gated and already writes an audit row,
  // so reactivating stays one explicit, audited decision rather than a new one-click verb
  // that would read as "undo" and re-approve a supplier by reflex.
  //
  // Gated on canCreateVendor, not canRestoreVendor: this is an ordinary vendor edit, and
  // the gate has to match the endpoint the button actually calls.
  const inactiveVendorColumns: Array<DataTableColumn<Vendor>> = [
    {
      key: 'code',
      header: 'Code',
      sortable: true,
      accessor: vendor => vendor.code,
      render: vendor => <span className="font-mono text-werco-primary">{vendor.code}</span>,
    },
    {
      key: 'name',
      header: 'Name',
      sortable: true,
      accessor: vendor => vendor.name,
      render: vendor => <span className="font-medium">{vendor.name}</span>,
    },
    {
      key: 'contact_name',
      header: 'Contact',
      sortable: true,
      accessor: vendor => vendor.contact_name ?? '',
      render: vendor => (
        <div>
          <div>{vendor.contact_name || '-'}</div>
          <div className="text-sm text-slate-400">{vendor.email}</div>
        </div>
      ),
      csv: vendor => vendor.contact_name ?? '',
    },
    {
      key: 'is_approved',
      header: 'Approved',
      sortable: true,
      align: 'center',
      accessor: vendor => (vendor.is_approved ? 1 : 0),
      render: vendor =>
        vendor.is_approved ? (
          <CheckCircleIcon className="h-5 w-5 text-green-500 mx-auto" aria-label="Approved" />
        ) : (
          <span className="text-slate-400">-</span>
        ),
      csv: vendor => (vendor.is_approved ? 'Yes' : 'No'),
    },
    {
      key: 'approval_status',
      header: 'ASL',
      sortable: true,
      accessor: vendor => aslStatusLabel(vendor.approval_status),
      render: vendor => <AslStatusPill status={vendor.approval_status} />,
    },
    {
      key: 'actions',
      header: 'Actions',
      align: 'center',
      render: vendor =>
        canCreateVendor ? (
          <div role="presentation" onClick={e => e.stopPropagation()}>
            <Button
              variant="secondary"
              size="sm"
              onClick={() => openEditVendorModal(vendor)}
              aria-label={`Edit vendor ${vendor.name}`}
            >
              Edit
            </Button>
          </div>
        ) : (
          <span className="text-sm text-slate-500">&mdash;</span>
        ),
    },
  ];

  const poWorkspace = useTableWorkspace('purchasing', 'orders', poColumns,
    { search: poSearch, poStatus: poStatusFilter }, filters => {
      setPoSearch(typeof filters.search === 'string' ? filters.search : '');
      const next = new URLSearchParams(searchParams);
      for (const key of ['search', 'poStatus']) {
        const value = filters[key];
        if (typeof value === 'string' && value) next.set(key, value); else next.delete(key);
      }
      next.set('poStatus', typeof filters.poStatus === 'string' ? filters.poStatus : '');
      setSearchParams(next);
    }, { key: 'po_number', dir: 'asc' });

  const renderInactiveVendorCard = (vendor: Vendor) => (
    <MobileDataCard
      title={vendor.name}
      subtitle={vendor.code}
      badge={vendor.is_approved ? <StatusBadge status="approved" /> : undefined}
      fields={[
        { label: 'Contact', value: vendor.contact_name || '-' },
        { label: 'Email', value: vendor.email || '-' },
      ]}
      actions={
        canCreateVendor ? (
          <div className="flex justify-end" role="presentation" onClick={e => e.stopPropagation()}>
            <Button
              variant="secondary"
              size="sm"
              onClick={() => openEditVendorModal(vendor)}
              aria-label={`Edit vendor ${vendor.name}`}
            >
              Edit
            </Button>
          </div>
        ) : undefined
      }
    />
  );

  // Mobile twin of the deleted vendor row. No onClick (a deleted vendor is not a supplier
  // anyone should be opening an edit form on) and no Delete — the only affordance is
  // Restore, same as the table.
  const renderDeletedVendorCard = (vendor: Vendor) => (
    <MobileDataCard
      title={vendor.name}
      subtitle={vendor.code}
      badge={vendor.is_approved ? <StatusBadge status="approved" /> : undefined}
      fields={[
        ...(restoreStateReported ? [{ label: 'Restores As', value: restoresAsBadge(vendor) }] : []),
        { label: 'Deleted', value: vendor.deleted_at ? formatCentralDateTime(vendor.deleted_at) : '-' },
        { label: 'Deleted By', value: vendor.deleted_by_name || 'Unknown' },
        { label: 'Contact', value: vendor.contact_name || '-' },
      ]}
      actions={
        canRestoreVendor ? (
          <div className="flex justify-end" role="presentation" onClick={e => e.stopPropagation()}>
            <LoadingButton
              variant="secondary"
              size="sm"
              loading={restoreVendorPendingId === vendor.id}
              loadingText="Restoring…"
              disabled={restoreVendorPendingId !== null}
              onClick={() => handleRestoreVendor(vendor)}
              aria-label={`Restore vendor ${vendor.name}`}
            >
              Restore
            </LoadingButton>
          </div>
        ) : undefined
      }
    />
  );

  if (loading) {
    return (
      <div className="flex items-center justify-center h-64">
        <div className="animate-spin rounded-full h-12 w-12 border-b-2 border-werco-primary"></div>
      </div>
    );
  }

  if (loadError) {
    return (
      <div className="space-y-6">
        <h1 className="text-2xl font-bold text-white">Purchasing &amp; Receiving</h1>
        <div className="card">
          <ErrorState message="Could not load purchasing data." onRetry={loadData} />
        </div>
      </div>
    );
  }

  return (
    <div className="space-y-6">
      {detailPOId > 0 && (
        <PurchaseOrderDetail id={detailPOId} onClose={closePODetail} onSaved={loadData} onLoaded={onPODetailLoaded} />
      )}
      <PageHeader title="Purchasing" description="Review supplier orders, deliveries and vendor records." actions={<>
          {(hasPermission(user?.role, 'purchasing:view') || user?.is_superuser) && (
            <Link to="/purchasing/price-history" className="btn-secondary flex items-center gap-2">
              <ChartBarIcon className="h-5 w-5" />
              Price history
            </Link>
          )}
          {canCreateVendor && (
            <Button variant="secondary" onClick={() => setShowVendorModal(true)} className="flex items-center">
              <BuildingOfficeIcon className="h-5 w-5 mr-2" />
              New Vendor
            </Button>
          )}
          {canCreatePO && poDraft.available && <Button variant="secondary" onClick={() => setShowPOModal(true)}>Continue PO draft</Button>}
          {canCreatePO && (
            <Button onClick={() => setShowPOModal(true)} className="flex items-center">
              <PlusIcon className="h-5 w-5 mr-2" />
              New PO
            </Button>
          )}
      </>} />

      {/* KPI strip */}
      <MiniStatStrip className="grid grid-cols-2 gap-2">
        <MiniStat
          icon={ClipboardDocumentListIcon}
          iconBg="bg-werco-navy-500/15"
          iconColor="text-werco-navy-400"
          label="Open POs"
          value={openPOs.length}
          active={activeTab === 'orders' && poView === 'active' && poStatusFilter === 'open'}
          onClick={() => {
            setActiveTab('orders'); setPoView('active'); setPoSearch('');
            const next = new URLSearchParams(searchParams);
            next.set('poStatus', 'open'); next.delete('search'); next.delete('po');
            setSearchParams(next);
          }}
        />
        <MiniStat
          icon={CheckCircleIcon}
          iconBg="bg-fd-green/15"
          iconColor="text-fd-green"
          label="Approved Vendors"
          value={vendors.filter(v => v.is_approved).length}
          valueColor="text-fd-green"
        />
      </MiniStatStrip>

      {/* Tabs */}
      <div className="border-b border-slate-700">
        <div
          tabIndex={-1}
          role="tablist"
          aria-label="Purchasing sections"
          onKeyDown={tabKeyboard}
          className="flex space-x-8"
        >
          {[
            { id: 'orders', label: 'Purchase Orders', count: purchaseOrders.length },
            { id: 'vendors', label: 'Vendors', count: vendors.length },
            ...(canManageFlowdown ? [{ id: 'flowdown', label: 'Quality flow-down', count: 0 }] : []),
          ].map(tab => (
            <button
              key={tab.id}
              role="tab"
              id={`purchasing-tab-${tab.id}`}
              aria-controls={tab.id === 'flowdown' ? 'purchasing-panel-flowdown' : 'purchasing-panel'}
              aria-selected={activeTab === tab.id}
              tabIndex={activeTab === tab.id ? 0 : -1}
              onClick={() => selectTab(tab.id as TabType)}
              className={`py-2 px-1 border-b-2 font-medium text-sm ${
                activeTab === tab.id
                  ? 'border-werco-primary text-werco-primary'
                  : 'border-transparent text-slate-400 hover:text-slate-300'
              }`}
            >
              {tab.label}
              {tab.count > 0 && (
                <span
                  className={`ml-2 px-2 py-0.5 rounded-full text-xs ${
                    activeTab === tab.id ? 'bg-werco-primary text-white' : 'bg-slate-800/50'
                  }`}
                >
                  {tab.count}
                </span>
              )}
            </button>
          ))}
        </div>
      </div>

      {/* Purchase Orders Tab */}
      {activeTab === 'orders' && (
        <div className="card" role="tabpanel" id="purchasing-panel" aria-labelledby="purchasing-tab-orders">
          <div className="flex flex-col md:flex-row md:items-center md:justify-between gap-4 mb-4">
            <h2 className="text-lg font-semibold">
              {poView === 'deleted' ? 'Deleted Purchase Orders' : 'Purchase Orders'}
            </h2>
            <div className="flex flex-col sm:flex-row sm:items-center gap-3">
              {/* Active / Deleted is a SEGMENTED control, not a "show deleted" checkbox,
                  because the two sets must never share a list: a deleted PO is a record
                  and a live one is workable, and a merged table is one misread row away
                  from someone printing or receiving against an order that no longer
                  exists. Mutually exclusive by construction. */}
              <div
                className="inline-flex border border-slate-700 rounded overflow-hidden self-start"
                role="group"
                aria-label="Purchase order view"
              >
                {[
                  { id: 'active' as POView, label: 'Active' },
                  { id: 'deleted' as POView, label: 'Deleted' },
                ].map(view => (
                  <button
                    key={view.id}
                    type="button"
                    onClick={() => showPOView(view.id)}
                    aria-pressed={poView === view.id}
                    className={`px-3 py-1.5 text-sm font-medium ${
                      poView === view.id
                        ? 'bg-werco-primary text-white'
                        : 'bg-transparent text-slate-400 hover:text-slate-200 hover:bg-slate-800'
                    }`}
                  >
                    {view.label}
                  </button>
                ))}
              </div>
              <select
                className="input max-w-xs"
                aria-label="Purchase order status"
                value={poStatusFilter}
                disabled={poView === 'deleted'}
                onChange={e => {
                  const next = new URLSearchParams(searchParams);
                  next.set('poStatus', e.target.value);
                  setSearchParams(next);
                }}
              >
                <option value="">Active book · all statuses</option>
                <option value="open">Open · awaiting receipt</option>
                {['draft', 'sent', 'acknowledged', 'partial', 'received', 'closed', 'cancelled'].map(status => (
                  <option key={status} value={status}>
                    {status.replace(/_/g, ' ')}
                  </option>
                ))}
              </select>
              <input
                type="text"
                value={poSearch}
                onChange={e => setPoSearch(e.target.value)}
                className="input max-w-sm"
                placeholder="Search by PO # or vendor..."
                aria-label="Search purchase orders"
              />
            </div>
          </div>

          {poView === 'active' && <TableWorkspaceControls workspace={poWorkspace} />}

          {poView === 'deleted' ? (
            <>
              <div className="flex items-start gap-2 mb-4 px-3 py-2 rounded border border-amber-500/40 bg-amber-500/10 text-sm text-amber-200">
                <TrashIcon className="h-5 w-5 flex-shrink-0" aria-hidden="true" />
                <p>
                  These purchase orders are deleted records. They are off the receiving list and nothing can be received
                  against them.
                  {canRestorePO
                    ? ' Restore one to put it back in the active book.'
                    : ' An admin or manager can restore one.'}
                </p>
              </div>
              <DataTable
                columns={deletedPOColumns}
                data={filteredDeletedPOs}
                rowKey={po => po.id}
                // No onRowClick: the active table's row click PRINTS the PO, and a deleted
                // order is not a document anyone should be handing to a vendor.
                rowClassName={() => 'opacity-70'}
                loading={deletedPOsLoading}
                error={deletedPOsError}
                onRetry={loadDeletedPOs}
                defaultSort={{ key: 'deleted_at', dir: 'desc' }}
                pageSize={25}
                csvExport={{ filename: 'deleted-purchase-orders' }}
                mobileCards={renderDeletedPOCard}
                empty={{
                  icon: TrashIcon,
                  title: debouncedPoSearch.trim()
                    ? 'No matching deleted purchase orders'
                    : 'No deleted purchase orders',
                  description: debouncedPoSearch.trim()
                    ? 'No deleted purchase orders match your search. Adjust the term above.'
                    : 'Purchase orders deleted from Purchasing or Receiving appear here so they can be restored.',
                }}
              />
            </>
          ) : (
            <DataTable
              columns={poWorkspace.displayColumns(poColumns)}
              {...poWorkspace.tableProps}
              data={filteredPOs}
              loading={statusPOLoading}
              error={statusPOError}
              onRetry={() => setStatusRetry(n => n + 1)}
              rowKey={po => po.id}
              onRowClick={po => openPODetail(po.id)}
              defaultSort={{ key: 'po_number', dir: 'asc' }}
              pageSize={25}
              csvExport={{ filename: 'purchase-orders' }}
              mobileCards={renderPOCard}
              empty={{
                icon: ClipboardDocumentListIcon,
                title: debouncedPoSearch.trim() ? 'No matching purchase orders' : 'No purchase orders',
                description: debouncedPoSearch.trim()
                  ? 'No purchase orders match your search. Adjust the term above.'
                  : 'Purchase orders you create will appear here.',
                action:
                  debouncedPoSearch.trim() || !canCreatePO
                    ? undefined
                    : { label: 'New PO', onClick: () => setShowPOModal(true) },
              }}
            />
          )}
        </div>
      )}

      {/* Vendors Tab */}
      {activeTab === 'vendors' && (
        <div className="card" role="tabpanel" id="purchasing-panel" aria-labelledby="purchasing-tab-vendors">
          <div className="flex flex-col md:flex-row md:items-center md:justify-between gap-4 mb-4">
            <h2 className="text-lg font-semibold">
              {vendorView === 'deleted'
                ? 'Deleted Vendors'
                : vendorView === 'inactive'
                  ? 'Inactive Vendors'
                  : 'Vendors'}
            </h2>
            {/* Active / Deleted is a SEGMENTED control, not a "show deleted" checkbox, for
                the same reason as the Orders tab's: the two sets must never share a list.
                A deleted vendor is a record and a live one is a supplier you can put on a
                purchase order, and a merged table is one misread row away from ordering
                material from a vendor that no longer exists. Same control, same position,
                same copy as the Orders tab — learn it once. */}
            <div
              className="inline-flex border border-slate-700 rounded overflow-hidden self-start"
              role="group"
              aria-label="Vendor view"
            >
              {[
                { id: 'active' as VendorView, label: 'Active' },
                // Inactive sits BETWEEN Active and Deleted because that is the order the
                // states actually run in, and because it is where a restored vendor
                // lands — Deleted → Restore → here → Edit → Active.
                { id: 'inactive' as VendorView, label: 'Inactive' },
                { id: 'deleted' as VendorView, label: 'Deleted' },
              ].map(view => (
                <button
                  key={view.id}
                  type="button"
                  onClick={() => showVendorView(view.id)}
                  aria-pressed={vendorView === view.id}
                  className={`px-3 py-1.5 text-sm font-medium ${
                    vendorView === view.id
                      ? 'bg-werco-primary text-white'
                      : 'bg-transparent text-slate-400 hover:text-slate-200 hover:bg-slate-800'
                  }`}
                >
                  {view.label}
                </button>
              ))}
            </div>
          </div>

          {vendorView === 'inactive' ? (
            <>
              <div className="flex items-start gap-2 mb-4 px-3 py-2 rounded border border-amber-500/40 bg-amber-500/10 text-sm text-amber-200">
                <BuildingOfficeIcon className="h-5 w-5 flex-shrink-0" aria-hidden="true" />
                <p>
                  These vendors exist but are switched off: they are kept out of the vendor list and cannot be selected
                  on a purchase order. Vendors restored from the Deleted view land here whenever they were switched off
                  before deletion, or were deleted before that was recorded.
                  {canCreateVendor
                    ? ' Edit one and tick Active to bring it back into use — a deliberate change, recorded in the audit log.'
                    : ' An admin or manager can reactivate one.'}
                </p>
              </div>
              <DataTable
                columns={inactiveVendorColumns}
                data={inactiveVendors}
                rowKey={vendor => vendor.id}
                rowClassName={() => 'opacity-70'}
                loading={inactiveVendorsLoading}
                error={inactiveVendorsError}
                onRetry={loadInactiveVendors}
                defaultSort={{ key: 'name', dir: 'asc' }}
                pageSize={25}
                csvExport={{ filename: 'inactive-vendors' }}
                mobileCards={renderInactiveVendorCard}
                empty={{
                  icon: BuildingOfficeIcon,
                  title: 'No inactive vendors',
                  description:
                    'Vendors switched off from the edit form, and vendors restored to an inactive state, appear here.',
                }}
              />
            </>
          ) : vendorView === 'deleted' ? (
            <>
              <div className="flex items-start gap-2 mb-4 px-3 py-2 rounded border border-amber-500/40 bg-amber-500/10 text-sm text-amber-200">
                <TrashIcon className="h-5 w-5 flex-shrink-0" aria-hidden="true" />
                <p>
                  These vendors are deleted records. They are off the vendor list and cannot be selected on a purchase
                  order. Restoring one returns it to the active or inactive state it had before deletion &mdash; a
                  supplier that was switched off comes back switched off, and one deleted before this was recorded comes
                  back inactive. The &ldquo;Restores As&rdquo; column says which, before you click. One that comes back
                  inactive appears under Inactive, where it can be reactivated.
                  {canRestoreVendor
                    ? ' Restore one to put it back in the vendor list.'
                    : ' An admin or manager can restore one.'}
                </p>
              </div>
              <DataTable
                columns={deletedVendorColumns}
                data={deletedVendors}
                rowKey={vendor => vendor.id}
                // No onRowClick: the active table's row action is Edit, and a deleted
                // vendor is a record, not something to open an edit form on. The server
                // agrees — PUT refuses to resolve a deleted vendor at all.
                rowClassName={() => 'opacity-70'}
                loading={deletedVendorsLoading}
                error={deletedVendorsError}
                onRetry={loadDeletedVendors}
                defaultSort={{ key: 'deleted_at', dir: 'desc' }}
                pageSize={25}
                csvExport={{ filename: 'deleted-vendors' }}
                mobileCards={renderDeletedVendorCard}
                empty={{
                  icon: TrashIcon,
                  title: 'No deleted vendors',
                  description: 'Vendors deleted from the Vendors tab appear here so they can be restored.',
                }}
              />
            </>
          ) : (
            <div className="overflow-x-auto">
              <table className="min-w-full divide-y divide-slate-700">
                <thead className="bg-slate-800">
                  <tr>
                    <th className="px-3 py-2 text-left text-xs font-medium text-slate-400 uppercase">Code</th>
                    <th className="px-3 py-2 text-left text-xs font-medium text-slate-400 uppercase">Name</th>
                    <th className="px-3 py-2 text-left text-xs font-medium text-slate-400 uppercase">Contact</th>
                    <th className="px-3 py-2 text-center text-xs font-medium text-slate-400 uppercase">Approved</th>
                    <th className="px-3 py-2 text-left text-xs font-medium text-slate-400 uppercase">ASL</th>
                    <th className="px-3 py-2 text-center text-xs font-medium text-slate-400 uppercase">AS9100</th>
                    <th className="px-3 py-2 text-center text-xs font-medium text-slate-400 uppercase">ISO9001</th>
                    <th className="px-3 py-2 text-left text-xs font-medium text-slate-400 uppercase">Payment Terms</th>
                    <th className="px-3 py-2 text-right text-xs font-medium text-slate-400 uppercase">Actions</th>
                  </tr>
                </thead>
                <tbody className="bg-fd-panel divide-y divide-slate-700">
                  {vendors.map(vendor => (
                    <tr key={vendor.id} className="hover:bg-slate-800">
                      <td className="px-3 py-2 font-mono">{vendor.code}</td>
                      <td className="px-3 py-2 font-medium">{vendor.name}</td>
                      <td className="px-3 py-2">
                        <div>{vendor.contact_name}</div>
                        <div className="text-sm text-slate-400">{vendor.email}</div>
                      </td>
                      <td className="px-3 py-2 text-center">
                        {vendor.is_approved ? (
                          <CheckCircleIcon className="h-5 w-5 text-green-500 mx-auto" />
                        ) : (
                          <span className="text-slate-400">-</span>
                        )}
                      </td>
                      <td className="px-3 py-2">
                        <AslStatusPill status={vendor.approval_status} />
                      </td>
                      <td className="px-3 py-2 text-center">
                        {vendor.is_as9100_certified ? (
                          <CheckCircleIcon className="h-5 w-5 text-blue-500 mx-auto" />
                        ) : (
                          <span className="text-slate-400">-</span>
                        )}
                      </td>
                      <td className="px-3 py-2 text-center">
                        {vendor.is_iso9001_certified ? (
                          <CheckCircleIcon className="h-5 w-5 text-blue-500 mx-auto" />
                        ) : (
                          <span className="text-slate-400">-</span>
                        )}
                      </td>
                      <td className="px-3 py-2 text-sm">{vendor.payment_terms || '-'}</td>
                      <td className="px-3 py-2 text-right">
                        <div className="flex items-center justify-end gap-3">
                          <button
                            onClick={() => openEditVendorModal(vendor)}
                            className="text-werco-primary hover:underline text-sm"
                          >
                            Edit
                          </button>
                          {canDeletePurchasing && (
                            <button
                              onClick={() => setDeleteVendorTarget(vendor)}
                              className="text-red-400 hover:text-red-300 text-sm"
                            >
                              Delete
                            </button>
                          )}
                        </div>
                      </td>
                    </tr>
                  ))}
                </tbody>
              </table>
            </div>
          )}
        </div>
      )}

      {/* Quality flow-down tab (AS9100D 8.4.3). Mounted on first entry, then kept mounted and
          hidden — see flowdownVisited. Its own panel id because it can coexist with the other
          tab's panel in the DOM. */}
      {canManageFlowdown && flowdownVisited && (
        <div
          className="card"
          role="tabpanel"
          id="purchasing-panel-flowdown"
          aria-labelledby="purchasing-tab-flowdown"
          hidden={activeTab !== 'flowdown'}
        >
          <QualityFlowdownSettings />
        </div>
      )}

      {emailPOId && <DocumentDeliveryComposer key={emailPOId} entityType="purchase_order" entityId={emailPOId} canPrepare={canSendPO && canDeletePurchasing} canReconcile={canSendPO && canDeletePurchasing} onClose={() => setEmailPOId(null)} onAccepted={() => void loadData()} />}
      {/* Create PO Modal */}
      <Modal open={showPOModal} onClose={requestClosePOModal} size="2xl" closeOnBackdrop={false}>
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
        <h3 className="text-lg font-semibold mb-4">Create Purchase Order</h3>
        <DraftRecovery draft={poDraft} />
        <form onSubmit={handleCreatePO} className="space-y-4">
          <div className="grid grid-cols-2 gap-4">
            <FormField label="Vendor" required>
              {field => (
                <select
                  {...field}
                  value={newPO.vendor_id}
                  onChange={e => setNewPO({ ...newPO, vendor_id: parseInt(e.target.value) })}
                  className="input"
                  required
                >
                  <option value={0}>Select vendor...</option>
                  {vendors.filter(isOfferedForPurchaseOrders).map(v => (
                    <option key={v.id} value={v.id}>
                      {v.code} - {v.name}
                      {v.approval_status === 'conditional' ? ' (Conditional)' : ''}
                    </option>
                  ))}
                </select>
              )}
            </FormField>
            <FormField label="Required Date">
              {field => (
                <input
                  {...field}
                  type="date"
                  value={newPO.required_date}
                  onChange={e => setNewPO({ ...newPO, required_date: e.target.value })}
                  className="input"
                />
              )}
            </FormField>
          </div>

          <SupplierApprovalWarnings
            warnings={currentAslCheck?.warnings}
            refusal={currentAslCheck?.refused ? currentAslCheck.refusal : null}
          />

          <div>
            <div className="flex justify-between items-center mb-2">
              <span className="label">Line Items</span>
              <button type="button" onClick={addPOLine} className="text-werco-primary text-sm hover:underline">
                + Add Line
              </button>
            </div>
            {newPO.lines.length > 0 && (
              <div className="flex gap-2 mb-1 text-xs text-slate-400 font-medium">
                <div className="flex-1">Part</div>
                <div className="w-24">Quantity</div>
                <div className="w-28">Unit Price ($)</div>
                <div className="w-6"></div>
              </div>
            )}
            {newPO.lines.map((line, idx) => (
              <div key={idx} className="flex gap-2 mb-2 items-start">
                <div className="flex-1">
                  <select
                    value={line.part_id}
                    onChange={e => updatePOLine(idx, 'part_id', parseInt(e.target.value))}
                    className="input text-sm"
                    required
                  >
                    <option value={0}>Select part...</option>
                    {parts.map(p => (
                      <option key={p.id} value={p.id}>
                        {p.part_number} - {p.name}
                      </option>
                    ))}
                  </select>
                  <button
                    type="button"
                    onClick={() => openAddPartModal(idx)}
                    className="text-werco-primary text-xs hover:underline mt-1"
                  >
                    + New Part
                  </button>
                </div>
                <div className="w-24">
                  <input
                    type="number"
                    value={line.quantity_ordered}
                    onChange={e => updatePOLine(idx, 'quantity_ordered', parseFloat(e.target.value) || 0)}
                    className="input text-sm"
                    min={1}
                    required
                    aria-label="Quantity ordered"
                  />
                </div>
                <div className="w-28">
                  <input
                    type="number"
                    value={line.unit_price}
                    onChange={e => updatePOLine(idx, 'unit_price', parseFloat(e.target.value) || 0)}
                    className="input text-sm"
                    step={0.01}
                    min={0}
                    required
                    aria-label="Unit price"
                  />
                </div>
                <button
                  type="button"
                  onClick={() => removePOLine(idx)}
                  className="text-red-500 hover:text-red-400 mt-2"
                >
                  &times;
                </button>
              </div>
            ))}
            {newPO.lines.length === 0 && <p className="text-slate-400 text-sm">Click "+ Add Line" to add items</p>}
          </div>

          <QualityClauseChecklist
            clauses={poClauses}
            loadError={poClausesError}
            loadErrorText={
              newPO.quality_clause_codes === null
                ? "Quality clauses could not be loaded. The purchase order will carry the catalog's default clauses."
                : `Quality clauses could not be loaded. The purchase order will carry the clauses saved with this draft: ${
                    newPO.quality_clause_codes.join(', ') || 'none'
                  }.`
            }
            selected={poSelectedClauseCodes}
            onChange={codes => setNewPO({ ...newPO, quality_clause_codes: codes })}
            note="Printed on the purchase order with the supplier quality requirements. Frozen when the PO is issued."
          />

          <FormField label="Notes">
            {field => (
              <textarea
                {...field}
                value={newPO.notes}
                onChange={e => setNewPO({ ...newPO, notes: e.target.value })}
                className="input"
                rows={2}
              />
            )}
          </FormField>

          <div className="flex justify-end gap-3 pt-4 border-t">
            <Button variant="secondary" onClick={requestClosePOModal}>
              Cancel
            </Button>
            <Button
              type="submit"
              disabled={actionBusy || !!currentAslCheck?.refused}
              title={currentAslCheck?.refused ? currentAslCheck.refusal ?? undefined : undefined}
            >
              Create PO
            </Button>
          </div>
        </form>
      </Modal>

      {/* Create Vendor Modal */}
      <Modal open={showVendorModal} onClose={requestCloseVendorModal} size="md" closeOnBackdrop={false}>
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
        <h3 className="text-lg font-semibold mb-4">Create Vendor</h3>
        <form onSubmit={handleCreateVendor} className="space-y-4">
          <div className="grid grid-cols-2 gap-4">
            <FormField label="Code" required>
              {field => (
                <input
                  {...field}
                  type="text"
                  value={newVendor.code}
                  onChange={e => setNewVendor({ ...newVendor, code: e.target.value })}
                  className="input"
                  placeholder="VND-001"
                  required
                />
              )}
            </FormField>
            <FormField label="Payment Terms">
              {field => (
                <input
                  {...field}
                  type="text"
                  value={newVendor.payment_terms}
                  onChange={e => setNewVendor({ ...newVendor, payment_terms: e.target.value })}
                  className="input"
                  placeholder="e.g., NET 30"
                />
              )}
            </FormField>
          </div>
          <FormField label="Name" required>
            {field => (
              <input
                {...field}
                type="text"
                value={newVendor.name}
                onChange={e => setNewVendor({ ...newVendor, name: e.target.value })}
                className="input"
                required
              />
            )}
          </FormField>
          <FormField label="Contact Name">
            {field => (
              <input
                {...field}
                type="text"
                value={newVendor.contact_name}
                onChange={e => setNewVendor({ ...newVendor, contact_name: e.target.value })}
                className="input"
              />
            )}
          </FormField>
          <div className="grid grid-cols-2 gap-4">
            <FormField label="Email">
              {field => (
                <input
                  {...field}
                  type="email"
                  value={newVendor.email}
                  onChange={e => setNewVendor({ ...newVendor, email: e.target.value })}
                  className="input"
                />
              )}
            </FormField>
            <FormField label="Phone">
              {field => (
                <input
                  {...field}
                  type="text"
                  value={newVendor.phone}
                  onChange={e => setNewVendor({ ...newVendor, phone: e.target.value })}
                  className="input"
                />
              )}
            </FormField>
          </div>
          <div>
            <label className="flex items-center">
              <input
                type="checkbox"
                checked={newVendor.is_approved}
                onChange={e => setNewVendor({ ...newVendor, is_approved: e.target.checked })}
                className="mr-2"
                aria-label="Approved Vendor"
              />
              <span>Approved Vendor</span>
            </label>
          </div>
          <div className="flex justify-end gap-3 pt-4 border-t">
            <Button variant="secondary" onClick={requestCloseVendorModal}>
              Cancel
            </Button>
            <Button type="submit" disabled={actionBusy}>
              Create Vendor
            </Button>
          </div>
        </form>
      </Modal>

      {/* Edit Vendor Modal */}
      <Modal
        open={showEditVendorModal && !!selectedVendor}
        onClose={requestCloseEditVendorModal}
        size="5xl"
        closeOnBackdrop={false}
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
        {selectedVendor && (
          <>
            <div className="flex items-center justify-between mb-4">
              <div>
                <h3 className="text-lg font-semibold">Edit Vendor</h3>
                <p className="text-sm text-slate-400">{selectedVendor.code}</p>
              </div>
              <button
                onClick={requestCloseEditVendorModal}
                className="text-slate-400 hover:text-slate-300"
                aria-label="Close"
              >
                <span className="text-xl">×</span>
              </button>
            </div>

            <form onSubmit={handleUpdateVendor} className="space-y-4">
              <div className="grid grid-cols-2 gap-4">
                <FormField label="Vendor Code" required>
                  {field => (
                    <input
                      {...field}
                      type="text"
                      value={editVendorForm.code}
                      onChange={e => setEditVendorForm({ ...editVendorForm, code: e.target.value })}
                      className="input"
                      placeholder="VND-001"
                      required
                    />
                  )}
                </FormField>
                <FormField label="Vendor Name" required>
                  {field => (
                    <input
                      {...field}
                      type="text"
                      value={editVendorForm.name}
                      onChange={e => setEditVendorForm({ ...editVendorForm, name: e.target.value })}
                      className="input"
                      required
                    />
                  )}
                </FormField>
                <FormField label="Payment Terms">
                  {field => (
                    <input
                      {...field}
                      type="text"
                      value={editVendorForm.payment_terms}
                      onChange={e => setEditVendorForm({ ...editVendorForm, payment_terms: e.target.value })}
                      className="input"
                      placeholder="e.g., NET 30"
                    />
                  )}
                </FormField>
              </div>

              <div className="grid grid-cols-2 gap-4">
                <FormField label="Contact Name">
                  {field => (
                    <input
                      {...field}
                      type="text"
                      value={editVendorForm.contact_name}
                      onChange={e => setEditVendorForm({ ...editVendorForm, contact_name: e.target.value })}
                      className="input"
                    />
                  )}
                </FormField>
                <FormField label="Email">
                  {field => (
                    <input
                      {...field}
                      type="email"
                      value={editVendorForm.email}
                      onChange={e => setEditVendorForm({ ...editVendorForm, email: e.target.value })}
                      className="input"
                    />
                  )}
                </FormField>
              </div>

              <div className="grid grid-cols-2 gap-4">
                <FormField label="Phone">
                  {field => (
                    <input
                      {...field}
                      type="text"
                      value={editVendorForm.phone}
                      onChange={e => setEditVendorForm({ ...editVendorForm, phone: e.target.value })}
                      className="input"
                    />
                  )}
                </FormField>
                <FormField label="Country">
                  {field => (
                    <input
                      {...field}
                      type="text"
                      value={editVendorForm.country}
                      onChange={e => setEditVendorForm({ ...editVendorForm, country: e.target.value.toUpperCase() })}
                      className="input"
                      maxLength={3}
                    />
                  )}
                </FormField>
              </div>

              <FormField label="Address Line 1">
                {field => (
                  <input
                    {...field}
                    type="text"
                    value={editVendorForm.address_line1}
                    onChange={e => setEditVendorForm({ ...editVendorForm, address_line1: e.target.value })}
                    className="input"
                  />
                )}
              </FormField>
              <FormField label="Address Line 2">
                {field => (
                  <input
                    {...field}
                    type="text"
                    value={editVendorForm.address_line2}
                    onChange={e => setEditVendorForm({ ...editVendorForm, address_line2: e.target.value })}
                    className="input"
                  />
                )}
              </FormField>
              <div className="grid grid-cols-3 gap-4">
                <FormField label="City">
                  {field => (
                    <input
                      {...field}
                      type="text"
                      value={editVendorForm.city}
                      onChange={e => setEditVendorForm({ ...editVendorForm, city: e.target.value })}
                      className="input"
                    />
                  )}
                </FormField>
                <FormField label="State">
                  {field => (
                    <input
                      {...field}
                      type="text"
                      value={editVendorForm.state}
                      onChange={e => setEditVendorForm({ ...editVendorForm, state: e.target.value.toUpperCase() })}
                      className="input"
                      maxLength={2}
                    />
                  )}
                </FormField>
                <FormField label="Postal Code">
                  {field => (
                    <input
                      {...field}
                      type="text"
                      value={editVendorForm.postal_code}
                      onChange={e => setEditVendorForm({ ...editVendorForm, postal_code: e.target.value })}
                      className="input"
                    />
                  )}
                </FormField>
              </div>

              <div className="grid grid-cols-2 gap-4">
                <div>
                  <label className="flex items-center gap-2">
                    <input
                      type="checkbox"
                      checked={editVendorForm.is_approved}
                      onChange={e => setEditVendorForm({ ...editVendorForm, is_approved: e.target.checked })}
                      disabled={!!selectedVendor.approval_status}
                      aria-describedby={selectedVendor.approval_status ? 'vendor-asl-approval-lock' : undefined}
                      className="rounded border-slate-600 disabled:opacity-60"
                      aria-label="Approved Vendor"
                    />
                    <span>Approved Vendor</span>
                  </label>
                  {selectedVendor.approval_status && (
                    <p id="vendor-asl-approval-lock" className="mt-1 text-xs text-slate-400">
                      Follows the Approved Supplier List status (
                      <AslStatusPill status={selectedVendor.approval_status} />
                      ). Change it with Update approval on{' '}
                      <Link
                        to="/supplier-scorecards?tab=asl"
                        className="text-werco-navy-300 underline hover:text-blue-200"
                      >
                        Supplier Scorecards → Approved Supplier List
                      </Link>
                      .
                    </p>
                  )}
                </div>
                <label className="flex items-center gap-2">
                  <input
                    type="checkbox"
                    checked={editVendorForm.is_active}
                    onChange={e => setEditVendorForm({ ...editVendorForm, is_active: e.target.checked })}
                    className="rounded border-slate-600"
                    aria-label="Active"
                  />
                  <span>Active</span>
                </label>
              </div>

              <div className="grid grid-cols-2 gap-4">
                <label className="flex items-center gap-2">
                  <input
                    type="checkbox"
                    checked={editVendorForm.is_as9100_certified}
                    onChange={e => setEditVendorForm({ ...editVendorForm, is_as9100_certified: e.target.checked })}
                    className="rounded border-slate-600"
                    aria-label="AS9100D Certified"
                  />
                  <span>AS9100D Certified</span>
                </label>
                <label className="flex items-center gap-2">
                  <input
                    type="checkbox"
                    checked={editVendorForm.is_iso9001_certified}
                    onChange={e => setEditVendorForm({ ...editVendorForm, is_iso9001_certified: e.target.checked })}
                    className="rounded border-slate-600"
                    aria-label="ISO 9001 Certified"
                  />
                  <span>ISO 9001 Certified</span>
                </label>
              </div>

              <FormField label="Notes">
                {field => (
                  <textarea
                    {...field}
                    value={editVendorForm.notes}
                    onChange={e => setEditVendorForm({ ...editVendorForm, notes: e.target.value })}
                    className="input"
                    rows={3}
                  />
                )}
              </FormField>

              <div className="flex justify-end gap-3 pt-4 border-t">
                <Button variant="secondary" onClick={requestCloseEditVendorModal}>
                  Cancel
                </Button>
                <Button type="submit" disabled={actionBusy}>
                  Save Vendor
                </Button>
              </div>
            </form>

            <div className="mt-6 pt-4 border-t">
              <div className="flex items-center justify-between mb-3">
                <h4 className="font-semibold">Documents</h4>
              </div>

              {canPublish && (
                <form onSubmit={handleVendorDocUpload} className="grid grid-cols-1 md:grid-cols-6 gap-3 mb-4">
                  <input
                    type="text"
                    value={vendorDocForm.title}
                    onChange={e => setVendorDocForm({ ...vendorDocForm, title: e.target.value })}
                    className="input md:col-span-2"
                    placeholder="Title"
                    aria-label="Document title"
                  />
                  <select
                    value={vendorDocForm.document_type}
                    onChange={e => setVendorDocForm({ ...vendorDocForm, document_type: e.target.value })}
                    className="input md:col-span-1"
                  >
                    {documentTypes.length > 0 ? (
                      documentTypes.map(t => (
                        <option key={t.value} value={t.value}>
                          {t.label}
                        </option>
                      ))
                    ) : (
                      <option value="certificate">Certificate</option>
                    )}
                  </select>
                  <input
                    type="text"
                    value={vendorDocForm.revision}
                    onChange={e => setVendorDocForm({ ...vendorDocForm, revision: e.target.value })}
                    className="input md:col-span-1"
                    placeholder="Rev"
                    aria-label="Document revision"
                  />
                  <input
                    type="file"
                    onChange={e => setVendorDocForm({ ...vendorDocForm, file: e.target.files?.[0] || null })}
                    className="input md:col-span-1"
                    aria-label="Document file"
                  />
                  <Button type="submit" className="md:col-span-1" disabled={actionBusy}>
                    Upload
                  </Button>
                  <input
                    type="text"
                    value={vendorDocForm.description}
                    onChange={e => setVendorDocForm({ ...vendorDocForm, description: e.target.value })}
                    className="input md:col-span-6"
                    placeholder="Description (optional)"
                    aria-label="Document description"
                  />
                </form>
              )}

              {vendorDocsLoading ? (
                <div className="text-sm text-slate-400">Loading documents...</div>
              ) : vendorDocsError ? (
                <ErrorState
                  message="Could not load vendor documents."
                  onRetry={() => selectedVendor && loadVendorDocuments(selectedVendor.id)}
                />
              ) : (
                <div className="overflow-x-auto">
                  <table className="min-w-full divide-y divide-slate-700">
                    <thead className="bg-slate-800">
                      <tr>
                        <th className="px-3 py-2 text-left text-xs font-medium text-slate-400 uppercase">Title</th>
                        <th className="px-3 py-2 text-left text-xs font-medium text-slate-400 uppercase">Type</th>
                        <th className="px-3 py-2 text-left text-xs font-medium text-slate-400 uppercase">File</th>
                        <th className="px-3 py-2 text-left text-xs font-medium text-slate-400 uppercase">Uploaded</th>
                        <th className="px-3 py-2 text-right text-xs font-medium text-slate-400 uppercase">Actions</th>
                      </tr>
                    </thead>
                    <tbody className="bg-fd-panel divide-y divide-slate-700">
                      {vendorDocuments.map(doc => (
                        <tr key={doc.id} className="hover:bg-slate-800">
                          <td className="px-3 py-2 text-sm">
                            <div className="font-medium">{doc.title}</div>
                            <div className="text-xs text-slate-400">
                              {doc.document_number} Rev {doc.revision}
                            </div>
                          </td>
                          <td className="px-3 py-2 text-sm capitalize">{doc.document_type.replace('_', ' ')}</td>
                          <td className="px-3 py-2 text-sm">
                            <div>{doc.file_name || '-'}</div>
                            <div className="text-xs text-slate-400">{formatFileSize(doc.file_size)}</div>
                          </td>
                          <td className="px-3 py-2 text-sm whitespace-nowrap">{formatCentralDate(doc.created_at)}</td>
                          <td className="px-3 py-2 text-right" aria-label="Document actions">
                            <div className="flex justify-end gap-2">
                              <button
                                type="button"
                                onClick={() => handleVendorDocDownload(doc)}
                                className="text-werco-primary hover:text-blue-400 text-sm"
                              >
                                Download
                              </button>
                              {canDeleteDocument && (
                                <button
                                  type="button"
                                  onClick={() => handleVendorDocDelete(doc)}
                                  className="text-red-600 hover:text-red-300 text-sm"
                                >
                                  Delete
                                </button>
                              )}
                            </div>
                          </td>
                        </tr>
                      ))}
                    </tbody>
                  </table>
                  {vendorDocuments.length === 0 && (
                    <EmptyState
                      title="No documents"
                      description="Upload a certificate or document for this vendor above."
                    />
                  )}
                </div>
              )}
            </div>
          </>
        )}
      </Modal>

      {/* Add New Part Modal */}
      <Modal open={showAddPartModal} onClose={() => setShowAddPartModal(false)} size="md" closeOnBackdrop={false}>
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
        <h3 className="text-lg font-semibold mb-4">Add New Part</h3>
        <form onSubmit={handleCreatePart} className="space-y-4">
          <div className="grid grid-cols-2 gap-4">
            <FormField label="Part Number" required>
              {field => (
                <input
                  {...field}
                  type="text"
                  value={newPart.part_number}
                  onChange={e => setNewPart({ ...newPart, part_number: e.target.value })}
                  className="input"
                  placeholder="e.g., RAW-001"
                  required
                />
              )}
            </FormField>
            <FormField label="Type">
              {field => (
                <select
                  {...field}
                  value={newPart.part_type}
                  onChange={e => setNewPart({ ...newPart, part_type: e.target.value })}
                  className="input"
                >
                  <option value="purchased">Purchased</option>
                  <option value="raw_material">Raw Material</option>
                  <option value="manufactured">Manufactured</option>
                </select>
              )}
            </FormField>
          </div>
          <FormField label="Name" required>
            {field => (
              <input
                {...field}
                type="text"
                value={newPart.name}
                onChange={e => setNewPart({ ...newPart, name: e.target.value })}
                className="input"
                placeholder="Part description"
                required
              />
            )}
          </FormField>
          <div className="grid grid-cols-2 gap-4">
            <FormField label="Unit of Measure">
              {field => (
                <select
                  {...field}
                  value={newPart.unit_of_measure}
                  onChange={e => setNewPart({ ...newPart, unit_of_measure: e.target.value })}
                  className="input"
                >
                  <option value="EA">Each (EA)</option>
                  <option value="FT">Feet (FT)</option>
                  <option value="IN">Inches (IN)</option>
                  <option value="LB">Pounds (LB)</option>
                  <option value="KG">Kilograms (KG)</option>
                  <option value="GAL">Gallons (GAL)</option>
                  <option value="SHT">Sheets (SHT)</option>
                  <option value="BOX">Box (BOX)</option>
                </select>
              )}
            </FormField>
            <FormField label="Unit Cost ($)">
              {field => (
                <input
                  {...field}
                  type="number"
                  value={newPart.unit_cost}
                  onChange={e => setNewPart({ ...newPart, unit_cost: parseFloat(e.target.value) || 0 })}
                  className="input"
                  step={0.01}
                  min={0}
                />
              )}
            </FormField>
          </div>
          <FormField label="Description">
            {field => (
              <textarea
                {...field}
                value={newPart.description}
                onChange={e => setNewPart({ ...newPart, description: e.target.value })}
                className="input"
                rows={2}
                placeholder="Optional details"
              />
            )}
          </FormField>
          <div className="flex justify-end gap-3 pt-4 border-t">
            <Button variant="secondary" onClick={() => setShowAddPartModal(false)}>
              Cancel
            </Button>
            <Button type="submit" disabled={actionBusy}>
              Create Part
            </Button>
          </div>
        </form>
      </Modal>

      {/* Delete PO confirm */}
      <ConfirmDialog
        open={!!deletePOTarget}
        title="Delete Purchase Order"
        message={
          deletePOTarget
            ? `Delete purchase order ${deletePOTarget.po_number}? This removes it from active lists while ` +
              'preserving the record for audit. An admin or manager can bring it back from the Deleted view above.'
            : ''
        }
        confirmLabel="Delete"
        pending={deletePOPending}
        variant="danger"
        onConfirm={handleConfirmDeletePO}
        onCancel={() => {
          if (!deletePOPending) setDeletePOTarget(null);
        }}
      />

      {/* Delete Vendor confirm */}
      <ConfirmDialog
        open={!!deleteVendorTarget}
        title="Delete Vendor"
        message={
          deleteVendorTarget
            ? `Delete vendor ${deleteVendorTarget.name}? This removes it from active lists while preserving the record for audit/restore.`
            : ''
        }
        confirmLabel="Delete"
        pending={deleteVendorPending}
        variant="danger"
        onConfirm={handleConfirmDeleteVendor}
        onCancel={() => {
          if (!deleteVendorPending) setDeleteVendorTarget(null);
        }}
      />

      {/* Delete vendor document confirm */}
      <ConfirmDialog
        open={!!deleteVendorDocTarget}
        title="Delete Document"
        message={
          deleteVendorDocTarget?.file_name ? `Delete "${deleteVendorDocTarget.file_name}"?` : 'Delete this document?'
        }
        confirmLabel="Delete"
        pending={deleteVendorDocPending}
        variant="danger"
        onConfirm={handleConfirmDeleteVendorDoc}
        onCancel={() => {
          if (!deleteVendorDocPending) setDeleteVendorDocTarget(null);
        }}
      />

      {/* Mark as sent confirm (non-destructive) */}
      <ConfirmDialog
        open={!!sendPOTarget}
        title="Mark purchase order as sent"
        message={
          sendPOTarget
            ? `Mark ${sendPOTarget.po_number} as sent? This updates its status and internal notifications. Send the printed document to the supplier using your communication channel.`
            : 'Mark this purchase order as sent?'
        }
        confirmLabel="Mark as sent"
        pending={sendPOPending}
        variant="info"
        onConfirm={handleConfirmSendPO}
        onCancel={() => {
          if (!sendPOPending) setSendPOTarget(null);
        }}
      />
    </div>
  );
}
