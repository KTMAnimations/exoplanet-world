import { Download, LoaderCircle } from "lucide-react";
import { createContext, useContext, useEffect, useRef, useState, type ReactNode } from "react";
import { ApiResponseError, apiErrorMessage, readApiResponse } from "@/lib/api-response";
import { romanRead } from "@/lib/roman-client";
import type { Disposition, RomanDecision, RomanInventory, RomanResult, RomanRun } from "@/lib/roman-types";
import styles from "./roman.module.css";

export const SignIn = createContext<() => void>(() => {});
export const decisions: Record<RomanDecision, string> = {
  unreviewed: "Unreviewed", follow_up: "Follow-up", uncertain: "Uncertain", rejected: "Rejected",
};
export const kinds: Record<RomanResult["kind"], string> = {
  transit: "Periodic dip", single_dip: "Single dip", microlensing: "Lens fit",
  short_lens: "Short lens fit", no_signal: "No signal", failed: "Search failed",
};
export const dispositions: Record<Disposition, string> = {
  check_field: "Check the field", counterpart: "Possible counterpart", inconclusive: "Inconclusive",
  anomaly: "Lens anomaly", rising: "Rising event", review: "Needs review",
};
export const dataKinds: Record<RomanRun["data_kind"], string> = {
  synthetic: "Simulated", science: "Survey", commissioning: "Commissioning", imported: "Uploaded",
};

export function format(value: unknown, digits = 2) {
  if (typeof value !== "number" || !Number.isFinite(value)) return "—";
  if (digits > 0 && value !== 0 && Math.abs(value) < 10 ** -digits) return value.toExponential(2);
  return value.toLocaleString("en-US", { maximumFractionDigits: digits, useGrouping: false });
}

export const withUnit = (value: unknown, unit: string, digits = 2) =>
  typeof value === "number" && Number.isFinite(value) ? `${format(value, digits)} ${unit}` : "—";

export function utc(value: string, showZone = true) {
  const time = new Date(value);
  return Number.isNaN(time.getTime()) ? "—" : time.toISOString().slice(0, 16).replace("T", " ") + (showZone ? " UTC" : "");
}

export function ArchiveInventory({ info, preview = false }: { info: RomanInventory; preview?: boolean }) {
  const size = info.bytes >= 1e9 ? withUnit(info.bytes / 1e9, "GB") : withUnit(info.bytes / 1e6, "MB");
  return <div className={styles.stack}>
    <p>MAST · {utc(info.checked_utc)}</p>
    {info.exposures > 0 ? <>
      <Metrics items={{
        "Public exposures": info.exposures, Visits: info.visits, "Product size": size,
        "Time span": withUnit(info.span_hours, "h"),
        "Median spacing": info.median_spacing_s == null ? null : withUnit(info.median_spacing_s / 60, "min"),
        "Largest pointing offset": withUnit(info.max_offset_deg, "°", 4),
        "First start": info.first_utc && utc(info.first_utc), "Last end": info.last_utc && utc(info.last_utc),
      }} />
      {preview && <p>Starting a search checks MAST again. Exposure counts can change.</p>}
    </> : <p>No public products matched this selection.</p>}
    {preview && <Notices messages={info.warnings} />}
  </div>;
}

type Snapshot<T> = { path: string; owner?: string; data?: T; error?: unknown };

