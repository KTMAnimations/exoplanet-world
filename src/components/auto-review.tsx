"use client";

import { useEffect, useLayoutEffect, useRef } from "react";
import { backgroundTimeout } from "@/lib/background-timer";
import { useSiteUpdating } from "@/lib/auto-mode";

//choice auto mode made for observation
export type AutoReviewStatus = { state: "working" | "blocked"; message: string; candidate?: string; temporary?: boolean; note?: string; bad?: string };

//what auto mode does with review
export type AutoDecision<Step extends string = string> =
  //still running so wait then give up
  | { kind: "wait"; message: string; patience?: number; giveUp?: string }
  //person must decide unless data bad
  | { kind: "blocked"; message: string; bad?: string }
  //next step a person would take
  | { kind: "act"; step: Step; key: string; message: string; note?: string };

const DEFAULT_PATIENCE = 30 * 60_000;
//repeating step means it did not work
const STEP_SETTLE = 20_000;
const STEP_REPEATS = 5;

function decisionKey(decision: AutoDecision) {
  if (decision.kind === "act") return `act:${decision.key}`;
  if (decision.kind === "wait") return JSON.stringify(["wait", decision.message, decision.patience ?? DEFAULT_PATIENCE, decision.giveUp]);
  return `blocked:${decision.bad ?? ""}:${decision.message}`;
}

//carries out review decisions for queue
export function AutoReview<Step extends string>({ decision: asked, onStep, onStatus }: {
  decision: AutoDecision<Step>; onStep?: (step: Step) => void; onStatus?: (status: AutoReviewStatus) => void;
}) {
  //pause deadlines while services drain
  const updating = useSiteUpdating();
  const decision: AutoDecision<Step> = updating && asked.kind !== "blocked"
    ? { kind: "wait", message: "Waiting for a site update", patience: 90 * 60_000, giveUp: "The site update did not finish." } : asked;
  const latest = useRef(decision);
  const take = useRef(onStep);
  //only a decision change restarts work
  const report = useRef(onStatus);
  useLayoutEffect(() => { latest.current = decision; report.current = onStatus; take.current = onStep; });
  const runs = useRef(new Map<string, number>());
  const identity = decisionKey(decision);
  useEffect(() => {
    const current = latest.current;
    if (current.kind === "blocked") { report.current?.({ state: "blocked", message: current.message, ...(current.bad ? { bad: current.bad } : {}) }); return; }
    report.current?.({ state: "working", message: current.message });
    if (current.kind === "wait") {
      return backgroundTimeout(() => {
        if (decisionKey(latest.current) === identity) report.current?.({ state: "blocked", message: current.giveUp ?? `No progress: ${current.message}` });
      }, current.patience ?? DEFAULT_PATIENCE);
    }
    const count = runs.current.get(current.key) ?? 0;
    if (count >= STEP_REPEATS) { report.current?.({ state: "blocked", message: `${current.message} kept repeating.` }); return; }
    let settle: (() => void) | undefined;
    //hidden tab timers can lag
    const cancel = backgroundTimeout(() => {
      const step = latest.current;
      if (step.kind !== "act" || step.key !== current.key) return;
      runs.current.set(step.key, count + 1);
      take.current?.(step.step);
      if (step.note) report.current?.({ state: "working", message: step.message, note: step.note });
      settle = backgroundTimeout(() => {
        if (decisionKey(latest.current) === identity) report.current?.({ state: "blocked", message: `${current.message} did not finish.` });
      }, STEP_SETTLE);
    }, 0);
    return () => { cancel(); settle?.(); };
  }, [identity]);
  return null;
}
