/**
 * usePermissions Hook Tests
 */

import { renderHook } from '@testing-library/react';
import { usePermissions } from './usePermissions';
import { useAuth } from '../context/AuthContext';
import { User, UserRole } from '../types';

// Mock the auth context
jest.mock('../context/AuthContext', () => ({
  useAuth: jest.fn(),
}));

const mockUseAuth = useAuth as jest.MockedFunction<typeof useAuth>;

// AuthContextType is not exported; derive it from the real hook so this mock
// can never drift from the shape the provider actually supplies.
type AuthContextValue = ReturnType<typeof useAuth>;

// Helper to create mock user with all required fields
const createMockUser = (overrides: {
  id: number;
  email: string;
  first_name: string;
  last_name: string;
  role: UserRole;
  is_superuser: boolean;
}): User => ({
  ...overrides,
  version: 1,
  employee_id: `EMP${overrides.id.toString().padStart(3, '0')}`,
  is_active: true,
  created_at: '2024-01-01T00:00:00Z',
  updated_at: '2024-01-01T00:00:00Z',
});

// Helper to create a complete auth context value; only `user` varies per test.
const createMockAuth = (user: User | null): AuthContextValue => ({
  user,
  isAuthenticated: user !== null,
  isLoading: false,
  sessionWarning: false,
  sessionWarningExpiresAt: null,
  login: jest.fn(),
  loginWithEmployeeId: jest.fn(),
  logout: jest.fn(),
  logoutWithEmployeeId: jest.fn(),
  extendSession: jest.fn(),
  refreshUser: jest.fn(),
});

