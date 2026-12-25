//first page gets only, no transfers
export const firstLcoSessions = "/api/lco/recent?limit=12&view=sessions&status=confirmed&search=&sort=coverage&minimum_frames=25&maximum_frames=350";
export const galleryPreviewURL = "/api/gallery?view=preview";
const listingURLs = new Set(["/api/microobservatory", firstLcoSessions, "/api/liverpool", "/api/eso", "/api/noirlab", galleryPreviewURL]);

export function allowListingPreload() {
  const connection = (navigator as Navigator & { connection?: { saveData?: boolean; effectiveType?: string } }).connection;
  return !document.hidden && !connection?.saveData && !["slow-2g", "2g"].includes(connection?.effectiveType ?? "");
}

export function whenIdle(callback: () => void) {
  if (typeof window.requestIdleCallback === "function") {
    const id = window.requestIdleCallback(callback, { timeout: 1500 });
    return () => window.cancelIdleCallback(id);
  }
  const id = window.setTimeout(callback, 250);
  return () => window.clearTimeout(id);
}

//one use handoff from hint to destination
export class ListingPreloads {
  private entries = new Map<string, { until: number; response: Promise<Response | null> }>();
  private readonly userId?: string;
  constructor(userId?: string) { this.userId = userId; }

  warmArchives() {
    //independent requests, slow provider gates nothing
    void this.warm("/api/microobservatory");
    void this.warm(firstLcoSessions);
    void this.warm("/api/liverpool");
  }

  async warm(url: string) {
    if (!listingURLs.has(url) || (!this.userId && url !== galleryPreviewURL) || !allowListingPreload()) return;
    const existing = this.entries.get(url);
    if (existing && existing.until > Date.now()) { await existing.response; return; }
    const response = fetch(url, { cache: "no-store", priority: "low", signal: AbortSignal.timeout(15_000) })
      .then(async result => {
        if (!result.ok) return null;
        //finish body before speculative timeout
        return new Response(await result.arrayBuffer(), { headers: result.headers, status: result.status });
      }).catch(() => null);
    this.entries.set(url, { response, until: Date.now() + 30_000 });
    await response;
  }

  async read(url: string, signal?: AbortSignal) {
    const entry = this.entries.get(url);
    if (entry && entry.until > Date.now()) {
      const response = await entry.response;
      signal?.throwIfAborted();
      //aborted consumer leaves handoff for others
      if (this.entries.get(url) === entry) this.entries.delete(url);
      if (response) return response.clone();
    }
    return fetch(url, { cache: "no-store", signal });
  }
}
