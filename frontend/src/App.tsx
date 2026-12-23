import React, { Suspense } from 'react';
import { createBrowserRouter, RouterProvider, Routes, Route, Navigate, useLocation, useParams } from 'react-router-dom';
import { UnsavedChangesProvider } from './context/UnsavedChangesContext';
import { getRouteAccessRequirement } from './utils/routeAccess';
import { getDefaultLandingPath } from './utils/defaultLanding';
import { isBadgeSignIn, passwordSessionMustChange } from './utils/passwordChangeGate';
import { AuthProvider, useAuth } from './context/AuthContext';
import { CompanyProvider } from './context/CompanyContext';
import { TourProvider } from './context/TourContext';
import { HelpProvider } from './context/HelpContext';
import HelpDrawer from './components/help/HelpDrawer';
import { KeyboardShortcutsProvider } from './context/KeyboardShortcutsContext';
import { usePermissions } from './hooks/usePermissions';
import { ToastProvider } from './components/ui/Toast';
import { TourHighlight } from './components/Tour';
import { ErrorBoundary } from './components/ErrorBoundary';
import Layout from './components/Layout';
import { SkeletonPage, LoadingOverlay } from './components/ui/Skeleton';
import { getKioskStationId, isKioskMode, syncKioskMode } from './utils/kiosk';
import { lazyWithRetry } from './utils/lazyWithRetry';

// Eagerly loaded - critical path
import Login from './pages/Login';
import Register from './pages/Register';
import AcceptInvite from './pages/AcceptInvite';
import ForcePasswordChange from './pages/ForcePasswordChange';
import Dashboard from './pages/Dashboard';
import Unauthorized from './pages/Unauthorized';
import NotFound from './pages/NotFound';

// Lazy loaded pages - code splitting for better performance
const WorkOrders = lazyWithRetry(() => import('./pages/WorkOrders'));
const CustomerPurchaseOrders = lazyWithRetry(() => import('./pages/CustomerPurchaseOrders'));
const WorkOrderNew = lazyWithRetry(() => import('./pages/WorkOrderNew'));
const WorkOrderDetail = lazyWithRetry(() => import('./pages/WorkOrderDetail'));
const ShopFloor = lazyWithRetry(() => import('./pages/ShopFloor'));
const ShopFloorSimple = lazyWithRetry(() => import('./pages/ShopFloorSimple'));
const OperatorKiosk = lazyWithRetry(() => import('./pages/OperatorKiosk'));
const CrewStationKiosk = lazyWithRetry(() => import('./pages/CrewStationKiosk'));
const Wallboard = lazyWithRetry(() => import('./pages/Wallboard'));
const TvPair = lazyWithRetry(() => import('./pages/TvPair'));
const WorkCenters = lazyWithRetry(() => import('./pages/WorkCenters'));
const HankEngineering = React.lazy(() => import('./pages/HankEngineering'));
const Parts = lazyWithRetry(() => import('./pages/PartsNew'));
const PartDetail = lazyWithRetry(() => import('./pages/PartDetail'));
const BOMCompare = lazyWithRetry(() => import('./pages/BOMCompare'));
const PartEdit = lazyWithRetry(() => import('./pages/PartEdit'));
const BOM = lazyWithRetry(() => import('./pages/BOM'));
const BOMUomMismatches = lazyWithRetry(() => import('./pages/BOMUomMismatches'));
const UntiedLaserNests = lazyWithRetry(() => import('./pages/UntiedLaserNests'));
const LaserNestPartsBackfill = lazyWithRetry(() => import('./pages/LaserNestPartsBackfill'));
const UnmatchedNestParts = lazyWithRetry(() => import('./pages/UnmatchedNestParts'));
const NestsWithNoAssembly = lazyWithRetry(() => import('./pages/NestsWithNoAssembly'));
const Routing = lazyWithRetry(() => import('./pages/Routing'));
const ProcessSheets = lazyWithRetry(() => import('./pages/ProcessSheets'));
const SetupWizard = lazyWithRetry(() => import('./pages/SetupWizard'));
const ImportCenter = lazyWithRetry(() => import('./pages/ImportCenter'));
const SearchResults = lazyWithRetry(() => import('./pages/SearchResults'));
const ActionInbox = lazyWithRetry(() => import('./pages/ActionInbox'));
const AndonBoard = lazyWithRetry(() => import('./pages/AndonBoard'));
const Notifications = lazyWithRetry(() => import('./pages/Notifications'));
const MySettings = lazyWithRetry(() => import('./pages/MySettings'));
const Warehouse = lazyWithRetry(() => import('./pages/Warehouse'));
const Materials = lazyWithRetry(() => import('./pages/Materials'));
const Consumables = lazyWithRetry(() => import('./pages/Consumables'));
const MRP = lazyWithRetry(() => import('./pages/MRP'));
const Quality = lazyWithRetry(() => import('./pages/Quality'));
const CustomFields = lazyWithRetry(() => import('./pages/CustomFields'));
const Purchasing = lazyWithRetry(() => import('./pages/Purchasing'));
const PurchaseOrderDetailPage = lazyWithRetry(() => import('./pages/PurchaseOrderDetailPage'));
const MaterialPriceHistory = lazyWithRetry(() => import('./pages/MaterialPriceHistory'));
const Scheduling = lazyWithRetry(() => import('./pages/Scheduling'));
const FlowCockpit = lazyWithRetry(() => import('./pages/FlowCockpit'));
const DueDates = lazyWithRetry(() => import('./pages/DueDates'));
const DispatchBoard = lazyWithRetry(() => import('./pages/DispatchBoard'));
const Documents = lazyWithRetry(() => import('./pages/Documents'));
const Reports = lazyWithRetry(() => import('./pages/Reports'));
const Quotes = lazyWithRetry(() => import('./pages/Quotes'));
const Users = lazyWithRetry(() => import('./pages/Users'));
const Customers = lazyWithRetry(() => import('./pages/Customers'));
const Calibration = lazyWithRetry(() => import('./pages/Calibration'));
const PrintTraveler = lazyWithRetry(() => import('./pages/PrintTraveler'));
const PrintBadges = lazyWithRetry(() => import('./pages/PrintBadges'));
const PrintPurchaseOrder = lazyWithRetry(() => import('./pages/PrintPurchaseOrder'));
const Traceability = lazyWithRetry(() => import('./pages/Traceability'));
const PrintPackingSlip = lazyWithRetry(() => import('./pages/PrintPackingSlip'));
const PrintShippingLabel = lazyWithRetry(() => import('./pages/PrintShippingLabel'));
const AuditLog = lazyWithRetry(() => import('./pages/AuditLog'));
const LaborReview = lazyWithRetry(() => import('./pages/LaborReview'));
const FabricationQuoting = lazyWithRetry(() => import('./pages/FabricationQuoting'));
const AdminSettings = lazyWithRetry(() => import('./pages/AdminSettings'));
const ApiTokens = lazyWithRetry(() => import('./pages/ApiTokens'));
const POUpload = lazyWithRetry(() => import('./pages/POUpload'));
const Analytics = lazyWithRetry(() => import('./pages/Analytics'));
const JobCosting = lazyWithRetry(() => import('./pages/JobCosting'));
const DowntimeTracking = lazyWithRetry(() => import('./pages/DowntimeTracking'));
const Maintenance = lazyWithRetry(() => import('./pages/Maintenance'));
const ContinuousImprovement = lazyWithRetry(() => import('./pages/ContinuousImprovement'));
const OEEDashboard = lazyWithRetry(() => import('./pages/OEE'));
const OperatorCertifications = lazyWithRetry(() => import('./pages/OperatorCertifications'));
const EngineeringChanges = lazyWithRetry(() => import('./pages/EngineeringChanges'));
const SPCPage = lazyWithRetry(() => import('./pages/SPC'));
const CustomerComplaints = lazyWithRetry(() => import('./pages/CustomerComplaints'));
const ToolManagement = lazyWithRetry(() => import('./pages/ToolManagement'));
const SupplierScorecards = lazyWithRetry(() => import('./pages/SupplierScorecards'));
const QMSStandards = lazyWithRetry(() => import('./pages/QMSStandards'));
const HelpCenter = lazyWithRetry(() => import('./pages/HelpCenter'));
const PlatformOverview = lazyWithRetry(() => import('./pages/PlatformOverview'));
const VisitorSignIn = lazyWithRetry(() => import('./pages/VisitorSignIn'));
const VisitorLog = lazyWithRetry(() => import('./pages/VisitorLog'));

