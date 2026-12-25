//drafts give way when storage fills
const DRAFT = /^(?:observation-session|observation-review|frame-exclusions|observation-preview|transit-exclusions|exoplanet-report-refit):([0-9a-f]{8}-[0-9a-f-]{27})(?::|$)/;

//observation a draft key belongs to
export function draftOwner(key: string): string | null {
  return DRAFT.exec(key)?.[1] ?? null;
}

//remove drafts except one observation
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

//store value, clear drafts if full
export function setStoredItem(key: string, value: string, keep = draftOwner(key) ?? undefined) {
  try { localStorage.setItem(key, value); }
  catch (error) {
    if (!freeDraftStorage(keep)) throw error;
    localStorage.setItem(key, value);
  }
}

//drop older draft revisions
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
