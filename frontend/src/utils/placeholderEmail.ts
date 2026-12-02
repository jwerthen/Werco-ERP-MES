/**
 * Placeholder email addresses the server mints for accounts that have no email of their own.
 *
 * A shop-floor employee can be created with only an employee ID; `users.email` is NOT NULL, so
 * the server stores `emp-<badge>@users.werco.com` and never sends anything to it. Legacy
 * imports used `@werco.local`, and the old Employees tab `employee-<4 digits>@werco.com`. Mirrors `is_synthetic_email` in
 * backend/app/services/user_identity.py -- keep the two domain lists identical.
 */
const PLACEHOLDER_EMAIL_DOMAINS = ['users.werco.com', 'werco.local'];

// The one placeholder on a real domain: what the Admin Settings Employees tab invented before
// 2026-12-02. Whole-address match only -- every other @werco.com address is real. Mirrors
// LEGACY_EMPLOYEE_TAB_EMAIL_PATTERN in user_identity.py.
const LEGACY_EMPLOYEE_TAB_EMAIL = /^employee-\d{4}@werco\.com$/;

export function isPlaceholderEmail(email: string | null | undefined): boolean {
  if (!email) return false;
  if (LEGACY_EMPLOYEE_TAB_EMAIL.test(email.trim().toLowerCase())) return true;
  const at = email.lastIndexOf('@');
  if (at < 0) return false;
  const domain = email
    .slice(at + 1)
    .trim()
    .toLowerCase();
  return PLACEHOLDER_EMAIL_DOMAINS.includes(domain);
}

/** The email to show a person: blank-equivalent text for a placeholder, else the address. */
export function displayEmail(email: string | null | undefined, emptyText = 'No email'): string {
  if (!email || isPlaceholderEmail(email)) return emptyText;
  return email;
}
