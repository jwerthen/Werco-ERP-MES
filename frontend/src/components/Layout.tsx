import React, { useState, useEffect, useMemo, useRef, useSyncExternalStore } from 'react';
import { Link, useLocation } from 'react-router-dom';
import { useAuth } from '../context/AuthContext';
import { useConnectionStatus } from '../hooks/useConnectionStatus';
import { canAccessPath } from '../utils/routeAccess';
import { useTour } from '../context/TourContext';
import { getTour, shouldAutoStartGettingStarted, shouldAutoStartOperatorFirstShift } from '../data/tours';
import CompanySwitcher from './CompanySwitcher';
import ReadOnlyBanner from './ReadOnlyBanner';
import { TourMenu } from './Tour';
import HelpButton from './help/HelpButton';
import FirstDayChecklistCard from './onboarding/FirstDayChecklistCard';
import SessionWarningModal from './SessionWarningModal';
import GlobalSearch, { useGlobalSearch } from './GlobalSearch';
import BottomNav from './ui/BottomNav';
import SkipLink from './SkipLink';
import AdaptivePromptPanel from './AdaptivePromptPanel';
import { CopilotPanel } from './ai/CopilotPanel';
import { HankAvatar } from './ai/HankAvatar';
import { getHankSessionScope, subscribeHankSession } from './ai/hankSession';
import api from '../services/api';
import { useKeyboardShortcuts, GLOBAL_SHORTCUTS } from '../hooks/useKeyboardShortcuts';
import { usePermissions } from '../hooks/usePermissions';
import type { Permission } from '../utils/permissions';
import { useKeyboardShortcutsContext } from '../context/KeyboardShortcutsContext';
import { useWebSocket } from '../hooks/useWebSocket';
import { useScrollRestoration } from '../hooks/useScrollRestoration';
import { usePageTitle } from '../hooks/usePageTitle';
import { buildWsUrl, getAccessToken } from '../services/realtime';
import { isKioskMode } from '../utils/kiosk';
import HudShift from './HudShift';
import { formatTabTitle, getRouteTitle } from '../utils/routeMeta';
import { formatCentralTime } from '../utils/centralTime';
import {
  HomeIcon,
  ClipboardDocumentListIcon,
  ClipboardDocumentCheckIcon,
  CogIcon,
  CubeIcon,
  WrenchScrewdriverIcon,
  ArrowRightOnRectangleIcon,
  Bars3Icon,
  XMarkIcon,
  DocumentDuplicateIcon,
  CalculatorIcon,
  AdjustmentsHorizontalIcon,
  ListBulletIcon,
  ShieldCheckIcon,
  ArchiveBoxIcon,
  TruckIcon,
  InboxArrowDownIcon,
  CalendarDaysIcon,
  CalendarIcon,
  DocumentTextIcon,
  ChartBarIcon,
  PaperAirplaneIcon,
  CurrencyDollarIcon,
  UsersIcon,
  BuildingOfficeIcon,
  WrenchScrewdriverIcon as WrenchIcon2,
  DocumentMagnifyingGlassIcon,
  ChevronDownIcon,
  Cog6ToothIcon,
  MagnifyingGlassIcon,
  StopIcon,
  ArrowUpTrayIcon,
  RocketLaunchIcon,
  BellAlertIcon,
  BellIcon,
  UserPlusIcon,
  UserGroupIcon,
  QueueListIcon,
  ScaleIcon,
  ScissorsIcon,
  PuzzlePieceIcon,
  RectangleStackIcon,
  LightBulbIcon,
  KeyIcon,
} from '@heroicons/react/24/outline';
import NotificationBell from './NotificationBell';

interface LayoutProps {
  children: React.ReactNode;
}

interface NavItem {
  name: string;
  href?: string;
  exact?: boolean;
  icon: React.ComponentType<{ className?: string }>;
  children?: NavItem[];
  badge?: number;
  adminOnly?: boolean;
  platformOnly?: boolean;
  /**
   * RBAC gate for this entry, matched against the SERVER's gate on the page's
   * endpoint(s) — not "who might find it interesting". An item whose permission
   * the user lacks is dropped (and a parent group left with no visible children
   * goes with it), so nobody is offered a link into a guaranteed 403.
   * Omitted = visible to any role that gets past the streamlined-nav filter.
   */
  permission?: Permission;
}

/**
 * The sidebar is organized into a small number of scannable sections, each with
 * a hairline mono/uppercase header. Every route lives under exactly one section;
 * items keep their existing href / active-state / collapse behavior unchanged.
 */
interface NavSection {
  /** Section header label (mono uppercase). Empty string = no header (Overview). */
  label: string;
  items: NavItem[];
}

