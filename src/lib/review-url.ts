/** The signal under review is kept in the address (`?review=`), so a reload reopens it. */
export function reviewParam(key = "review") {
  return typeof window === "undefined" ? null : new URL(window.location.href).searchParams.get(key);
}

export function rememberReview(value: string | null, key = "review") {
  if (typeof window === "undefined") return;
  const url = new URL(window.location.href);
  if (value) url.searchParams.set(key, value); else url.searchParams.delete(key);
  if (url.href !== window.location.href) window.history.replaceState(window.history.state, "", url);
}
