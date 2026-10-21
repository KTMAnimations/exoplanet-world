"use client";
import type { ReductionExecution } from "@/lib/reduction-execution";

export function ExecutionChoice({ value, onChange, disabled = false }: {
  value: ReductionExecution; onChange: (value: ReductionExecution) => void; disabled?: boolean;
}) {
  return <fieldset className="execution-choice" disabled={disabled}>
    <legend>Run on</legend>
    <div className="execution-choice__options">
      <label><input type="radio" name="reduction-execution" value="browser" checked={value === "browser"} onChange={() => onChange("browser")} />This computer</label>
      <label><input type="radio" name="reduction-execution" value="server" checked={value === "server"} onChange={() => onChange("server")} />Server</label>
    </div>
  </fieldset>;
}
