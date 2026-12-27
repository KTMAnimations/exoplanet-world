"use client";

import { useEffect, useRef } from "react";
import { PAGE_BUILD, currentSiteBuild, reportAutoReview, setAutoMoving, setSiteBuild, siteOutdated, useAutoImports, useAutoMode, useAutoQueue, useAutoStage, useSiteUpdating } from "@/lib/auto-mode";
import { AUTO_MOVE_IDLE_MS, AUTO_UPDATE_ALLOWANCE_MS, WHOLE_QUEUE, autoFitting, autoMoveStep, autoStatusDue, autoStatusLine, autoStopNotes, autoStopped, autoWatchTick, parseAutoWatch,
  watchedJob, type WatchedJob } from "@/lib/auto-watchdog";
import { AUTO_STALL_NOTE } from "@/lib/auto-queue";
import { backgroundTimeout } from "@/lib/background-timer";
import { canReloadForUpdate, reloadForUpdateOnce, reportClientProblem } from "@/lib/client-log";
import { reloadClosesSomething, reloadCutsWork } from "@/lib/reload-holds";

type Listed = WatchedJob & { id: string; logTail?: string | null; controlledHere?: boolean; serverMode?: boolean };
//whether site answers and which release
async function probe(): Promise<{ up: boolean; build: string | null }> {
  if (navigator.onLine === false) return { up: false, build: null };
  try {
    const body = await (await fetch("/api/health", { cache: "no-store" })).json() as { service?: unknown; build?: unknown } | null;
    return body?.service === "exoplanet-world-web" ? { up: true, build: typeof body.build === "string" ? body.build : null } : { up: false, build: null };
  } catch { return { up: false, build: null }; }
}
const watchKey = (userId: string) => `exoplanet-world:auto-watch:${userId}`;
const minutes = (time: number) => Math.round(time / 60_000);

