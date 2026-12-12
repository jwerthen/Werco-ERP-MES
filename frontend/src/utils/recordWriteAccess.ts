import type { UserRole } from '../types';

type Actor =
  | {
      id?: number;
      role?: UserRole;
      is_superuser?: boolean;
      /** The per-user Engineering grant (PUT /users/{id}/engineering-authorization). */
      engineering_authorized?: boolean;
      is_active?: boolean;
    }
  | null
  | undefined;

function hasWriteRole(actor: Actor, roles: UserRole[]): boolean {
  return (
    !!actor &&
    (actor.is_superuser === true ||
      actor.role === 'platform_admin' ||
      (actor.role !== undefined && roles.includes(actor.role)))
  );
}

// Mirror the fixed server role gates. Company permission overrides do not grant
// these financial/document verbs; the API also enforces active-company context.
export const canWriteJobCosts = (actor: Actor): boolean => hasWriteRole(actor, ['admin', 'manager']);
export const canPublishDocuments = (actor: Actor): boolean => hasWriteRole(actor, ['admin', 'manager', 'quality']);

/**
 * The per-user Engineering grant, as far as the browser can tell: the flag is set and the account
 * is not deactivated. Mirrors `services/engineering_access.has_engineering_grant`, which also
 * refuses the grant to every API token and outside the user's own company. This only keeps the UI
 * honest; the server gate is the enforcement.
 */
export const hasEngineeringGrant = (actor: Actor): boolean =>
  !!actor && actor.engineering_authorized === true && actor.is_active !== false;

/**
 * Engineering work (POST /parts/{id}/revision and every ECO write) — mirrors
 * `engineering_access.can_engineer`: Admin / Manager / superuser / platform admin, or any role
 * holding the Engineering grant. The grant only ever ADDS: no role loses anything.
 */
export const canEngineer = (actor: Actor): boolean =>
  hasWriteRole(actor, ['admin', 'manager']) || hasEngineeringGrant(actor);

/**
 * Uploading a document or a new document revision (POST /documents/upload, which the backend
 * widens with `require_role_or_engineering`). A grant-only caller may set `work_order_id` on the
 * upload but not `vendor_id` (the server answers 403). The other document verbs — delete, access
 * level, vendor linking — stay role-only (`canPublishDocuments` / `canDeleteDocuments` /
 * `canManageDocumentAccess`), and the grant never widens which documents a person can SEE.
 */
export const canUploadDocuments = (actor: Actor): boolean => canPublishDocuments(actor) || hasEngineeringGrant(actor);
/**
 * Attaching a document to a work order — POST /documents/{id}/attach-work-order, an upload that
 * carries `work_order_id`, and Hank's `attach_document`. Admin / Manager / Quality, or the
 * Engineering grant (owner decision 2026-12-10). Laser-nest PDF attach stays on its own gate.
 */
export const canAttachDocumentsToWorkOrder = (actor: Actor): boolean => canUploadDocuments(actor);
export const canDeleteDocuments = (actor: Actor): boolean => hasWriteRole(actor, ['admin', 'manager']);
// Document access levels (POST /documents/{id}/access-level) and the access review
// (GET /documents/access-review) are Admin / Quality. Manager publishes documents but does not
// decide who may open them. The server also 404s a change to a document the caller cannot view.
export const canManageDocumentAccess = (actor: Actor): boolean => hasWriteRole(actor, ['admin', 'quality']);
export const canEditFAIs = (actor: Actor): boolean =>
  hasWriteRole(actor, ['admin', 'manager', 'supervisor', 'quality']);
// Customer quote writes (edit terms / accept / reject / expire, mark sent, convert to work
// orders) — mirrors QUOTE_WRITE_ROLES in backend/app/api/endpoints/quotes.py.
export const canWriteQuotes = (actor: Actor): boolean => hasWriteRole(actor, ['admin', 'manager', 'supervisor']);
// FAI final disposition and the customer-approval verb — mirrors fai_service.APPROVE_ROLES.
export const canApproveFAIs = (actor: Actor): boolean => hasWriteRole(actor, ['admin', 'manager', 'quality']);
// Server-side spreadsheet exports (GET /exports/*) — mirrors EXPORT_ROLES in
// backend/app/api/endpoints/exports.py. Quality is deliberately NOT in it.
export const canExportRecords = (actor: Actor): boolean => hasWriteRole(actor, ['admin', 'manager']);
// Production calendar (backend/app/api/endpoints/production_calendar.py): saving the
// calendar is CALENDAR_EDIT_ROLES (Admin); the working-calendar sync is
// WORKING_CALENDAR_SYNC_ROLES, the roles of the scheduling calendar PUT it writes through.
export const canEditProductionCalendar = (actor: Actor): boolean => hasWriteRole(actor, ['admin']);
export const canSyncWorkingCalendars = (actor: Actor): boolean =>
  hasWriteRole(actor, ['admin', 'manager', 'supervisor']);
// Supplier scorecard and supplier audit writes (create / update / auto-calculate) — mirrors the
// require_role([ADMIN, MANAGER]) on backend/app/api/endpoints/supplier_scorecards.py. The page is
// also open to Quality (it owns the ASL tab), which reads these but cannot write them.
export const canManageSupplierScorecards = (actor: Actor): boolean => hasWriteRole(actor, ['admin', 'manager']);

