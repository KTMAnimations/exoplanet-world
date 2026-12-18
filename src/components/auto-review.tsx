"use client";

import { useEffect, useLayoutEffect, useRef } from "react";
import { backgroundTimeout } from "@/lib/background-timer";
import { useSiteUpdating } from "@/lib/auto-mode";

/** `note` records a choice auto mode made for the observation, kept on its queue row. */
export type AutoReviewStatus = { state: "working" | "blocked"; message: string; note?: string; bad?: string };

/** What auto mode does with the review as it stands. The review decides; this component only carries it out. */
export type AutoDecision<Step extends string = string> =
  /** Something is still running. After `patience` with no change, auto mode stops with `giveUp`. */
  | { kind: "wait"; message: string; patience?: number; giveUp?: string }
  /** A person has to decide. With `bad`, the data itself is unusable for that reason and nobody is asked to review it. */
  | { kind: "blocked"; message: string; bad?: string }
  /** The step a person would take next. `key` identifies it so it is taken once for each state of the review. */
  | { kind: "act"; step: Step; key: string; message: string; note?: string };

const DEFAULT_PATIENCE = 30 * 60_000;
// A step that leaves the review asking for the same step did not work.
const STEP_SETTLE = 20_000;
const STEP_REPEATS = 5;

/** Carries out the review's decisions for an observation in the auto queue. Renders nothing. */
export function AutoReview<Step extends string>({ decision: asked, onStep, onStatus }: {
  decision: AutoDecision<Step>; onStep?: (step: Step) => void; onStatus?: (status: AutoReviewStatus) => void;
}) {
  // A deployment is letting running work finish. No further step is taken until it is through, so nothing new starts.
  const updating = useSiteUpdating();
  const decision: AutoDecision<Step> = updating && asked.kind === "act"
    ? { kind: "wait", message: "Waiting for a site update", patience: 90 * 60_000, giveUp: "The site update did not finish." } : asked;
  const latest = useRef(decision);
  const take = useRef(onStep);
  // The caller's handler may be a new function on every render; only a change of decision restarts the work.
  const report = useRef(onStatus);
  useLayoutEffect(() => { latest.current = decision; report.current = onStatus; take.current = onStep; });
  const runs = useRef(new Map<string, number>());
  const identity = decision.kind === "act" ? `act:${decision.key}` : `${decision.kind}:${decision.kind === "blocked" && decision.bad || ""}:${decision.message}`;
  useEffect(() => {
    const current = latest.current;
    if (current.kind === "blocked") { report.current?.({ state: "blocked", message: current.message, ...(current.bad ? { bad: current.bad } : {}) }); return; }
    report.current?.({ state: "working", message: current.message });
    if (current.kind === "wait") {
      const timer = setTimeout(() => report.current?.({ state: "blocked", message: current.giveUp ?? `No progress: ${current.message}` }), current.patience ?? DEFAULT_PATIENCE);
      return () => clearTimeout(timer);
    }
    const count = runs.current.get(current.key) ?? 0;
    if (count >= STEP_REPEATS) { report.current?.({ state: "blocked", message: `${current.message} kept repeating.` }); return; }
    let settle: ReturnType<typeof setTimeout> | undefined;
    // Timers in a hidden tab can wait a minute; the queue has to keep moving there.
    const cancel = backgroundTimeout(() => {
      const step = latest.current;
      if (step.kind !== "act" || step.key !== current.key) return;
      runs.current.set(step.key, count + 1);
      take.current?.(step.step);
      if (step.note) report.current?.({ state: "working", message: step.message, note: step.note });
      settle = setTimeout(() => report.current?.({ state: "blocked", message: `${current.message} did not finish.` }), STEP_SETTLE);
    }, 0);
    return () => { cancel(); clearTimeout(settle); };
  }, [identity]);
  return null;
}
