//who made the review choices
export type ReviewedBy = "auto" | "person";
export const reviewedBy = (value: unknown): ReviewedBy | null => value === "auto" || value === "person" ? value : null;
//reviewer label, person taking over counts
export const reviewerOf = (auto: boolean): ReviewedBy => auto ? "auto" : "person";