const navSections: NavSection[] = [
  {
    label: 'Overview',
    items: [
      { name: 'Dashboard', href: '/', icon: HomeIcon },
      { name: 'Floor Exceptions', href: '/action-inbox', icon: BellAlertIcon },
      { name: 'Live Andon', href: '/andon', icon: BellAlertIcon },
      { name: 'Notifications', href: '/notifications', icon: BellIcon },
    ],
  },
  {
    label: 'Production',
    items: [
      {
        name: 'Shop Floor',
        icon: WrenchScrewdriverIcon,
        children: [
          { name: 'Time Clock', href: '/shop-floor', icon: WrenchScrewdriverIcon },
          { name: 'Operations', href: '/shop-floor/operations', icon: ClipboardDocumentListIcon },
          { name: 'Downtime', href: '/downtime', icon: StopIcon },
          // Same gate as the route (routeAccess: quality:inspect = Admin / Manager /
          // Supervisor / Quality), the GET /shop-floor/time-entries role set.
          { name: 'Labor Review', href: '/labor-review', icon: ClipboardDocumentCheckIcon, permission: 'quality:inspect' },
        ],
      },
      {
        name: 'Planning',
        icon: CalendarDaysIcon,
        children: [
          { name: 'Scheduling', href: '/scheduling', icon: CalendarDaysIcon },
          // Stale-draft triage and late-risk; gated like the route (work_orders:view).
          { name: 'Flow Cockpit', href: '/flow-cockpit', icon: QueueListIcon },
          // Read-only calendar / timeline / due board; gated like the route (work_orders:view).
          { name: 'Due Dates', href: '/due-dates', icon: CalendarIcon },
          // Route-gated on work_orders:edit in App.tsx (admin/manager/supervisor);
          // operator/kiosk navs are already streamlined below.
          { name: 'Dispatch Board', href: '/dispatch', icon: QueueListIcon, permission: 'work_orders:edit' },
        ],
      },
      { name: 'Work Orders', href: '/work-orders', icon: ClipboardDocumentListIcon },
      // Customer PO dashboard — same gate as the route (work_orders:view).
      { name: 'Customer POs', href: '/work-orders/customer-pos', icon: DocumentTextIcon },
      {
        name: 'Laser Nests',
        icon: ScissorsIcon,
        children: [
          // Laser nests with no sheet tied. Same gate as the route and the endpoints
          // (laser_nests.py -> ADMIN / MANAGER / SUPERVISOR = work_orders:edit).
          {
            name: 'Untied Laser Nests',
            href: '/laser-nests/untied',
            icon: ScissorsIcon,
            permission: 'work_orders:edit',
          },
          // Backfill part links on existing nests from their stored PDFs (PR 6c).
          // Same gate as the route and the endpoints (ADMIN / MANAGER / SUPERVISOR).
          {
            name: 'Nest Parts Backfill',
            href: '/laser-nests/parts-backfill',
            icon: DocumentMagnifyingGlassIcon,
            permission: 'work_orders:edit',
          },
          // Nest parts-table rows with no confirmed part (PR 6b). Same gate as the route and the
          // endpoint (GET /laser-nests/parts/unmatched -> ADMIN / MANAGER / SUPERVISOR = work_orders:edit).
          {
            name: 'Unmatched Nest Parts',
            href: '/laser-nests/unmatched-parts',
            icon: PuzzlePieceIcon,
            permission: 'work_orders:edit',
          },
          {
            name: 'Nests with no assembly',
            href: '/laser-nests/no-assembly',
            icon: RectangleStackIcon,
            permission: 'work_orders:edit',
          },
        ],
      },
      { name: 'Maintenance', href: '/maintenance', icon: WrenchIcon2 },
      { name: 'Continuous Improvement', href: '/continuous-improvement', icon: LightBulbIcon },
      { name: 'Tool Management', href: '/tool-management', icon: WrenchScrewdriverIcon },
      { name: 'OEE', href: '/oee', icon: ChartBarIcon },
    ],
  },
  {
    label: 'Engineering',
    items: [
      {
        name: 'Engineering',
        icon: CubeIcon,
        children: [
          { name: 'Parts', href: '/parts', icon: CubeIcon },
          { name: 'Bill of Materials', href: '/bom', icon: DocumentDuplicateIcon },
          // Pre-arming remediation worklist for automatic backflush. Gated to
          // ADMIN / MANAGER / SUPERVISOR to match the endpoint's own gate
          // (bom.py -> list_bom_uom_mismatches); `boms:edit` is exactly that set.
          {
            name: 'BOM Unit Mismatches',
            href: '/bom/uom-mismatches',
            icon: ScaleIcon,
            permission: 'boms:edit',
          },
          { name: 'Routing', href: '/routing', icon: ListBulletIcon },
          { name: 'Process Sheets', href: '/process-sheets', icon: ClipboardDocumentCheckIcon },
          { name: 'Engineering Changes', href: '/engineering-changes', icon: DocumentDuplicateIcon },
        ],
      },
    ],
  },
  {
    label: 'Inventory & Purchasing',
    items: [
      {
        name: 'Warehouse',
        icon: ArchiveBoxIcon,
        children: [
          { name: 'Inventory', href: '/warehouse?tab=inventory', icon: ArchiveBoxIcon },
          { name: 'Materials & Supplies', href: '/materials', icon: WrenchScrewdriverIcon },
          { name: 'Consumables', href: '/consumables', icon: ClipboardDocumentCheckIcon },
          { name: 'Receiving', href: '/warehouse?tab=receiving', icon: InboxArrowDownIcon },
          { name: 'Shipping', href: '/warehouse?tab=shipping', icon: PaperAirplaneIcon },
        ],
      },
      {
        name: 'Purchasing',
        icon: TruckIcon,
        children: [
          { name: 'Purchase Orders', href: '/purchasing', icon: TruckIcon, exact: true },
          { name: 'Material Price History', href: '/purchasing/price-history', icon: ChartBarIcon, permission: 'purchasing:view' },
          { name: 'Upload PO', href: '/po-upload', icon: DocumentDuplicateIcon },
          { name: 'MRP', href: '/mrp', icon: CalculatorIcon },
        ],
      },
    ],
  },
  {
    label: 'Sales & Quoting',
    items: [
      {
        name: 'Sales & Quoting',
        icon: CurrencyDollarIcon,
        children: [
          { name: 'Fabrication Quoting', href: '/fabrication-quotes', icon: CalculatorIcon, permission: 'purchasing:view' },
          { name: 'Quotes', href: '/quotes', icon: CurrencyDollarIcon },
          { name: 'Customers', href: '/customers', icon: BuildingOfficeIcon },
        ],
      },
    ],
  },
  {
    label: 'Quality',
    items: [
      {
        name: 'Quality',
        icon: ShieldCheckIcon,
        children: [
          { name: 'NCR / CAR / FAI', href: '/quality', icon: ShieldCheckIcon },
          { name: 'SPC', href: '/spc', icon: ChartBarIcon },
          { name: 'Calibration', href: '/calibration', icon: WrenchIcon2 },
          { name: 'Traceability', href: '/traceability', icon: DocumentMagnifyingGlassIcon },
          { name: 'Customer Complaints', href: '/customer-complaints', icon: DocumentTextIcon },
          { name: 'QMS Standards', href: '/qms-standards', icon: DocumentMagnifyingGlassIcon },
        ],
      },
    ],
  },
  {
    label: 'Insights',
    items: [
      { name: 'Documents', href: '/documents', icon: DocumentTextIcon },
      { name: 'Job Costing', href: '/job-costing', icon: CurrencyDollarIcon },
      { name: 'Analytics', href: '/analytics', icon: ChartBarIcon },
      { name: 'Reports', href: '/reports', icon: DocumentTextIcon },
    ],
  },
  {
    label: 'Admin',
    items: [
      {
        name: 'Administration',
        icon: Cog6ToothIcon,
        children: [
          { name: 'Setup Wizard', href: '/setup', icon: RocketLaunchIcon },
          { name: 'Import Center', href: '/import-center', icon: ArrowUpTrayIcon },
          { name: 'Work Centers', href: '/work-centers', icon: CogIcon },
          { name: 'Users', href: '/users', icon: UsersIcon },
          { name: 'User Approvals', href: '/users?approvals=pending', icon: UserPlusIcon, adminOnly: true },
          { name: 'Operator Certifications', href: '/certifications', icon: ShieldCheckIcon },
          { name: 'Supplier Scorecards', href: '/supplier-scorecards', icon: ChartBarIcon },
          { name: 'Custom Fields', href: '/custom-fields', icon: AdjustmentsHorizontalIcon },
          { name: 'Admin Settings', href: '/admin/settings', icon: Cog6ToothIcon, adminOnly: true },
          // Same role set as the route's AdminRoute and the server's require_role([ADMIN]).
          { name: 'API Tokens', href: '/admin/api-tokens', icon: KeyIcon, adminOnly: true },
          { name: 'Platform Overview', href: '/platform', icon: BuildingOfficeIcon, platformOnly: true },
          { name: 'Audit Log', href: '/audit-log', icon: ShieldCheckIcon },
          { name: 'Visitor Log', href: '/visitor-log', icon: UserGroupIcon },
        ],
      },
    ],
  },
];

