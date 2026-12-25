// Only these first-page GETs can be started before navigation. No file transfers
// or per-dataset operations belong in this list.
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

/** A short-lived, one-use handoff between a navigation hint and its destination. */
export class ListingPreloads {
  private entries = new Map<string, { until: number; response: Promise<Response | null> }>();
  private readonly userId?: string;
  constructor(userId?: string) { this.userId = userId; }

  warmArchives() {
    // Independent requests. A slow or unavailable provider must never gate another.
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
        // Finish the body while the request is live. A later navigation must
        // still be able to read it after the speculative request's timeout.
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
      // A quick tab switch may have aborted the first consumer. Keep its
      // handoff available and let simultaneous consumers read separate bodies.
      if (this.entries.get(url) === entry) this.entries.delete(url);
      if (response) return response.clone();
    }
    return fetch(url, { cache: "no-store", signal });
  }
}
