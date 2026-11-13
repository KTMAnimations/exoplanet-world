"use client";

import { useEffect, useRef, useState } from "react";
import type { ArchiveTransitNote } from "@/lib/transit-window";

type ListedRun = { id: string; target: string; host?: string | null; start: string; end: string };

// Transit timing notes for the listed observations, checked from their first
// and last frame times before anything is imported.
export function useArchiveTransitTiming(runs: ListedRun[]): Record<string, ArchiveTransitNote[]> {
  const [notes, setNotes] = useState<Record<string, ArchiveTransitNote[]>>({});
  const requested = useRef(new Set<string>());
  const key = runs.map(run => `${run.id}\t${run.start}\t${run.end}`).join("\n");
  useEffect(() => {
    const pending = runs.filter(run => !requested.current.has(run.id)).slice(0, 60);
    if (!pending.length) return;
    for (const run of pending) requested.current.add(run.id);
    void fetch("/api/archive-transit-timing", { method: "POST", headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ runs: pending.map(({ id, target, host, start, end }) => ({ id, target, host: host ?? undefined, start, end })) }) })
      .then(response => response.ok ? response.json() : null)
      .then(payload => {
        const received = payload?.notes && typeof payload.notes === "object" ? payload.notes as Record<string, ArchiveTransitNote[]> : null;
        if (received) setNotes(current => ({ ...current, ...received }));
        else for (const run of pending) requested.current.delete(run.id);
      })
      .catch(() => { for (const run of pending) requested.current.delete(run.id); });
    // `key` captures the runs' identities and times.
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [key]);
  return notes;
}
