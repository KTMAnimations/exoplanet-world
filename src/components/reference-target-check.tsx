"use client";

import { useEffect, useState } from "react";
import { useObservationFetch } from "@/lib/execution-context";
import { apiErrorMessage, readApiResponse } from "@/lib/api-response";
import type { Pixel } from "@/lib/reduction-selection";
import { targetCheckIdentity, type TargetCheckResult } from "@/lib/target-check";

export function ReferenceTargetCheck({ jobId, reference, revision, target, paused, disabled }: {
  jobId: string; reference: string; revision: string; target: Pixel | null; paused: boolean; disabled: boolean;
}) {
  const fetch = useObservationFetch();
  const identity = targetCheckIdentity(jobId, reference, revision, target);
  const [attempt, setAttempt] = useState(0);
  const [notice, setNotice] = useState<{ identity: string; message: string; error?: boolean } | null>(null);
  useEffect(() => {
    if (!target || paused || disabled) return;
    const controller = new AbortController();
    let timer: ReturnType<typeof setTimeout>;
    const check = async () => {
      try {
        const response = await fetch(`/api/jobs/${jobId}/selection/target-check`, { method: "POST",
          headers: { "Content-Type": "application/json" }, cache: "no-store",
          body: JSON.stringify({ reference_file: reference, revision, target, calibrated: false }),
          signal: AbortSignal.any([controller.signal, AbortSignal.timeout(75_000)]) });
        // A serial browser worker may still be completing another aid. Wait
        // quietly without cancelling it or presenting a stale computation error.
        if (response.status === 409 && (await response.clone().json().catch(() => null))?.retry === true) {
          if (!controller.signal.aborted) timer = setTimeout(() => void check(), 1500);
          return;
        }
        const result = await readApiResponse<TargetCheckResult>(response, "Could not check the target pixels");
        if (controller.signal.aborted) return;
        if (!["clear", "warning", "not_applicable"].includes(result.state) || result.scope !== "reference" || result.blocking !== false
          || result.reference_file !== reference || result.revision !== revision
          || JSON.stringify(result.target) !== JSON.stringify(target)) throw new Error("The target selection changed. Retry the target check.");
        if (result.state !== "not_applicable" && (result.measurement?.method !== "EXOTIC fit_centroid"
          || result.measurement.runtime !== "wasm" || typeof result.measurement.available !== "boolean")) {
          throw new Error("The EXOTIC measurement check is unavailable.");
        }
        setNotice({ identity, message: result.message ?? "" });
      } catch (reason) {
        if (controller.signal.aborted) return;
        const message = `${apiErrorMessage(reason, "Could not check the target pixels.")} You can still run EXOTIC.`;
        setNotice({ identity, message, error: true });
      }
    };
    timer = setTimeout(() => void check(), 350);
    return () => { controller.abort(); clearTimeout(timer); };
    // The stable serialized identity includes the target coordinates.
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [fetch, identity, paused, disabled, attempt]);

  const current = notice?.identity === identity ? notice : null;
  if (!target || !current?.message) return null;
  return <p className="field-note" role="status">{current.message}
    {current.error && <button type="button" className="text-button" disabled={disabled || paused} onClick={() => { setNotice(null); setAttempt(value => value + 1); }}>Retry target check</button>}
  </p>;
}