// Routes that render outside Layout, so this fallback has no page padding of its own.
const FULLSCREEN_LOADER_PATHS = ['/wallboard', '/tv', '/visitor-signin', '/kiosk'];

// Loading fallback for lazy-loaded pages. Layout already insets office pages.
const PageLoader = () => {
  const { pathname } = useLocation();
  const inset = FULLSCREEN_LOADER_PATHS.some(
    (path) => pathname === path || pathname.startsWith(`${path}/`)
  );
  if (!inset) return <SkeletonPage />;
  return (
    <div className="p-6">
      <SkeletonPage />
    </div>
  );
};

/**
 * Legacy notification / QMS-evidence deep links.
 *
 * Rows already written to `notifications.link` — and absolute URLs already
 * DELIVERED by email (`notification_dispatch._enqueue_email` bakes
 * `FRONTEND_BASE_URL + link` into the "Open in Werco" button) — carry route
 * shapes that no longer exist. `vercel.json` rewrites every path to
 * index.html, so even a cold navigation from a mail client lands in the
 * router and hits these routes.
 *
 * That makes them a PERMANENT compatibility guarantee, not a temporary shim:
 * the shapes are enumerated in `backend/app/services/notification_links.py`
 * (`LEGACY_LINK_SHAPES`) and `backend/tests/test_notification_link_routes.py`
 * parses this file and fails if one of them stops resolving.
 *
 * An UNRECOGNIZED shape deliberately still falls through to the catch-all
 * `NotFound` — this is an allowlist of shapes we know were written, and
 * guessing at a destination is what produced the original bug.
 */
type LegacyRouteParams = Readonly<Record<string, string | undefined>>;

/**
 * Path params are attacker-influenceable text, and these resolvers interpolate
 * into a QUERY STRING — a raw `&` in the segment would inject extra params.
 * Anything that isn't a bare integer degrades to the plain list page.
 */
export const legacyId = (value?: string): string | null => (value && /^\d+$/.test(value) ? value : null);

export const resolveLegacyQuality = (params: LegacyRouteParams): string => {
  const id = legacyId(params.legacyId);
  if (params.legacyTab === 'fai' && id) return `/quality?tab=fai&fai=${id}`;
  if (params.legacyTab === 'car') return '/quality?tab=car';
  if (params.legacyTab === 'ncr') return '/quality?tab=ncr';
  return '/quality';
};

export const resolveLegacyQuote = (params: LegacyRouteParams): string => {
  const id = legacyId(params.quoteId);
  return id ? `/quotes?id=${id}` : '/quotes';
};

