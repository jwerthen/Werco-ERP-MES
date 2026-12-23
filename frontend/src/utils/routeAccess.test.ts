/**
 * routeAccess — the client route gate `PrivateRoute` and the sidebar both read.
 *
 * Due Dates (`/due-dates`) reads `GET /work-orders/due-dates`, which the server gates
 * on the `work-orders` workspace, i.e. `work_orders:view` (`require_workspace_access`).
 * The client gate must ask for the same permission so a deep link from a role whose
 * company override removed it lands on /unauthorized rather than a page of 403s.
 */
import { getRouteAccessRequirement, canAccessPath } from './routeAccess';
import { getPermissionsForRole, hasPermission, setCustomPermissions, type Permission } from './permissions';
import type { UserRole } from '../types';

const canFor = (role: UserRole) => (permission: Permission) => hasPermission(role, permission);

afterEach(() => setCustomPermissions(null));

describe('Flow Cockpit route gate', () => {
  it('requires work_orders:view, the same tier as Scheduling', () => {
    expect(getRouteAccessRequirement('/flow-cockpit')).toEqual({
      prefix: '/flow-cockpit',
      permission: 'work_orders:view',
    });
    expect(getRouteAccessRequirement('/flow-cockpit')?.permission).toBe(
      getRouteAccessRequirement('/scheduling')?.permission
    );
  });

  it('admits every default role that holds work_orders:view', () => {
    const roles: UserRole[] = ['admin', 'manager', 'supervisor', 'operator', 'quality', 'shipping', 'viewer'];
    roles.forEach(role => {
      const holds = getPermissionsForRole(role).includes('work_orders:view');
      expect(canAccessPath('/flow-cockpit', canFor(role))).toBe(holds);
    });
  });
});

describe('Due Dates route gate', () => {
  it('requires work_orders:view, the same tier as Scheduling', () => {
    expect(getRouteAccessRequirement('/due-dates')).toEqual({ prefix: '/due-dates', permission: 'work_orders:view' });
    expect(getRouteAccessRequirement('/due-dates')?.permission).toBe(
      getRouteAccessRequirement('/scheduling')?.permission
    );
  });

  it('applies whatever the view state in the query string says', () => {
    const none = () => false;
    expect(canAccessPath('/due-dates?view=board&only=risk', none)).toBe(false);
    expect(canAccessPath('/due-dates#calendar', none)).toBe(false);
    expect(canAccessPath('/due-dates?view=timeline&group=none', p => p === 'work_orders:view')).toBe(true);
  });

  it('matches whole path segments only', () => {
    expect(getRouteAccessRequirement('/due-dates/anything')?.prefix).toBe('/due-dates');
    expect(getRouteAccessRequirement('/due-dates-archive')).toBeUndefined();
  });

  it('admits every default role that holds work_orders:view', () => {
    const roles: UserRole[] = ['admin', 'manager', 'supervisor', 'operator', 'quality', 'shipping', 'viewer'];
    roles.forEach(role => {
      const holds = getPermissionsForRole(role).includes('work_orders:view');
      expect(canAccessPath('/due-dates', canFor(role))).toBe(holds);
    });
  });

  it('refuses an operator or viewer whose company override drops work_orders:view', () => {
    setCustomPermissions({
      operator: ['quality:view'],
      viewer: ['parts:view', 'inventory:view'],
    });
    expect(canAccessPath('/due-dates', canFor('operator'))).toBe(false);
    expect(canAccessPath('/due-dates', canFor('viewer'))).toBe(false);
    // The same override that grants it back opens the page again.
    setCustomPermissions({ viewer: ['work_orders:view'] });
    expect(canAccessPath('/due-dates?view=board', canFor('viewer'))).toBe(true);
  });

  it('a platform admin always passes (mirrors the backend bypass)', () => {
    setCustomPermissions({ platform_admin: [] });
    expect(canAccessPath('/due-dates', canFor('platform_admin'))).toBe(true);
  });
});
