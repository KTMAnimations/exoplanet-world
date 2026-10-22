"use client";

import { useEffect, useRef } from "react";
import { LoaderCircle } from "lucide-react";
import type { JobRecord } from "@/lib/jobs";
import { QuickLookCurve } from "@/components/quick-look-curve";

export function ReductionRun({ job, execution = "server" }: { job: JobRecord; execution?: "server" | "browser" }) {
  const logRef = useRef<HTMLPreElement>(null);
  useEffect(() => {
    if (logRef.current) logRef.current.scrollTop = logRef.current.scrollHeight;
  }, [job.logTail]);
  const registration = /^Registering frame (\d+) of (\d+)$/.exec(job.message);
  const photometry = /^Testing photometry · (\d+) of (\d+) combinations$/.exec(job.message);
  const fit = /^EXOTIC posterior fit · current pass (\d+(?:\.\d+)?)%$/.exec(job.message);
  const counted = registration ?? photometry;
  const total = counted ? Number(counted[2]) : 0;
  const phaseProgress = counted && total > 0 ? Number(counted[1]) / total * 100 : fit ? Number(fit[1]) : null;
  const progress = phaseProgress !== null ? Math.round(Math.min(100, Math.max(0, phaseProgress)) * 10) / 10 : null;
  const phaseLabel = registration ? "Frame registration" : photometry ? "Photometry combinations" : fit ? "Current fit pass" : "Reduction activity";
  return <section className="single-task single-task--run">
    <span className="single-task__icon"><LoaderCircle className="spin" /></span>
    <h2>{job.message}</h2>
    <p>{job.target ? `${job.target} · ${job.telescope ?? "Unknown telescope"} · ${job.frameCount ?? "—"} ${job.sourceName.toLowerCase().endsWith(".txt") ? "measurements" : "frames"}` : job.sourceName}</p>
    <div className="run-progress">
      {progress !== null && <div className="run-progress__label"><span>{phaseLabel}</span><span>{progress}%</span></div>}
      <div className={`run-meter${progress === null ? " run-meter--indeterminate" : ""}`} role="progressbar" aria-label={phaseLabel}
        aria-valuemin={0} aria-valuemax={100} aria-valuenow={progress ?? undefined} aria-valuetext={job.message}>
        <i style={progress === null ? undefined : { width: `${progress}%` }} />
      </div>
    </div>
    {job.state === "running" && !job.sourceName.toLowerCase().endsWith(".txt") && <QuickLookCurve key={job.id} jobId={job.id} />}
    <div className="run-log" aria-label="Live EXOTIC output"><div className="run-log__head"><span>EXOTIC 4.3.1</span><span>Overall estimate · {job.progress}%</span></div><pre ref={logRef}>{job.logTail || "Waiting for EXOTIC output…"}</pre></div>
    <small className="single-task__note">{execution === "browser" ? "Keep this tab open until the reduction finishes." : "You can leave this page while the reduction runs."}</small>
  </section>;
}

