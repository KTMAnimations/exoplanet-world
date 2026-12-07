// The browser's key-value store holds about 10 MB for the whole site. Review drafts are a convenience copy
// of choices the account or the browser workspace also keeps, so they give way when the store is full.
const DRAFT = /^(?:observation-session|observation-review|frame-exclusions|observation-preview|transit-exclusions|exoplanet-report-refit):([0-9a-f]{8}-[0-9a-f-]{27})(?::|$)/;

/** The observation a draft key belongs to, or null for anything that is not a draft. */
export function draftOwner(key: string): string | null {
  return DRAFT.exec(key)?.[1] ?? null;
}

/** Remove the drafts of every observation except `keep`. Returns how many entries were removed. */
export function freeDraftStorage(keep?: string): number {
  const keys: string[] = [];
  for (let i = 0; i < localStorage.length; i++) {
    const key = localStorage.key(i);
    const owner = key ? draftOwner(key) : null;
    if (key && owner && owner !== keep) keys.push(key);
  }
  for (const key of keys) localStorage.removeItem(key);
  return keys.length;
}

/** Store a value; when the store is full, drop other observations' drafts and store it again. */
export function setStoredItem(key: string, value: string, keep = draftOwner(key) ?? undefined) {
  try { localStorage.setItem(key, value); }
  catch (error) {
    if (!freeDraftStorage(keep)) throw error;
    localStorage.setItem(key, value);
  }
}

/** Drop this observation's drafts for earlier revisions of the same kind; only the current one is ever read. */
export function removeOlderRevisions(key: string) {
  const owner = draftOwner(key);
  if (!owner) return;
  const prefix = key.slice(0, key.indexOf(owner) + owner.length + 1);
  const stale: string[] = [];
  for (let i = 0; i < localStorage.length; i++) {
    const other = localStorage.key(i);
    if (other && other !== key && other.startsWith(prefix)) stale.push(other);
  }
  for (const other of stale) localStorage.removeItem(other);
}
