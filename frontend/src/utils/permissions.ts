/**
 * Role-Based Access Control (RBAC) Utilities
 *
 * Defines permissions for each role and provides helper functions
 * for checking user access to features and actions.
 */

import { UserRole } from '../types';

/**
 * Permission actions that can be performed in the system
 */
export type Permission =
  // Work Orders
  | 'work_orders:view'
  | 'work_orders:create'
  | 'work_orders:edit'
  | 'work_orders:delete'
  | 'work_orders:release'
  | 'work_orders:complete'
  // Parts
  | 'parts:view'
  | 'parts:create'
  | 'parts:edit'
  // Renumbering a part in place. Deliberately NARROWER than parts:edit, which
  // reaches supervisor: changing an article's identity is an AS9100D 8.5.2
  // controlled change, so it sits with revision/delete rather than with editing a
  // description. Mirrors require_role([ADMIN, MANAGER]) on POST /parts/{id}/renumber.
  | 'parts:renumber'
  // Changing a part's revision (POST /parts/{id}/revision, with a required reason and
  // append-only history). Mirrors require_role([ADMIN, MANAGER]) on that route; PUT
  // /parts/{id} refuses a changed revision, so parts:edit (supervisor) cannot do it.
  | 'parts:revise'
  | 'parts:delete'
  // BOMs
  | 'boms:view'
  | 'boms:create'
  | 'boms:edit'
  | 'boms:delete'
  | 'boms:release'
  // Routings
  | 'routings:view'
  | 'routings:create'
  | 'routings:edit'
  | 'routings:delete'
  | 'routings:release'
  // Process Sheets (reads are open to any authenticated user; these gate writes.
  // Mirrors the backend role split: author = Admin/Manager/Supervisor/Quality,
  // release/obsolete = Admin/Manager/Quality — quality owns released inspection
  // documents. See backend/app/api/endpoints/process_sheets.py.)
  | 'process_sheets:author'
  | 'process_sheets:release'
  // Inventory
  | 'inventory:view'
  | 'inventory:adjust'
  | 'inventory:transfer'
  // Folding two SKUs into one when a numbering recut left both describing the
  // same physical material. Deliberately NARROWER than inventory:adjust, which
  // reaches supervisor: adjusting one lot corrects a count, while combining
  // changes which article the material IS — an AS9100D 8.5.2 controlled change,
  // so it sits with parts:renumber rather than with a cycle-count correction.
  // Mirrors require_role([ADMIN, MANAGER]) on POST /inventory/combine.
  //
  // FRONTEND-ONLY, like parts:renumber: this key gates the button, and the
  // backend role check is the enforcement. It is deliberately absent from the
  // backend's role_permission.py ALL_PERMISSIONS.
  | 'inventory:combine'
  // Purchasing
  | 'purchasing:view'
  | 'purchasing:create'
  | 'purchasing:approve'
  // Receiving
  | 'receiving:view'
  | 'receiving:create'
  | 'receiving:inspect'
  // Shipping
  | 'shipping:view'
  | 'shipping:create'
  | 'shipping:complete'
  // Quality
  | 'quality:view'
  | 'quality:inspect'
  | 'quality:approve'
  | 'quality:calibration'
  // Users
  | 'users:view'
  | 'users:create'
  | 'users:edit'
  | 'users:delete'
  | 'users:roles'
  // Analytics
  | 'analytics:view'
  | 'analytics:export'
  // Admin
  | 'admin:settings'
  | 'admin:audit_logs'
  | 'admin:system'
  | 'visitor_logs:view';

/**
 * Permission matrix defining which roles have which permissions.
 *
 * Role hierarchy (from most to least privileged):
 * - admin: Full system access
 * - manager: Department-wide access, can approve/release
 * - supervisor: Team-level access, can create/edit
 * - operator: Can view and update assigned work
 * - quality: Quality-specific actions
 * - shipping: Shipping-specific actions
 * - viewer: Read-only access
 */
