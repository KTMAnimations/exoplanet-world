"use client";

import { useEffect, useState } from "react";
import { useObservationFetch } from "@/lib/execution-context";
import { apiErrorMessage, readApiResponse } from "@/lib/api-response";
import type { Pixel } from "@/lib/reduction-selection";
import { targetCheckIdentity, type TargetCheckNotice, type TargetCheckResult } from "@/lib/target-check";

const AUTOMATIC_RETRIES = 3;

export function ReferenceTargetCheck({ jobId, reference, revision, target, paused, disabled, onCheck }: {
  jobId: string; reference: string; revision: string; target: Pixel | null; paused: boolean; disabled: boolean;
  onCheck: (notice: TargetCheckNotice) => void;
}) {
  const fetch = useObservationFetch();
  const identity = targetCheckIdentity(jobId, reference, revision, target);
  const [attempt, setAttempt] = useState(0);
  const [notice, setNotice] = useState<TargetCheckNotice | null>(null);
  useEffect(() => {
    if (!target || paused || disabled) return;
    const controller = new AbortController();
    const signal = AbortSignal.any([controller.signal, AbortSignal.timeout(210_000)]);
    let failures = 0, conclusive = false;
    const publish = (next: TargetCheckNotice) => { setNotice(next); onCheck(next); };
    publish({ identity, state: "checking", message: "Checking target star…" });
    let timer: ReturnType<typeof setTimeout>;
    const check = async () => {
      try {
        if (signal.aborted) throw signal.reason;
        const response = await fetch(`/api/jobs/${jobId}/selection/target-check`, { method: "POST",
          headers: { "Content-Type": "application/json" }, cache: "no-store",
          body: JSON.stringify({ reference_file: reference, revision, target, calibrated: false }),
          signal });
        // A serial browser worker may still be completing another aid. Wait
        // quietly without cancelling it or presenting a stale computation error.
        if (response.status === 409 && (await response.clone().json().catch(() => null))?.retry === true) {
          if (!controller.signal.aborted) timer = setTimeout(() => void check(), 1500);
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
        publish({ identity, state: result.state, message });
      } catch (reason) {
        if (controller.signal.aborted) return;
        // A cold engine or brief outage usually clears; retry before asking.
        if (!conclusive && !signal.aborted && ++failures <= AUTOMATIC_RETRIES) {
          timer = setTimeout(() => void check(), 2000 * failures);
          return;
        }
        publish({ identity, state: "error", message: apiErrorMessage(reason, "Could not check the target pixels") });
      }
    };
    timer = setTimeout(() => void check(), 350);
    return () => { controller.abort(); clearTimeout(timer); };
    // The stable serialized identity includes the target coordinates.
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [fetch, identity, paused, disabled, attempt, onCheck]);

  const current = notice?.identity === identity ? notice : null;
  if (!target || !current?.message) return null;
  const warning = current.state === "warning" || current.state === "error";
  return <p className={`field-note${warning ? " field-note--error" : ""}`} role={warning ? "alert" : "status"}>{current.message}
    {current.state === "error" && <button type="button" className="text-button" disabled={disabled || paused} onClick={() => {
      const next: TargetCheckNotice = { identity, state: "checking", message: "Checking target star…" };
      setNotice(next); onCheck(next); setAttempt(value => value + 1);
    }}>Retry target check</button>}
  </p>;
}
