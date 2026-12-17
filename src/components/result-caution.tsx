"use client";

import { useEffect, useState } from "react";
import { eclipsingBinaryNote, type EclipsingBinary } from "@/lib/eclipsing-binary";

/** The yellow note on a finished reduction: EXOTIC placed no transit in the frames,
 * or the host star has eclipses of its own that can pass for one. */
export function ResultCaution({ planet, transitOutsideFrames }: { planet?: string | null; transitOutsideFrames: boolean }) {
  const [found, setFound] = useState<{ planet: string; binary: EclipsingBinary } | null>(null);
  useEffect(() => {
    if (!planet) return;
    const controller = new AbortController();
    void (async () => {
      try {
        const response = await fetch(`/api/eclipsing-binary?${new URLSearchParams({ planet })}`, { signal: controller.signal });
        const body = response.ok ? await response.json() : null;
        if (body?.binary && !controller.signal.aborted) setFound({ planet, binary: body.binary });
      } catch { /* The variable star record is advisory; the result stands without it. */ }
    })();
    return () => controller.abort();
  }, [planet]);
  const binary = found && found.planet === planet ? found.binary : null;
  if (!transitOutsideFrames && !binary) return null;
  return <p className="submission-state submission-state--warning" role="status">
    {transitOutsideFrames && "EXOTIC predicted no transit midpoint in these frames, so this light curve may not show a transit. "}
    {binary && `${eclipsingBinaryNote(binary)} `}
    {binary?.url && <><a href={binary.url} target="_blank" rel="noreferrer">Variable star record (AAVSO)</a>. </>}
    Check it before submitting.
  </p>;
}
