"use client";
import type { ReductionExecution } from "@/lib/reduction-execution";

export function ExecutionChoice({ value, onChange, disabled = false }: {
  value: ReductionExecution; onChange: (value: ReductionExecution) => void; disabled?: boolean;
}) {
  return <fieldset className="execution-choice" disabled={disabled}>
    <legend>Run comparison-star analysis and EXOTIC</legend>
    <div className="execution-choice__options">
      <label><input type="radio" name="reduction-execution" value="browser" checked={value === "browser"} onChange={() => onChange("browser")} />In this browser <small>Default · no installation</small></label>
      <label><input type="radio" name="reduction-execution" value="server" checked={value === "server"} onChange={() => onChange("server")} />On the server</label>
    </div>
    <p>{value === "browser" ? "Star analysis and EXOTIC use this computer. Keep the browser workspace open until they finish." : "Your observation is processed on the server. You can close the page after starting EXOTIC."}</p>
  </fieldset>;
}
