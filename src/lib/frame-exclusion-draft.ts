import { removeOlderRevisions, setStoredItem } from "./draft-storage.ts";
// A synchronous backup protects changes when a reload interrupts the network save.
export function readExclusionDraft(key: string, known: string[]): string[] | null {
  try {
    const paths: unknown = JSON.parse(localStorage.getItem(key) ?? "null");
    if (!Array.isArray(paths) || paths.some(path => typeof path !== "string" || !known.includes(path))) return null;
    const normalized = known.filter(path => paths.includes(path));
    return normalized.length < known.length ? normalized : null;
  } catch { return null; }
}

export function writeExclusionDraft(key: string, paths: string[]) {
  try { setStoredItem(key, JSON.stringify(paths)); removeOlderRevisions(key); } catch { /* Server save remains available. */ }
}

export class ExclusionSaver {
  private pending: string[] | null = null;
  private running = false;
  private persist: (paths: string[]) => Promise<void>;
  private status: (error: string | null, saving: boolean) => void;
  constructor(persist: (paths: string[]) => Promise<void>, status: (error: string | null, saving: boolean) => void) {
    this.persist = persist; this.status = status;
  }
  save(paths: string[]) {
    this.pending = paths;
    this.status(null, true);
    void this.flush();
  }
  private async flush() {
    if (this.running) return;
    this.running = true;
    while (this.pending !== null) {
      const paths = this.pending;
      this.pending = null;
      try {
        await this.persist(paths);
        if (this.pending === null) this.status(null, false);
      } catch (error) {
        if (this.pending === null) this.status(error instanceof Error ? error.message : "Could not save frame exclusions.", false);
      }
    }
    this.running = false;
  }
}
