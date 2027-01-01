"use client";

import { useEffect, useState } from "react";
import { useObservationFetch } from "@/lib/execution-context";
import { apiErrorMessage, readApiResponse } from "@/lib/api-response";
import { backgroundTimeout } from "@/lib/background-timer";
import type { Pixel } from "@/lib/reduction-selection";
import { nightTargetNotice, targetCheckIdentity, targetFrameFlags, type TargetCheckNotice, type TargetCheckResult, type TargetFrameFlag } from "@/lib/target-check";

const AUTOMATIC_RETRIES = 3;
const REQUEST_TIMEOUT = 90_000;   //route allows worker 75 s
const DECISION_AFTER = 210_000;   //wait this long before asking
const QUIET_RETRY = 15_000;       //retry spacing after decision shown

const NONE: string[] = [];

export function ReferenceTargetCheck({ jobId, reference, revision, target, excluded = NONE, paused, disabled, onCheck, verifySequence = false, alignmentFiles = NONE, registrationPlanet }: {
  jobId: string; reference: string; revision: string; target: Pixel | null; excluded?: string[]; paused: boolean; disabled: boolean;
  onCheck: (notice: TargetCheckNotice) => void;
  verifySequence?: boolean;
  alignmentFiles?: string[];
  registrationPlanet?: string;
}) {
  const fetch = useObservationFetch();
  const identity = targetCheckIdentity(jobId, reference, revision, target);
  const alignmentKey = JSON.stringify(alignmentFiles);
  const [attempt, setAttempt] = useState(0);
  const [notice, setNotice] = useState<TargetCheckNotice | null>(null);
  //keep answer so warning follows exclusions
  const [answer, setAnswer] = useState<{ identity: string; state: TargetCheckResult["state"]; message: string; frames: TargetFrameFlag[] } | null>(null);
  useEffect(() => {
    if (!target || paused || disabled) return;
    const controller = new AbortController();
    const started = Date.now();
    let failures = 0, reported = false;
    const publish = (next: TargetCheckNotice) => { setNotice(next); onCheck(next); };
    publish({ identity, state: "checking", message: "Checking target star…" });
    //paced from worker so hidden tabs work
    let cancel = () => {};
    const later = (delay: number) => { if (!controller.signal.aborted) cancel = backgroundTimeout(() => void check(), delay); };
    //ask once then keep retrying quietly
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
          body: JSON.stringify({ reference_file: reference, revision, target, calibrated: false, ...(verifySequence ? { verify_sequence: true } : {}),
            ...(alignmentFiles.length ? { check_alignment: alignmentFiles, registration_planet: registrationPlanet } : {}) }),
          signal: AbortSignal.any([controller.signal, AbortSignal.timeout(verifySequence || alignmentFiles.length ? 8 * 60_000 : REQUEST_TIMEOUT)]) });
        //wait quietly while worker finishes another aid
        if (response.status === 409 && (await response.clone().json().catch(() => null))?.retry === true) {
          if (Date.now() - started >= DECISION_AFTER) report({ name: "TimeoutError" });
          const delay = reported ? QUIET_RETRY : 1500;
          if (response.whenUpdated) response.whenUpdated(controller.signal, check, delay);
          else later(delay);
          return;
        }
        const result = await readApiResponse<TargetCheckResult>(response, "Could not check the target pixels");
        if (controller.signal.aborted) return;
        conclusive = true;  //service answered so retry would repeat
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
        const complete = verifySequence && result.sequence_checked === true;
        const aligned = Array.isArray(result.aligned) && alignmentFiles.length
          ? alignmentFiles.filter(path => result.aligned!.includes(path)) : undefined;
        const alternateReference = registrationPlanet && result.aligned?.length === 0 && alignmentFiles[0] === reference
          && result.alternate_reference && alignmentFiles.indexOf(result.alternate_reference) > 0 ? result.alternate_reference : undefined;
        const answered = { identity, state: result.state, message, complete, aligned, alternateReference,
          saturatedReference: result.reason === "saturated", frames: targetFrameFlags(result.frames, complete) };
        setAnswer(answered);
        publish(nightTargetNotice(answered, excluded));
      } catch (reason) {
        if (controller.signal.aborted) return;
        if (conclusive) { reported = false; report(reason); return; }
        //retry before asking on brief outages
        if (!reported && ++failures <= AUTOMATIC_RETRIES) { later(2000 * failures); return; }
        report(reason);
        later(QUIET_RETRY);
      }
    };
    later(350);
    return () => { controller.abort(); cancel(); };
    //identity includes target coordinates
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [fetch, identity, paused, disabled, attempt, onCheck, verifySequence, alignmentKey, registrationPlanet]);

  const excludedKey = excluded.join("\n");
  useEffect(() => {
    if (!answer || answer.identity !== identity || !answer.frames.length) return;
    onCheck(nightTargetNotice(answer, excluded));
    //serialized exclusions stand in for array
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