const ROLE_PERMISSIONS: Record<UserRole, Permission[]> = {
  platform_admin: [
    // Platform admin has ALL permissions (cross-company oversight)
    'work_orders:view',
    'work_orders:create',
    'work_orders:edit',
    'work_orders:delete',
    'work_orders:release',
    'work_orders:complete',
    'parts:view',
    'parts:create',
    'parts:edit',
    'parts:delete',
    'parts:renumber',
    'parts:revise',
    'boms:view',
    'boms:create',
    'boms:edit',
    'boms:delete',
    'boms:release',
    'routings:view',
    'routings:create',
    'routings:edit',
    'routings:delete',
    'routings:release',
    'process_sheets:author',
    'process_sheets:release',
    'inventory:view',
    'inventory:adjust',
    'inventory:transfer',
    'inventory:combine',
    'purchasing:view',
    'purchasing:create',
    'purchasing:approve',
    'receiving:view',
    'receiving:create',
    'receiving:inspect',
    'shipping:view',
    'shipping:create',
    'shipping:complete',
    'quality:view',
    'quality:inspect',
    'quality:approve',
    'quality:calibration',
    'users:view',
    'users:create',
    'users:edit',
    'users:delete',
    'users:roles',
    'analytics:view',
    'analytics:export',
    'admin:settings',
    'admin:audit_logs',
    'admin:system',
    'visitor_logs:view',
  ],
  admin: [
    // Admin has ALL permissions
    'work_orders:view',
    'work_orders:create',
    'work_orders:edit',
    'work_orders:delete',
    'work_orders:release',
    'work_orders:complete',
    'parts:view',
    'parts:create',
    'parts:edit',
    'parts:delete',
    'parts:renumber',
    'parts:revise',
    'boms:view',
    'boms:create',
    'boms:edit',
    'boms:delete',
    'boms:release',
    'routings:view',
    'routings:create',
    'routings:edit',
    'routings:delete',
    'routings:release',
    'process_sheets:author',
    'process_sheets:release',
    'inventory:view',
    'inventory:adjust',
    'inventory:transfer',
    'inventory:combine',
    'purchasing:view',
    'purchasing:create',
    'purchasing:approve',
    'receiving:view',
    'receiving:create',
    'receiving:inspect',
    'shipping:view',
    'shipping:create',
    'shipping:complete',
    'quality:view',
    'quality:inspect',
    'quality:approve',
    'quality:calibration',
    'users:view',
    'users:create',
    'users:edit',
    'users:delete',
    'users:roles',
    'analytics:view',
    'analytics:export',
    'admin:settings',
    'admin:audit_logs',
    'admin:system',
    'visitor_logs:view',
  ],

  manager: [
    'work_orders:view',
    'work_orders:create',
    'work_orders:edit',
    'work_orders:delete',
    'work_orders:release',
    'work_orders:complete',
    'parts:view',
    'parts:create',
    'parts:edit',
    'parts:renumber',
    'parts:revise',
    'boms:view',
    'boms:create',
    'boms:edit',
    'boms:delete',
    'boms:release',
    'routings:view',
    'routings:create',
    'routings:edit',
    'routings:delete',
    'routings:release',
    'process_sheets:author',
    'process_sheets:release',
    'inventory:view',
    'inventory:adjust',
    'inventory:transfer',
    'inventory:combine',
    'purchasing:view',
    'purchasing:create',
    'purchasing:approve',
    'receiving:view',
    'receiving:create',
    'receiving:inspect',
    'shipping:view',
    'shipping:create',
    'shipping:complete',
    'quality:view',
    'quality:inspect',
    'quality:approve',
    'quality:calibration',
    'users:view',
    'analytics:view',
    'analytics:export',
    'admin:audit_logs',
    'visitor_logs:view',
  ],

  supervisor: [
    'work_orders:view',
    'work_orders:create',
    'work_orders:edit',
    'work_orders:release',
    'work_orders:complete',
    'parts:view',
    'parts:create',
    'parts:edit',
    'boms:view',
    'boms:create',
    'boms:edit',
    'routings:view',
    'routings:create',
    'routings:edit',
    'process_sheets:author',
    'inventory:view',
    'inventory:adjust',
    'inventory:transfer',
    'purchasing:view',
    'purchasing:create',
    'receiving:view',
    'receiving:create',
    'receiving:inspect',
    'shipping:view',
    'shipping:create',
    'shipping:complete',
    'quality:view',
    'quality:inspect',
    'analytics:view',
    'visitor_logs:view',
  ],

  operator: [
    'work_orders:view',
    'work_orders:complete',
    'parts:view',
    'boms:view',
    'routings:view',
    'inventory:view',
    'quality:view',
    'analytics:view',
  ],

  quality: [
    'work_orders:view',
    'work_orders:complete',
    'parts:view',
    'boms:view',
    'routings:view',
    'process_sheets:author',
    'process_sheets:release',
    'inventory:view',
    'receiving:view',
    'receiving:inspect',
    // Read only (shipping/2): Quality ships over open quality items and issues a withheld
    // CoC from the Shipping list, and opens the packing slip; no create or complete.
    'shipping:view',
    'quality:view',
    'quality:inspect',
    'quality:approve',
    'quality:calibration',
    'analytics:view',
  ],

  shipping: [
    'work_orders:view',
    'parts:view',
    'inventory:view',
    'shipping:view',
    'shipping:create',
    'shipping:complete',
    'analytics:view',
  ],

  viewer: [
    'work_orders:view',
    'parts:view',
    'boms:view',
    'routings:view',
    'inventory:view',
    'purchasing:view',
    'receiving:view',
    'shipping:view',
    'quality:view',
    'analytics:view',
  ],
};

/**
 * Runtime permission overrides loaded from backend.
 * When set, these take precedence over default ROLE_PERMISSIONS.
 */
let customPermissions: Record<string, Permission[]> | null = null;

/**
 * Load custom permissions from backend. Call this on app initialization.
 */
export function setCustomPermissions(permissions: Record<string, string[]> | null): void {
  customPermissions = permissions as Record<string, Permission[]> | null;
}

