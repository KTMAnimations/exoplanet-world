"use client";

import { useEffect, useState } from "react";
import { eclipsingBinaryNote, nearestEclipse, reportSpan, type EclipsingBinary } from "@/lib/eclipsing-binary";

/** The catalogue record of a planet's host star when its two stars eclipse each other. */
function useEclipsingBinary(planet: string | null | undefined) {
  const [found, setFound] = useState<{ planet: string; binary: EclipsingBinary } | null>(null);
  useEffect(() => {
    if (!planet) return;
    const controller = new AbortController();
    // A name still being typed is not looked up.
    const timer = setTimeout(() => void (async () => {
      try {
        // "v" keeps a browser from reusing a reply cached before the record carried an eclipse time.
        const response = await fetch(`/api/eclipsing-binary?${new URLSearchParams({ planet, v: "2" })}`, { signal: controller.signal });
        const body = response.ok ? await response.json() : null;
        if (body?.binary && !controller.signal.aborted) setFound({ planet, binary: body.binary });
      } catch { /* The catalogue record is advisory; the page stands without it. */ }
    })(), 300);
    return () => { controller.abort(); clearTimeout(timer); };
  }, [planet]);
  return found && found.planet === planet ? found.binary : null;
}

const record = (binary: EclipsingBinary) => binary.url && <><a href={binary.url} target="_blank" rel="noreferrer">Variable star record (AAVSO)</a>. </>;

/** The yellow note on a finished reduction: EXOTIC placed no transit in the frames,
 * or the host star has eclipses of its own that can pass for one. */
export function ResultCaution({ planet, transitOutsideFrames, reportUrl }: { planet?: string | null; transitOutsideFrames: boolean; reportUrl?: string | null }) {
  const binary = useEclipsingBinary(planet);
  // The report's first and last times place the catalogue's eclipse against this run.
  const [span, setSpan] = useState<{ url: string; times: [number, number] } | null>(null);
  const timed = Boolean(binary?.epoch);
  useEffect(() => {
    if (!timed || !reportUrl) return;
    const controller = new AbortController();
    void (async () => {
      try {
        const response = await fetch(reportUrl, { signal: controller.signal });
        const times = response.ok ? reportSpan(await response.text()) : null;
        if (times && !controller.signal.aborted) setSpan({ url: reportUrl, times });
      } catch { /* Without the times the note still names the binary and its period. */ }
    })();
    return () => controller.abort();
  }, [timed, reportUrl]);
  if (!transitOutsideFrames && !binary) return null;
  const times = span && span.url === reportUrl ? span.times : null;
  return <p className="submission-state submission-state--warning" role="status">
    {transitOutsideFrames && "EXOTIC predicted no transit midpoint in these frames, so this light curve may not show a transit. "}
    {binary && `${eclipsingBinaryNote(binary, times && nearestEclipse(binary, times[0], times[1]))} `}
    {binary && record(binary)}
    Check it before submitting.
  </p>;
}

const julian = (time: string) => Date.parse(time) / 86_400_000 + 2440587.5;

/** The same note before a run, for the chosen planet and the retained frames' UTC times. */
export function EclipsingBinaryNote({ planet, times }: { planet: string; times: string[] }) {
  const binary = useEclipsingBinary(planet);
  if (!binary) return null;
  const days = times.map(julian).filter(Number.isFinite);
  const prediction = days.length ? nearestEclipse(binary, Math.min(...days), Math.max(...days)) : null;
  return <p className="submission-state submission-state--warning" role="status">{eclipsingBinaryNote(binary, prediction)} {record(binary)}</p>;
}
