import React, { useEffect, useState, useCallback, useMemo } from 'react';
import api from '../services/api';
import { UserRole } from '../types';
import { useSearchParams } from 'react-router-dom';
import { useAuth } from '../context/AuthContext';
import { usePermissions } from '../hooks/usePermissions';
import { formatCentralDate, toDate } from '../utils/centralTime';
import { displayEmail, isPlaceholderEmail } from '../utils/placeholderEmail';
import {
  PlusIcon,
  PencilIcon,
  KeyIcon,
  LockOpenIcon,
  UserMinusIcon,
  UserPlusIcon,
  ArrowUpTrayIcon,
  CheckCircleIcon,
  ClockIcon,
  IdentificationIcon,
  LockClosedIcon,
  UsersIcon,
} from '@heroicons/react/24/outline';
import { Modal } from '../components/ui/Modal';
import { PageHeader } from '../components/ui/PageHeader';
import {
  useToast,
  DataTable,
  DataTableColumn,
  MobileDataCard,
  FormField,
  StatusBadge,
} from '../components/ui';
import useUnsavedChanges from '../hooks/useUnsavedChanges';
import { importTimeoutMessage } from '../utils/apiError';
import FloorPinDialog, {
  FloorPinCell,
  floorPinManageRefusal,
  floorPinStatus,
  isFloorPinLocked,
} from '../components/users/FloorPinDialog';
import ExportAuthorizationDialog, { ExportAuthorizationCell } from '../components/users/ExportAuthorizationDialog';
import EngineeringAuthorizationDialog, {
  EngineeringAuthorizationCell,
} from '../components/users/EngineeringAuthorizationDialog';
import { FALLBACK_DEPARTMENTS, type UserDepartments } from '../types/userDepartments';

interface UserData {
  id: number;
  version?: number;
  email: string;
  employee_id: string;
  first_name: string;
  last_name: string;
  role: UserRole;
  department?: string;
  phone?: string;
  is_active: boolean;
  created_at: string;
  last_login?: string;
  locked_until?: string | null;
  is_superuser?: boolean;
  // Floor PIN (Employee ID sign-in second factor) — state only, never the PIN.
  has_floor_pin?: boolean;
  floor_pin_set_at?: string | null;
  floor_pin_locked_until?: string | null;
  floor_pin_reset_required?: boolean;
  // Export authorization (the only way to open an export-controlled document).
  export_authorized?: boolean;
  export_authorized_at?: string | null;
  export_authorized_by?: number | null;
  engineering_authorized?: boolean;
  engineering_authorized_at?: string | null;
  engineering_authorized_by?: number | null;
}

// Floor PINs are managed by Admin AND Manager (PUT/DELETE /users/{id}/floor-pin, POST
// .../unlock), unlike every other user write here (Admin only) — a Manager only for
// Operator / Supervisor / Shipping / Viewer accounts (`floorPinManageRefusal` per row).
// Platform principals pass the server's role gate too.
const FLOOR_PIN_MANAGER_ROLES: ReadonlySet<UserRole> = new Set<UserRole>(['admin', 'manager', 'platform_admin']);

const floorPinLabel = (user: UserData): string => floorPinStatus(user).label;

// A user is locked out of login while locked_until sits in the future (5 failed
// attempts -> 30-min lock). toDate parses the UTC ISO string (and treats any
// zone-less legacy value as UTC).
const isLockedOut = (user: UserData): boolean => {
  if (!user.locked_until) return false;
  const lockedUntil = toDate(user.locked_until);
  return !!lockedUntil && lockedUntil.getTime() > Date.now();
};

interface UserCsvImportError {
  row: number;
  employee_id?: string;
  email?: string;
  reason: string;
}

interface UserCsvImportResult {
  total_rows: number;
  created_count: number;
  skipped_count: number;
  created_ids: number[];
  errors: UserCsvImportError[];
}

const roleColors: Record<UserRole, string> = {
  platform_admin: 'bg-slate-800/50 text-slate-200',
  admin: 'bg-slate-800/50 text-slate-200',
  manager: 'bg-slate-800/50 text-slate-200',
  supervisor: 'bg-slate-800/50 text-slate-200',
  operator: 'bg-slate-800/50 text-slate-200',
  quality: 'bg-slate-800/50 text-slate-200',
  shipping: 'bg-slate-800/50 text-slate-200',
  viewer: 'bg-slate-800/50 text-slate-200',
};

const roleLabels: Record<UserRole, string> = {
  platform_admin: 'Platform Admin',
  admin: 'Administrator',
  manager: 'Manager',
  supervisor: 'Supervisor',
  operator: 'Operator',
  quality: 'Quality',
  shipping: 'Shipping',
  viewer: 'View Only',
};

// Must mirror validate_password_strength in backend/app/schemas/user.py.
const passwordRequirements = [
  'At least 12 characters — longer is better',
  'A passphrase of a few words works well and is easier to remember',
  'No common words or patterns like password, admin, welcome, or werco',
];

const approvableRoles: UserRole[] = ['operator', 'supervisor', 'quality', 'shipping', 'manager', 'admin', 'viewer'];

/** Short numeric Employee IDs pad to four digits, matching kiosk Employee ID sign-in. */
function kioskCreateEmployeeId(value: string): string {
  const trimmed = value.trim();
  return /^\d{1,4}$/.test(trimmed) ? trimmed.padStart(4, '0') : trimmed;
}

const EMPTY_FORM = {
  email: '',
  employee_id: '',
  first_name: '',
  last_name: '',
  password: '',
  role: 'operator' as UserRole,
  department: '',
  phone: '',
};

type HireMode = 'invite' | 'badge' | 'password';

type UserFormData = typeof EMPTY_FORM;

const getApiErrorMessage = (err: any, fallback: string) => {
  const detail = err.response?.data?.detail;
  if (Array.isArray(detail)) {
    return detail
      .map((item) => {
        const path = Array.isArray(item.loc) ? item.loc.filter((part: string) => part !== 'body').join('.') : '';
        return path ? `${path}: ${item.msg}` : item.msg;
      })
      .join('\n');
  }
  return detail || fallback;
};

