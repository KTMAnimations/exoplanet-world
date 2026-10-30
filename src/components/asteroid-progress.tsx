import type { ReactNode } from "react";
import styles from "./asteroids.module.css";

/** A bar describes the current stage, never an estimated overall completion. */
export function AsteroidProgress({ label, message, completed, total, action }: {
  label: string; message?: string; completed?: number; total?: number; action?: ReactNode;
}) {
  const detail = message?.replace(/ · on this device$/, "");
  const count = detail?.match(/^(?:Step \d of \d · )?(Loading images|Preparing analysis|Loading analysis inputs|Measuring exposure|Measuring marked motion|Checking known objects) (\d+) \/ (\d+)/);
  if (completed === undefined && count) {
    // Measurement announces an exposure before it has finished processing it.
    completed = Number(count[2]) - (count[1].startsWith("Measuring") ? 1 : 0);
    total = Number(count[3]);
  }
  const measurable = total !== undefined && total > 0 && completed !== undefined;
  return <div className={styles.inlineProgress} role="status">
    <div className={styles.progressHeading}><span>{label}</span>{action}</div>
    {detail && <p>{detail}</p>}
    <progress aria-label={label} aria-valuetext={detail} max={measurable ? total : 1}
      value={measurable ? Math.max(0, Math.min(total!, completed!)) : undefined} />
  </div>;
}