// No per-equipment calibration view exists, and the due-soon FILTER is the wrong
// destination even though the notification says "calibration due": the cron that
// wrote these legacy links selects `Equipment.status == ACTIVE`, while
// `?status=due` filters the persisted column before the backend recomputes it, so
// the notified equipment is precisely what that filter excludes. Unfiltered, the
// list sorts due-soonest first and repairs the stale status. See
// backend/app/services/notification_links.py :: CALIBRATION_LIST.
export const resolveLegacyCalibration = (): string => '/calibration';

// Shipments have no detail view; /shipping already redirects to the warehouse
// shipping tab, so the legacy id-bearing shape lands in the same place.
export const resolveLegacyShipping = (): string => '/warehouse?tab=shipping';

export function LegacyDeepLinkRedirect({ resolve }: { resolve: (params: LegacyRouteParams) => string }) {
  const params = useParams();
  return <Navigate to={resolve(params)} replace />;
}

function PrivateRoute({ children }: { children: React.ReactNode }) {
  const { isAuthenticated, isLoading, user } = useAuth();
  const location = useLocation();
  const { can, canAny, canAll } = usePermissions();

  if (isLoading) {
    return <LoadingOverlay message="Authenticating..." />;
  }

  if (!isAuthenticated) {
    return <Navigate to="/login" state={{ from: location.pathname + location.search + location.hash }} replace />;
  }

  if (passwordSessionMustChange(user) && location.pathname !== '/change-password') {
    return <Navigate to="/change-password" replace />;
  }
  if (isBadgeSignIn() && location.pathname === '/change-password') {
    return <Navigate to={getDefaultLandingPath(user?.role)} replace />;
  }

  const requirement = getRouteAccessRequirement(location.pathname);
  if (requirement?.permission && !can(requirement.permission)) {
    return <Navigate to="/unauthorized" state={{ from: location }} replace />;
  }
  if (requirement?.anyOf && !canAny(requirement.anyOf)) {
    return <Navigate to="/unauthorized" state={{ from: location }} replace />;
  }
  if (requirement?.allOf && !canAll(requirement.allOf)) {
    return <Navigate to="/unauthorized" state={{ from: location }} replace />;
  }

  return <>{children}</>;
}

function AdminRoute({ children }: { children: React.ReactNode }) {
  const location = useLocation();
  const { user, isAuthenticated, isLoading } = useAuth();

  if (isLoading) {
    return <LoadingOverlay message="Authenticating..." />;
  }

  if (!isAuthenticated) {
    return <Navigate to="/login" state={{ from: location.pathname + location.search + location.hash }} replace />;
  }

  if (passwordSessionMustChange(user) && location.pathname !== '/change-password') {
    return <Navigate to="/change-password" replace />;
  }
  if (isBadgeSignIn() && location.pathname === '/change-password') {
    return <Navigate to={getDefaultLandingPath(user?.role)} replace />;
  }

  if (user?.role !== 'admin' && user?.role !== 'platform_admin' && !user?.is_superuser) {
    return <Navigate to="/unauthorized" state={{ from: location, adminOnly: true }} replace />;
  }

  return <>{children}</>;
}

function PlatformAdminRoute({ children }: { children: React.ReactNode }) {
  const location = useLocation();
  const { user, isAuthenticated, isLoading } = useAuth();

  if (isLoading) {
    return <LoadingOverlay message="Authenticating..." />;
  }

  if (!isAuthenticated) {
    return <Navigate to="/login" state={{ from: location.pathname + location.search + location.hash }} replace />;
  }

  if (user?.role !== 'platform_admin' && !user?.is_superuser) {
    return <Navigate to="/unauthorized" state={{ from: location, platformOnly: true }} replace />;
  }

  return <>{children}</>;
}

function KioskGuard({ children }: { children: React.ReactNode }) {
  const { user, isAuthenticated, isLoading } = useAuth();
  const location = useLocation();
  const kioskMode = isKioskMode(location.pathname, location.search);
  const enforceKiosk = kioskMode && user?.role === 'operator';

  if (!enforceKiosk) {
    return <>{children}</>;
  }

  if (isLoading) {
    return <LoadingOverlay message="Authenticating..." />;
  }

  if (!isAuthenticated) {
    return <Navigate to="/login?kiosk=1" replace />;
  }

  return <>{children}</>;
}

/**
 * /kiosk mode dispatcher: ?station=<id> selects the crew-station kiosk
 * (shared-PIN station auth, multi-operator roster). Otherwise the operator
 * signs in and chooses a workstation; existing work-center links still work.
 */
function KioskRouteDispatcher() {
  const location = useLocation();
  return getKioskStationId(location.search) != null ? <CrewStationKiosk /> : <OperatorKiosk />;
}

// Wrapper for lazy-loaded routes with Suspense
function LazyRoute({ children }: { children: React.ReactNode }) {
  return <Suspense fallback={<PageLoader />}>{children}</Suspense>;
}

