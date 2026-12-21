/**
 * Forced password change applies to password sessions only.
 *
 * The API skips the gate for badge / PIN sessions (`_auth_methods`), and
 * `POST /users/change-password` refuses a crew-station badge token. The SPA
 * must match: a Employee ID sign-in never lands on `/change-password`.
 */

export const MUST_CHANGE_PASSWORD_DETAIL =
  'Set a new password before continuing. This account still has a temporary password.';

export function isBadgeSignIn(): boolean {
  return sessionStorage.getItem('auth_sign_in_method') === 'employee';
}

export function passwordSessionMustChange(user: { must_change_password?: boolean } | null | undefined): boolean {
  return Boolean(user?.must_change_password) && !isBadgeSignIn();
}
