import {
  canWriteJobCosts,
  canPublishDocuments,
  canDeleteDocuments,
  canEditFAIs,
  canWriteQuotes,
  canApproveFAIs,
  canExportRecords,
  canEngineer,
  canUploadDocuments,
  canAttachDocumentsToWorkOrder,
  canManageDocumentAccess,
  hasEngineeringGrant,
  canRecordPartChange,
  canDecidePartChange,
  canSuggestPartChange,
  canVerifyPartChange,
  partChangeVerifyConflict,
  canImportPartChangeLog,
  canExportPartChangeLog,
} from './recordWriteAccess';

it('requires a signed-in actor and preserves explicit elevated server roles', () => {
  for (const check of [
    canWriteJobCosts,
    canPublishDocuments,
    canDeleteDocuments,
    canEditFAIs,
    canWriteQuotes,
    canApproveFAIs,
    canExportRecords,
  ]) {
    expect(check(null)).toBe(false);
    expect(check(undefined)).toBe(false);
    expect(check({ role: 'viewer' })).toBe(false);
    expect(check({ role: 'viewer', is_superuser: true })).toBe(true);
    expect(check({ role: 'platform_admin' })).toBe(true);
  }
});

it('quote writes match the server QUOTE_WRITE_ROLES gate', () => {
  for (const role of ['admin', 'manager', 'supervisor'] as const) expect(canWriteQuotes({ role })).toBe(true);
  for (const role of ['operator', 'quality', 'shipping', 'viewer'] as const)
    expect(canWriteQuotes({ role })).toBe(false);
});

it('FAI approval matches the server APPROVE_ROLES gate', () => {
  for (const role of ['admin', 'manager', 'quality', 'platform_admin'] as const)
    expect(canApproveFAIs({ role })).toBe(true);
  for (const role of ['supervisor', 'operator', 'shipping', 'viewer'] as const)
    expect(canApproveFAIs({ role })).toBe(false);
});

it('server exports match the EXPORT_ROLES gate (Quality is not in it)', () => {
  for (const role of ['admin', 'manager', 'platform_admin'] as const) expect(canExportRecords({ role })).toBe(true);
  for (const role of ['supervisor', 'quality', 'operator', 'shipping', 'viewer'] as const)
    expect(canExportRecords({ role })).toBe(false);
  expect(canExportRecords({ role: 'quality', is_superuser: true })).toBe(true);
});

describe('Engineering authorization (per-user grant)', () => {
  const NON_ENGINEERING_ROLES = ['supervisor', 'operator', 'quality', 'shipping', 'viewer'] as const;

  it('canEngineer mirrors engineering_access.can_engineer: Admin / Manager / platform / superuser by role', () => {
    for (const role of ['admin', 'manager', 'platform_admin'] as const) expect(canEngineer({ role })).toBe(true);
    for (const role of NON_ENGINEERING_ROLES) expect(canEngineer({ role })).toBe(false);
    expect(canEngineer({ role: 'viewer', is_superuser: true })).toBe(true);
    expect(canEngineer(null)).toBe(false);
    expect(canEngineer(undefined)).toBe(false);
  });

  it('the grant adds engineering to any role', () => {
    for (const role of NON_ENGINEERING_ROLES) {
      expect(canEngineer({ role, engineering_authorized: true })).toBe(true);
      expect(hasEngineeringGrant({ role, engineering_authorized: true })).toBe(true);
    }
  });

  it('only a literal true grant on an active account counts', () => {
    expect(hasEngineeringGrant({ role: 'operator', engineering_authorized: false })).toBe(false);
    expect(hasEngineeringGrant({ role: 'operator' })).toBe(false);
    expect(hasEngineeringGrant({ role: 'operator', engineering_authorized: 'true' as unknown as boolean })).toBe(false);
    expect(hasEngineeringGrant({ role: 'operator', engineering_authorized: true, is_active: false })).toBe(false);
    expect(canEngineer({ role: 'operator', engineering_authorized: true, is_active: false })).toBe(false);
    expect(hasEngineeringGrant(null)).toBe(false);
  });

  it('document upload opens to the grant; delete and access level stay role-only', () => {
    const grantedSupervisor = { role: 'supervisor' as const, engineering_authorized: true };
    expect(canPublishDocuments(grantedSupervisor)).toBe(false);
    expect(canUploadDocuments(grantedSupervisor)).toBe(true);
    expect(canDeleteDocuments(grantedSupervisor)).toBe(false);
    expect(canManageDocumentAccess(grantedSupervisor)).toBe(false);
    // Without the grant, upload is exactly the old publish role set.
    for (const role of ['admin', 'manager', 'platform_admin', 'quality'] as const)
      expect(canUploadDocuments({ role })).toBe(true);
    for (const role of ['supervisor', 'operator', 'shipping', 'viewer'] as const)
      expect(canUploadDocuments({ role })).toBe(false);
  });

  it('attaching a document to a work order opens to the grant (owner decision 2026-12-10)', () => {
    for (const role of ['supervisor', 'operator', 'shipping', 'viewer'] as const) {
      expect(canAttachDocumentsToWorkOrder({ role })).toBe(false);
      expect(canAttachDocumentsToWorkOrder({ role, engineering_authorized: true })).toBe(true);
      expect(canAttachDocumentsToWorkOrder({ role, engineering_authorized: true, is_active: false })).toBe(false);
    }
    for (const role of ['admin', 'manager', 'platform_admin', 'quality'] as const)
      expect(canAttachDocumentsToWorkOrder({ role })).toBe(true);
    expect(canAttachDocumentsToWorkOrder(null)).toBe(false);
  });
});

