// Only these fixed labels can reach the activity log. Never include a URL,
// observation ID, form value, free-form error or an account identifier.
export const activityEvents = [
  "view_home", "view_gallery", "view_guides", "view_new", "view_workspace", "view_other",
  "sign_in", "sign_in_error", "signed_in", "options", "nasa", "zip_choice", "browse", "upload", "archive", "invalid_file", "upload_error",
  "archive_error", "inspection_error", "review_blocked", "review", "run_local", "run_server", "start_error",
  "reduction_error", "stopped", "result", "submit", "connect_required", "prepare_error",
  "send", "submission_error", "unconfirmed", "confirmed",
] as const;
export type ActivityEvent = typeof activityEvents[number];

export function pageEvent(path: string): ActivityEvent {
  if (path === "/") return "view_home";
  if (path === "/observations/new" || path === "/observations/new/archive") return "view_new";
  if (path === "/observations" || path.startsWith("/observations/") || path === "/settings") return "view_workspace";
  if (path === "/gallery" || path.startsWith("/gallery/")) return "view_gallery";
  if (path === "/guides" || path.startsWith("/guides/")) return "view_guides";
  return "view_other";
}