describe('usePermissions', () => {
  beforeEach(() => {
    jest.clearAllMocks();
  });

  describe('with admin user', () => {
    beforeEach(() => {
      mockUseAuth.mockReturnValue(
        createMockAuth(
          createMockUser({
            id: 1,
            email: 'admin@werco.com',
            first_name: 'Admin',
            last_name: 'User',
            role: 'admin',
            is_superuser: true,
          })
        )
      );
    });

    it('can() returns true for any permission', () => {
      const { result } = renderHook(() => usePermissions());
      expect(result.current.can('users:create')).toBe(true);
      expect(result.current.can('parts:delete')).toBe(true);
      expect(result.current.can('admin:system')).toBe(true);
    });

    it('canAny() returns true', () => {
      const { result } = renderHook(() => usePermissions());
      expect(result.current.canAny(['users:create', 'parts:delete'])).toBe(true);
    });

    it('canAll() returns true', () => {
      const { result } = renderHook(() => usePermissions());
      expect(result.current.canAll(['users:create', 'parts:delete', 'admin:settings'])).toBe(true);
    });

    it('isAdmin returns true', () => {
      const { result } = renderHook(() => usePermissions());
      expect(result.current.isAdmin).toBe(true);
    });

    it('isSuperuser returns true', () => {
      const { result } = renderHook(() => usePermissions());
      expect(result.current.isSuperuser).toBe(true);
    });

    it('role is admin', () => {
      const { result } = renderHook(() => usePermissions());
      expect(result.current.role).toBe('admin');
    });
  });

  describe('with operator user', () => {
    beforeEach(() => {
      mockUseAuth.mockReturnValue(
        createMockAuth(
          createMockUser({
            id: 2,
            email: 'operator@werco.com',
            first_name: 'Operator',
            last_name: 'User',
            role: 'operator',
            is_superuser: false,
          })
        )
      );
    });

    it('can() returns true for allowed permissions', () => {
      const { result } = renderHook(() => usePermissions());
      expect(result.current.can('work_orders:view')).toBe(true);
      expect(result.current.can('parts:view')).toBe(true);
    });

    it('can() returns false for disallowed permissions', () => {
      const { result } = renderHook(() => usePermissions());
      expect(result.current.can('users:create')).toBe(false);
      expect(result.current.can('parts:delete')).toBe(false);
    });

    it('canAny() returns true when at least one permission matches', () => {
      const { result } = renderHook(() => usePermissions());
      expect(result.current.canAny(['work_orders:view', 'users:create'])).toBe(true);
    });

    it('canAny() returns false when no permissions match', () => {
      const { result } = renderHook(() => usePermissions());
      expect(result.current.canAny(['users:create', 'admin:settings'])).toBe(false);
    });

    it('canAll() returns false when missing any permission', () => {
      const { result } = renderHook(() => usePermissions());
      expect(result.current.canAll(['work_orders:view', 'users:create'])).toBe(false);
    });

    it('isAdmin returns false', () => {
      const { result } = renderHook(() => usePermissions());
      expect(result.current.isAdmin).toBe(false);
    });

    it('isSuperuser returns false', () => {
      const { result } = renderHook(() => usePermissions());
      expect(result.current.isSuperuser).toBe(false);
    });

    it('role is operator', () => {
      const { result } = renderHook(() => usePermissions());
      expect(result.current.role).toBe('operator');
    });
  });

  describe('with manager user', () => {
    beforeEach(() => {
      mockUseAuth.mockReturnValue(
        createMockAuth(
          createMockUser({
            id: 3,
            email: 'manager@werco.com',
            first_name: 'Manager',
            last_name: 'User',
            role: 'manager',
            is_superuser: false,
          })
        )
      );
    });

    it('has management permissions', () => {
      const { result } = renderHook(() => usePermissions());
      expect(result.current.can('parts:create')).toBe(true);
      expect(result.current.can('work_orders:create')).toBe(true);
      expect(result.current.can('users:view')).toBe(true);
    });

    it('isAdmin returns false (manager is not admin)', () => {
      const { result } = renderHook(() => usePermissions());
      expect(result.current.isAdmin).toBe(false);
    });
  });

  describe('with no user (unauthenticated)', () => {
    beforeEach(() => {
      mockUseAuth.mockReturnValue(createMockAuth(null));
    });

    it('can() returns false for all permissions', () => {
      const { result } = renderHook(() => usePermissions());
      expect(result.current.can('parts:view')).toBe(false);
      expect(result.current.can('work_orders:view')).toBe(false);
    });

    it('canAny() returns false', () => {
      const { result } = renderHook(() => usePermissions());
      expect(result.current.canAny(['parts:view', 'work_orders:view'])).toBe(false);
    });

    it('canAll() returns false', () => {
      const { result } = renderHook(() => usePermissions());
      expect(result.current.canAll(['parts:view'])).toBe(false);
    });

    it('isAdmin returns false', () => {
      const { result } = renderHook(() => usePermissions());
      expect(result.current.isAdmin).toBe(false);
    });

    it('isSuperuser returns false', () => {
      const { result } = renderHook(() => usePermissions());
      expect(result.current.isSuperuser).toBe(false);
    });

    it('role is undefined', () => {
      const { result } = renderHook(() => usePermissions());
      expect(result.current.role).toBeUndefined();
    });
  });

  describe('with quality user', () => {
    beforeEach(() => {
      mockUseAuth.mockReturnValue(
        createMockAuth(
          createMockUser({
            id: 4,
            email: 'quality@werco.com',
            first_name: 'Quality',
            last_name: 'User',
            role: 'quality',
            is_superuser: false,
          })
        )
      );
    });

    it('has quality-specific permissions', () => {
      const { result } = renderHook(() => usePermissions());
      expect(result.current.can('quality:view')).toBe(true);
      expect(result.current.can('quality:inspect')).toBe(true);
      expect(result.current.can('quality:approve')).toBe(true);
    });

    it('lacks admin permissions', () => {
      const { result } = renderHook(() => usePermissions());
      expect(result.current.can('users:create')).toBe(false);
      expect(result.current.can('admin:settings')).toBe(false);
    });
  });

  describe('with viewer user', () => {
    beforeEach(() => {
      mockUseAuth.mockReturnValue(
        createMockAuth(
          createMockUser({
            id: 5,
            email: 'viewer@werco.com',
            first_name: 'Viewer',
            last_name: 'User',
            role: 'viewer',
            is_superuser: false,
          })
        )
      );
    });

    it('has view-only permissions', () => {
      const { result } = renderHook(() => usePermissions());
      expect(result.current.can('parts:view')).toBe(true);
      expect(result.current.can('work_orders:view')).toBe(true);
    });

    it('cannot create, edit, or delete', () => {
      const { result } = renderHook(() => usePermissions());
      expect(result.current.can('parts:create')).toBe(false);
      expect(result.current.can('parts:edit')).toBe(false);
      expect(result.current.can('parts:delete')).toBe(false);
    });
  });

  describe('engineeringAuthorized (per-user Engineering grant)', () => {
    const operator = (extra: Partial<User>): User => ({
      ...createMockUser({
        id: 6,
        email: 'operator@example.test',
        first_name: 'Op',
        last_name: 'Erator',
        role: 'operator',
        is_superuser: false,
      }),
      ...extra,
    });

    it('is true only for an exact true grant on an active account', () => {
      mockUseAuth.mockReturnValue(createMockAuth(operator({ engineering_authorized: true })));
      expect(renderHook(() => usePermissions()).result.current.engineeringAuthorized).toBe(true);
    });

    it('is false without the grant, and the grant does not change the role permissions', () => {
      mockUseAuth.mockReturnValue(createMockAuth(operator({ engineering_authorized: false })));
      expect(renderHook(() => usePermissions()).result.current.engineeringAuthorized).toBe(false);
      mockUseAuth.mockReturnValue(createMockAuth(operator({})));
      expect(renderHook(() => usePermissions()).result.current.engineeringAuthorized).toBe(false);
      mockUseAuth.mockReturnValue(createMockAuth(operator({ engineering_authorized: true })));
      const { result } = renderHook(() => usePermissions());
      expect(result.current.can('users:create')).toBe(false);
      expect(result.current.isAdmin).toBe(false);
    });

    it('is false for a deactivated grantee', () => {
      mockUseAuth.mockReturnValue(createMockAuth(operator({ engineering_authorized: true, is_active: false })));
      expect(renderHook(() => usePermissions()).result.current.engineeringAuthorized).toBe(false);
    });

    it('is false when signed out', () => {
      mockUseAuth.mockReturnValue(createMockAuth(null));
      expect(renderHook(() => usePermissions()).result.current.engineeringAuthorized).toBe(false);
    });
  });
});