// One request at a time. Pause polling in background tabs, refresh on return,
// and never show another run's data while switching deep links.
export function useRomanRead<T>(path: string | null, delay?: (data: T) => number, owner?: string) {
  const [snapshot, setSnapshot] = useState<Snapshot<T>>();
  const [revision, setRevision] = useState(0);
  const mutation = useRef(0);
  useEffect(() => {
    if (path === null) return;
    const controller = new AbortController();
    let timer: number | undefined;
    let reading = false;
    async function load() {
      if (path === null || reading || controller.signal.aborted) return;
      window.clearTimeout(timer);
      reading = true;
      const version = mutation.current;
      try {
        const data = await romanRead<T>(path, controller.signal);
        if (controller.signal.aborted || version !== mutation.current) return;
        setSnapshot({ path, owner, data });
        const period = delay?.(data);
        if (period && !document.hidden) timer = window.setTimeout(load, period);
      } catch (error) {
        if (controller.signal.aborted || version !== mutation.current) return;
        setSnapshot(previous => ({
          path, owner, error,
          data: previous?.path === path && previous.owner === owner && !(error instanceof ApiResponseError && [401, 403, 404].includes(error.status))
            ? previous.data : undefined,
        }));
        if (delay && !document.hidden && (!(error instanceof ApiResponseError) || error.status >= 500 || error.status === 429)) {
          timer = window.setTimeout(load, 30_000);
        }
      } finally {
        reading = false;
      }
    }
    function onVisible() {
      if (document.hidden) window.clearTimeout(timer);
      else void load();
    }
    void load();
    if (delay) document.addEventListener("visibilitychange", onVisible);
    return () => {
      controller.abort();
      window.clearTimeout(timer);
      document.removeEventListener("visibilitychange", onVisible);
    };
  }, [path, revision, delay, owner]);

  const current = snapshot?.path === path && snapshot?.owner === owner ? snapshot : undefined;
  return {
    data: current?.data, error: current?.error,
    retry: () => setRevision(n => n + 1),
    replace: (data: T) => {
      if (path === null) return;
      // A slow read must not overwrite a newer decision or activity response.
      mutation.current++;
      setSnapshot({ path, owner, data });
      if (delay?.(data)) setRevision(n => n + 1);
    },
  };
}

export function Loading({ children }: { children: ReactNode }) {
  return <div className={styles.loading} role="status"><LoaderCircle className="spin" size={17} aria-hidden />{children}</div>;
}

export function Problem({ error, retry }: { error: unknown; retry?: () => void }) {
  const signIn = useContext(SignIn);
  if (!error) return null;
  const expired = error instanceof ApiResponseError && error.status === 401;
  return <div role="alert" className={styles.problem}>
    <span>{expired ? "Your session expired." : apiErrorMessage(error, "Could not complete this request")}</span>
    {expired && <button type="button" className="secondary-button" onClick={signIn}>Sign in</button>}
    {retry && <button type="button" className="secondary-button" onClick={retry}>Try again</button>}
  </div>;
}

export function Metrics({ items }: { items: Record<string, ReactNode> }) {
  return <dl className={styles.metrics}>
    {Object.entries(items).map(([label, value]) => value != null && <div key={label}><dt>{label}</dt><dd>{value}</dd></div>)}
  </dl>;
}

export function Warnings({ messages }: { messages: string[] }) {
  if (messages.length <= 2) return <Notices messages={messages} />;
  return <details className={styles.warnings}>
    <summary>{messages.length} warnings · {messages[0]}</summary>
    <Notices messages={messages.slice(1)} />
  </details>;
}

export function Notices({ messages }: { messages: string[] }) {
  return messages.length ? <ul className={styles.notices}>
    {[...new Set(messages)].map(value => <li key={value}>{value}</li>)}
  </ul> : null;
}

export function ExportButton({ path, label, id, revision }: { path: string; label: string; id: string; revision?: number }) {
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<unknown>();
  async function download() {
    setBusy(true);
    setError(undefined);
    try {
      const suffix = revision ? `?revision=${revision}` : "";
      const response = await fetch(`/api/roman${path}/export${suffix}`, { cache: "no-store" });
      if (!response.ok) await readApiResponse(response, "Could not download the evidence");
      if (!/application\/(zip|octet-stream|x-zip-compressed)/i.test(response.headers.get("Content-Type") ?? "")) {
        throw new Error("The evidence file is unavailable. Try again.");
      }
      const url = URL.createObjectURL(await response.blob());
      const link = document.createElement("a");
      link.href = url;
      link.download = `roman-${id}${revision ? "-r" + revision : ""}.zip`;
      link.click();
      window.setTimeout(() => URL.revokeObjectURL(url), 60_000);
    } catch (error) {
      setError(error);
    } finally {
      setBusy(false);
    }
  }
  return <div className={styles.export}>
    <button type="button" className="secondary-button" disabled={busy} onClick={download}>
      {busy ? <LoaderCircle className="spin" aria-hidden /> : <Download aria-hidden />}
      {busy ? "Preparing ZIP…" : label}
    </button>
    <Problem error={error} />
  </div>;
}
