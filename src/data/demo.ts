export type PipelineStage = "intake" | "reduce" | "review" | "submit";

export type QualityCheck = {
  label: string;
  detail: string;
  status: "pass" | "review" | "pending";
};

export const pipelineStages: Array<{
  id: PipelineStage;
  number: string;
  label: string;
  shortLabel: string;
}> = [
  { id: "intake", number: "01", label: "Dataset", shortLabel: "Data" },
  { id: "reduce", number: "02", label: "EXOTIC reduction", shortLabel: "Reduce" },
  { id: "review", number: "03", label: "Scientific review", shortLabel: "Review" },
  { id: "submit", number: "04", label: "AAVSO submission", shortLabel: "Submit" },
];

export const qualityChecks: QualityCheck[] = [
  {
    label: "Transit coverage",
    detail: "Ingress, midpoint, and egress present",
    status: "pass",
  },
  {
    label: "Timing standard",
    detail: "BJD_TDB conversion verified",
    status: "pass",
  },
  {
    label: "Comparison ensemble",
    detail: "4 stable comparison stars retained",
    status: "pass",
  },
  {
    label: "Residual scatter",
    detail: "2.7 mmag RMS — inside threshold",
    status: "pass",
  },
  {
    label: "Transit depth",
    detail: "1.21% ± 0.09%",
    status: "pass",
  },
  {
    label: "Baseline length",
    detail: "Post-egress baseline is 11 min short",
    status: "review",
  },
];

export const contributions = [
  {
    target: "HATS-43 b",
    observed: "Sep 29, 2026",
    status: "Ready to submit",
    quality: "Strong",
    points: 184,
  },
  {
    target: "WASP-43 b",
    observed: "Sep 18, 2026",
    status: "Archived",
    quality: "Accepted",
    points: 211,
  },
  {
    target: "XO-2 N b",
    observed: "Sep 04, 2026",
    status: "Archived",
    quality: "Accepted",
    points: 167,
  },
];

export const cohortMembers = [
  { name: "Maya Chen", target: "WASP-12 b", state: "Review", initials: "MC" },
  { name: "Theo Brooks", target: "HAT-P-32 b", state: "Reducing", initials: "TB" },
  { name: "Nina Patel", target: "TrES-3 b", state: "Dataset ready", initials: "NP" },
  { name: "Eli Morgan", target: "Qatar-1 b", state: "Submitted", initials: "EM" },
];
