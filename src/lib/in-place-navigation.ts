"use client";

import type { MouseEvent } from "react";

//navigate dashboard views without server request
export function navigateInPlace(event: MouseEvent<HTMLAnchorElement>, href: string) {
  if (event.defaultPrevented || event.button !== 0 || event.metaKey || event.ctrlKey || event.shiftKey || event.altKey) return false;
  event.preventDefault();
  pushInPlace(href);
  return true;
}

const here = () => `${window.location.pathname}${window.location.search}${window.location.hash}`;

//in place push and replace
export function pushInPlace(href: string) {
  if (here() !== href) window.history.pushState(null, "", href);
  window.scrollTo(0, 0);
}

export function replaceInPlace(href: string) {
  if (here() !== href) window.history.replaceState(null, "", href);
}
