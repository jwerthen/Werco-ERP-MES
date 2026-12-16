/**
 * Which dashboard sources a viewer is offered — a UX proxy that mirrors each endpoint's
 * server gate as closely as the client can (`hasRole` where the server uses `require_role`,
 * the route permission otherwise). A source the viewer is not eligible for is never fetched;
 * its section says "Not available for your role". Every endpoint still enforces its own
 * authorization, and a 403 renders the same notice in its section.
 */
import type { UserRole } from '../../types';
import type { DashboardSourceKey, WidgetEligibilityContext } from './widgetTypes';

/** The server's `require_role([ADMIN, MANAGER, SUPERVISOR])` list (superuser / platform_admin pass via hasRole). */
export const PLANNER_ROLES: UserRole[] = ['admin', 'manager', 'supervisor'];

const canViewWorkOrders = ({ can }: WidgetEligibilityContext) => can('work_orders:view');

/** Omitted = every viewer who can open `/`. */
export const SOURCE_ELIGIBILITY: Partial<Record<DashboardSourceKey, (ctx: WidgetEligibilityContext) => boolean>> = {
  wallboard: canViewWorkOrders,
  workOrdersOverdue: canViewWorkOrders,
  workOrdersHeldOrBlocked: canViewWorkOrders,
  downtime: canViewWorkOrders,
  dueDates: canViewWorkOrders,
  // GET /analytics/kpis is require_role ADMIN / MANAGER / SUPERVISOR.
  deliveryKpis: ({ hasRole }) => hasRole(PLANNER_ROLES),
};

export function isSourceEligible(key: DashboardSourceKey, ctx: WidgetEligibilityContext): boolean {
  const predicate = Object.prototype.hasOwnProperty.call(SOURCE_ELIGIBILITY, key) ? SOURCE_ELIGIBILITY[key] : undefined;
  return predicate ? predicate(ctx) : true;
}

/** Every source the page shows, in a stable order. */
export const DASHBOARD_SOURCE_KEYS: readonly DashboardSourceKey[] = [
  'quality',
  'capacity',
  'wallboard',
  'workOrdersOverdue',
  'workOrdersHeldOrBlocked',
  'downtime',
  'deliveryKpis',
  'dueDates',
];

/** The sources this viewer is offered (the page's fetch list). */
export function eligibleSourceKeys(ctx: WidgetEligibilityContext): DashboardSourceKey[] {
  return DASHBOARD_SOURCE_KEYS.filter(key => isSourceEligible(key, ctx));
}
