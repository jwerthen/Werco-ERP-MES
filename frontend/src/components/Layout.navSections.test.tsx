/**
 * Layout sectioned sidebar — Batch 7 navigation & wayfinding.
 *
 * The sidebar moved from a flat nav list to `navSections` (8 sections), each
 * with a mono/uppercase header. RBAC filtering now happens *within* sections,
 * and any section that ends up empty is dropped so no orphan header renders.
 *
 * This guards three things:
 *   1. Section headers render for a full-access (admin) user.
 *   2. Every prior nav link is still present (no nav item lost in the refactor).
 *   3. For a streamlined role (operator), sections that filter down to zero
 *      items are dropped — no header without links underneath it.
 *
 * Layout pulls a large dependency tree (global search, copilot, websocket,
 * keyboard shortcuts, company switcher, API-driven effects). We mock those to
 * inert stand-ins so the real sidebar JSX renders without unrelated machinery.
 * `useAuth` is mocked per-test so we can flip the active role.
 *
 * Note on text collisions: a few section-header labels (Engineering, Quality,
 * Sales & Quoting) are *also* the label of a collapsible nav group within that
 * section, so a bare getByText would match two nodes. Section headers render as
 * mono/uppercase <p> elements; nav entries render inside <a>/<button>. The
 * helpers below target each kind precisely.
 */

import React from 'react';
import { render, screen, within } from '@testing-library/react';
import { MemoryRouter } from 'react-router-dom';

// --- Heavy child components reduced to inert stand-ins. -------------------
jest.mock('./CompanySwitcher', () => ({ __esModule: true, default: () => null }));
jest.mock('./ReadOnlyBanner', () => ({ __esModule: true, default: () => null }));
jest.mock('./SessionWarningModal', () => ({ __esModule: true, default: () => null }));
jest.mock('./SkipLink', () => ({ __esModule: true, default: () => null }));
jest.mock('./AdaptivePromptPanel', () => ({ __esModule: true, default: () => null }));
jest.mock('./Tour', () => ({ __esModule: true, TourMenu: () => null }));
jest.mock('./onboarding/FirstDayChecklistCard', () => ({ __esModule: true, default: () => null }));
jest.mock('./ui/BottomNav', () => ({ __esModule: true, default: () => null }));
jest.mock('./ai/CopilotPanel', () => ({ __esModule: true, CopilotPanel: () => null }));
jest.mock('./NotificationBell', () => ({ __esModule: true, default: () => null }));
jest.mock('./GlobalSearch', () => ({
  __esModule: true,
  default: () => null,
  useGlobalSearch: () => ({ isOpen: false, open: jest.fn(), close: jest.fn() }),
}));

// --- Hooks / services with side effects stubbed out. ---------------------
jest.mock('../hooks/useWebSocket', () => ({ __esModule: true, useWebSocket: () => ({}) }));
jest.mock('../hooks/useScrollRestoration', () => ({ useScrollRestoration: () => undefined }));
jest.mock('../hooks/useKeyboardShortcuts', () => ({
  __esModule: true,
  useKeyboardShortcuts: () => undefined,
  GLOBAL_SHORTCUTS: [],
}));
jest.mock('../context/KeyboardShortcutsContext', () => ({
  __esModule: true,
  useKeyboardShortcutsContext: () => ({ showHelp: jest.fn() }),
}));
jest.mock('../services/realtime', () => ({
  __esModule: true,
  buildWsUrl: () => 'ws://localhost/ws',
  getAccessToken: () => 'tok',
}));
jest.mock('../services/api', () => ({
  __esModule: true,
  default: { getPendingUserApprovalSummary: jest.fn().mockResolvedValue({ count: 0 }) },
}));

// useAuth is the seam we vary per-test (role drives RBAC nav filtering).
const mockUser: { value: any } = { value: { id: 1, role: 'admin', first_name: 'Ada', last_name: 'L', email: 'a@x.y' } };
jest.mock('../context/AuthContext', () => ({
  __esModule: true,
  useAuth: () => ({ user: mockUser.value }),
}));

// Tour auto-start (added with the onboarding triggers) pulls TourContext into
// Layout. Stub it so the sidebar renders without a TourProvider wrapper.
jest.mock('../context/TourContext', () => ({
  __esModule: true,
  useTour: () => ({ startTour: jest.fn(), isTourComplete: () => true, completionsReady: true }),
}));

