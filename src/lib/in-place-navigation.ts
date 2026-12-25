"use client";

import type { MouseEvent } from "react";

/** Moves between the dashboard's own views (Observations, an observation, New reductions, Settings) without asking
 *  the server for the page: every view is already in this page. After a release the server's answer comes from a
 *  newer build, and Next then reloads the whole tab, which stops a run in progress here and asks to leave the page.
 *  A click with a modifier key keeps the link's own behaviour. Returns whether it navigated. */
export function navigateInPlace(event: MouseEvent<HTMLAnchorElement>, href: string) {
  if (event.defaultPrevented || event.button !== 0 || event.metaKey || event.ctrlKey || event.shiftKey || event.altKey) return false;
  event.preventDefault();
  pushInPlace(href);
  return true;
}

const here = () => `${window.location.pathname}${window.location.search}${window.location.hash}`;

/** The in-place forms of router.push and router.replace, for the dashboard's own views. */
export function pushInPlace(href: string) {
  if (here() !== href) window.history.pushState(null, "", href);
  window.scrollTo(0, 0);
}

export function replaceInPlace(href: string) {
  if (here() !== href) window.history.replaceState(null, "", href);
}
