import type { ArchiveProvider } from "./archive-providers.ts";

type Phase = "access" | "listing" | "flags" | "aavso" | "reviews" | "receipts" | "identity" | "worker";

/** Measure elapsed time, including failed attempts. Parallel phases may overlap.
 * No request data or error messages are included in the log. */
export class ArchiveTiming {
  private readonly started = performance.now();
  private readonly phases: Partial<Record<Phase, number>> = {};
  private readonly provider: ArchiveProvider;

  constructor(provider: ArchiveProvider) { this.provider = provider; }

  async measure<T>(phase: Phase, work: Promise<T>): Promise<T> {
    const start = performance.now();
    try { return await work; }
    finally { this.phases[phase] = Math.round(performance.now() - start); }
  }

  finish() {
    const elapsed = performance.now() - this.started;
    if (elapsed >= 5000) console.info("Slow archive import", JSON.stringify({
      provider: this.provider, elapsedMs: Math.round(elapsed), phasesMs: this.phases,
    }));
  }
}
