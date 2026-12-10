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
