"use client";

import { useEffect, useRef } from "react";
import { reportAutoReview, useAutoImports, useAutoMode, useAutoQueue, useAutoStage, useSiteUpdating } from "@/lib/auto-mode";
import { AUTO_STALL_MS, AUTO_UPDATE_ALLOWANCE_MS, WHOLE_QUEUE, autoWatchTick, parseAutoWatch, watchedJob, type WatchedJob } from "@/lib/auto-watchdog";
import { backgroundTimeout } from "@/lib/background-timer";
import { reportClientProblem } from "@/lib/client-log";

type Listed = WatchedJob & { id: string; logTail?: string | null };
const watchKey = (userId: string) => `exoplanet-world:auto-watch:${userId}`;
const minutes = (time: number) => Math.round(time / 60_000);

/** Keeps auto mode moving while nobody is watching. Once a minute it compares the queue, and what each
 *  observation being worked on last reported, with the minute before. When work is queued and nothing has
 *  changed for a quarter of an hour it reloads the page, which restores the queue and the run in progress. An
 *  observation that stalls again after that is stopped so the ones behind it run. Each stall is written to
 *  the service log with what the queue was waiting on. */
export function AutoWatchdog({ user, jobs, browserJobs }: { user: { id: string } | null; jobs: Listed[]; browserJobs: Listed[] }) {
  const auto = useAutoMode(), stage = useAutoStage(), updating = useSiteUpdating();
  const userId = user?.id, on = auto.enabled && Boolean(userId);
  const { items } = useAutoQueue(userId);
  const { items: imports } = useAutoImports(userId);
  // The observations this tab's queue is on now. One it has started and set aside until the others finish is not stalled.
  const lanes = stage?.lanes.map(lane => lane.id).join() ?? "";
  const latest = useRef({ items, imports, jobs, browserJobs, updating, elsewhere: Boolean(stage?.elsewhere), lanes });
  useEffect(() => { latest.current = { items, imports, jobs, browserJobs, updating, elsewhere: Boolean(stage?.elsewhere), lanes }; });
  useEffect(() => {
    if (!on || !userId) return;
    let stop = () => {}, ended = false, updatingSince = 0, acting = false;
    const look = async () => {
      if (ended || acting) return;
      const now = Date.now(), current = latest.current;
      updatingSince = current.updating ? updatingSince || now : 0;
      const open = current.items.filter(item => item.state === "waiting" || item.state === "working");
      const account = new Map(current.jobs.map(job => [job.id, job])), local = new Map(current.browserJobs.map(job => [job.id, job]));
      const facts = (id: string) => `${watchedJob(account.get(id))}/${watchedJob(local.has(id) ? { ...local.get(id), log: local.get(id)!.logTail } : undefined)}`;
      const waitingImports = current.imports.filter(pick => pick.state === "waiting");
      const inHand = new Set(current.lanes.split(","));
      const subjects = [
        // Only runs in this browser are this tab's to unstick. A server run reports through the account's record.
        ...open.filter(item => item.state === "working" && item.execution === "browser" && inHand.has(item.id)).map(item => ({ id: item.id, mark: `${item.state}|${item.note ?? ""}|${facts(item.id)}` })),
        ...(open.length || waitingImports.length ? [{ id: WHOLE_QUEUE,
          mark: JSON.stringify([current.items.map(item => [item.id, item.state, item.note, item.attempts, item.interruptions]), current.imports.map(pick => [pick.key, pick.state, pick.note]), open.map(item => facts(item.id))]) }] : []),
      ];
      // Expected waits: another tab runs the queue, or a release is letting work finish.
      const paused = current.elsewhere || updatingSince > 0 && now - updatingSince < AUTO_UPDATE_ALLOWANCE_MS;
      let saved = null;
      try { saved = parseAutoWatch(window.localStorage.getItem(watchKey(userId))); } catch { /* Without storage each page load starts the watch afresh. */ }
      const { watch, action } = autoWatchTick(saved, subjects, current.items.map(item => item.id), now, paused);
      const save = (value: typeof watch) => { try { window.localStorage.setItem(watchKey(userId), JSON.stringify(value)); } catch { /* As above. */ } };
      if (!action) { save(watch); return; }
      acting = true;
      try {
        // A reload with the site out of reach would leave an error page that nobody is there to dismiss.
        const reachable = navigator.onLine !== false && await fetch("/api/health", { cache: "no-store" }).then(response => response.ok, () => false);
        if (!reachable || ended) return;  // The watch is left as it was, so the next look tries again.
        save(watch);
        const item = current.items.find(entry => entry.id === action.id);
        reportClientProblem({ kind: "auto-stall", ...(action.id ? { jobId: action.id } : {}),
          message: `No progress for ${minutes(action.waited)} minutes: ${action.kind === "reload" ? "reloading the page" : "setting the observation aside"}`,
          detail: action.id ? `${item?.state ?? "gone"} | ${item?.note ?? ""} | account ${watchedJob(account.get(action.id))} | browser ${watchedJob(local.get(action.id))}`
            : `${open.length} open, ${waitingImports.length} to import | ${open.slice(0, 6).map(entry => `${entry.state}:${facts(entry.id)}`).join(" ; ")}`.slice(0, 1500),
          context: { stalls: action.stalls, open: open.length, imports: waitingImports.length, updating: current.updating, hidden: document.visibilityState === "hidden" } });
        if (action.kind === "set-aside") {
          reportAutoReview(userId, action.id, { state: "blocked", message: `Auto mode made no progress on this observation for ${minutes(AUTO_STALL_MS)} minutes, even after reloading the page.` });
        }
        // The report above is sent before the page goes.
        await new Promise(resolve => setTimeout(resolve, 1500));
        if (!ended) window.location.reload();
      } finally { acting = false; }
    };
    const again = () => { stop = backgroundTimeout(() => { void look().finally(() => { if (!ended) again(); }); }, 60_000); };
    again();
    return () => { ended = true; stop(); };
  }, [on, userId]);
  return null;
}