/** Check if a nav href matches the current location (supports query params in href) */
function isHrefActive(href: string | undefined, location: { pathname: string; search: string }, exact = false): boolean {
  if (!href) return false;
  if (href.includes('?')) {
    const [path, query] = href.split('?');
    if (location.pathname !== path) return false;
    const hrefParams = new URLSearchParams(query);
    const locParams = new URLSearchParams(location.search);
    let match = true;
    hrefParams.forEach((value, key) => {
      if (locParams.get(key) !== value) match = false;
    });
    if (!match) return false;
    return true;
  }
  // Customer POs lives under /work-orders/customer-pos; keep Work Orders from
  // claiming that child route as its own active state.
  if (href === '/work-orders' && location.pathname.startsWith('/work-orders/customer-pos')) {
    return location.pathname === href;
  }
  return location.pathname === href || (!exact && href !== '/' && location.pathname.startsWith(`${href}/`));
}

const NavGroup = React.memo(function NavGroup({
  item,
  location,
  onNavigate,
  collapsed,
  isAdmin,
  isPlatformAdmin,
}: {
  item: NavItem;
  location: any;
  onNavigate?: () => void;
  collapsed?: boolean;
  isAdmin?: boolean;
  isPlatformAdmin?: boolean;
}) {
  // Filter children based on admin status
  const visibleChildren = useMemo(
    () => item.children?.filter(child => (!child.adminOnly || isAdmin) && (!child.platformOnly || isPlatformAdmin)),
    [item.children, isAdmin, isPlatformAdmin]
  );

  const [isOpen, setIsOpen] = useState(() => {
    if (visibleChildren) {
      return visibleChildren.some(child => isHrefActive(child.href, location, child.exact));
    }
    return false;
  });

  // Auto-open when navigating to a child
  useEffect(() => {
    if (visibleChildren?.some(child => isHrefActive(child.href, location, child.exact))) {
      setIsOpen(true);
    }
  }, [location.pathname, location.search, visibleChildren]);

  const isActive = isHrefActive(item.href, location, item.exact);
  const hasActiveChild = visibleChildren?.some(child => isHrefActive(child.href, location, child.exact));

  if (item.href) {
    return (
      <Link
        to={item.href}
        className={`
          group relative flex items-center gap-3 px-3 py-2 rounded-[3px]
          text-[13px] font-medium transition-all duration-150
          ${
            isActive
              ? 'bg-[rgba(47,129,247,0.1)] text-fd-ink shadow-[inset_2px_0_0_#2f81f7]'
              : 'text-fd-body hover:bg-white/[0.03] hover:text-fd-ink'
          }
        `}
        onClick={onNavigate}
        title={collapsed ? item.name : undefined}
      >
        <item.icon
          className={`h-[17px] w-[17px] flex-shrink-0 transition-colors ${isActive ? 'text-fd-blue' : 'text-fd-mute group-hover:text-fd-body'}`}
        />
        {!collapsed && <span className="flex-1">{item.name}</span>}
        {item.badge && !collapsed && (
          <span className="ml-auto bg-fd-red text-white text-[10px] font-bold font-mono px-1.5 py-0.5 rounded-[3px]">
            {item.badge}
          </span>
        )}
      </Link>
    );
  }

  return (
    <div>
      <button
        onClick={() => setIsOpen(!isOpen)}
        className={`
          group w-full flex items-center gap-3 px-3 py-2 rounded-[3px]
          text-[13px] font-medium transition-all duration-150
          ${hasActiveChild ? 'text-fd-ink' : 'text-fd-body hover:bg-white/[0.03] hover:text-fd-ink'}
        `}
        title={collapsed ? item.name : undefined}
      >
        <item.icon
          className={`h-[17px] w-[17px] flex-shrink-0 transition-colors ${hasActiveChild ? 'text-fd-blue' : 'text-fd-mute group-hover:text-fd-body'}`}
        />
        {!collapsed && (
          <>
            <span className="flex-1 text-left">{item.name}</span>
            <ChevronDownIcon
              className={`h-4 w-4 text-fd-mute transition-transform duration-200 ${isOpen ? 'rotate-180' : ''}`}
            />
          </>
        )}
      </button>

      {!collapsed && isOpen && visibleChildren && visibleChildren.length > 0 && (
        <div className="mt-0.5 ml-[18px] pl-3 border-l border-fd-line space-y-px">
          {visibleChildren.map(child => {
            const isChildActive = isHrefActive(child.href, location, child.exact);
            return (
              <Link
                key={child.name}
                to={child.href!}
                className={`
                  flex items-center gap-2.5 px-3 py-1.5 rounded-[3px]
                  text-[12.5px] transition-all duration-150
                  ${
                    isChildActive
                      ? 'bg-[rgba(47,129,247,0.1)] text-fd-ink font-medium shadow-[inset_2px_0_0_#2f81f7]'
                      : 'text-fd-mute hover:bg-white/[0.03] hover:text-fd-body'
                  }
                `}
                onClick={onNavigate}
              >
                <child.icon className={`h-4 w-4 flex-shrink-0 ${isChildActive ? 'text-fd-blue' : ''}`} />
                <span>{child.name}</span>
                {child.badge && (
                  <span className="ml-auto bg-fd-amber text-slate-950 text-[10px] font-bold font-mono px-1.5 py-0.5 rounded-[3px]">
                    {child.badge}
                  </span>
                )}
              </Link>
            );
          })}
        </div>
      )}
    </div>
  );
});