import Layout from './Layout';

function renderLayout(initialPath = '/dashboard') {
  return render(
    <MemoryRouter initialEntries={[initialPath]}>
      <Layout>
        <div>child</div>
      </Layout>
    </MemoryRouter>
  );
}

/** The sidebar <nav> — the seam under test, distinct from the top-bar breadcrumb. */
function sidebar(): HTMLElement {
  return screen.getByRole('navigation', { name: /main navigation/i });
}

// The eight section headers introduced by Batch 7. They render as mono/uppercase
// <p> labels; the visible text is title-cased per `navSections[].label`.
const SECTION_HEADERS = [
  'Overview',
  'Production',
  'Engineering',
  'Inventory & Purchasing',
  'Sales & Quoting',
  'Quality',
  'Insights',
  'Admin',
];

/** All <p> section-header elements (mono/uppercase headers), by text. */
function sectionHeaderEls(): HTMLElement[] {
  return Array.from(sidebar().querySelectorAll('p')).filter(p =>
    SECTION_HEADERS.includes((p.textContent || '').trim())
  ) as HTMLElement[];
}

/** True if a given section header (the <p>) is rendered. */
function hasSectionHeader(label: string): boolean {
  return sectionHeaderEls().some(p => (p.textContent || '').trim() === label);
}

/** True if a nav entry (link or collapsible-group button) with this label renders. */
function hasNavEntry(label: string): boolean {
  const nav = sidebar();
  const interactive = Array.from(nav.querySelectorAll('a, button'));
  return interactive.some(el => (el.textContent || '').includes(label));
}

// Nav entries that are ALWAYS rendered for an admin regardless of which group
// is expanded: the top-level (childless) links plus every collapsible-group
// button label. Collapsible-group *children* only render when their group is
// open (collapse hides them from the DOM), so they're covered separately below.
const ALWAYS_RENDERED_NAV_LABELS = [
  // Overview (top-level links)
  'Dashboard',
  'Floor Exceptions',
  'Live Andon',
  // Production: Shop Floor, Planning, and Laser Nests are groups.
  'Shop Floor',
  'Planning',
  'Work Orders',
  'Customer POs',
  'Laser Nests',
  'Maintenance',
  'Tool Management',
  'OEE',
  // Group buttons (their children are gated behind the collapse).
  'Engineering',
  'Warehouse',
  'Purchasing',
  'Sales & Quoting',
  'Quality',
  'Administration',
  // Insights (top-level links)
  'Documents',
  'Job Costing',
  'Analytics',
  'Reports',
];

// Children of the Engineering group — present in the DOM only once that group
// is expanded. Rendering at /parts auto-opens it (Parts is an active child).
const ENGINEERING_GROUP_CHILDREN = ['Parts', 'Bill of Materials', 'Routing', 'Engineering Changes'];

describe('Layout sectioned sidebar (admin / full access)', () => {
  beforeEach(() => {
    mockUser.value = { id: 1, role: 'admin', is_superuser: true, first_name: 'Ada', last_name: 'L', email: 'a@x.y' };
  });

  it('renders all eight section headers', () => {
    renderLayout();
    for (const header of SECTION_HEADERS) {
      expect(hasSectionHeader(header)).toBe(true);
    }
    // Exactly the eight expected headers, no more.
    expect(sectionHeaderEls()).toHaveLength(SECTION_HEADERS.length);
  });

  it('keeps every always-rendered nav entry present after the flat -> sectioned refactor', () => {
    renderLayout();
    // Top-level links + collapsible-group buttons are always in the DOM.
    const missing = ALWAYS_RENDERED_NAV_LABELS.filter(label => !hasNavEntry(label));
    expect(missing).toEqual([]);
  });

  it('still renders a collapsible group\'s children once its group is open', () => {
    // Navigating into the Engineering group (/parts) auto-opens it, exposing
    // the children that the collapse otherwise hides. This proves the refactor
    // didn't drop child links — they're behind the (unchanged) collapse, not gone.
    renderLayout('/parts');
    const missing = ENGINEERING_GROUP_CHILDREN.filter(label => !hasNavEntry(label));
    expect(missing).toEqual([]);
  });

  it.each(['/routing', '/routing/42'])('opens Engineering and highlights Routing at %s', path => {
    renderLayout(path);
    const navigation = within(sidebar());
    expect(navigation.getByRole('link', { name: 'Routing' })).toHaveAttribute('href', '/routing');
    expect(navigation.getByRole('link', { name: 'Routing' })).toHaveClass('text-fd-ink');
    for (const [name, href] of [
      ['Parts', '/parts'],
      ['Bill of Materials', '/bom'],
      ['BOM Unit Mismatches', '/bom/uom-mismatches'],
    ]) {
      const link = navigation.getByRole('link', { name });
      expect(link).toHaveAttribute('href', href);
      expect(link).not.toHaveClass('text-fd-ink');
    }
  });
});