//keeps auto mode moving unattended
export function AutoWatchdog({ user, jobs, browserJobs }: { user: { id: string } | null; jobs: Listed[]; browserJobs: Listed[] }) {
  const auto = useAutoMode(), stage = useAutoStage(), updating = useSiteUpdating();
  const userId = user?.id, on = auto.enabled && Boolean(userId);
  const { items } = useAutoQueue(userId);
  const { items: imports } = useAutoImports(userId);
  //observations this tab's queue is on
  const lanes = stage?.lanes.map(lane => lane.id).join() ?? "";
  const laneMessages = stage?.lanes.map(lane => `${lane.id.slice(0, 8)} ${lane.message}`).join(" ; ") ?? "";
  const laneProgress = new Map(stage?.lanes.map(lane => [lane.id, `${lane.message}|${lane.percent ?? ""}`]) ?? []);
  const latest = useRef({ items, imports, jobs, browserJobs, updating, elsewhere: Boolean(stage?.elsewhere), lanes, laneMessages, laneProgress });
  useEffect(() => { latest.current = { items, imports, jobs, browserJobs, updating, elsewhere: Boolean(stage?.elsewhere), lanes, laneMessages, laneProgress }; });
  useEffect(() => {
    if (!on || !userId) return;
    let stop = () => {}, ended = false, updatingSince = 0, acting = false, reported = 0, lastInput = Date.now();
    //never reload under active user
    const touched = () => { lastInput = Date.now(); };
    const inputs = ["pointerdown", "keydown", "wheel", "touchstart"] as const;
    for (const name of inputs) window.addEventListener(name, touched, { passive: true, capture: true });
    const look = async () => {
      if (ended || acting) return;
      const site = await probe();
      if (ended) return;
      if (site.up) setSiteBuild(site.build);
      const now = Date.now(), current = latest.current;
      updatingSince = current.updating ? updatingSince || now : 0;
      const open = current.items.filter(item => item.state === "waiting" || item.state === "working");
      const account = new Map(current.jobs.map(job => [job.id, job])), local = new Map(current.browserJobs.map(job => [job.id, job]));
      const facts = (id: string) => `${watchedJob(account.get(id))}/${watchedJob(local.has(id) ? { ...local.get(id), log: local.get(id)!.logTail } : undefined)}`;
      const waitingImports = current.imports.filter(pick => pick.state === "waiting");
      const inHand = new Set(current.lanes.split(","));
      //stopped queues report so they show remotely
      const stopped = autoStopped(current.items, current.imports);
      if (autoStatusDue(Boolean(open.length || waitingImports.length), stopped, now - reported)) {
        reported = now;
        const name = (id: string) => current.items.find(item => item.id === id)?.name ?? id.slice(0, 8);
        reportClientProblem({ kind: "auto-status", message: autoStatusLine(current.items, current.imports),
          detail: `${stopped ? `stopped: ${autoStopNotes(current.items, current.imports)} | ` : ""}${current.elsewhere ? "run by another tab" : current.laneMessages || "nothing in hand"} | ${open.filter(item => item.state === "working").map(item => `${name(item.id)}: ${facts(item.id)}`).join(" ; ")}`.slice(0, 1500),
          context: { updating: current.updating, outdated: siteOutdated(), site: currentSiteBuild(), hidden: document.visibilityState === "hidden", stopped } });
      }
      //reload onto newer release when idle
      const move = current.elsewhere || !canReloadForUpdate() || reloadClosesSomething() ? "stay" : autoMoveStep({ outdated: siteOutdated(), fitting: autoFitting(current.browserJobs) || current.lanes !== "",
        idle: document.visibilityState === "hidden" || now - lastInput >= AUTO_MOVE_IDLE_MS });
      setAutoMoving(move !== "stay");
      if (move === "reload") {
        acting = true;
        try {
          if (!site.up) return;
          reportClientProblem({ kind: "auto-update", message: "Reloading onto the new release", detail: `${PAGE_BUILD} → ${currentSiteBuild()}`,
            context: { open: open.length, imports: waitingImports.length } });
          await new Promise(resolve => setTimeout(resolve, 1500));
          if (!ended && !reloadForUpdateOnce()) setAutoMoving(false);
        } finally { acting = false; }
        return;
      }
      const subjects = [
        //only browser runs need unsticking here
        ...open.filter(item => item.state === "working" && item.execution === "browser" && inHand.has(item.id)).map(item => ({ id: item.id, mark: `${item.state}|${item.note ?? ""}|${facts(item.id)}|${current.laneProgress.get(item.id) ?? ""}` })),
        ...(open.length || waitingImports.length ? [{ id: WHOLE_QUEUE,
          mark: JSON.stringify([current.items.map(item => [item.id, item.state, item.note, item.attempts, item.interruptions]), current.imports.map(pick => [pick.key, pick.state, pick.note]), open.map(item => facts(item.id)), current.laneMessages]) }] : []),
      ];
      //expected waits are not stalls
      const paused = current.elsewhere || updatingSince > 0 && now - updatingSince < AUTO_UPDATE_ALLOWANCE_MS;
      let saved = null;
      try { saved = parseAutoWatch(window.localStorage.getItem(watchKey(userId))); } catch { /*without storage watch restarts each load*/ }
      const { watch, action } = autoWatchTick(saved, subjects, current.items.map(item => item.id), now, paused);
      const save = (value: typeof watch) => { try { window.localStorage.setItem(watchKey(userId), JSON.stringify(value)); } catch { /*same as above*/ } };
      if (!action) { save(watch); return; }
      //submit all still sending: watch stays so next look retries
      if (reloadCutsWork()) return;
      acting = true;
      try {
        if (!site.up) return;  //watch stays so next look retries
        save(watch);
        const item = current.items.find(entry => entry.id === action.id);
        reportClientProblem({ kind: "auto-stall", ...(action.id ? { jobId: action.id } : {}),
          message: `No progress for ${minutes(action.waited)} minutes: ${action.kind === "reload" ? "reloading the page" : "setting the observation aside"}`,
          detail: action.id ? `${item?.state ?? "gone"} | ${item?.note ?? ""} | account ${watchedJob(account.get(action.id))} | browser ${watchedJob(local.get(action.id))}`
            : `${open.length} open, ${waitingImports.length} to import | ${open.slice(0, 6).map(entry => `${entry.state}:${facts(entry.id)}`).join(" ; ")}`.slice(0, 1500),
          context: { stalls: action.stalls, open: open.length, imports: waitingImports.length, updating: current.updating, hidden: document.visibilityState === "hidden" } });
        if (action.kind === "set-aside") {
          reportAutoReview(userId, action.id, { state: "blocked", message: AUTO_STALL_NOTE });
        }
        //report is sent before page goes
        await new Promise(resolve => setTimeout(resolve, 1500));
        if (!ended) window.location.reload();
      } finally { acting = false; }
    };
    const again = () => { stop = backgroundTimeout(() => { void look().finally(() => { if (!ended) again(); }); }, 60_000); };
    again();
    return () => { ended = true; stop(); setAutoMoving(false); for (const name of inputs) window.removeEventListener(name, touched, { capture: true }); };
  }, [on, userId]);
  return null;
}