// ── Part change log (Unit Change Log PR 4a) ─────────────────────────────────────────────────
// Mirrors backend/app/services/part_change_service.py. The server is the enforcement on every
// verb; these only keep the buttons honest.

/**
 * Recording an engineering change, and every decision on an entry (edit, respond / decide,
 * implemented, withdraw, supersede): `require_role_or_engineering([ADMIN, MANAGER])` — the same
 * gate as the part revision door (D4 / D17).
 */
export const canRecordPartChange = (actor: Actor): boolean => canEngineer(actor);
export const canDecidePartChange = (actor: Actor): boolean => canEngineer(actor);

/**
 * A floor suggestion from the part page: any signed-in, active person (D3, owner decision Q5),
 * Operator / Viewer / Shipping included. API tokens are refused by the server.
 */
export const canSuggestPartChange = (actor: Actor): boolean => !!actor && actor.is_active !== false;

/**
 * Importing the legacy unit change log workbook (PR 4d, owner decision Q1): Admin / Manager only,
 * by role. The import creates unit parts and BOM lines as well as entries, so the Engineering grant
 * alone does not open it. API tokens are refused by the server on preview and commit.
 */
export const canImportPartChangeLog = (actor: Actor): boolean => hasWriteRole(actor, ['admin', 'manager']);

/**
 * Exporting a unit's change log as the workbook-layout XLSX (PR 4d, owner decision Q7): Admin /
 * Manager / Quality, or the Engineering grant — `require_role_or_engineering([ADMIN, MANAGER,
 * QUALITY])`. Wider than the `/exports/*` roles on purpose. The server audits every export.
 */
export const canExportPartChangeLog = (actor: Actor): boolean =>
  hasWriteRole(actor, ['admin', 'manager', 'quality']) || hasEngineeringGrant(actor);

/**
 * Who may mark an engineering change production-verified (owner decision Q4): Supervisor,
 * Quality, Admin or Manager, by ROLE — mirrors `part_change_service.VERIFY_ROLES`, an explicit
 * list rather than a bare `require_role`, so neither the superuser flag nor the Platform Admin
 * role verifies unless the account's role is on the list. The Engineering grant does not add it.
 */
const VERIFY_ROLES: UserRole[] = ['admin', 'manager', 'supervisor', 'quality'];
export const canVerifyPartChange = (actor: Actor): boolean =>
  !!actor && actor.role !== undefined && VERIFY_ROLES.includes(actor.role);

/**
 * Why THIS person may not verify THIS entry even though their role may: the author, or anyone who
 * wrote a `recorded` / `edited` event on it, never verifies it (owner decision Q4). Returns the
 * sentence to show in place of the button, or null. The server answers 403 regardless.
 */
export function partChangeVerifyConflict(
  actor: Actor,
  entry: {
    author_id?: number | null;
    events?: Array<{ kind: string; actor_id?: number | null }>;
    carried_from_writer_ids?: number[];
  }
): string | null {
  if (!actor || actor.id === undefined) return null;
  if (entry.author_id === actor.id) {
    return 'You recorded this change; another Supervisor, Quality, Manager or Admin must verify it.';
  }
  const wrote = (entry.events ?? []).some(
    event => (event.kind === 'recorded' || event.kind === 'edited') && event.actor_id === actor.id
  );
  if (wrote) return 'You edited this change; someone who did not write it must verify it.';
  // PR 10b, owner Q12: a carried copy's words are the source's. The list comes from the server
  // (`carried_from_writer_ids`), so this never re-derives who wrote the source.
  if ((entry.carried_from_writer_ids ?? []).includes(actor.id)) {
    return 'You wrote the change this copy was carried from; someone who did not write it must verify it.';
  }
  return null;
}

// ── BOM per revision (Unit Change Log PR 7b, owner decision 5, 2026-12-11) ─────────────────
// By ROLE only: the Engineering grant alone opens neither verb. Both refuse every API token and a
// badge-only kiosk session server-side; these only keep the buttons honest.

/**
 * New customer revision — `POST /parts/{id}/customer-revision`: records the new part revision
 * through the revision door and copies the active BOM into a DRAFT, inactive BOM at that label.
 * The BOM-create roles: Admin / Manager / Supervisor.
 */
export const canCopyBomRevision = (actor: Actor): boolean => hasWriteRole(actor, ['admin', 'manager', 'supervisor']);

/**
 * Activate a released BOM revision — `POST /bom/{id}/activate`: the BOM release roles, Admin /
 * Manager. In-flight work orders keep the BOM they were built from (owner decision 1).
 */
export const canActivateBomRevision = (actor: Actor): boolean => hasWriteRole(actor, ['admin', 'manager']);

/**
 * Re-confirm an engineering change carried to a new customer revision (Still needed / Obsolete) —
 * `POST /part-change-log/{id}/reconfirm`. The engineering-change gate (role or the Engineering
 * grant), like every other decision on an entry; never an API token.
 */
export const canReconfirmPartChange = (actor: Actor): boolean => canEngineer(actor);
