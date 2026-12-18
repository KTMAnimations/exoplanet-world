/** Who made the review choices for a run: auto mode, or a person stepping through the review. */
export type ReviewedBy = "auto" | "person";
export const reviewedBy = (value: unknown): ReviewedBy | null => value === "auto" || value === "person" ? value : null;
/** The label a run started from the review gets. A person who takes a queued observation over is the reviewer. */
export const reviewerOf = (auto: boolean): ReviewedBy => auto ? "auto" : "person";