export default function Users() {
  const [searchParams, setSearchParams] = useSearchParams();
  const { user: currentUser } = useAuth();
  // Badge printing (and all user write-actions) are admin-only in the UI: canManageUsers
  // now resolves to admin/platform_admin only, since manager holds users:view (read-only
  // list) but no users:create/edit. Managers keep the read-only list; the Print Badges
  // button, selection column, and row actions all mirror canManageUsers. (The badge data
  // source GET /users still permits MANAGER server-side — the UI gate is just stricter.)
  const { canManageUsers } = usePermissions();
  const { showToast } = useToast();
  const approvalMode = searchParams.get('approvals') === 'pending';
  const canApproveUsers =
    currentUser?.role === 'admin' || currentUser?.role === 'platform_admin' || currentUser?.is_superuser === true;
  const canManageFloorPins =
    currentUser?.is_superuser === true || (!!currentUser?.role && FLOOR_PIN_MANAGER_ROLES.has(currentUser.role));
  // The user whose floor PIN dialog is open (null = closed). Held by id and read from
  // the loaded list, so a reload (after an unlock, which keeps the dialog open) shows
  // the server's new state rather than the snapshot the dialog opened with.
  const [floorPinUserId, setFloorPinUserId] = useState<number | null>(null);
  // The user whose export-authorization dialog is open (null = closed). Admin only, like every
  // other write here (PUT /users/{id}/export-authorization is require_role([ADMIN])).
  const [exportAuthUser, setExportAuthUser] = useState<UserData | null>(null);
  // The user whose engineering-authorization dialog is open (null = closed). Admin only
  // (PUT /users/{id}/engineering-authorization is require_role([ADMIN])).
  const [engineeringAuthUser, setEngineeringAuthUser] = useState<UserData | null>(null);
  const [users, setUsers] = useState<UserData[]>([]);
  const floorPinUser = floorPinUserId == null ? null : (users.find((u) => u.id === floorPinUserId) ?? null);
  // Floor PINs locked after repeated wrong PINs, listed above the table. The `floor_pin.lockout`
  // notification (Admins, on a lock of 24 h or more) links here record-less (`/users`), so this
  // is where the person it is about has to be findable without scanning the whole list.
  const lockedFloorPinUsers = useMemo(
    () => (canManageFloorPins ? users.filter((u) => isFloorPinLocked(u)) : []),
    [users, canManageFloorPins]
  );
  const [pendingUsers, setPendingUsers] = useState<UserData[]>([]);
  const [loading, setLoading] = useState(true);
  const [loadError, setLoadError] = useState(false);
  const [showInactive, setShowInactive] = useState(false);
  const [showModal, setShowModal] = useState(false);
  const [hireMode, setHireMode] = useState<HireMode>('invite');
  const [inviteUrl, setInviteUrl] = useState<string | null>(null);
  const [showPasswordModal, setShowPasswordModal] = useState(false);
  const [showImportModal, setShowImportModal] = useState(false);
  const [editingUser, setEditingUser] = useState<UserData | null>(null);
  const [selectedUserId, setSelectedUserId] = useState<number | null>(null);
  const [importFile, setImportFile] = useState<File | null>(null);
  const [importDefaultPassword, setImportDefaultPassword] = useState('');
  const [importing, setImporting] = useState(false);
  const [importResult, setImportResult] = useState<UserCsvImportResult | null>(null);
  const [approvalRoles, setApprovalRoles] = useState<Record<number, UserRole>>({});
  // Department picked on each pending-approval row ('' = keep what the person registered with).
  const [approvalDepartments, setApprovalDepartments] = useState<Record<number, string>>({});
  // The Department pick list + users whose stored value is not on it (GET /users/departments,
  // Admin only — the same gate as every user write here).
  const [departmentInfo, setDepartmentInfo] = useState<UserDepartments | null>(null);
  const departmentOptions = departmentInfo?.departments ?? FALLBACK_DEPARTMENTS;
  const [approvingUserIds, setApprovingUserIds] = useState<Record<number, boolean>>({});
  // A0.4: selection for the badge print sheet.
  const [selectedUserIds, setSelectedUserIds] = useState<number[]>([]);

  const [formData, setFormData] = useState<UserFormData>(EMPTY_FORM);
  // Snapshot of the values the Add/Edit form opened with, so an untouched form
  // (create or edit) is never considered dirty. Mirrors formData on open/edit.
  const [initialFormData, setInitialFormData] = useState<UserFormData>(EMPTY_FORM);

  const [newPassword, setNewPassword] = useState('');

  // Unsaved-changes guard for the Add/Edit User modal: prompts on
  // refresh/tab-close while dirty, and gates the Cancel/backdrop close.
  const isFormDirty = useMemo(
    () => showModal && JSON.stringify(formData) !== JSON.stringify(initialFormData),
    [showModal, formData, initialFormData]
  );
  const { confirmDiscard } = useUnsavedChanges(isFormDirty);

  // A0.4: badge-print selection backed by DataTable's selection prop (Set-based).
  const selectedKeySet = React.useMemo(() => new Set<number>(selectedUserIds), [selectedUserIds]);

  // Who granted an export authorization, by name when the granter is in the loaded list.
  const grantorName = React.useCallback(
    (userId: number) => {
      const grantor = users.find((u) => u.id === userId);
      return grantor ? `${grantor.first_name} ${grantor.last_name}` : undefined;
    },
    [users]
  );

  const userColumns: Array<DataTableColumn<UserData>> = React.useMemo(() => {
    const cols: Array<DataTableColumn<UserData>> = [
      {
        key: 'employee',
        header: 'Employee',
        sortable: true,
        accessor: (u) => `${u.last_name} ${u.first_name}`,
        csv: (u) => `${u.first_name} ${u.last_name}`,
        render: (u) => (
          <div>
            <div className="font-medium">{u.first_name} {u.last_name}</div>
            <div className="text-sm text-slate-400">ID: {u.employee_id}</div>
          </div>
        ),
      },
      {
        key: 'email',
        header: 'Email',
        sortable: true,
        accessor: (u) => (isPlaceholderEmail(u.email) ? '' : u.email),
        render: (u) =>
          isPlaceholderEmail(u.email) ? <span className="text-slate-500">No email</span> : u.email,
      },
      {
        key: 'role',
        header: 'Role',
        sortable: true,
        accessor: (u) => roleLabels[u.role],
        render: (u) => (
          <span className={`inline-flex px-2 py-1 rounded text-xs font-medium ${roleColors[u.role]}`}>
            {roleLabels[u.role]}
          </span>
        ),
      },
      {
        key: 'department',
        header: 'Department',
        sortable: true,
        accessor: (u) => u.department || '',
        render: (u) => u.department || '-',
      },
      {
        key: 'status',
        header: 'Status',
        sortable: true,
        accessor: (u) => (u.is_active ? 'Active' : 'Inactive'),
        render: (u) => (
          <div className="flex items-center gap-1.5">
            <span className={`inline-flex px-2 py-1 rounded text-xs font-medium ${
              u.is_active ? 'bg-green-500/20 text-emerald-300' : 'bg-slate-800/50 text-slate-400'
            }`}>
              {u.is_active ? 'Active' : 'Inactive'}
            </span>
            {isLockedOut(u) && <StatusBadge status="locked" />}
          </div>
        ),
      },
    ];

    if (canManageFloorPins) {
      cols.push({
        key: 'floor_pin',
        header: 'Floor PIN',
        sortable: true,
        accessor: floorPinLabel,
        render: (u) => (
          <FloorPinCell
            user={u}
            onManage={() => setFloorPinUserId(u.id)}
            manageRefusal={floorPinManageRefusal(currentUser, u)}
          />
        ),
      });
    }

    if (canManageUsers) {
      cols.push({
        key: 'export_authorized',
        header: 'Export-authorized',
        sortable: true,
        accessor: (u) => (u.export_authorized ? 'Authorized' : 'Not authorized'),
        render: (u) => (
          <ExportAuthorizationCell user={u} grantorName={grantorName} onManage={() => setExportAuthUser(u)} />
        ),
      });
      cols.push({
        key: 'engineering_authorized',
        header: 'Engineering',
        sortable: true,
        accessor: (u) => (u.engineering_authorized ? 'Granted' : 'Not granted'),
        render: (u) => (
          <EngineeringAuthorizationCell user={u} grantorName={grantorName} onManage={() => setEngineeringAuthUser(u)} />
        ),
      });
    }

    // User provisioning is Admin-only on the backend (every write in users.py is
    // require_role([ADMIN])). Only surface the row write-actions to viewers who can
    // actually perform them; managers keep the read-only list (users:view).
    if (canManageUsers) {
      cols.push({
        key: 'actions',
        header: 'Actions',
        align: 'center',
        render: (u) => (
          <div
            className="flex justify-center gap-2"
            role="presentation"
            onClick={(e) => e.stopPropagation()}
            onKeyDown={(e) => e.stopPropagation()}
          >
            <button
              onClick={() => handleEdit(u)}
              className="text-slate-200 hover:text-white"
              title="Edit"
              aria-label="Edit user"
            >
              <PencilIcon className="h-5 w-5" aria-hidden="true" />
            </button>
            <button
              onClick={() => openPasswordReset(u.id)}
              className="text-slate-200 hover:text-blue-300"
              title="Reset Password"
              aria-label="Reset Password"
            >
              <KeyIcon className="h-5 w-5" aria-hidden="true" />
            </button>
            {isLockedOut(u) && (
              <button
                onClick={() => handleUnlock(u)}
                className="text-slate-200 hover:text-amber-300"
                title="Unlock"
                aria-label="Unlock user"
              >
                <LockOpenIcon className="h-5 w-5" aria-hidden="true" />
              </button>
            )}
            <button
              onClick={() => handleToggleActive(u)}
              className={u.is_active ? 'text-slate-200 hover:text-red-300' : 'text-slate-200 hover:text-green-300'}
              title={u.is_active ? 'Deactivate' : 'Activate'}
              aria-label={u.is_active ? 'Deactivate user' : 'Activate user'}
            >
              {u.is_active ? (
                <UserMinusIcon className="h-5 w-5" aria-hidden="true" />
              ) : (
                <UserPlusIcon className="h-5 w-5" aria-hidden="true" />
              )}
            </button>
          </div>
        ),
      });
    }

    return cols;
  }, [canManageUsers, canManageFloorPins, currentUser, grantorName]);

  const loadUsers = useCallback(async () => {
    setLoadError(false);
    try {
      const [userList, pendingApprovals] = await Promise.all([
        api.getUsers(showInactive || approvalMode),
        canApproveUsers ? api.getPendingUserApprovals() : Promise.resolve([]),
      ]);
      setUsers(userList);
      setPendingUsers(pendingApprovals);
      // Prune badge selections that no longer correspond to a visible user, so a
      // refetch (filter change, approval, deactivation) cannot leave stale ids
      // selected for printing.
      setSelectedUserIds((current) => current.filter((id) => userList.some((u: UserData) => u.id === id)));
    } catch (err) {
      console.error('Failed to load users:', err);
      setLoadError(true);
    } finally {
      setLoading(false);
    }
  }, [approvalMode, canApproveUsers, showInactive]);

  useEffect(() => {
    loadUsers();
  }, [loadUsers]);

  const loadDepartments = useCallback(async () => {
    if (!canApproveUsers) return;
    try {
      setDepartmentInfo(await api.getUserDepartments());
    } catch (err) {
      // The form falls back to the shipped list; the correction panel just stays hidden.
      console.error('Failed to load departments:', err);
    }
  }, [canApproveUsers]);

  useEffect(() => {
    void loadDepartments();
  }, [loadDepartments]);

  useEffect(() => {
    if (approvalMode) {
      setShowInactive(true);
    }
  }, [approvalMode]);

  useEffect(() => {
    setApprovalDepartments((current) => {
      const next = { ...current };
      pendingUsers.forEach((user) => {
        if (next[user.id] === undefined) {
          next[user.id] = user.department && departmentOptions.includes(user.department) ? user.department : '';
        }
      });
      return next;
    });
  }, [pendingUsers, departmentOptions]);

  useEffect(() => {
    setApprovalRoles((current) => {
      const next = { ...current };
      pendingUsers.forEach((user) => {
        if (!next[user.id]) {
          next[user.id] = 'operator';
        }
      });
      return next;
    });
  }, [pendingUsers]);

  const handleSubmit = async (e: React.FormEvent) => {
    e.preventDefault();
    try {
      if (editingUser) {
        // eslint-disable-next-line @typescript-eslint/no-unused-vars
        const { password: _password, employee_id: _employee_id, email, ...updateData } = formData;
        await api.updateUser(editingUser.id, {
          ...updateData,
          // Blank means "leave it as it is" -- an Employee ID kiosk account keeps its placeholder.
          ...(email.trim() ? { email: email.trim() } : {}),
          version: editingUser.version ?? 0,
        });
      } else {
        const { email, password, ...createData } = formData;
        const created = await api.createUser({
          ...createData,
          employee_id:
            hireMode === 'badge' ? kioskCreateEmployeeId(createData.employee_id) : createData.employee_id.trim(),
          role: hireMode === 'badge' ? 'operator' : createData.role,
          ...(hireMode === 'badge' ? {} : email.trim() ? { email: email.trim() } : {}),
          ...(hireMode === 'password' && password ? { password } : {}),
          ...(hireMode === 'invite' ? { invite: true, email: email.trim() } : {}),
        });
        if (created?.invite_url) {
          const url = String(created.invite_url);
          setInviteUrl(url.startsWith('http') ? url : `${window.location.origin}${url}`);
          loadUsers();
          void loadDepartments();
          return;
        }
      }
      setShowModal(false);
      resetForm();
      loadUsers();
      void loadDepartments();
    } catch (err: any) {
      showToast('error', getApiErrorMessage(err, 'Failed to save user'));
    }
  };

  const handleResetPassword = async (e: React.FormEvent) => {
    e.preventDefault();
    if (!selectedUserId) return;
    try {
      await api.resetUserPassword(selectedUserId, newPassword);
      showToast('success', 'Password reset successfully');
      setShowPasswordModal(false);
      setNewPassword('');
      setSelectedUserId(null);
    } catch (err: any) {
      showToast('error', getApiErrorMessage(err, 'Failed to reset password'));
    }
  };

  const handleToggleActive = async (user: UserData) => {
    try {
      if (user.is_active) {
        await api.deactivateUser(user.id);
      } else {
        await api.activateUser(user.id);
      }
      loadUsers();
    } catch (err: any) {
      showToast('error', getApiErrorMessage(err, 'Failed to update user status'));
    }
  };

  // Non-optimistic on purpose: the lock state only clears when the server says
  // so — reflect the reload, never a presumed success.
  const handleUnlock = async (user: UserData) => {
    try {
      await api.unlockUser(user.id);
      showToast('success', `Unlocked ${user.first_name} ${user.last_name}`);
      await loadUsers();
    } catch (err: any) {
      showToast('error', getApiErrorMessage(err, 'Failed to unlock user'));
    }
  };

  const handleApproveUser = async (user: UserData) => {
    setApprovingUserIds((current) => ({ ...current, [user.id]: true }));
    try {
      await api.approveUser(user.id, {
        role: approvalRoles[user.id] || 'operator',
        // Blank keeps what the person registered with (the server leaves it untouched).
        department: approvalDepartments[user.id] || undefined,
      });
      await loadUsers();
      void loadDepartments();
    } catch (err: any) {
      showToast('error', getApiErrorMessage(err, 'Failed to approve user'));
    } finally {
      setApprovingUserIds((current) => {
        const next = { ...current };
        delete next[user.id];
        return next;
      });
    }
  };

  const handleEdit = (user: UserData) => {
    setEditingUser(user);
    const editValues: UserFormData = {
      email: isPlaceholderEmail(user.email) ? '' : user.email,
      employee_id: user.employee_id,
      first_name: user.first_name,
      last_name: user.last_name,
      password: '',
      role: user.role,
      department: user.department || '',
      phone: user.phone || '',
    };
    setFormData(editValues);
    setInitialFormData(editValues);
    setShowModal(true);
  };

  useEffect(() => {
    const requestedId = Number(searchParams.get('id') || 0);
    if (!requestedId || users.length === 0 || editingUser?.id === requestedId) return;
    const requestedUser = users.find(user => user.id === requestedId);
    if (requestedUser) handleEdit(requestedUser);
  }, [users, searchParams, editingUser?.id]);

  useEffect(() => {
    if (searchParams.get('add') !== 'person' || !canManageUsers) return;
    const presetParam = searchParams.get('preset');
    const preset = presetParam === 'badge' || presetParam === 'employee-id' ? 'badge' : 'invite';
    openAddPerson(preset);
    // Open once from the deep link; resetForm clears the params.
  }, [searchParams, canManageUsers]);

  const openPasswordReset = (userId: number) => {
    setSelectedUserId(userId);
    setNewPassword('');
    setShowPasswordModal(true);
  };

  // A0.4 badge printing
  const toggleBadgeSelection = (userId: number) => {
    setSelectedUserIds((current) =>
      current.includes(userId) ? current.filter((id) => id !== userId) : [...current, userId]
    );
  };

  const handlePrintBadges = () => {
    if (selectedUserIds.length === 0) return;
    window.open(`/print/badges?user_ids=${selectedUserIds.join(',')}`, '_blank');
  };

  const handleImportCsv = async (e: React.FormEvent) => {
    e.preventDefault();
    if (!importFile) {
      showToast('error', 'Please choose a CSV file');
      return;
    }

    setImporting(true);
    try {
      const result = await api.importUsersCsv(importFile, importDefaultPassword);
      setImportResult(result);
      setShowImportModal(false);
      setImportFile(null);
      setImportDefaultPassword('');
      if (result.created_count > 0) {
        await loadUsers();
        void loadDepartments();
      }
    } catch (err: any) {
      // This modal commits directly (no dry run), so an Axios timeout means the server
      // may still be importing — translate it before falling back to the generic handler.
      showToast('error', importTimeoutMessage(err, 'commit') ?? getApiErrorMessage(err, 'Failed to import CSV'));
    } finally {
      setImporting(false);
    }
  };

  const resetForm = () => {
    setEditingUser(null);
    setInviteUrl(null);
    setHireMode('invite');
    const nextParams = new URLSearchParams(searchParams);
    nextParams.delete('id');
    nextParams.delete('add');
    nextParams.delete('preset');
    setSearchParams(nextParams, { replace: true });
    setFormData(EMPTY_FORM);
    setInitialFormData(EMPTY_FORM);
  };

  const openAddPerson = (preset: HireMode = 'invite') => {
    resetForm();
    setHireMode(preset);
    if (preset === 'badge') {
      const badgeForm = { ...EMPTY_FORM, role: 'operator' as UserRole };
      setFormData(badgeForm);
      setInitialFormData(badgeForm);
    }
    setShowModal(true);
  };

  // Gate the Add/Edit modal's Cancel/backdrop close behind the dirty-confirm.
  // The successful-submit path calls setShowModal(false)/resetForm() directly,
  // so saving never triggers the discard prompt.
  const requestCloseModal = () => {
    if (!confirmDiscard()) return;
    setShowModal(false);
    resetForm();
  };

  return (
    <div className="space-y-4">
      <PageHeader
        title="User Management"
        description={
          pendingUsers.length > 0 ? (
            <span className="text-fd-amber">
              {pendingUsers.length} account{pendingUsers.length === 1 ? '' : 's'} awaiting approval
            </span>
          ) : undefined
        }
        actions={
          <>
            {pendingUsers.length > 0 && (
              <button
                onClick={() => {
                  const nextParams = new URLSearchParams(searchParams);
                  nextParams.set('approvals', 'pending');
                  setSearchParams(nextParams, { replace: true });
                  setShowInactive(true);
                }}
                className="btn-secondary flex items-center"
              >
                <ClockIcon className="h-5 w-5 mr-2 text-fd-amber" />
                Pending ({pendingUsers.length})
              </button>
            )}
            {canManageUsers && (
              <div className="flex flex-col items-start gap-1">
                <button
                  onClick={handlePrintBadges}
                  className="btn-secondary flex items-center !text-slate-100 !border-slate-400 disabled:!text-slate-400"
                  disabled={selectedUserIds.length === 0}
                  title={selectedUserIds.length === 0 ? 'Select users below to print badges' : 'Print badges for selected users'}
                >
                  <IdentificationIcon className="h-5 w-5 mr-2" />
                  Print Badges{selectedUserIds.length > 0 ? ` (${selectedUserIds.length})` : ''}
                </button>
                {selectedUserIds.length === 0 && <span className="text-xs text-fd-mute">Select users to print badges</span>}
              </div>
            )}
            {canManageUsers && (
              <button
                onClick={() => setShowImportModal(true)}
                className="btn-secondary flex items-center"
              >
                <ArrowUpTrayIcon className="h-5 w-5 mr-2" />
                Import CSV
              </button>
            )}
            {canManageUsers && (
              <button
                onClick={() => openAddPerson('invite')}
                className="btn-primary flex items-center"
              >
                <PlusIcon className="h-5 w-5 mr-2" />
                Add Person
              </button>
            )}
          </>
        }
      />

      <div className="flex items-center">
        <label className="flex items-center cursor-pointer">
          <input
            type="checkbox"
            checked={showInactive}
            onChange={(e) => setShowInactive(e.target.checked)}
            className="mr-2 rounded border-slate-600"
            aria-label="Show inactive users"
          />
          <span className="text-sm text-slate-300">Show inactive users</span>
        </label>
      </div>

      {importResult && (
        <div className="card">
          <div className="flex flex-wrap items-center gap-x-6 gap-y-2">
            <div className="text-sm text-slate-300">
              Imported rows: <span className="font-semibold">{importResult.total_rows}</span>
            </div>
            <div className="text-sm text-emerald-400">
              Created: <span className="font-semibold">{importResult.created_count}</span>
            </div>
            <div className="text-sm text-amber-400">
              Skipped: <span className="font-semibold">{importResult.skipped_count}</span>
            </div>
          </div>
          {importResult.errors.length > 0 && (
            <div className="mt-3 border-t border-slate-700 pt-3">
              <p className="text-sm font-medium text-white mb-2">Import issues</p>
              <ul className="space-y-1 text-sm text-slate-300 max-h-40 overflow-auto">
                {importResult.errors.map((error, idx) => (
                  <li key={`${error.row}-${idx}`}>
                    Row {error.row}: {error.reason}
                    {error.employee_id ? ` (employee_id: ${error.employee_id})` : ''}
                    {error.email ? ` (email: ${error.email})` : ''}
                  </li>
                ))}
              </ul>
            </div>
          )}
        </div>
      )}

      {pendingUsers.length > 0 && (
        <div className="card border-amber-500/30 bg-amber-500/5">
          <div className="card-header">
            <div>
              <h2 className="card-title flex items-center gap-2">
                <ClockIcon className="h-5 w-5 text-amber-300" />
                Pending Account Approvals
              </h2>
              <p className="card-subtitle">New self-registered accounts are inactive until an admin approves them.</p>
            </div>
          </div>
          <div className="mt-4 grid gap-3">
            {pendingUsers.map((user) => (
              <div
                key={user.id}
                className="grid gap-3 rounded-[4px] border border-slate-700 bg-[#101722] p-4 lg:grid-cols-[minmax(0,1fr)_180px_180px_120px] lg:items-center"
              >
                <div className="min-w-0">
                  <div className="font-medium text-white">{user.first_name} {user.last_name}</div>
                  <div className="mt-1 flex flex-wrap gap-x-4 gap-y-1 text-sm text-slate-400">
                    <span>{displayEmail(user.email)}</span>
                    <span>ID: {user.employee_id}</span>
                    <span>Requested {formatCentralDate(user.created_at)}</span>
                    {user.department && !departmentOptions.includes(user.department) && (
                      <span className="text-amber-300">Registered department “{user.department}” is not on the list</span>
                    )}
                  </div>
                </div>
                <select
                  value={approvalRoles[user.id] || 'operator'}
                  onChange={(e) =>
                    setApprovalRoles((current) => ({
                      ...current,
                      [user.id]: e.target.value as UserRole,
                    }))
                  }
                  className="input h-10"
                  aria-label={`Approval role for ${user.first_name} ${user.last_name}`}
                >
                  {approvableRoles.map((role) => (
                    <option key={role} value={role}>{roleLabels[role]}</option>
                  ))}
                </select>
                <select
                  value={approvalDepartments[user.id] ?? ''}
                  onChange={(e) =>
                    setApprovalDepartments((current) => ({
                      ...current,
                      [user.id]: e.target.value,
                    }))
                  }
                  className="input h-10"
                  aria-label={`Approval department for ${user.first_name} ${user.last_name}`}
                >
                  <option value="">{user.department ? 'Keep registered department' : 'No department'}</option>
                  {departmentOptions.map((department) => (
                    <option key={department} value={department}>{department}</option>
                  ))}
                </select>
                <button
                  onClick={() => handleApproveUser(user)}
                  className="btn-primary h-10 justify-center"
                  disabled={!!approvingUserIds[user.id]}
                >
                  <CheckCircleIcon className="h-5 w-5 mr-2" />
                  {approvingUserIds[user.id] ? 'Approving' : 'Approve'}
                </button>
              </div>
            ))}
          </div>
        </div>
      )}

      {lockedFloorPinUsers.length > 0 && (
        <section
          aria-label="Locked floor PINs"
          className="card border-amber-500/30 bg-amber-500/5"
          data-testid="locked-floor-pins"
        >
          <h2 className="card-title flex items-center gap-2">
            <LockClosedIcon className="h-5 w-5 text-amber-300" aria-hidden="true" />
            {lockedFloorPinUsers.length === 1
              ? '1 floor PIN is locked after repeated wrong PINs'
              : `${lockedFloorPinUsers.length} floor PINs are locked after repeated wrong PINs`}
          </h2>
          <p className="card-subtitle">
            The lock lifts on its own at the time shown. Unlock early if the person needs to sign in — or, if they
            did not make those attempts, set a new PIN.
          </p>
          <ul className="mt-3 grid gap-2">
            {lockedFloorPinUsers.map((u) => (
              <li
                key={u.id}
                className="grid gap-2 rounded-[4px] border border-slate-700 bg-[#101722] px-3 py-2 sm:grid-cols-[minmax(0,1fr)_minmax(0,1.4fr)] sm:items-center"
              >
                <div className="min-w-0">
                  <div className="font-medium text-white">
                    {u.first_name} {u.last_name}
                  </div>
                  <div className="text-xs text-slate-400">ID: {u.employee_id}</div>
                </div>
                <FloorPinCell
                  user={u}
                  onManage={() => setFloorPinUserId(u.id)}
                  manageRefusal={floorPinManageRefusal(currentUser, u)}
                />
              </li>
            ))}
          </ul>
        </section>
      )}

      {canManageUsers && departmentInfo && departmentInfo.unlisted.length > 0 && (
        <section
          aria-label="Departments to correct"
          className="card border-amber-500/30 bg-amber-500/5"
          data-testid="unlisted-departments"
        >
          <h2 className="card-title">
            {departmentInfo.unlisted.length === 1
              ? '1 user has a department that is not on the list'
              : `${departmentInfo.unlisted.length} users have a department that is not on the list`}
          </h2>
          <p className="card-subtitle">
            Department-based alerts match the list exactly, so these people are missed until a listed department is
            picked: {departmentOptions.join(', ')}.
          </p>
          <ul className="mt-3 grid gap-2">
            {departmentInfo.unlisted.map((u) => (
              <li
                key={u.id}
                className="grid gap-2 rounded-[4px] border border-slate-700 bg-[#101722] px-3 py-2 sm:grid-cols-[minmax(0,1fr)_minmax(0,1fr)_auto] sm:items-center"
              >
                <div className="min-w-0">
                  <div className="font-medium text-white">
                    {u.name}
                    {!u.is_active && <span className="ml-2 text-xs text-slate-400">(inactive)</span>}
                  </div>
                  <div className="text-xs text-slate-400">ID: {u.employee_id}</div>
                </div>
                <div className="text-sm text-amber-300 break-words">“{u.department}”</div>
                <button
                  type="button"
                  className="btn-secondary btn-sm"
                  aria-label={`Pick a department for ${u.name}`}
                  onClick={() => {
                    if (!u.is_active) setShowInactive(true);
                    const nextParams = new URLSearchParams(searchParams);
                    nextParams.set('id', String(u.id));
                    setSearchParams(nextParams, { replace: true });
                  }}
                >
                  Pick department
                </button>
              </li>
            ))}
          </ul>
        </section>
      )}

      <DataTable<UserData>
        columns={userColumns}
        data={users}
        rowKey={(u) => u.id}
        loading={loading}
        error={loadError}
        onRetry={loadUsers}
        defaultSort={{ key: 'employee', dir: 'asc' }}
        pageSize={25}
        csvExport={{ filename: 'users' }}
        selection={
          canManageUsers
            ? {
                selectedKeys: selectedKeySet as Set<string | number>,
                onChange: (keys) => setSelectedUserIds(Array.from(keys).map((k) => Number(k))),
              }
            : undefined
        }
        empty={{
          icon: UsersIcon,
          title: 'No users found',
          description: showInactive
            ? 'No users match the current filter.'
            : 'Add a person or import a CSV to get started.',
          action: canManageUsers
            ? { label: 'Add Person', onClick: () => openAddPerson('invite') }
            : undefined,
        }}
        mobileCards={(user) => (
          <MobileDataCard
            key={user.id}
            title={`${user.first_name} ${user.last_name}`}
            subtitle={`ID: ${user.employee_id}`}
            className={!user.is_active ? 'opacity-60' : ''}
            badge={
              <span className={`inline-flex px-2 py-0.5 rounded text-xs font-medium ${roleColors[user.role]}`}>
                {roleLabels[user.role]}
              </span>
            }
            fields={[
              { label: 'Email', value: displayEmail(user.email), fullWidth: true },
              { label: 'Department', value: user.department || '-' },
              {
                label: 'Status',
                value: (
                  <span className="inline-flex items-center gap-1.5">
                    <span className={`inline-flex px-2 py-0.5 rounded text-xs font-medium ${
                      user.is_active ? 'bg-green-500/20 text-emerald-300' : 'bg-slate-800/50 text-slate-400'
                    }`}>
                      {user.is_active ? 'Active' : 'Inactive'}
                    </span>
                    {isLockedOut(user) && <StatusBadge status="locked" />}
                  </span>
                ),
              },
              ...(canManageFloorPins
                ? [
                    {
                      label: 'Floor PIN',
                      fullWidth: true,
                      value: (
                        <FloorPinCell
                          user={user}
                          onManage={() => setFloorPinUserId(user.id)}
                          manageRefusal={floorPinManageRefusal(currentUser, user)}
                        />
                      ),
                    },
                  ]
                : []),
              ...(canManageUsers
                ? [
                    {
                      label: 'Export-authorized',
                      fullWidth: true,
                      value: (
                        <ExportAuthorizationCell
                          user={user}
                          grantorName={grantorName}
                          onManage={() => setExportAuthUser(user)}
                        />
                      ),
                    },
                    {
                      label: 'Engineering',
                      fullWidth: true,
                      value: (
                        <EngineeringAuthorizationCell
                          user={user}
                          grantorName={grantorName}
                          onManage={() => setEngineeringAuthUser(user)}
                        />
                      ),
                    },
                  ]
                : []),
            ]}
            actions={
              <>
                {canManageUsers && (
                  <label className="flex items-center gap-1.5 text-xs text-slate-300 mr-auto cursor-pointer">
                    <input
                      type="checkbox"
                      checked={selectedUserIds.includes(user.id)}
                      onChange={() => toggleBadgeSelection(user.id)}
                      className="rounded border-slate-600"
                      aria-label={`Select ${user.first_name} ${user.last_name} for badge printing`}
                    />
                    Badge
                  </label>
                )}
                {canManageUsers && (
                  <>
                    <button
                      onClick={() => handleEdit(user)}
                      className="text-slate-200 hover:text-white"
                      title="Edit"
                      aria-label="Edit user"
                    >
                      <PencilIcon className="h-5 w-5" aria-hidden="true" />
                    </button>
                    <button
                      onClick={() => openPasswordReset(user.id)}
                      className="text-slate-200 hover:text-blue-300"
                      title="Reset Password"
                      aria-label="Reset Password"
                    >
                      <KeyIcon className="h-5 w-5" aria-hidden="true" />
                    </button>
                    {isLockedOut(user) && (
                      <button
                        onClick={() => handleUnlock(user)}
                        className="text-slate-200 hover:text-amber-300"
                        title="Unlock"
                        aria-label="Unlock user"
                      >
                        <LockOpenIcon className="h-5 w-5" aria-hidden="true" />
                      </button>
                    )}
                    <button
                      onClick={() => handleToggleActive(user)}
                      className={user.is_active ? 'text-slate-200 hover:text-red-300' : 'text-slate-200 hover:text-green-300'}
                      title={user.is_active ? 'Deactivate' : 'Activate'}
                      aria-label={user.is_active ? 'Deactivate user' : 'Activate user'}
                    >
                      {user.is_active ? (
                        <UserMinusIcon className="h-5 w-5" aria-hidden="true" />
                      ) : (
                        <UserPlusIcon className="h-5 w-5" aria-hidden="true" />
                      )}
                    </button>
                  </>
                )}
              </>
            }
          />
        )}
      />

      <FloorPinDialog user={floorPinUser} onClose={() => setFloorPinUserId(null)} onChanged={loadUsers} />

      {canManageUsers && (
        <ExportAuthorizationDialog
          user={exportAuthUser}
          grantorName={grantorName}
          onClose={() => setExportAuthUser(null)}
          onChanged={loadUsers}
        />
      )}

      {canManageUsers && (
        <EngineeringAuthorizationDialog
          user={engineeringAuthUser}
          grantorName={grantorName}
          onClose={() => setEngineeringAuthUser(null)}
          onChanged={loadUsers}
        />
      )}

      {/* Add/Edit User Modal */}
      <Modal
        open={showModal}
        onClose={requestCloseModal}
        size="lg"
        closeOnBackdrop={false}
      >
            <h3 className="text-lg font-semibold mb-4">
              {editingUser ? 'Edit User' : 'Add Person'}
            </h3>
            {!editingUser && inviteUrl && (
              <div className="space-y-3">
                <p className="text-sm text-fd-ink">
                  Copy this invite link and send it to the new person. They set their own password. The link expires in
                  7 days.
                </p>
                <FormField label="Invite link">
                  {(field) => <input {...field} className="input" readOnly value={inviteUrl} />}
                </FormField>
                <div className="flex justify-end gap-3">
                  <button
                    type="button"
                    className="btn-secondary"
                    onClick={() => {
                      void navigator.clipboard?.writeText(inviteUrl);
                      showToast('success', 'Invite link copied');
                    }}
                  >
                    Copy link
                  </button>
                  <button
                    type="button"
                    className="btn-primary"
                    onClick={() => {
                      setShowModal(false);
                      resetForm();
                    }}
                  >
                    Done
                  </button>
                </div>
              </div>
            )}
            {(editingUser || !inviteUrl) && (
            <form onSubmit={handleSubmit} className="space-y-4">
              {!editingUser && (
                <fieldset className="space-y-2">
                  <legend className="text-sm font-medium text-fd-ink">How they start</legend>
                  <label className="flex items-center gap-2 text-sm">
                    <input
                      type="radio"
                      name="hire-mode"
                      checked={hireMode === 'invite'}
                      onChange={() => setHireMode('invite')}
                    />
                    Invite by email — they set their own password
                  </label>
                  <label className="flex items-center gap-2 text-sm">
                    <input
                      type="radio"
                      name="hire-mode"
                      checked={hireMode === 'badge'}
                      onChange={() => {
                        setHireMode('badge');
                        setFormData({ ...formData, role: 'operator', email: '', password: '' });
                      }}
                    />
                    Employee ID only (kiosk)
                  </label>
                  <label className="flex items-center gap-2 text-sm">
                    <input
                      type="radio"
                      name="hire-mode"
                      checked={hireMode === 'password'}
                      onChange={() => setHireMode('password')}
                    />
                    Temporary password — they must change it at first sign-in
                  </label>
                </fieldset>
              )}
              <div className="grid grid-cols-2 gap-4">
                <FormField label="First Name" required>
                  {(field) => (
                    <input
                      {...field}
                      autoFocus
                      type="text"
                      value={formData.first_name}
                      onChange={(e) => setFormData({ ...formData, first_name: e.target.value })}
                      className="input"
                      required
                    />
                  )}
                </FormField>
                <FormField label="Last Name" required>
                  {(field) => (
                    <input
                      {...field}
                      type="text"
                      value={formData.last_name}
                      onChange={(e) => setFormData({ ...formData, last_name: e.target.value })}
                      className="input"
                      required
                    />
                  )}
                </FormField>
              </div>

              <div className="grid grid-cols-2 gap-4">
                <FormField
                  label="Employee ID"
                  required
                  help={
                    !editingUser && hireMode === 'badge'
                      ? 'Signs in with Employee ID on shop-floor kiosks. Short numbers pad to four digits.'
                      : undefined
                  }
                >
                  {(field) => (
                    <input
                      {...field}
                      type="text"
                      value={formData.employee_id}
                      onChange={(e) => setFormData({ ...formData, employee_id: e.target.value })}
                      className="input"
                      required
                      disabled={!!editingUser}
                    />
                  )}
                </FormField>
                {!(!editingUser && hireMode === 'badge') && (
                <FormField
                  label="Email"
                  required={!editingUser && hireMode === 'invite'}
                  help={
                    editingUser
                      ? isPlaceholderEmail(editingUser.email)
                        ? 'No email on file. Add one to send this person notifications.'
                        : undefined
                      : hireMode === 'invite'
                        ? 'Required. The invite is for this address; SMTP is optional — copy the link if mail is not configured.'
                        : 'Optional. Leave blank for production employees who sign in with their employee ID.'
                  }
                >
                  {(field) => (
                    <input
                      {...field}
                      type="email"
                      value={formData.email}
                      onChange={(e) => setFormData({ ...formData, email: e.target.value })}
                      className="input"
                      autoComplete="off"
                      // A real address can be changed but not blanked: a blank edit is sent as
                      // "no change", so clearing it here would look saved and do nothing.
                      required={
                        (!!editingUser && !isPlaceholderEmail(editingUser.email)) ||
                        (!editingUser && hireMode === 'invite')
                      }
                    />
                  )}
                </FormField>
                )}
              </div>

              {!editingUser && hireMode === 'password' && (
                <FormField
                  label="Temporary password"
                  required
                  help={`They must change this password the first time they sign in. ${passwordRequirements.join(' · ')}`}
                >
                  {(field) => (
                    <input
                      {...field}
                      type="password"
                      value={formData.password}
                      onChange={(e) => setFormData({ ...formData, password: e.target.value })}
                      className="input"
                      required
                      minLength={12}
                      autoComplete="new-password"
                    />
                  )}
                </FormField>
              )}

              <div className="grid grid-cols-2 gap-4">
                <FormField label="Role" required>
                  {(field) => (
                    <select
                      {...field}
                      value={hireMode === 'badge' && !editingUser ? 'operator' : formData.role}
                      onChange={(e) => setFormData({ ...formData, role: e.target.value as UserRole })}
                      className="input"
                      required
                      disabled={!editingUser && hireMode === 'badge'}
                    >
                      <option value="operator">Operator</option>
                      <option value="supervisor">Supervisor</option>
                      <option value="quality">Quality</option>
                      <option value="shipping">Shipping</option>
                      <option value="manager">Manager</option>
                      <option value="admin">Administrator</option>
                      <option value="viewer">View Only</option>
                    </select>
                  )}
                </FormField>
                <FormField
                  label="Department"
                  help={
                    formData.department && !departmentOptions.includes(formData.department)
                      ? 'This department is not on the list, so department-based alerts do not reach this person. Pick one to fix it.'
                      : 'Department-based alerts (for example low stock to Purchasing) go to the people in that department.'
                  }
                >
                  {(field) => (
                    <select
                      {...field}
                      value={formData.department}
                      onChange={(e) => setFormData({ ...formData, department: e.target.value })}
                      className="input"
                    >
                      <option value="">No department</option>
                      {departmentOptions.map((department) => (
                        <option key={department} value={department}>
                          {department}
                        </option>
                      ))}
                      {/* A legacy value stays selectable until someone picks a listed one: the
                          server accepts re-sending the current stored value unchanged. */}
                      {formData.department && !departmentOptions.includes(formData.department) && (
                        <option value={formData.department}>{formData.department} (not on the list)</option>
                      )}
                    </select>
                  )}
                </FormField>
              </div>

              <div className="flex justify-end gap-3 mt-6">
                <button type="button" onClick={requestCloseModal} className="btn-secondary">
                  Cancel
                </button>
                <button type="submit" className="btn-primary">
                  {editingUser ? 'Update' : hireMode === 'invite' ? 'Create invite' : 'Create'}
                </button>
              </div>
            </form>
            )}
      </Modal>

      {/* Reset Password Modal */}
      <Modal
        open={showPasswordModal}
        onClose={() => setShowPasswordModal(false)}
        size="sm"
        closeOnBackdrop={false}
      >
            <h3 className="text-lg font-semibold mb-4">Reset Password</h3>
            <form onSubmit={handleResetPassword} className="space-y-4">
              <FormField label="New Password" required help={
                <ul className="space-y-1">
                  {passwordRequirements.map((requirement) => (
                    <li key={requirement}>{requirement}</li>
                  ))}
                </ul>
              }>
                {(field) => (
                  <input
                    {...field}
                    type="password"
                    value={newPassword}
                    onChange={(e) => setNewPassword(e.target.value)}
                    className="input"
                    required
                    minLength={12}
                    autoComplete="new-password"
                  />
                )}
              </FormField>
              <div className="flex justify-end gap-3">
                <button type="button" onClick={() => setShowPasswordModal(false)} className="btn-secondary">
                  Cancel
                </button>
                <button type="submit" className="btn-primary">Reset Password</button>
              </div>
            </form>
      </Modal>

      {/* CSV Import Modal */}
      <Modal
        open={showImportModal}
        onClose={() => {
          setShowImportModal(false);
          setImportFile(null);
          setImportDefaultPassword('');
        }}
        size="lg"
        closeOnBackdrop={false}
        closeOnEscape={!importing}
      >
            <h3 className="text-lg font-semibold mb-4">Import Users From CSV</h3>
            <form onSubmit={handleImportCsv} className="space-y-4">
              <FormField label="CSV File" required>
                {(field) => (
                  <input
                    {...field}
                    type="file"
                    accept=".csv,text/csv"
                    onChange={(e) => setImportFile(e.target.files?.[0] || null)}
                    className="input"
                    required
                  />
                )}
              </FormField>
              <FormField label="Default Password (optional)">
                {(field) => (
                  <input
                    {...field}
                    type="password"
                    value={importDefaultPassword}
                    onChange={(e) => setImportDefaultPassword(e.target.value)}
                    className="input"
                    placeholder="Used when a CSV row does not include password"
                  />
                )}
              </FormField>
              <div className="text-xs text-slate-400 bg-slate-800 border border-slate-700 rounded p-3">
                <p className="font-medium text-slate-100 mb-1">CSV columns</p>
                <p>Required: employee_id, first_name, last_name</p>
                <p>Optional: email, password, role, department</p>
                <p className="mt-1">department, when given, must be one of: {departmentOptions.join(', ')}.</p>
                <p className="mt-1">
                  Operators can omit passwords and use employee-ID login only. For non-operators, provide a password
                  in CSV or set a default password.
                </p>
              </div>
              <div className="flex justify-end gap-3">
                <button
                  type="button"
                  onClick={() => {
                    setShowImportModal(false);
                    setImportFile(null);
                    setImportDefaultPassword('');
                  }}
                  className="btn-secondary"
                  disabled={importing}
                >
                  Cancel
                </button>
                <button type="submit" className="btn-primary" disabled={importing}>
                  {importing ? 'Importing...' : 'Import'}
                </button>
              </div>
            </form>
      </Modal>
    </div>
  );
}
