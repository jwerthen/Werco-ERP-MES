/**
 * Source eligibility and the link gate come from the real role → permission map (and its
 * runtime overrides), the same `can` PrivateRoute uses — never a hand-made permission list.
 */
import { renderHook } from '@testing-library/react';
import { setCustomPermissions } from '../../utils/permissions';
import { DASHBOARD_SOURCE_KEYS, eligibleSourceKeys } from './sourceEligibility';
import { useWidgetEligibility } from './useWidgetEligibility';

let mockUser: { id: number; role: string; is_superuser: boolean } | null = null;
jest.mock('../../context/AuthContext', () => ({
  useAuth: () => ({ user: mockUser, isAuthenticated: mockUser !== null, isLoading: false }),
}));
jest.mock('../../services/api', () => ({ __esModule: true, default: {} }));

const WORK_ORDER_SOURCES = ['wallboard', 'workOrdersOverdue', 'workOrdersHeldOrBlocked', 'downtime', 'dueDates'];

function accessFor(role: string, isSuperuser = false) {
  mockUser = { id: 1, role, is_superuser: isSuperuser };
  return renderHook(() => useWidgetEligibility()).result.current;
}

const eligible = (role: string, isSuperuser = false) => eligibleSourceKeys(accessFor(role, isSuperuser).eligibility);
const allExcept = (...excluded: string[]) => DASHBOARD_SOURCE_KEYS.filter(key => !excluded.includes(key));

afterEach(() => {
  setCustomPermissions(null);
  mockUser = null;
});

describe('dashboard source eligibility', () => {
  it('offers a viewer everything but the planner-only delivery KPIs', () => {
    expect(eligible('viewer')).toEqual(allExcept('deliveryKpis'));
  });

  it('offers a supervisor and an admin every source', () => {
    expect(eligible('supervisor')).toEqual([...DASHBOARD_SOURCE_KEYS]);
    expect(eligible('admin')).toEqual([...DASHBOARD_SOURCE_KEYS]);
  });

  it('passes a superuser and a platform admin through the role gate, as the backend require_role does', () => {
    expect(eligible('viewer', true)).toEqual([...DASHBOARD_SOURCE_KEYS]);
    // Login stores `platform_admin: []` from the admin-only role-permissions endpoint; the role gate still passes.
    setCustomPermissions({ platform_admin: [] });
    expect(eligible('platform_admin')).toContain('deliveryKpis');
  });

  it('follows the runtime role-permission overrides the router follows', () => {
    setCustomPermissions({ manager: ['inventory:view'] });
    const offered = eligible('manager');
    WORK_ORDER_SOURCES.forEach(key => expect(offered).not.toContain(key));
    expect(offered).toEqual(expect.arrayContaining(['quality', 'capacity', 'deliveryKpis']));
    const { canOpen } = accessFor('manager');
    expect(canOpen('/quality?tab=ncr')).toBe(false);
    expect(canOpen('/work-orders?scope=overdue&cots=1')).toBe(false);
  });

  it('gates links exactly as PrivateRoute does (query strings ignored, unguarded paths open)', () => {
    const shipping = accessFor('shipping').canOpen;
    expect(shipping('/quality')).toBe(false);
    expect(shipping('/receiving')).toBe(false);
    expect(shipping('/action-inbox')).toBe(true);

    const viewer = accessFor('viewer').canOpen;
    expect(viewer('/quality?tab=ncr&filter=open')).toBe(true);
    expect(viewer('/dispatch?view=machines&machine=3')).toBe(false);
    expect(viewer('/scheduling?work_center=3')).toBe(true);
    expect(accessFor('supervisor').canOpen('/dispatch?view=machines&machine=3')).toBe(true);
  });
});
