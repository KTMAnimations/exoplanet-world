import type { Dispatch, ReactNode, SetStateAction } from "react";
import type { ArchiveRun } from "@/lib/microobservatory";
import type { LcoSession } from "@/lib/lco-sessions";

export function LcoSessionList({ sessions, renderRun, expanded, setExpanded }: {
  sessions: LcoSession[];
  renderRun: (run: ArchiveRun, grouped: boolean) => ReactNode;
  expanded: Set<string>;
  setExpanded: Dispatch<SetStateAction<Set<string>>>;
}) {
  return <ul className="archive-runs lco-session-list" aria-label="LCO observing sessions">{sessions.map(({ key, runs }) => {
    const first = runs[0];
    if (runs.length === 1) return renderRun(first, false);
    return <li key={key} className="lco-session"><details open={expanded.has(key)} onToggle={event => {
      const open = event.currentTarget.open;
      setExpanded(current => {
        if (current.has(key) === open) return current;
        const next = new Set(current);
        if (open) next.add(key); else next.delete(key);
        return next;
      });
    }}>
      <summary>
        <span className="archive-run__identity"><strong>{first.host ?? first.target}</strong><span>{first.night} · {first.site} · {first.telescope}</span>
          {first.timing && <small>{first.filter} · {first.timing.label}</small>}
          {runs.every(run => run.badData) ? <small>All configurations flagged</small> : runs.every(run => run.submissions?.length || run.history?.some(item => item.submitted)) && <small>All configurations submitted</small>}</span>
        <span className="archive-run__frames"><strong>{runs.length} configurations</strong><small>{[...new Set(runs.map(run => run.filter))].join(" · ")}</small></span>
      </summary>
      {expanded.has(key) && <ul className="archive-runs" aria-label={`${first.target} configurations`}>{runs.map(run => renderRun(run, true))}</ul>}
    </details></li>;
  })}</ul>;
}
