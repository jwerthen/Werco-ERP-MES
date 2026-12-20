/** Casefold and drop spacing/punctuation so near-match warnings can find drift. */
export function normalizeCustomerIdentity(value: string | null | undefined): string {
  return (value || '').toLowerCase().replace(/[^a-z0-9]+/g, '');
}

export function identitiesNearlyMatch(typed: string, persisted: string): boolean {
  const left = typed.trim();
  const right = persisted.trim();
  if (!left || !right || left === right) return false;
  const key = normalizeCustomerIdentity(left);
  return key.length > 0 && key === normalizeCustomerIdentity(right);
}