describe('Layout sectioned sidebar (operator / streamlined RBAC)', () => {
  beforeEach(() => {
    mockUser.value = { id: 2, role: 'operator', first_name: 'Op', last_name: 'R', email: 'op@x.y' };
  });

  it('drops sections that filter to zero items — no orphan headers', () => {
    renderLayout();

    // Operators see only Dashboard, Shop Floor, Quality, Maintenance items,
    // which live in Overview / Production / Quality — so those headers stay.
    expect(hasSectionHeader('Overview')).toBe(true);
    expect(hasSectionHeader('Production')).toBe(true);
    expect(hasSectionHeader('Quality')).toBe(true);

    // Engineering, Inventory & Purchasing, Sales & Quoting, Insights, and Admin
    // have no operator-visible items -> the header must be gone (no orphan).
    expect(hasSectionHeader('Engineering')).toBe(false);
    expect(hasSectionHeader('Inventory & Purchasing')).toBe(false);
    expect(hasSectionHeader('Sales & Quoting')).toBe(false);
    expect(hasSectionHeader('Insights')).toBe(false);
    expect(hasSectionHeader('Admin')).toBe(false);
  });

  it.each(['/dashboard', '/shop-floor', '/shop-floor/operations'])(
    'shows the streamlined operator items at %s and hides the full office program list', path => {
    renderLayout(path);

    // Visible to operators.
    expect(hasNavEntry('Dashboard')).toBe(true);
    expect(hasNavEntry('Shop Floor')).toBe(true);
    expect(hasNavEntry('Maintenance')).toBe(true);
    expect(hasNavEntry('Continuous Improvement')).toBe(true);
    // Quality group label collides with the Quality section header; assert the
    // interactive group entry exists.
    expect(hasNavEntry('Quality')).toBe(true);

    // Filtered out for operators (top-level items / groups in dropped sections).
    expect(hasNavEntry('Work Orders')).toBe(false);
    expect(hasNavEntry('Floor Exceptions')).toBe(false);
    expect(hasNavEntry('Administration')).toBe(false);
    expect(hasNavEntry('Engineering Changes')).toBe(false);
    expect(hasNavEntry('Parts')).toBe(false);
    expect(hasNavEntry('Planning')).toBe(false);
    expect(hasNavEntry('Customer POs')).toBe(false);
    expect(hasNavEntry('Purchasing')).toBe(false);
    expect(hasSectionHeader('Admin')).toBe(false);
    if (path.startsWith('/shop-floor')) {
      expect(within(sidebar()).getByRole('link', { name: 'Operations' })).toHaveAttribute('href', '/shop-floor/operations');
      expect(within(sidebar()).getByRole('link', { name: 'Time Clock' })).toHaveAttribute('href', '/shop-floor');
    }
  });

  it.each(['/shop-floor?kiosk=1', '/shop-floor/operations?kiosk=1'])(
    'keeps the existing focused kiosk navigation at %s', path => {
      renderLayout(path);
      expect(hasNavEntry('Shop Floor')).toBe(true);
      expect(within(sidebar()).getByRole('link', { name: 'Operations' })).toBeInTheDocument();
      expect(hasNavEntry('Administration')).toBe(false);
      expect(hasNavEntry('Scheduling')).toBe(false);
      expect(hasNavEntry('Purchasing')).toBe(false);
      expect(screen.queryByRole('button', { name: 'Toggle Hank' })).not.toBeInTheDocument();
    }
  );

  it('keeps operator Quality and Maintenance destinations available', () => {
    renderLayout('/quality');
    expect(within(sidebar()).getByRole('link', { name: 'NCR / CAR / FAI' })).toHaveAttribute('href', '/quality');
    expect(within(sidebar()).getByRole('link', { name: 'Maintenance' })).toHaveAttribute('href', '/maintenance');
  });

  it('renders no empty section header (every header has at least one nav link below it)', () => {
    renderLayout();
    const headerEls = sectionHeaderEls();
    expect(headerEls.length).toBeGreaterThan(0);
    for (const header of headerEls) {
      // The section is the header's parent <div>; its links live in the sibling
      // container after the header <p>. There must be at least one.
      const section = header.parentElement as HTMLElement;
      const links = section.querySelectorAll('a, button');
      expect(links.length).toBeGreaterThan(0);
    }
  });
});

