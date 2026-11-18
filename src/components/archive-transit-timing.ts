"use client";

import { useEffect, useRef, useState } from "react";
import type { ArchiveTransitNote } from "@/lib/transit-window";

type ListedRun = { id: string; target: string; host?: string | null; start: string; end: string };

// Canonical catalog names are screened in the listing response. Resolve any
// remaining aliases in bounded batches without delaying the usable rows.
export function useArchiveTransitTiming(runs: ListedRun[]): Record<string, ArchiveTransitNote[]> {
  const [notes, setNotes] = useState<Record<string, ArchiveTransitNote[]>>({});
  const saved = useRef(new Map<string, ArchiveTransitNote[]>());
  const key = JSON.stringify(runs.map(({id,target,host,start,end}) => ({id,target,host,start,end})));
  useEffect(() => {
    const controller = new AbortController();
    const listed: ListedRun[] = JSON.parse(key);
    const publish = () => setNotes(Object.fromEntries(listed.map(run => [run.id, saved.current.get(JSON.stringify(run)) ?? []])));
    const pending = listed.filter(run => !saved.current.has(JSON.stringify(run)));
    void (async () => {
      publish();
      for (let i = 0; i < pending.length; i += 20) {
        const batch = pending.slice(i, i + 20);
        const response = await fetch("/api/archive-transit-timing", { method: "POST", headers: { "Content-Type": "application/json" },
          body: JSON.stringify({ runs: batch }), signal: controller.signal });
        if (!response.ok) continue;
        const { notes } = await response.json();
        if (controller.signal.aborted) return;
        for (const run of batch) {
          if (Array.isArray(notes?.[run.id])) saved.current.set(JSON.stringify(run), notes[run.id]);
        }
        publish();
      }
    })().catch(() => {}); // The listing already shows when timing is unavailable.
    return () => controller.abort();
  }, [key]);
  return notes;
}
