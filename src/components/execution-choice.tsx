"use client";
import type { ReductionExecution } from "@/lib/reduction-execution";

export function ExecutionChoice({ value, onChange, disabled = false, browserAvailable = true }: {
  value: ReductionExecution; onChange: (value: ReductionExecution) => void; disabled?: boolean; browserAvailable?: boolean;
}) {
  return <fieldset className="execution-choice" disabled={disabled}>
    <legend>Run on</legend>
    <div className="execution-choice__options">
      <label title={browserAvailable ? undefined : "This observation needs server processing."}><input type="radio" name="reduction-execution" value="browser" disabled={!browserAvailable} checked={value === "browser"} onChange={() => onChange("browser")} />This computer</label>
      <label><input type="radio" name="reduction-execution" value="server" checked={value === "server"} onChange={() => onChange("server")} />Server</label>
    </div>
  </fieldset>;
}