describe('Part change log (Unit Change Log PR 4a)', () => {
  it('recording and deciding a change follow the engineering gate (role or grant)', () => {
    for (const fn of [canRecordPartChange, canDecidePartChange]) {
      expect(fn({ role: 'admin' })).toBe(true);
      expect(fn({ role: 'manager' })).toBe(true);
      expect(fn({ role: 'supervisor' })).toBe(false);
      expect(fn({ role: 'quality' })).toBe(false);
      expect(fn({ role: 'operator', engineering_authorized: true, is_active: true })).toBe(true);
      expect(fn(null)).toBe(false);
    }
  });

  it('any signed-in active person may suggest a change (owner decision Q5)', () => {
    for (const role of ['operator', 'viewer', 'shipping', 'supervisor'] as const)
      expect(canSuggestPartChange({ role })).toBe(true);
    expect(canSuggestPartChange({ role: 'operator', is_active: false })).toBe(false);
    expect(canSuggestPartChange(null)).toBe(false);
  });

  it('verification is Supervisor / Quality / Admin / Manager; the grant does not add it (Q4)', () => {
    for (const role of ['admin', 'manager', 'supervisor', 'quality'] as const)
      expect(canVerifyPartChange({ role })).toBe(true);
    for (const role of ['operator', 'viewer', 'shipping'] as const)
      expect(canVerifyPartChange({ role, engineering_authorized: true })).toBe(false);
    // An explicit role list on the server: neither the superuser flag nor Platform Admin adds it.
    expect(canVerifyPartChange({ role: 'platform_admin' })).toBe(false);
    expect(canVerifyPartChange({ role: 'operator', is_superuser: true })).toBe(false);
    expect(canVerifyPartChange({ role: 'admin', is_superuser: true })).toBe(true);
  });

  it('the author and anyone who wrote a recorded / edited event cannot verify', () => {
    const entry = {
      author_id: 5,
      events: [
        { kind: 'recorded', actor_id: 5 },
        { kind: 'edited', actor_id: 6 },
        { kind: 'responded', actor_id: 7 },
      ],
    };
    expect(partChangeVerifyConflict({ id: 5, role: 'supervisor' }, entry)).toMatch(/you recorded this change/i);
    expect(partChangeVerifyConflict({ id: 6, role: 'quality' }, entry)).toMatch(/you edited this change/i);
    expect(partChangeVerifyConflict({ id: 7, role: 'quality' }, entry)).toBeNull();
    // A legacy entry with no author: only the event writers are excluded.
    expect(partChangeVerifyConflict({ id: 5, role: 'quality' }, { author_id: null, events: [] })).toBeNull();
  });
});

describe('Change-log workbook import / export (Unit Change Log PR 4d)', () => {
  it('import is Admin / Manager only, mirroring require_role([ADMIN, MANAGER]); the grant does not open it (Q1)', () => {
    for (const role of ['admin', 'manager', 'platform_admin'] as const)
      expect(canImportPartChangeLog({ role })).toBe(true);
    expect(canImportPartChangeLog({ role: 'viewer', is_superuser: true })).toBe(true);
    for (const role of ['supervisor', 'quality', 'operator', 'shipping', 'viewer'] as const) {
      expect(canImportPartChangeLog({ role })).toBe(false);
      expect(canImportPartChangeLog({ role, engineering_authorized: true, is_active: true })).toBe(false);
    }
    expect(canImportPartChangeLog(null)).toBe(false);
    expect(canImportPartChangeLog(undefined)).toBe(false);
  });

  it('export is Admin / Manager / Quality or the Engineering grant (require_role_or_engineering)', () => {
    for (const role of ['admin', 'manager', 'quality', 'platform_admin'] as const)
      expect(canExportPartChangeLog({ role })).toBe(true);
    expect(canExportPartChangeLog({ role: 'viewer', is_superuser: true })).toBe(true);
    for (const role of ['supervisor', 'operator', 'shipping', 'viewer'] as const) {
      expect(canExportPartChangeLog({ role })).toBe(false);
      expect(canExportPartChangeLog({ role, engineering_authorized: true, is_active: true })).toBe(true);
    }
    expect(canExportPartChangeLog({ role: 'operator', engineering_authorized: true, is_active: false })).toBe(false);
    expect(canExportPartChangeLog(null)).toBe(false);
  });
});
