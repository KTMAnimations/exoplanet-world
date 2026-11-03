import type { ReactNode } from "react";
import { LoaderCircle } from "lucide-react";
import styles from "./asteroids.module.css";

/**
 * The same progress card reductions show while plate solving or checking
 * comparison stars. A bar describes the current stage, never an estimated
 * overall completion. Compact cards sit inline beside other content.
 */
export function AsteroidProgress({ label, message, completed, total, action, compact }: {
  label: string; message?: string; completed?: number; total?: number; action?: ReactNode; compact?: boolean;
}) {
  const detail = message?.replace(/ · on this device$/, "");
  const count = detail?.match(/^(?:Step \d of \d · )?(Loading images|Preparing analysis|Loading analysis inputs|Measuring exposure|Measuring marked motion|Checking known objects) (\d+) \/ (\d+)/);
  if (completed === undefined && count) {
    // Measurement announces an exposure before it has finished processing it.
    completed = Number(count[2]) - (count[1].startsWith("Measuring") ? 1 : 0);
    total = Number(count[3]);
  }
  const done = total !== undefined && total > 0 && completed !== undefined ? Math.max(0, Math.min(total, completed)) : null;
  const percent = done === null ? null : Math.round(100 * done / total!);
  const body = <>
    {compact ? <strong>{label}</strong> : <h2>{label}</h2>}
    {detail && percent === null && <p>{detail}</p>}
    <div className="run-progress">
      {percent !== null && <div className="run-progress__label"><span>{detail ?? `${done} of ${total}`}</span><span>{percent}%</span></div>}
      <div className={`run-meter${percent === null ? " run-meter--indeterminate" : ""}`} role="progressbar" aria-label={label}
        aria-valuemin={0} aria-valuemax={done === null ? 1 : total} aria-valuenow={done ?? undefined} aria-valuetext={detail}>
        <i style={percent === null ? undefined : { width: `${percent}%` }} />
      </div>
    </div>
    {action && <div className="task-controls">{action}</div>}
  </>;
  return <section className={`single-task single-task--run ${compact ? styles.compactProgress : styles.progress}`} role="status">
    <span className="single-task__icon"><LoaderCircle className="spin" /></span>
    {compact ? <div className={styles.compactBody}>{body}</div> : body}
  </section>;
}