// Blueprint grid pattern for sidebar - matches wercomfg.com aesthetic
const SidebarPattern = () => (
  <svg className="absolute inset-0 w-full h-full opacity-[0.03]" xmlns="http://www.w3.org/2000/svg">
    <defs>
      <pattern id="sidebar-blueprint" width="40" height="40" patternUnits="userSpaceOnUse">
        <path d="M0 0h40v40H0z" fill="none" stroke="currentColor" strokeWidth="0.5" className="text-blue-300" />
        <path d="M20 0v40M0 20h40" fill="none" stroke="currentColor" strokeWidth="0.25" className="text-blue-300" />
      </pattern>
    </defs>
    <rect width="100%" height="100%" fill="url(#sidebar-blueprint)" />
  </svg>
);

// Foundry HUD live clock (24h, shop-local Central)
const HudClock = React.memo(function HudClock() {
  const [t, setT] = useState('');
  useEffect(() => {
    const tick = () =>
      setT(
        formatCentralTime(new Date(), {
          hour: '2-digit',
          minute: '2-digit',
          second: '2-digit',
          hour12: false,
        })
      );
    tick();
    const id = setInterval(tick, 1000);
    return () => clearInterval(id);
  }, []);
  return <span className="text-fd-ink tabular-nums">{t}</span>;
});