/**
 * Get current permissions for a role (custom if loaded, else default).
 *
 * `platform_admin` never takes a per-company override. The backend's `require_role`
 * waves PLATFORM_ADMIN through every gate and `DEFAULT_ROLE_PERMISSIONS` has no row for
 * it, so `GET /admin/settings/role-permissions` (loaded at login) answers
 * `platform_admin: []` — which, read as an override, made every `can()` false for a
 * password-login platform admin until the next page reload.
 */
function getCurrentRolePermissions(role: UserRole): Permission[] {
  if (role !== 'platform_admin' && customPermissions && customPermissions[role]) {
    return customPermissions[role];
  }
  return ROLE_PERMISSIONS[role] || [];
}

/**
 * Check if a user has a specific permission. `platform_admin` passes every check,
 * mirroring the backend (see getCurrentRolePermissions).
 */
export function hasPermission(userRole: UserRole | undefined, permission: Permission): boolean {
  if (!userRole) return false;
  if (userRole === 'platform_admin') return true;
  return getCurrentRolePermissions(userRole).includes(permission);
}

/**
 * Check if a user has ANY of the specified permissions
 */
export function hasAnyPermission(userRole: UserRole | undefined, permissions: Permission[]): boolean {
  if (!userRole) return false;
  return permissions.some(p => hasPermission(userRole, p));
}

/**
 * Check if a user has ALL of the specified permissions
 */
export function hasAllPermissions(userRole: UserRole | undefined, permissions: Permission[]): boolean {
  if (!userRole) return false;
  return permissions.every(p => hasPermission(userRole, p));
}

/**
 * Check if user is an admin or superuser
 */
export function isAdmin(userRole: UserRole | undefined, isSuperuser?: boolean): boolean {
  return isSuperuser === true || userRole === 'admin';
}

/**
 * Check if user can manage other users
 */
export function canManageUsers(userRole: UserRole | undefined): boolean {
  return hasPermission(userRole, 'users:create') || hasPermission(userRole, 'users:edit');
}

/**
 * Check if user can approve/release items
 */
export function canApprove(userRole: UserRole | undefined): boolean {
  return hasAnyPermission(userRole, ['work_orders:release', 'boms:release', 'routings:release', 'purchasing:approve']);
}

/**
 * Can this user release work orders? Release — single (`POST /work-orders/{id}/release`)
 * and bulk (`POST /work-orders/bulk-release`) — is require_role([ADMIN, MANAGER,
 * SUPERVISOR]) on the backend, plus superuser / platform admin via require_role itself:
 * exactly the population `work_orders:release` maps to. The work-order list (row Release
 * and bulk selection) and the work-order detail page's Release button both read this one
 * gate, so a hidden button and a refused call agree on every screen.
 */
export function userCanReleaseWorkOrders(
  user: { role?: UserRole; is_superuser?: boolean } | null | undefined
): boolean {
  return hasPermission(user?.role, 'work_orders:release') || user?.is_superuser === true;
}

/**
 * Change the part a work order builds — `POST /work-orders/{id}/change-part` and
 * `POST /work-orders/bulk-change-part` are `require_role([ADMIN, MANAGER])`, which also
 * waves platform admins and superusers through. Deliberately narrower than
 * `work_orders:edit` (Supervisor is not included).
 */
export function userCanChangeWorkOrderPart(
  user: { role?: UserRole; is_superuser?: boolean } | null | undefined
): boolean {
  if (!user) return false;
  if (user.is_superuser === true) return true;
  return user.role === 'admin' || user.role === 'manager' || user.role === 'platform_admin';
}

/**
 * Correct the part number on a work order that already has recorded work — the
 * `correct_recorded_work` record-correction override on both change-part routes.
 * The server refuses it 403 for anyone but an Admin (superuser / platform admin pass
 * as `require_role` does), so a Manager never sees the checkbox and never sends it.
 */
export function userCanCorrectRecordedWork(
  user: { role?: UserRole; is_superuser?: boolean } | null | undefined
): boolean {
  if (!user) return false;
  if (user.is_superuser === true) return true;
  return user.role === 'admin' || user.role === 'platform_admin';
}

/**
 * Get all permissions for a role
 */
export function getPermissionsForRole(role: UserRole): Permission[] {
  return getCurrentRolePermissions(role);
}

/**
 * Role display names
 */
export const ROLE_LABELS: Record<UserRole, string> = {
  platform_admin: 'Platform Admin',
  admin: 'Administrator',
  manager: 'Manager',
  supervisor: 'Supervisor',
  operator: 'Operator',
  quality: 'Quality',
  shipping: 'Shipping',
  viewer: 'Viewer',
};

/**
 * Role descriptions
 */
export const ROLE_DESCRIPTIONS: Record<UserRole, string> = {
  platform_admin: 'Cross-company oversight with full read access to all companies',
  admin: 'Full system access including user management and system settings',
  manager: 'Department-wide access with approval and release capabilities',
  supervisor: 'Team-level access with create and edit permissions',
  operator: 'View and update assigned work orders',
  quality: 'Quality inspection and approval capabilities',
  shipping: 'Shipping and fulfillment operations',
  viewer: 'Read-only access to all data',
};
