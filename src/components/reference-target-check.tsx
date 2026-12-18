"use client";

import { useEffect, useState } from "react";
import { useObservationFetch } from "@/lib/execution-context";
import { apiErrorMessage, readApiResponse } from "@/lib/api-response";
import { backgroundTimeout } from "@/lib/background-timer";
import type { Pixel } from "@/lib/reduction-selection";
import { nightTargetNotice, targetCheckIdentity, targetFrameFlags, type TargetCheckNotice, type TargetCheckResult, type TargetFrameFlag } from "@/lib/target-check";

const AUTOMATIC_RETRIES = 3;
const REQUEST_TIMEOUT = 90_000;   // One request; the route allows the worker 75 s.
const DECISION_AFTER = 210_000;   // How long a busy engine is awaited before asking.
const QUIET_RETRY = 15_000;       // Spacing of attempts after the decision is on screen.

const NONE: string[] = [];

export function ReferenceTargetCheck({ jobId, reference, revision, target, excluded = NONE, paused, disabled, onCheck }: {
  jobId: string; reference: string; revision: string; target: Pixel | null; excluded?: string[]; paused: boolean; disabled: boolean;
  onCheck: (notice: TargetCheckNotice) => void;
}) {
  const fetch = useObservationFetch();
  const identity = targetCheckIdentity(jobId, reference, revision, target);
  const [attempt, setAttempt] = useState(0);
  const [notice, setNotice] = useState<TargetCheckNotice | null>(null);
  // The service's answer, kept so the night-wide warning follows later frame exclusions without another check.
  const [answer, setAnswer] = useState<{ identity: string; state: TargetCheckResult["state"]; message: string; frames: TargetFrameFlag[] } | null>(null);
  useEffect(() => {
    if (!target || paused || disabled) return;
    const controller = new AbortController();
    const started = Date.now();
    let failures = 0, reported = false;
    const publish = (next: TargetCheckNotice) => { setNotice(next); onCheck(next); };
    publish({ identity, state: "checking", message: "Checking target star…" });
    // Paced from a worker: a hidden tab holds a page timer back to the next whole second.
    let cancel = () => {};
    const later = (delay: number) => { if (!controller.signal.aborted) cancel = backgroundTimeout(() => void check(), delay); };
    // Ask for a decision once, then keep trying quietly: the engine was usually
    // busy or starting, and the answer arrives without anyone pressing Retry.
    const report = (reason: unknown) => {
      if (reported) return;
      reported = true;
      publish({ identity, state: "error", message: apiErrorMessage(reason, "Could not check the target pixels") });
    };
    const check = async () => {
      let conclusive = false;
      try {
        const response = await fetch(`/api/jobs/${jobId}/selection/target-check`, { method: "POST",
          headers: { "Content-Type": "application/json" }, cache: "no-store",
          body: JSON.stringify({ reference_file: reference, revision, target, calibrated: false }),
          signal: AbortSignal.any([controller.signal, AbortSignal.timeout(REQUEST_TIMEOUT)]) });
        // A serial browser worker may still be completing another aid. Wait
        // quietly without cancelling it or presenting a stale computation error.
        if (response.status === 409 && (await response.clone().json().catch(() => null))?.retry === true) {
          if (Date.now() - started >= DECISION_AFTER) report({ name: "TimeoutError" });
          const delay = reported ? QUIET_RETRY : 1500;
          if (response.whenUpdated) response.whenUpdated(controller.signal, check, delay);
          else later(delay);
          return;
        }
        const result = await readApiResponse<TargetCheckResult>(response, "Could not check the target pixels");
        if (controller.signal.aborted) return;
        conclusive = true;  // The service answered; a retry would repeat it.
        if (!["clear", "warning", "not_applicable"].includes(result.state) || result.scope !== "reference" || result.blocking !== false
          || result.reference_file !== reference || result.revision !== revision
          || JSON.stringify(result.target) !== JSON.stringify(target)) throw new Error("The target selection changed. Retry the target check.");
        if (result.state !== "not_applicable" && (result.measurement?.method !== "EXOTIC fit_centroid"
          || result.measurement.runtime !== "wasm" || result.measurement.available !== (result.state === "clear"))) {
          throw new Error("The EXOTIC measurement check is unavailable.");
        }
        const message = result.state === "warning"
          ? result.reason === "saturated" ? "Target is saturated in this reference frame. The reduction may fail."
            : "Target cannot be measured in this reference frame. The reduction may fail."
          : result.message || (result.state === "clear" ? "Target check passed." : "Target check does not apply to this image.");
        const answered = { identity, state: result.state, message, frames: targetFrameFlags(result.frames) };
        setAnswer(answered);
        publish(nightTargetNotice(answered, excluded));
      } catch (reason) {
        if (controller.signal.aborted) return;
        if (conclusive) { reported = false; report(reason); return; }
        // A cold engine or brief outage usually clears; retry before asking.
        if (!reported && ++failures <= AUTOMATIC_RETRIES) { later(2000 * failures); return; }
        report(reason);
        later(QUIET_RETRY);
      }
    };
    later(350);
    return () => { controller.abort(); cancel(); };
    // The stable serialized identity includes the target coordinates.
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [fetch, identity, paused, disabled, attempt, onCheck]);

  const excludedKey = excluded.join("\n");
  useEffect(() => {
    if (!answer || answer.identity !== identity || !answer.frames.length) return;
    onCheck(nightTargetNotice(answer, excluded));
    // The serialized exclusions stand in for the array.
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [answer, excludedKey, identity, onCheck]);

  const shown = notice?.identity === identity ? notice : null;
  const current = shown && answer?.identity === identity && shown.state !== "checking" && shown.state !== "error" ? nightTargetNotice(answer, excluded) : shown;
  if (!target || !current?.message) return null;
  const warning = current.state === "warning" || current.state === "error";
  return <p className={`field-note${warning ? " field-note--error" : ""}`} role={warning ? "alert" : "status"}>{current.message}
    {current.state === "error" && <button type="button" className="text-button" disabled={disabled || paused} onClick={() => {
      const next: TargetCheckNotice = { identity, state: "checking", message: "Checking target star…" };
      setNotice(next); onCheck(next); setAttempt(value => value + 1);
    }}>Retry target check</button>}
  </p>;
}
