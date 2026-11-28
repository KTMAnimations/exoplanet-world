"use client";

import { useContext, useEffect, useRef } from "react";
import { LoaderCircle } from "lucide-react";
import { reductionProgress } from "@/lib/reduction-progress";
import type { JobRecord } from "@/lib/jobs";
import { ExecutionContext } from "@/lib/execution-context";
import { QuickLookCurve } from "@/components/quick-look-curve";
import { ActivityElapsed } from "@/components/activity-elapsed";
import { KeepRunningNote } from "@/components/keep-running";

export function ReductionRun({ job, execution }: { job: JobRecord; execution?: "server" | "browser" }) {
  const contextExecution = useContext(ExecutionContext);
  const runtime = execution ?? contextExecution;
  const logRef = useRef<HTMLPreElement>(null);
  useEffect(() => {
    if (logRef.current) logRef.current.scrollTop = logRef.current.scrollHeight;
  }, [job.logTail]);
  const phase = reductionProgress(job.message);
  const progress = phase?.percent ?? null;
  const phaseLabel = phase?.label ?? "Reduction activity";
  return <section className="single-task single-task--run">
    <span className="single-task__icon"><LoaderCircle className="spin" /></span>
    <h2>{job.message}</h2>
    <ActivityElapsed key={`${job.id}:${phase?.label ?? job.message}`} />
    <p>{job.target ? `${job.target} · ${job.telescope ?? "Unknown telescope"} · ${job.frameCount ?? "—"} ${job.sourceName.toLowerCase().endsWith(".txt") ? "measurements" : "frames"}` : job.sourceName}</p>
    {runtime === "browser" && <KeepRunningNote activity={{ id: `observation:${job.id}`, title: job.target || job.sourceName, message: job.message, percent: progress }} />}
    <div className="run-progress">
      {progress !== null && <div className="run-progress__label"><span>{phaseLabel}</span><span>{progress}%</span></div>}
      <div className={`run-meter${progress === null ? " run-meter--indeterminate" : ""}`} role="progressbar" aria-label={phaseLabel}
        aria-valuemin={0} aria-valuemax={100} aria-valuenow={progress ?? undefined} aria-valuetext={job.message}>
        <i style={progress === null ? undefined : { width: `${progress}%` }} />
      </div>
    </div>
    {job.state === "running" && !job.sourceName.toLowerCase().endsWith(".txt") && <QuickLookCurve key={job.id} jobId={job.id} target={job.target} />}
    <div className="run-log" aria-label="Live EXOTIC output"><div className="run-log__head"><span>EXOTIC 4.3.1</span><span>Overall estimate · {job.progress}%</span></div><pre ref={logRef}>{job.logTail || "Waiting for EXOTIC output…"}</pre></div>
    {runtime !== "browser" && <small className="single-task__note">You can leave this page while the reduction runs.</small>}
  </section>;
}

