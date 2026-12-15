"use client";

import { usePathname } from "next/navigation";
import { useEffect, useRef } from "react";
import { observeJobs, track } from "@/lib/activity-client";
import { pageEvent } from "@/lib/activity-events";
import type { JobRecord } from "@/lib/jobs";

export function SiteActivity() {
  const path = usePathname();
  const last = useRef("");
  useEffect(() => {
    const visit = () => {
      if (document.visibilityState !== "visible" || path === last.current) return;
      last.current = path;
      if (path !== "/privacy" && !path.includes("preview-internal")) track(pageEvent(path));
    };
    visit();
    document.addEventListener("visibilitychange", visit);
    return () => document.removeEventListener("visibilitychange", visit);
  }, [path]);
  return null;
}

export function JobActivity({ jobs, signedIn, choosing }: { jobs: JobRecord[]; signedIn: boolean; choosing: boolean }) {
  useEffect(() => { if (signedIn) track("signed_in"); }, [signedIn]);
  useEffect(() => { if (choosing) track("options"); }, [choosing]);
  useEffect(() => observeJobs(jobs), [jobs]);
  return null;
}