function AppRoutes() {
  const location = useLocation();
  const { user } = useAuth();

  // Sync kiosk mode based on URL query params
  syncKioskMode(location.pathname, location.search);

  return (
    <ErrorBoundary level="page" name="AppRoutes">
      <Routes>
        <Route path="/login" element={<Login />} />
        <Route path="/register" element={<Register />} />
        <Route path="/invite/:token" element={<AcceptInvite />} />
        <Route
          path="/change-password"
          element={
            <PrivateRoute>
              <ForcePasswordChange />
            </PrivateRoute>
          }
        />
        <Route path="/unauthorized" element={<Unauthorized />} />

        {/* TV wallboard (A0.5) — full-screen, NO Layout chrome, NO PrivateRoute.
          Auth is a scoped display token via ?token= (or a signed-in session);
          the backend endpoint rejects anything else. */}
        <Route
          path="/wallboard"
          element={
            <LazyRoute>
              <Wallboard />
            </LazyRoute>
          }
        />

        {/* TV pairing — full-screen, NO Layout chrome, NO PrivateRoute. Safe as a
          TV's browser homepage: already-paired displays bounce straight to
          /wallboard; otherwise an 8-char setup code (issued in Admin Settings →
          Wallboard Displays) is claimed via the PUBLIC single-use claim endpoint. */}
        <Route
          path="/tv"
          element={
            <LazyRoute>
              <TvPair />
            </LazyRoute>
          }
        />
        <Route
          path="/tv/:code"
          element={
            <LazyRoute>
              <TvPair />
            </LazyRoute>
          }
        />

        {/* Visitor sign-in tablet — full-screen, NO Layout chrome, NO PrivateRoute.
          Auth is a shared-PIN station token minted via POST /visitor-logs/station-login;
          the backend write endpoints reject anything else. */}
        <Route
          path="/visitor-signin"
          element={
            <LazyRoute>
              <VisitorSignIn />
            </LazyRoute>
          }
        />

        {/* Platform Administration (platform admin only) */}
        <Route
          path="/platform"
          element={
            <PlatformAdminRoute>
              <Layout>
                <LazyRoute>
                  <PlatformOverview />
                </LazyRoute>
              </Layout>
            </PlatformAdminRoute>
          }
        />

        {/* Dashboard - eagerly loaded */}
        <Route
          path="/"
          element={
            <PrivateRoute>
              {user?.role === 'operator' ? (
                <Navigate to="/shop-floor/operations?kiosk=1" replace />
              ) : (
                <Layout>
                  <Dashboard />
                </Layout>
              )}
            </PrivateRoute>
          }
        />

        {/* Work Orders */}
        <Route path="/search" element={<PrivateRoute><Layout><LazyRoute><SearchResults /></LazyRoute></Layout></PrivateRoute>} />
        <Route path="/help" element={<PrivateRoute><Layout><LazyRoute><HelpCenter /></LazyRoute></Layout></PrivateRoute>} />
        <Route path="/help/:guideId" element={<PrivateRoute><Layout><LazyRoute><HelpCenter /></LazyRoute></Layout></PrivateRoute>} />
        <Route
          path="/work-orders"
          element={
            <PrivateRoute>
              <Layout>
                <LazyRoute>
                  <WorkOrders />
                </LazyRoute>
              </Layout>
            </PrivateRoute>
          }
        />
        <Route
          path="/work-orders/customer-pos"
          element={
            <PrivateRoute>
              <Layout>
                <LazyRoute>
                  <CustomerPurchaseOrders />
                </LazyRoute>
              </Layout>
            </PrivateRoute>
          }
        />
        <Route
          path="/work-orders/new"
          element={
            <PrivateRoute>
              <Layout>
                <LazyRoute>
                  <WorkOrderNew />
                </LazyRoute>
              </Layout>
            </PrivateRoute>
          }
        />
        <Route
          path="/work-orders/:id"
          element={
            <PrivateRoute>
              <Layout>
                <LazyRoute>
                  <WorkOrderDetail />
                </LazyRoute>
              </Layout>
            </PrivateRoute>
          }
        />

        {/* Operator kiosk (A0.3) — full-screen, no Layout. Handles its own auth:
          unauthenticated visitors get the badge-login screen, not a redirect.
          ?station=<id> routes to the crew-station kiosk (shared-PIN station
          auth + per-badge operator tokens); ?work_center_id=N stays the
          single-operator badge-login kiosk. */}
        <Route
          path="/kiosk"
          element={
            <LazyRoute>
              <KioskRouteDispatcher />
            </LazyRoute>
          }
        />

        {/* Shop Floor */}
        <Route
          path="/shop-floor"
          element={
            <PrivateRoute>
              <KioskGuard>
                <Layout>
                  <LazyRoute>
                    <ShopFloor />
                  </LazyRoute>
                </Layout>
              </KioskGuard>
            </PrivateRoute>
          }
        />
        <Route
          path="/shop-floor/operations"
          element={
            <PrivateRoute>
              <KioskGuard>
                <Layout>
                  <LazyRoute>
                    <ShopFloorSimple />
                  </LazyRoute>
                </Layout>
              </KioskGuard>
            </PrivateRoute>
          }
        />

        {/* Work Centers */}
        <Route
          path="/work-centers"
          element={
            <PrivateRoute>
              <Layout>
                <LazyRoute>
                  <WorkCenters />
                </LazyRoute>
              </Layout>
            </PrivateRoute>
          }
        />

        <Route path="/hank-engineering" element={<PrivateRoute><Layout><LazyRoute><HankEngineering /></LazyRoute></Layout></PrivateRoute>} />

        {/* Parts & BOM */}
        <Route
          path="/parts"
          element={
            <PrivateRoute>
              <Layout>
                <LazyRoute>
                  <Parts />
                </LazyRoute>
              </Layout>
            </PrivateRoute>
          }
        />
        <Route
          path="/parts/:id"
          element={
            <PrivateRoute>
              <Layout>
                <LazyRoute>
                  <PartDetail />
                </LazyRoute>
              </Layout>
            </PrivateRoute>
          }
        />
        {/* PR 7c: two BOM revisions of one part side by side (inherits /parts → parts:view). */}
        <Route
          path="/parts/:id/bom-compare"
          element={
            <PrivateRoute>
              <Layout>
                <LazyRoute>
                  <BOMCompare />
                </LazyRoute>
              </Layout>
            </PrivateRoute>
          }
        />
        <Route
          path="/parts/:id/edit"
          element={
            <PrivateRoute>
              <Layout>
                <LazyRoute>
                  <PartEdit />
                </LazyRoute>
              </Layout>
            </PrivateRoute>
          }
        />
        <Route
          path="/bom"
          element={
            <PrivateRoute>
              <Layout>
                <LazyRoute>
                  <BOM />
                </LazyRoute>
              </Layout>
            </PrivateRoute>
          }
        />
        {/* Declared AFTER /bom is fine — react-router v6 ranks by specificity, not
          declaration order — but the access requirement above must stay longest-prefix. */}
        <Route
          path="/bom/uom-mismatches"
          element={
            <PrivateRoute>
              <Layout>
                <LazyRoute>
                  <BOMUomMismatches />
                </LazyRoute>
              </Layout>
            </PrivateRoute>
          }
        />
        {/* Office worklist of laser nests with no sheet tied. Gated on work_orders:edit
          (routeAccess.ts) to match the endpoints' ADMIN / MANAGER / SUPERVISOR gate. */}
        <Route
          path="/laser-nests/untied"
          element={
            <PrivateRoute>
              <Layout>
                <LazyRoute>
                  <UntiedLaserNests />
                </LazyRoute>
              </Layout>
            </PrivateRoute>
          }
        />
        {/* Backfill nest -> part links from stored nest PDFs (PR 6c). Gated on work_orders:edit
          (routeAccess.ts '/laser-nests' prefix) to match the endpoints' ADMIN / MANAGER / SUPERVISOR gate. */}
        <Route
          path="/laser-nests/parts-backfill"
          element={
            <PrivateRoute>
              <Layout>
                <LazyRoute>
                  <LaserNestPartsBackfill />
                </LazyRoute>
              </Layout>
            </PrivateRoute>
          }
        />
        {/* Office worklist of laser nest parts-table rows with no confirmed part (PR 6b). Gated on
          work_orders:edit by the '/laser-nests' prefix (routeAccess.ts), matching the endpoint's
          ADMIN / MANAGER / SUPERVISOR gate. */}
        <Route
          path="/laser-nests/unmatched-parts"
          element={
            <PrivateRoute>
              <Layout>
                <LazyRoute>
                  <UnmatchedNestParts />
                </LazyRoute>
              </Layout>
            </PrivateRoute>
          }
        />
        <Route
          path="/laser-nests/no-assembly"
          element={
            <PrivateRoute>
              <Layout>
                <LazyRoute>
                  <NestsWithNoAssembly />
                </LazyRoute>
              </Layout>
            </PrivateRoute>
          }
        />
        <Route
          path="/routing"
          element={
            <PrivateRoute>
              <Layout>
                <LazyRoute>
                  <Routing />
                </LazyRoute>
              </Layout>
            </PrivateRoute>
          }
        />
        {/* Reads are open to any authenticated user (mirrors the backend);
          author/release actions are role-gated inside the page. */}
        <Route
          path="/process-sheets"
          element={
            <PrivateRoute>
              <Layout>
                <LazyRoute>
                  <ProcessSheets />
                </LazyRoute>
              </Layout>
            </PrivateRoute>
          }
        />
        <Route
          path="/setup"
          element={
            <PrivateRoute>
              <Layout>
                <LazyRoute>
                  <SetupWizard />
                </LazyRoute>
              </Layout>
            </PrivateRoute>
          }
        />
        <Route
          path="/import-center"
          element={
            <PrivateRoute>
              <Layout>
                <LazyRoute>
                  <ImportCenter />
                </LazyRoute>
              </Layout>
            </PrivateRoute>
          }
        />
        <Route
          path="/action-inbox"
          element={
            <PrivateRoute>
              <Layout>
                <LazyRoute>
                  <ActionInbox />
                </LazyRoute>
              </Layout>
            </PrivateRoute>
          }
        />
        <Route
          path="/andon"
          element={
            <PrivateRoute>
              <Layout>
                <LazyRoute>
                  <AndonBoard />
                </LazyRoute>
              </Layout>
            </PrivateRoute>
          }
        />
        {/* In-app notification inbox — all authenticated roles (auth-only gate). */}
        <Route
          path="/notifications"
          element={
            <PrivateRoute>
              <Layout>
                <LazyRoute>
                  <Notifications />
                </LazyRoute>
              </Layout>
            </PrivateRoute>
          }
        />
        {/* Per-user notification settings (self-scoped) — all authenticated roles. */}
        <Route
          path="/settings"
          element={
            <PrivateRoute>
              <Layout>
                <LazyRoute>
                  <MySettings />
                </LazyRoute>
              </Layout>
            </PrivateRoute>
          }
        />

        {/* Warehouse (unified Inventory + Receiving + Shipping) */}
        <Route
          path="/warehouse"
          element={
            <PrivateRoute>
              <Layout>
                <LazyRoute>
                  <Warehouse />
                </LazyRoute>
              </Layout>
            </PrivateRoute>
          }
        />
        <Route
          path="/materials"
          element={
            <PrivateRoute>
              <Layout>
                <LazyRoute>
                  <Materials />
                </LazyRoute>
              </Layout>
            </PrivateRoute>
          }
        />
        <Route
          path="/consumables"
          element={
            <PrivateRoute>
              <Layout>
                <LazyRoute>
                  <Consumables />
                </LazyRoute>
              </Layout>
            </PrivateRoute>
          }
        />
        {/* Legacy redirects */}
        <Route
          path="/inventory"
          element={
            <PrivateRoute>
              <Navigate to="/warehouse?tab=inventory" replace />
            </PrivateRoute>
          }
        />
        <Route
          path="/inventory/parts"
          element={
            <PrivateRoute>
              <Navigate to="/warehouse?tab=inventory&group=parts" replace />
            </PrivateRoute>
          }
        />
        <Route
          path="/inventory/materials"
          element={
            <PrivateRoute>
              <Navigate to="/warehouse?tab=inventory&group=materials" replace />
            </PrivateRoute>
          }
        />

        {/* Legacy notification / evidence deep links — see LegacyDeepLinkRedirect
          above. These are a permanent compatibility guarantee (already-delivered
          emails carry them as absolute URLs), enforced by a backend test that
          parses this file. Do NOT remove them.
          No routeAccessRequirements entries are needed: getRouteAccessRequirement
          matches by longest prefix, so each inherits its parent's permission
          (purchasing:view / quality:view / quality:calibration / shipping:view)
          and every redirect target is equal-or-looser. */}
        <Route
          path="/quality/:legacyTab/:legacyId"
          element={
            <PrivateRoute>
              <LegacyDeepLinkRedirect resolve={resolveLegacyQuality} />
            </PrivateRoute>
          }
        />
        <Route
          path="/calibration/:equipmentId"
          element={
            <PrivateRoute>
              <LegacyDeepLinkRedirect resolve={resolveLegacyCalibration} />
            </PrivateRoute>
          }
        />
        <Route
          path="/quotes/:quoteId"
          element={
            <PrivateRoute>
              <LegacyDeepLinkRedirect resolve={resolveLegacyQuote} />
            </PrivateRoute>
          }
        />
        <Route
          path="/shipping/:shipmentId"
          element={
            <PrivateRoute>
              <LegacyDeepLinkRedirect resolve={resolveLegacyShipping} />
            </PrivateRoute>
          }
        />

        <Route
          path="/mrp"
          element={
            <PrivateRoute>
              <Layout>
                <LazyRoute>
                  <MRP />
                </LazyRoute>
              </Layout>
            </PrivateRoute>
          }
        />

        {/* Quality */}
        <Route
          path="/quality"
          element={
            <PrivateRoute>
              <Layout>
                <LazyRoute>
                  <Quality />
                </LazyRoute>
              </Layout>
            </PrivateRoute>
          }
        />

        {/* Custom Fields */}
        <Route
          path="/custom-fields"
          element={
            <PrivateRoute>
              <Layout>
                <LazyRoute>
                  <CustomFields />
                </LazyRoute>
              </Layout>
            </PrivateRoute>
          }
        />

        {/* Purchasing & Receiving */}
        <Route
          path="/purchasing/price-history"
          element={
            <PrivateRoute>
              <Layout>
                <LazyRoute>
                  <MaterialPriceHistory />
                </LazyRoute>
              </Layout>
            </PrivateRoute>
          }
        />
        <Route
          path="/purchasing"
          element={
            <PrivateRoute>
              <Layout>
                <LazyRoute>
                  <Purchasing />
                </LazyRoute>
              </Layout>
            </PrivateRoute>
          }
        />
        <Route
          path="/purchasing/:poId"
          element={
            <PrivateRoute>
              <Layout>
                <LazyRoute>
                  <PurchaseOrderDetailPage />
                </LazyRoute>
              </Layout>
            </PrivateRoute>
          }
        />
        <Route
          path="/receiving"
          element={
            <PrivateRoute>
              <Navigate to="/warehouse?tab=receiving" replace />
            </PrivateRoute>
          }
        />
        <Route
          path="/po-upload"
          element={
            <PrivateRoute>
              <Layout>
                <LazyRoute>
                  <POUpload />
                </LazyRoute>
              </Layout>
            </PrivateRoute>
          }
        />

        {/* Scheduling */}
        <Route
          path="/scheduling"
          element={
            <PrivateRoute>
              <Layout>
                <LazyRoute>
                  <Scheduling />
                </LazyRoute>
              </Layout>
            </PrivateRoute>
          }
        />

        {/* Flow Cockpit — stale draft triage and late-risk */}
        <Route
          path="/flow-cockpit"
          element={
            <PrivateRoute>
              <Layout>
                <LazyRoute>
                  <FlowCockpit />
                </LazyRoute>
              </Layout>
            </PrivateRoute>
          }
        />

        {/* Due Dates — read-only calendar / timeline / due board */}
        <Route
          path="/due-dates"
          element={
            <PrivateRoute>
              <Layout>
                <LazyRoute>
                  <DueDates />
                </LazyRoute>
              </Layout>
            </PrivateRoute>
          }
        />

        {/* Dispatch Board — manager-controlled run order (write tool) */}
        <Route
          path="/dispatch"
          element={
            <PrivateRoute>
              <Layout>
                <LazyRoute>
                  <DispatchBoard />
                </LazyRoute>
              </Layout>
            </PrivateRoute>
          }
        />

        {/* Documents & Reports */}
        <Route
          path="/documents"
          element={
            <PrivateRoute>
              <Layout>
                <LazyRoute>
                  <Documents />
                </LazyRoute>
              </Layout>
            </PrivateRoute>
          }
        />
        <Route
          path="/reports"
          element={
            <PrivateRoute>
              <Layout>
                <LazyRoute>
                  <Reports />
                </LazyRoute>
              </Layout>
            </PrivateRoute>
          }
        />

        {/* Shipping (redirect to warehouse) */}
        <Route
          path="/shipping"
          element={
            <PrivateRoute>
              <Navigate to="/warehouse?tab=shipping" replace />
            </PrivateRoute>
          }
        />

        <Route
          path="/nest"
          element={
            <PrivateRoute>
              <Navigate to="/fabrication-quotes" replace />
            </PrivateRoute>
          }
        />
        {/* Quotes */}
        <Route
          path="/rfq-packages/new"
          element={
            <PrivateRoute>
              <Navigate to="/fabrication-quotes" replace />
            </PrivateRoute>
          }
        />
        <Route
          path="/quotes"
          element={
            <PrivateRoute>
              <Layout>
                <LazyRoute>
                  <Quotes />
                </LazyRoute>
              </Layout>
            </PrivateRoute>
          }
        />
        <Route
          path="/fabrication-quotes"
          element={
            <PrivateRoute>
              <Layout>
                <LazyRoute>
                  <FabricationQuoting />
                </LazyRoute>
              </Layout>
            </PrivateRoute>
          }
        />
        <Route
          path="/quote-calculator"
          element={
            <PrivateRoute>
              <Navigate to="/fabrication-quotes" replace />
            </PrivateRoute>
          }
        />
        <Route
          path="/estimate-workbench"
          element={
            <PrivateRoute>
              <Navigate to="/fabrication-quotes" replace />
            </PrivateRoute>
          }
        />
        <Route
          path="/estimate-workbench/:estimateId"
          element={
            <PrivateRoute>
              <Navigate to="/fabrication-quotes" replace />
            </PrivateRoute>
          }
        />
        <Route
          path="/shop-data"
          element={
            <PrivateRoute>
              <Navigate to="/fabrication-quotes" replace />
            </PrivateRoute>
          }
        />

        {/* Users & Customers */}
        <Route
          path="/users"
          element={
            <PrivateRoute>
              <Layout>
                <LazyRoute>
                  <Users />
                </LazyRoute>
              </Layout>
            </PrivateRoute>
          }
        />
        <Route
          path="/customers"
          element={
            <PrivateRoute>
              <Layout>
                <LazyRoute>
                  <Customers />
                </LazyRoute>
              </Layout>
            </PrivateRoute>
          }
        />

        {/* Calibration */}
        <Route
          path="/calibration"
          element={
            <PrivateRoute>
              <Layout>
                <LazyRoute>
                  <Calibration />
                </LazyRoute>
              </Layout>
            </PrivateRoute>
          }
        />

        {/* Print Pages (no Layout) */}
        <Route
          path="/print/traveler/:id"
          element={
            <PrivateRoute>
              <LazyRoute>
                <PrintTraveler />
              </LazyRoute>
            </PrivateRoute>
          }
        />
        <Route
          path="/print/purchase-order/:id"
          element={
            <PrivateRoute>
              <LazyRoute>
                <PrintPurchaseOrder />
              </LazyRoute>
            </PrivateRoute>
          }
        />
        <Route
          path="/print/packing-slip/:id"
          element={
            <PrivateRoute>
              <LazyRoute>
                <PrintPackingSlip />
              </LazyRoute>
            </PrivateRoute>
          }
        />
        <Route
          path="/print/shipping-label/:id"
          element={
            <PrivateRoute>
              <LazyRoute>
                <PrintShippingLabel />
              </LazyRoute>
            </PrivateRoute>
          }
        />
        {/* A0.4 badge print sheet — admin/manager only (its GET /users fetch is
          server-enforced to ADMIN/MANAGER; see routeAccessRequirements). */}
        <Route
          path="/print/badges"
          element={
            <PrivateRoute>
              <LazyRoute>
                <PrintBadges />
              </LazyRoute>
            </PrivateRoute>
          }
        />

        {/* Traceability */}
        <Route
          path="/traceability"
          element={
            <PrivateRoute>
              <Layout>
                <LazyRoute>
                  <Traceability />
                </LazyRoute>
              </Layout>
            </PrivateRoute>
          }
        />

        {/* Labor Review — time-entry review / approval / close a forgotten clock.
            Gated in routeAccess on quality:inspect = Admin / Manager / Supervisor / Quality,
            the GET /shop-floor/time-entries role set. */}
        <Route
          path="/labor-review"
          element={
            <PrivateRoute>
              <Layout>
                <LazyRoute>
                  <LaborReview />
                </LazyRoute>
              </Layout>
            </PrivateRoute>
          }
        />

        {/* Audit Log */}
        <Route
          path="/audit-log"
          element={
            <PrivateRoute>
              <Layout>
                <LazyRoute>
                  <AuditLog />
                </LazyRoute>
              </Layout>
            </PrivateRoute>
          }
        />

        {/* Visitor Log (admin) */}
        <Route
          path="/visitor-log"
          element={
            <PrivateRoute>
              <Layout>
                <LazyRoute>
                  <VisitorLog />
                </LazyRoute>
              </Layout>
            </PrivateRoute>
          }
        />

        {/* Admin Settings */}
        <Route
          path="/admin/settings"
          element={
            <AdminRoute>
              <Layout>
                <LazyRoute>
                  <AdminSettings />
                </LazyRoute>
              </Layout>
            </AdminRoute>
          }
        />

        {/* API Tokens — every /api-tokens verb is require_role([ADMIN]) server-side
            (platform admins / superusers pass), exactly AdminRoute's role set. */}
        <Route
          path="/admin/api-tokens"
          element={
            <AdminRoute>
              <Layout>
                <LazyRoute>
                  <ApiTokens />
                </LazyRoute>
              </Layout>
            </AdminRoute>
          }
        />

        {/* Analytics */}
        <Route
          path="/analytics"
          element={
            <PrivateRoute>
              <Layout>
                <LazyRoute>
                  <Analytics />
                </LazyRoute>
              </Layout>
            </PrivateRoute>
          }
        />
        <Route
          path="/analytics/production"
          element={
            <PrivateRoute>
              <Layout>
                <LazyRoute>
                  <Analytics />
                </LazyRoute>
              </Layout>
            </PrivateRoute>
          }
        />
        <Route
          path="/analytics/quality"
          element={
            <PrivateRoute>
              <Layout>
                <LazyRoute>
                  <Analytics />
                </LazyRoute>
              </Layout>
            </PrivateRoute>
          }
        />
        <Route
          path="/analytics/inventory"
          element={
            <PrivateRoute>
              <Layout>
                <LazyRoute>
                  <Analytics />
                </LazyRoute>
              </Layout>
            </PrivateRoute>
          }
        />
        <Route
          path="/analytics/forecasting"
          element={
            <PrivateRoute>
              <Layout>
                <LazyRoute>
                  <Analytics />
                </LazyRoute>
              </Layout>
            </PrivateRoute>
          }
        />
        <Route
          path="/analytics/costs"
          element={
            <PrivateRoute>
              <Layout>
                <LazyRoute>
                  <Analytics />
                </LazyRoute>
              </Layout>
            </PrivateRoute>
          }
        />
        <Route
          path="/analytics/flow"
          element={
            <PrivateRoute>
              <Layout>
                <LazyRoute>
                  <Analytics />
                </LazyRoute>
              </Layout>
            </PrivateRoute>
          }
        />
        <Route
          path="/analytics/reports"
          element={
            <PrivateRoute>
              <Layout>
                <LazyRoute>
                  <Analytics />
                </LazyRoute>
              </Layout>
            </PrivateRoute>
          }
        />

        {/* Job Costing */}
        <Route
          path="/job-costing"
          element={
            <PrivateRoute>
              <Layout>
                <LazyRoute>
                  <JobCosting />
                </LazyRoute>
              </Layout>
            </PrivateRoute>
          }
        />

        {/* Downtime Tracking */}
        <Route
          path="/downtime"
          element={
            <PrivateRoute>
              <Layout>
                <LazyRoute>
                  <DowntimeTracking />
                </LazyRoute>
              </Layout>
            </PrivateRoute>
          }
        />

        <Route
          path="/continuous-improvement"
          element={
            <PrivateRoute>
              <Layout>
                <LazyRoute>
                  <ContinuousImprovement />
                </LazyRoute>
              </Layout>
            </PrivateRoute>
          }
        />

        {/* Maintenance */}
        <Route
          path="/maintenance"
          element={
            <PrivateRoute>
              <Layout>
                <LazyRoute>
                  <Maintenance />
                </LazyRoute>
              </Layout>
            </PrivateRoute>
          }
        />

        {/* OEE */}
        <Route
          path="/oee"
          element={
            <PrivateRoute>
              <Layout>
                <LazyRoute>
                  <OEEDashboard />
                </LazyRoute>
              </Layout>
            </PrivateRoute>
          }
        />

        {/* Operator Certifications */}
        <Route
          path="/certifications"
          element={
            <PrivateRoute>
              <Layout>
                <LazyRoute>
                  <OperatorCertifications />
                </LazyRoute>
              </Layout>
            </PrivateRoute>
          }
        />

        {/* Engineering Changes */}
        <Route
          path="/engineering-changes"
          element={
            <PrivateRoute>
              <Layout>
                <LazyRoute>
                  <EngineeringChanges />
                </LazyRoute>
              </Layout>
            </PrivateRoute>
          }
        />

        {/* SPC */}
        <Route
          path="/spc"
          element={
            <PrivateRoute>
              <Layout>
                <LazyRoute>
                  <SPCPage />
                </LazyRoute>
              </Layout>
            </PrivateRoute>
          }
        />

        {/* Customer Complaints */}
        <Route
          path="/customer-complaints"
          element={
            <PrivateRoute>
              <Layout>
                <LazyRoute>
                  <CustomerComplaints />
                </LazyRoute>
              </Layout>
            </PrivateRoute>
          }
        />

        {/* Tool Management */}
        <Route
          path="/tool-management"
          element={
            <PrivateRoute>
              <Layout>
                <LazyRoute>
                  <ToolManagement />
                </LazyRoute>
              </Layout>
            </PrivateRoute>
          }
        />

        {/* QMS Standards & Audit Readiness */}
        <Route
          path="/qms-standards"
          element={
            <PrivateRoute>
              <Layout>
                <LazyRoute>
                  <QMSStandards />
                </LazyRoute>
              </Layout>
            </PrivateRoute>
          }
        />

        {/* Supplier Scorecards */}
        <Route
          path="/supplier-scorecards"
          element={
            <PrivateRoute>
              <Layout>
                <LazyRoute>
                  <SupplierScorecards />
                </LazyRoute>
              </Layout>
            </PrivateRoute>
          }
        />

        {/* Catch-all 404 */}
        <Route path="*" element={<NotFound />} />
      </Routes>
    </ErrorBoundary>
  );
}

const router = createBrowserRouter([
  {
    path: '*',
    element: (
      <UnsavedChangesProvider>
        <KeyboardShortcutsProvider>
          <AppRoutes />
          <TourHighlight />
          <HelpDrawer />
        </KeyboardShortcutsProvider>
      </UnsavedChangesProvider>
    ),
  },
]);

function App() {
  return (
    // Global boundary OUTSIDE every provider — including ToastProvider, whose toast
    // list renders above the router's page-level boundary. Without this, a render
    // error there (e.g. a raw 422 detail array in a toast) unmounts the whole SPA to
    // a blank #root; now it falls back to a friendly full-page reload screen instead.
    <ErrorBoundary level="global" name="App">
      <AuthProvider>
        <CompanyProvider>
          <ToastProvider>
            <TourProvider>
              <HelpProvider>
                <RouterProvider router={router} />
              </HelpProvider>
            </TourProvider>
          </ToastProvider>
        </CompanyProvider>
      </AuthProvider>
    </ErrorBoundary>
  );
}

export default App;