export default function Layout({ children }: LayoutProps) {
  const { user, logout, logoutWithEmployeeId } = useAuth();
  const hankSessionScope = useSyncExternalStore(subscribeHankSession, getHankSessionScope);
  // Drives `NavItem.permission` gating below. `can` is memoized on `user`, so it
  // is a stable dependency for the nav memo.
  const { can } = usePermissions();
  const location = useLocation();
  const updateConnection = useConnectionStatus();
  const [sidebarOpen, setSidebarOpen] = useState(false);
  const [desktopNavigation, setDesktopNavigation] = useState(() => window.innerWidth >= 1024);
  const sidebarRef = useRef<HTMLElement>(null);
  useEffect(() => {
    const update = () => setDesktopNavigation(window.innerWidth >= 1024);
    window.addEventListener('resize', update);
    return () => window.removeEventListener('resize', update);
  }, []);
  useEffect(() => {
    if (!sidebarOpen || desktopNavigation) return;
    const previous = document.activeElement as HTMLElement | null;
    const controls = () =>
      Array.from(
        sidebarRef.current?.querySelectorAll<HTMLElement>('a[href],button:not([disabled]),[tabindex="0"]') ?? []
      );
    controls()[0]?.focus();
    const onKey = (event: KeyboardEvent) => {
      if (event.key === 'Escape') {
        event.preventDefault();
        setSidebarOpen(false);
      }
      if (event.key !== 'Tab') return;
      const all = controls();
      const first = all[0];
      const last = all[all.length - 1];
      if (
        event.shiftKey &&
        (document.activeElement === first || !sidebarRef.current?.contains(document.activeElement))
      ) {
        event.preventDefault();
        last?.focus();
      } else if (
        !event.shiftKey &&
        (document.activeElement === last || !sidebarRef.current?.contains(document.activeElement))
      ) {
        event.preventDefault();
        first?.focus();
      }
    };
    document.addEventListener('keydown', onKey);
    return () => {
      document.removeEventListener('keydown', onKey);
      previous?.focus();
    };
  }, [sidebarOpen, desktopNavigation]);
  const [logoutModalOpen, setLogoutModalOpen] = useState(false);
  const [logoutEmployeeId, setLogoutEmployeeId] = useState('');
  const [logoutError, setLogoutError] = useState('');
  const [pendingApprovalCount, setPendingApprovalCount] = useState(0);
  const [copilotOpen, setCopilotOpen] = useState(false);
  const globalSearch = useGlobalSearch();
  useEffect(() => {
    if (globalSearch.isOpen) setSidebarOpen(false);
  }, [globalSearch.isOpen]);
  const keyboardShortcuts = useKeyboardShortcutsContext();
  const { startTour, isTourComplete, completionsReady } = useTour();
  const isKiosk = isKioskMode(location.pathname, location.search) && user?.role === 'operator';
  useEffect(() => {
    const params = new URLSearchParams(location.search);
    const taskId = Number(params.get('hank_task'));
    const workId = Number(params.get('hank_id'));
    const workLink = ['handoff', 'routine', 'intake'].includes(params.get('hank_work') || '') && Number.isSafeInteger(workId) && workId > 0;
    if (!isKiosk && ((Number.isSafeInteger(taskId) && taskId > 0) || workLink)) setCopilotOpen(true);
  }, [location.search, location.key, isKiosk]);
  const presenceUrl = useMemo(() => {
    if (!user) return null;
    const token = getAccessToken();
    if (!token) return null;
    return buildWsUrl('/ws/updates', { token });
  }, [user]);

  useWebSocket({
    url: presenceUrl,
    enabled: Boolean(presenceUrl),
  });

  // Manual window-scroll restoration (useScrollRestoration explains why it is not
  // react-router's <ScrollRestoration>). Called once here in the shell; saves/restores
  // window scroll per route via sessionStorage.
  useScrollRestoration();

  // Global keyboard shortcuts for layout
  useKeyboardShortcuts([
    {
      ...GLOBAL_SHORTCUTS.SEARCH,
      action: globalSearch.open,
      preventDefault: true,
    },
    {
      ...GLOBAL_SHORTCUTS.COPILOT,
      action: () => {
        if (!isKiosk) setCopilotOpen(open => !open);
      },
      preventDefault: true,
    },
  ]);

  // Close sidebar on route change (mobile)
  useEffect(() => {
    setSidebarOpen(false);
  }, [location.pathname]);

  // Automatic onboarding is local to its Dashboard start page. A first-time
  // sign-in to a record/form must retain that destination; TourHighlight would
  // otherwise navigate it to the tour's first step. Help can still start tours
  // explicitly from any page. Deferring here does not consume the first-use flag.
  useEffect(() => {
    const shouldStart = shouldAutoStartGettingStarted({
      userKey: user ? `${user.company_id ?? 'workspace'}:${user.id ?? user.email}` : undefined,
      pathname: location.pathname,
      isKiosk,
      isTourComplete,
    });
    if (!shouldStart) return;
    const tour = getTour('getting-started');
    if (tour) startTour(tour);
  }, [user, location.pathname, isKiosk, isTourComplete, startTour]);

  // First-shift operator tour runs on the landing page, kiosk chrome included.
  // Getting Started stays office-only; this one is the tablet walk-through.
  // Wait until the server completion list has settled so a second device does
  // not consume the auto-start marker against an empty local cache.
  useEffect(() => {
    if (!completionsReady) return;
    const shouldStart = shouldAutoStartOperatorFirstShift({
      userKey: user ? `${user.company_id ?? 'workspace'}:${user.id ?? user.email}` : undefined,
      pathname: location.pathname,
      role: user?.role,
      isTourComplete,
    });
    if (!shouldStart) return;
    const tour = getTour('operator-first-shift');
    if (tour) startTour(tour);
  }, [user, location.pathname, isTourComplete, startTour, completionsReady]);

  // Get current page title from the shared route-title source so it resolves on
  // detail routes too (not just nav entries) and stays in sync with breadcrumbs.
  const pageTitle = useMemo(() => getRouteTitle(location), [location.pathname, location.search]);

  // Browser-tab title follows the routed page (formatTabTitle keeps the
  // unknown-route fallback as the bare app name — never "X · X").
  usePageTitle(formatTabTitle(pageTitle));

  const isShopFloorKiosk = useMemo(
    () =>
      location.pathname.startsWith('/shop-floor') &&
      isKioskMode(location.pathname, location.search) &&
      user?.role === 'operator',
    [location.pathname, location.search, user?.role]
  );

  const isMac = typeof navigator !== 'undefined' && navigator.platform.toUpperCase().indexOf('MAC') >= 0;
  const isOperator = user?.role === 'operator';
  const role = user?.role;
  const isAdminUser = user?.role === 'admin' || user?.role === 'platform_admin' || user?.is_superuser === true;
  const isPlatformAdmin = user?.role === 'platform_admin' || user?.is_superuser === true;
  const operatorDisplayName = useMemo(() => {
    const name = [user?.first_name, user?.last_name].filter(Boolean).join(' ').trim();
    return name || user?.email || 'Operator';
  }, [user?.email, user?.first_name, user?.last_name]);
  const operatorInitials = useMemo(() => {
    const initials = `${user?.first_name?.[0] || ''}${user?.last_name?.[0] || ''}`.trim();
    return initials || operatorDisplayName.slice(0, 2).toUpperCase();
  }, [operatorDisplayName, user?.first_name, user?.last_name]);

  const visibleNavigation = useMemo(() => {
    // Inject the live pending-approvals badge onto the Administration group.
    const withApprovalBadge: NavSection[] = navSections.map(section => ({
      ...section,
      items: section.items.map(item => {
        if (item.name !== 'Administration' || !item.children) return item;
        return {
          ...item,
          children: item.children.map(child =>
            child.name === 'User Approvals'
              ? { ...child, badge: pendingApprovalCount > 0 ? pendingApprovalCount : undefined }
              : child
          ),
        };
      }),
    }));

    // Permission-gated entries (`NavItem.permission`) are dropped for roles that
    // lack them, at BOTH levels — a collapsible group whose children all vanish
    // is dropped with them, so no group opens onto nothing. Entries with no
    // `permission` are untouched, so this changes nothing for existing items.
    const permitted = (item: NavItem): boolean =>
      (!item.permission || can(item.permission)) &&
      (!item.href || item.children !== undefined || canAccessPath(item.href, can));
    const withPermissions: NavSection[] = withApprovalBadge
      .map(section => ({
        ...section,
        items: section.items
          .filter(permitted)
          .map(item => (item.children ? { ...item, children: item.children.filter(permitted) } : item))
          .filter(item => !item.children || item.children.length > 0),
      }))
      .filter(section => section.items.length > 0);

    // RBAC-gated nav visibility: kiosk and floor/support roles see a streamlined set.
    let allowed: ((item: NavItem) => boolean) | null = null;
    if (isKiosk) {
      allowed = item => item.name === 'Shop Floor';
    } else if (isOperator) {
      // Operators can follow shop improvements alongside their production tools.
      const operatorAllowed = new Set(['Dashboard', 'Shop Floor', 'Quality', 'Maintenance', 'Continuous Improvement']);
      allowed = item => operatorAllowed.has(item.name);
    } else if (role === 'quality') {
      const qualityAllowed = new Set([
        'Dashboard',
        'Floor Exceptions',
        'Notifications',
        'Shop Floor',
        'Work Orders',
        'Customer POs',
        'Maintenance',
        'Continuous Improvement',
        'Engineering',
        'Warehouse',
        'Quality',
        'Documents',
        'Analytics',
      ]);
      allowed = item => qualityAllowed.has(item.name);
    } else if (role === 'shipping') {
      const shippingAllowed = new Set([
        'Dashboard',
        'Notifications',
        'Work Orders',
        'Customer POs',
        'Warehouse',
        'Documents',
      ]);
      allowed = item => shippingAllowed.has(item.name);
    } else if (role === 'viewer') {
      const viewerAllowed = new Set([
        'Dashboard',
        'Notifications',
        'Shop Floor',
        'Planning',
        'Work Orders',
        'Customer POs',
        'Maintenance',
        'Engineering',
        'Warehouse',
        'Purchasing',
        'Sales & Quoting',
        'Quality',
        'Documents',
        'Analytics',
        'Reports',
      ]);
      allowed = item => viewerAllowed.has(item.name);
    }

    if (!allowed) return withPermissions;

    // Quality owns the Approved Supplier List and viewers can read scorecards,
    // but neither role should see the rest of Administration. Keep that group
    // with only Supplier Scorecards rather than dropping the page from the sidebar.
    const scorecardOnlyAdmin = role === 'quality' || role === 'viewer';

    // Drop empty sections so no orphan headers render for streamlined roles.
    return withPermissions
      .map(section => ({
        ...section,
        items: section.items
          .filter(item => allowed!(item) || (scorecardOnlyAdmin && item.name === 'Administration'))
          .map(item => {
            if (!(scorecardOnlyAdmin && item.name === 'Administration' && item.children)) return item;
            return {
              ...item,
              children: item.children.filter(child => child.name === 'Supplier Scorecards'),
            };
          })
          .filter(item => !item.children || item.children.length > 0),
      }))
      .filter(section => section.items.length > 0);
  }, [isKiosk, isOperator, role, pendingApprovalCount, can]);

  useEffect(() => {
    if (!isAdminUser) {
      setPendingApprovalCount(0);
      return;
    }

    let cancelled = false;
    const loadPendingApprovalCount = async () => {
      try {
        const summary = await api.getPendingUserApprovalSummary();
        if (!cancelled) {
          setPendingApprovalCount(summary.count || 0);
        }
      } catch {
        if (!cancelled) {
          setPendingApprovalCount(0);
        }
      }
    };

    loadPendingApprovalCount();
    const interval = setInterval(loadPendingApprovalCount, 60000);
    return () => {
      cancelled = true;
      clearInterval(interval);
    };
  }, [isAdminUser, location.pathname, location.search]);

  const handleLogoutConfirm = async () => {
    setLogoutError('');
    try {
      await logoutWithEmployeeId(logoutEmployeeId);
      setLogoutModalOpen(false);
      setLogoutEmployeeId('');
    } catch (err: any) {
      setLogoutError(err?.message || 'Employee ID did not match. Please try again.');
    }
  };

  return (
    <div className="min-h-screen" style={{ background: 'var(--fd-canvas)' }}>
      {/* Skip to main content link for accessibility */}
      <SkipLink />

      {/* Mobile sidebar backdrop — purely presentational; the sidebar's Close
          button dismisses it for keyboard users. Only direct backdrop clicks
          close (target === currentTarget). */}
      {sidebarOpen && (
        <div
          className="fixed inset-0 z-40 bg-slate-900/60 backdrop-blur-sm lg:hidden"
          role="presentation"
          onClick={e => {
            if (e.target === e.currentTarget) setSidebarOpen(false);
          }}
        />
      )}

      {/* Sidebar - Foundry instrument rail */}
      <aside
        ref={sidebarRef}
        aria-hidden={!desktopNavigation && !sidebarOpen}
        inert={!desktopNavigation && !sidebarOpen}
        aria-label="Workspace navigation"
        className={`
          fixed inset-y-0 left-0 z-50 w-72
          transform transition-transform duration-300 ease-out
          lg:translate-x-0
          ${sidebarOpen ? 'translate-x-0 visible' : '-translate-x-full invisible lg:visible'}
          flex flex-col overflow-hidden
        `}
        style={{
          background: 'var(--fd-panel)',
          borderRight: '1px solid var(--fd-line)',
        }}
      >
        {/* Blueprint grid background */}
        <SidebarPattern />

        {/* Logo header */}
        <div
          className="relative flex items-center justify-between h-14 px-4 flex-shrink-0"
          style={{ borderBottom: '1px solid var(--fd-line)' }}
        >
          <Link to="/" className="flex items-center gap-3">
            <img src="/Werco_Logo-PNG.png" alt="Werco Manufacturing" className="h-6 w-auto brightness-0 invert" />
          </Link>
          <div className="flex items-center gap-2">
            <span
              className="hidden lg:inline-flex items-center gap-1.5 font-mono text-[10px] tracking-[0.08em] text-fd-body px-1.5 py-0.5 rounded-[3px]"
              style={{ border: '1px solid var(--fd-line)' }}
            >
              <span
                className={`w-1.5 h-1.5 rounded-full ${updateConnection.connected ? 'bg-fd-green' : 'bg-fd-amber'}`}
              />
              {updateConnection.label}
            </span>
            <button
              onClick={() => setSidebarOpen(false)}
              className="lg:hidden p-2 rounded-[3px] text-fd-mute hover:text-fd-ink hover:bg-white/5 transition-colors"
              aria-label="Close navigation menu"
            >
              <XMarkIcon className="h-6 w-6" aria-hidden="true" />
            </button>
          </div>
        </div>

        {/* Navigation */}
        <nav
          className="relative flex-1 px-3 py-4 overflow-y-auto scrollbar-hide"
          data-tour="sidebar"
          aria-label="Main navigation"
        >
          {visibleNavigation.map((section, idx) => (
            <div key={section.label || `section-${idx}`} className={idx > 0 ? 'mt-4' : ''}>
              {section.label && (
                <p className="px-3 mb-1 font-mono text-[10px] uppercase tracking-[0.14em] text-fd-faint select-none">
                  {section.label}
                </p>
              )}
              <div className="space-y-1">
                {section.items.map(item => (
                  <NavGroup
                    key={item.name}
                    item={item}
                    location={location}
                    onNavigate={() => setSidebarOpen(false)}
                    isAdmin={isAdminUser}
                    isPlatformAdmin={isPlatformAdmin}
                  />
                ))}
              </div>
            </div>
          ))}
        </nav>

        {/* Certifications strip */}
        <div className="relative flex-shrink-0 px-4 py-2" style={{ borderTop: '1px solid var(--fd-line)' }}>
          <div className="flex items-center justify-center gap-2 text-[9px] font-mono uppercase tracking-[0.14em] text-fd-faint">
            <span>AS9100D</span>
            <span>·</span>
            <span>ISO 9001</span>
            <span>·</span>
            <span>ITAR</span>
          </div>
        </div>

        {/* User section */}
        <div className="relative flex-shrink-0 px-3.5 py-2.5" style={{ borderTop: '1px solid var(--fd-line)' }}>
          <div className="flex items-center gap-2.5">
            <div className="flex-shrink-0">
              <div
                className="h-[30px] w-[30px] rounded-[3px] flex items-center justify-center text-fd-blue font-bold font-mono text-xs"
                /* fd-sunken (not -raised): 12px bold fd-blue needs >=4.5:1 (WCAG AA) — 5.16:1 on the sunken well */
                style={{ background: 'var(--fd-sunken)', border: '1px solid var(--fd-line-bright)' }}
              >
                {user?.first_name?.[0]}
                {user?.last_name?.[0]}
              </div>
            </div>
            <div className="flex-1 min-w-0">
              <p className="text-[12.5px] font-semibold text-fd-ink truncate">
                {user?.first_name} {user?.last_name}
              </p>
              <p className="text-[10px] font-mono tracking-[0.05em] uppercase text-fd-mute truncate">
                {user?.role?.replace('_', ' ')}
              </p>
            </div>
            {/* My Settings (password, text alerts) — self-scoped, every signed-in role. */}
            <Link
              to="/settings"
              className="p-1.5 rounded-[3px] text-fd-mute hover:text-fd-ink hover:bg-white/5 transition-all duration-150"
              title="My Settings"
              aria-label="My Settings"
            >
              <Cog6ToothIcon className="h-[18px] w-[18px]" aria-hidden="true" />
            </Link>
            <button
              onClick={() => {
                if (isShopFloorKiosk) {
                  setLogoutModalOpen(true);
                } else {
                  logout();
                }
              }}
              className="p-1.5 rounded-[3px] text-fd-mute hover:text-fd-ink hover:bg-white/5 transition-all duration-150"
              title="Sign out"
              aria-label="Sign out"
            >
              <ArrowRightOnRectangleIcon className="h-[18px] w-[18px]" />
            </button>
          </div>
        </div>
      </aside>

      {/* Main content area */}
      <div className="lg:pl-72 flex flex-col min-h-screen">
        {/* Top bar - Foundry HUD command bar */}
        <header
          className="sticky top-0 z-30 backdrop-blur-md"
          style={{ background: 'rgba(12,16,23,0.92)', borderBottom: '1px solid var(--fd-line)' }}
        >
          <div className="flex items-center justify-between h-14 px-4 sm:px-6 lg:px-8">
            {/* Mobile menu button */}
            <button
              onClick={() => setSidebarOpen(true)}
              className="lg:hidden p-2 -ml-2 rounded-[3px] text-fd-mute hover:bg-white/5 transition-colors"
            >
              <Bars3Icon className="h-6 w-6" />
            </button>

            {/* Breadcrumb (desktop) */}
            <div className="hidden lg:block font-mono text-xs tracking-[0.04em] whitespace-nowrap">
              <span className="text-fd-mute">WERCO / </span>
              <span className="text-fd-ink">{pageTitle}</span>
            </div>

            {/* Mobile center: kiosk operator identity, else current page title */}
            <div className="lg:hidden flex-1 min-w-0 px-3">
              {isShopFloorKiosk ? (
                <div className="flex items-center justify-center gap-2 min-w-0">
                  <div
                    className="h-[30px] w-[30px] rounded-[3px] flex items-center justify-center text-fd-blue font-mono text-xs font-bold flex-shrink-0"
                    style={{ background: 'var(--fd-sunken)', border: '1px solid var(--fd-line-bright)' }}
                  >
                    {operatorInitials}
                  </div>
                  <div className="min-w-0">
                    <p className="text-[11px] leading-3 font-medium uppercase tracking-wide text-slate-400">
                      Signed in
                    </p>
                    <p className="text-sm leading-5 font-semibold text-slate-100 truncate">{operatorDisplayName}</p>
                  </div>
                </div>
              ) : (
                <div className="min-w-0">
                  <p className="font-mono text-[9px] uppercase tracking-[0.14em] text-fd-faint leading-none">Werco</p>
                  <p className="text-sm font-semibold text-fd-ink truncate leading-tight">{pageTitle}</p>
                </div>
              )}
            </div>

            {/* Right side actions */}
            <div className="flex items-center gap-2" data-tour="user-menu">
              {isShopFloorKiosk && (
                <button
                  onClick={() => setLogoutModalOpen(true)}
                  className="lg:hidden inline-flex items-center gap-1.5 min-h-11 px-3 rounded-[3px] text-sm font-semibold text-white transition-colors"
                  // #ce3a30 is --fd-red (#f04438) at 86% over black. White on the token is 3.8:1; this pair is 4.9:1.
                  style={{ backgroundColor: '#ce3a30' }}
                  aria-label="Sign out"
                >
                  <ArrowRightOnRectangleIcon className="h-5 w-5" />
                  <span>Sign out</span>
                </button>
              )}

              {/* Help stays reachable on shop-floor kiosk tablets; the rest of the
                  header cluster is still desktop-only in kiosk mode. */}
              <HelpButton compact={isShopFloorKiosk} />

              <div className={`${isShopFloorKiosk ? 'hidden lg:flex' : 'flex'} items-center gap-2`}>
                {/* Company switcher (platform admins) */}
                <CompanySwitcher />

                {/* Quick search button */}
                <button
                  onClick={globalSearch.open}
                  className="flex items-center gap-2 px-3 h-[34px] rounded-[3px] text-fd-mute hover:text-fd-body transition-all duration-150"
                  style={{ background: 'var(--fd-sunken)', border: '1px solid var(--fd-line)' }}
                  title="Search (Ctrl+K)"
                  data-tour="search"
                >
                  <MagnifyingGlassIcon className="h-4 w-4" />
                  <span className="hidden md:inline font-mono text-xs">search</span>
                  <kbd
                    className="hidden md:inline-flex items-center px-1.5 py-0.5 font-mono text-[10px] text-fd-mute rounded-[3px]"
                    style={{ border: '1px solid var(--fd-line)' }}
                  >
                    {isMac ? '⌘K' : 'Ctrl K'}
                  </kbd>
                </button>

                {/* Hank shop teammate toggle */}
                {!isKiosk && (
                  <button
                    onClick={() => setCopilotOpen(open => !open)}
                    className="flex items-center gap-2 px-3 h-[34px] rounded-[3px] text-fd-mute hover:text-fd-body transition-all duration-150"
                    style={{ background: 'var(--fd-sunken)', border: '1px solid var(--fd-line)' }}
                    title="Hank (Ctrl+.)"
                    aria-label="Toggle Hank"
                    aria-expanded={copilotOpen}
                    data-tour="copilot"
                  >
                    <HankAvatar className="h-6 w-6" />
                    <span className="hidden md:inline font-mono text-xs">Hank</span>
                  </button>
                )}

                {/* Notification bell + unread badge (poll-only in PR 1; WS push is PR 2) */}
                {!isKiosk && <NotificationBell />}

                {/* HUD status cluster */}
                <div className="hidden xl:flex items-center gap-3.5 pl-1 font-mono text-[11px]">
                  <div>
                    {/* text-fd-mute (not -faint): 11px labels on the #0c1017 header need >=4.5:1 (WCAG AA) */}
                    <span className="text-fd-mute">UPDATES </span>
                    <span
                      title="Update connection status. Each page shows its data freshness."
                      className={updateConnection.connected ? 'text-fd-green' : 'text-amber-300'}
                    >
                      {updateConnection.label}
                    </span>
                  </div>
                  <div>
                    <span className="text-fd-mute">SHIFT </span>
                    <HudShift />
                  </div>
                  <HudClock />
                </div>

                {/* Keyboard shortcuts help */}
                <button
                  onClick={keyboardShortcuts.showHelp}
                  className="hidden md:flex items-center justify-center h-[34px] px-2 rounded-[3px] text-fd-mute hover:text-fd-body transition-all duration-150"
                  style={{ background: 'var(--fd-sunken)', border: '1px solid var(--fd-line)' }}
                  title="Keyboard shortcuts (Ctrl+/)"
                  aria-label="Show keyboard shortcuts"
                >
                  <svg className="h-5 w-5" fill="none" stroke="currentColor" viewBox="0 0 24 24" strokeWidth={1.5}>
                    <path
                      strokeLinecap="round"
                      strokeLinejoin="round"
                      d="M3.75 6A2.25 2.25 0 016 3.75h2.25A2.25 2.25 0 0110.5 6v2.25a2.25 2.25 0 01-2.25 2.25H6a2.25 2.25 0 01-2.25-2.25V6zM3.75 15.75A2.25 2.25 0 016 13.5h2.25a2.25 2.25 0 012.25 2.25V18a2.25 2.25 0 01-2.25 2.25H6A2.25 2.25 0 013.75 18v-2.25zM13.5 6a2.25 2.25 0 012.25-2.25H18A2.25 2.25 0 0120.25 6v2.25A2.25 2.25 0 0118 10.5h-2.25a2.25 2.25 0 01-2.25-2.25V6zM13.5 15.75a2.25 2.25 0 012.25-2.25H18a2.25 2.25 0 012.25 2.25V18A2.25 2.25 0 0118 20.25h-2.25A2.25 2.25 0 0113.5 18v-2.25z"
                    />
                  </svg>
                </button>

                {/* Help & Tours menu */}
                <div>
                  <TourMenu />
                </div>

                {/* User avatar (mobile) */}
                <div className="lg:hidden flex items-center">
                  <div
                    className="h-[30px] w-[30px] rounded-[3px] flex items-center justify-center text-fd-blue font-mono text-xs font-bold"
                    style={{ background: 'var(--fd-sunken)', border: '1px solid var(--fd-line-bright)' }}
                  >
                    {user?.first_name?.[0]}
                    {user?.last_name?.[0]}
                  </div>
                </div>
              </div>
            </div>
          </div>
        </header>

        {/* Read-only banner when viewing another company */}
        <ReadOnlyBanner />

        {/* Main content - extra bottom padding for mobile nav */}
        <main id="main-content" className="relative flex-1 p-4 sm:p-6 lg:p-8 pb-20 lg:pb-8" role="main" tabIndex={-1}>
          <div className="relative max-w-[90rem] mx-auto">
            <FirstDayChecklistCard />
            {children}
          </div>
        </main>

        {/* Footer - Hidden on mobile, visible on desktop */}
        <footer
          className="hidden lg:block flex-shrink-0 py-3 px-6"
          style={{ borderTop: '1px solid var(--fd-line)', background: 'var(--fd-sunken)' }}
        >
          <div className="max-w-7xl mx-auto flex items-center justify-between text-sm text-fd-mute">
            <div className="flex items-center gap-2 font-mono text-xs">
              <span className="font-medium text-fd-body">WERCO MANUFACTURING</span>
              <span className="text-fd-faint">·</span>
              <span className="text-fd-blue font-semibold">ERP / MES</span>
            </div>
            <div className="flex items-center gap-3 font-mono">
              <span className="text-[10px] uppercase tracking-[0.14em] text-fd-mute">
                AS9100D &middot; ISO 9001 &middot; ITAR
              </span>
              <span className="text-fd-faint">·</span>
              <span className="text-[10px] text-fd-mute">v1.0.0</span>
            </div>
          </div>
        </footer>
      </div>

      {/* Bottom Navigation - Mobile only */}
      {!isKiosk && <div className={location.pathname === '/shop-floor/operations' ? 'hidden md:block' : undefined}><BottomNav onMenuClick={() => setSidebarOpen(true)} /></div>}

      {/* Global Search Modal */}
      <GlobalSearch isOpen={globalSearch.isOpen} onClose={globalSearch.close} />

      {/* Session Warning Modal */}
      <SessionWarningModal />

      {!isKiosk && <AdaptivePromptPanel />}

      {/* Hank drawer — stays mounted so the conversation survives open/close.
          Not rendered in kiosk mode (and kiosk/wallboard screens bypass Layout entirely). */}
      {!isKiosk && <CopilotPanel key={`${user?.id ?? 'anonymous'}:${hankSessionScope ?? 'none'}`} isOpen={copilotOpen} onClose={() => setCopilotOpen(false)} />}

      {/* Employee ID Logout Modal */}
      {logoutModalOpen && isShopFloorKiosk && (
        <div
          className="du-modal du-modal-open"
          role="presentation"
          onClick={e => {
            if (e.target === e.currentTarget) setLogoutModalOpen(false);
          }}
        >
          <div className="du-modal-box max-w-sm p-0 overflow-hidden">
            <div className="flex items-center justify-between px-6 py-4 border-b border-base-300">
              <h3 className="text-lg font-semibold text-base-content">Sign out</h3>
              <button
                onClick={() => setLogoutModalOpen(false)}
                className="du-btn du-btn-sm du-btn-circle du-btn-ghost"
                aria-label="Close"
              >
                <XMarkIcon className="h-5 w-5" />
              </button>
            </div>

            <div className="px-6 py-4 space-y-3">
              <p className="text-sm text-base-content/70">Enter your Employee ID to sign out.</p>
              <input
                type="text"
                inputMode="text"
                maxLength={50}
                value={logoutEmployeeId}
                onChange={e => setLogoutEmployeeId(e.target.value.replace(/[^A-Za-z0-9\-_]/g, '').slice(0, 50))}
                className="du-input du-input-bordered w-full text-center text-lg"
                placeholder="0000 or EMP-1001"
                aria-label="Employee ID to sign out"
                autoFocus
              />
              {logoutError && <div className="du-alert du-alert-error py-2 text-sm">{logoutError}</div>}
            </div>

            <div className="du-modal-action mt-0 px-6 py-4 bg-base-200/60 border-t border-base-300 justify-end gap-3">
              <button
                onClick={() => {
                  setLogoutModalOpen(false);
                  setLogoutEmployeeId('');
                  setLogoutError('');
                }}
                className="du-btn du-btn-ghost"
              >
                Cancel
              </button>
              <button
                onClick={handleLogoutConfirm}
                className="du-btn du-btn-error"
                disabled={logoutEmployeeId.trim().length === 0}
              >
                Sign Out
              </button>
            </div>
          </div>
        </div>
      )}
    </div>
  );
}