describe('Layout role-streamlined navigation', () => {
  it('hides planner and purchasing clutter from quality while keeping quality work', () => {
    mockUser.value = { id: 4, role: 'quality', first_name: 'Q', last_name: 'A', email: 'q@x.y' };
    renderLayout('/quality');
    expect(hasNavEntry('Quality')).toBe(true);
    expect(hasNavEntry('Work Orders')).toBe(true);
    expect(hasNavEntry('Customer POs')).toBe(true);
    expect(hasNavEntry('Floor Exceptions')).toBe(true);
    expect(hasNavEntry('Planning')).toBe(false);
    expect(hasNavEntry('Purchasing')).toBe(false);
    expect(hasNavEntry('Laser Nests')).toBe(false);
    expect(hasSectionHeader('Sales & Quoting')).toBe(false);
    expect(hasNavEntry('Administration')).toBe(true);
  });

  it('keeps shipping on warehouse, work orders, and customer POs', () => {
    mockUser.value = { id: 5, role: 'shipping', first_name: 'S', last_name: 'H', email: 's@x.y' };
    renderLayout('/warehouse?tab=shipping');
    expect(hasNavEntry('Warehouse')).toBe(true);
    expect(hasNavEntry('Work Orders')).toBe(true);
    expect(hasNavEntry('Customer POs')).toBe(true);
    expect(hasNavEntry('Quality')).toBe(false);
    expect(hasNavEntry('Planning')).toBe(false);
    expect(hasNavEntry('Engineering')).toBe(false);
    expect(hasSectionHeader('Admin')).toBe(false);
  });

  it('keeps viewer scorecards without the rest of Administration', () => {
    mockUser.value = { id: 6, role: 'viewer', first_name: 'V', last_name: 'W', email: 'v@x.y' };
    renderLayout('/supplier-scorecards');
    expect(hasNavEntry('Administration')).toBe(true);
    expect(hasNavEntry('Supplier Scorecards')).toBe(true);
    expect(hasNavEntry('Users')).toBe(false);
    expect(hasNavEntry('Admin Settings')).toBe(false);
  });
});

describe('Layout office navigation remains available by role', () => {
  it.each([
    ['admin', '/work-orders'], ['manager', '/work-orders'],
    ['admin', '/scheduling'], ['manager', '/scheduling'],
  ])('retains full permitted office navigation for %s at %s', (role, path) => {
    mockUser.value = { id: 3, role, is_superuser: false, first_name: 'Office', last_name: 'User', email: 'office@x.y' };
    renderLayout(path);
    for (const label of ['Dashboard', 'Floor Exceptions', 'Planning', 'Work Orders', 'Customer POs', 'Engineering', 'Purchasing', 'Reports']) {
      expect(hasNavEntry(label)).toBe(true);
    }
    expect(screen.getByRole('button', { name: 'Toggle Hank' })).toBeInTheDocument();
  });

  it('opens Planning on Flow Cockpit and links the page', () => {
    mockUser.value = { id: 3, role: 'admin', is_superuser: false, first_name: 'Office', last_name: 'User', email: 'office@x.y' };
    renderLayout('/flow-cockpit');
    expect(within(sidebar()).getByRole('link', { name: 'Flow Cockpit' })).toHaveAttribute('href', '/flow-cockpit');
  });
});
