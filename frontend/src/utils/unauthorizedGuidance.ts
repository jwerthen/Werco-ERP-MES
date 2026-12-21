/**
 * Guidance for /unauthorized: name the access the refused page needs and who to ask.
 *
 * PrivateRoute and AdminRoute pass `state.from` (the Location they refused). This
 * module turns that path into role labels from the same permission map the route
 * guards use, so the page never invents a second RBAC table.
 */

import type { UserRole } from '../types';
import { ROLE_LABELS, getPermissionsForRole, type Permission } from './permissions';
import { getRouteAccessRequirement } from './routeAccess';
import { getRouteTitle } from './routeMeta';

const ROLE_ORDER: UserRole[] = [
  'platform_admin',
  'admin',
  'manager',
  'supervisor',
  'quality',
  'shipping',
  'operator',
  'viewer',
];

const ALL_ROLES: UserRole[] = ROLE_ORDER;

export interface UnauthorizedGuidance {
  pageLabel: string | null;
  requiredRoles: string[];
  askWho: string;
}

function labelsFor(roles: UserRole[]): string[] {
  return ROLE_ORDER.filter(role => roles.includes(role)).map(role => ROLE_LABELS[role]);
}

function rolesHolding(permission: Permission): UserRole[] {
  return ALL_ROLES.filter(role => role === 'platform_admin' || getPermissionsForRole(role).includes(permission));
}

function rolesHoldingAny(permissions: Permission[]): UserRole[] {
  return ALL_ROLES.filter(
    role => role === 'platform_admin' || permissions.some(permission => getPermissionsForRole(role).includes(permission))
  );
}

function rolesHoldingAll(permissions: Permission[]): UserRole[] {
  return ALL_ROLES.filter(
    role => role === 'platform_admin' || permissions.every(permission => getPermissionsForRole(role).includes(permission))
  );
}

function askWhoFor(roles: UserRole[]): string {
  if (roles.every(role => role === 'admin' || role === 'platform_admin')) {
    return 'Ask an Administrator if you need this page.';
  }
  if (roles.includes('quality') && !roles.includes('manager') && !roles.includes('supervisor')) {
    return 'Ask Quality or an Administrator if you need this page.';
  }
  if (roles.includes('shipping') && !roles.includes('manager')) {
    return 'Ask Shipping or an Administrator if you need this page.';
  }
  return 'Ask a Manager or an Administrator if you need this page.';
}

function pageLabelFromPath(pathname: string): string {
  const titled = getRouteTitle({ pathname, search: '' });
  if (titled && titled !== 'Werco ERP') return titled;
  const trimmed = pathname.replace(/\/+$/, '') || '/';
  if (trimmed === '/') return 'Dashboard';
  const last = trimmed.split('/').filter(Boolean).pop() || trimmed;
  return last
    .split('-')
    .map(part => part.charAt(0).toUpperCase() + part.slice(1))
    .join(' ');
}

export function unauthorizedGuidance(pathname: string | undefined, adminOnly = false, platformOnly = false): UnauthorizedGuidance {
  if (platformOnly) {
    return {
      pageLabel: pathname ? pageLabelFromPath(pathname) : null,
      requiredRoles: labelsFor(['platform_admin']),
      askWho: 'Ask a Platform Admin if you need this page.',
    };
  }
  if (adminOnly) {
    return {
      pageLabel: pathname ? pageLabelFromPath(pathname) : 'Admin Settings',
      requiredRoles: labelsFor(['platform_admin', 'admin']),
      askWho: 'Ask an Administrator if you need this page.',
    };
  }
  if (!pathname) {
    return {
      pageLabel: null,
      requiredRoles: [],
      askWho: 'Ask a Manager or an Administrator if you need this page.',
    };
  }

  const requirement = getRouteAccessRequirement(pathname);
  let roles: UserRole[] = [];
  if (requirement?.permission) roles = rolesHolding(requirement.permission);
  else if (requirement?.anyOf?.length) roles = rolesHoldingAny(requirement.anyOf);
  else if (requirement?.allOf?.length) roles = rolesHoldingAll(requirement.allOf);

  return {
    pageLabel: pageLabelFromPath(pathname),
    requiredRoles: labelsFor(roles),
    askWho: roles.length ? askWhoFor(roles) : 'Ask a Manager or an Administrator if you need this page.',
  };
}
