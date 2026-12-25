"use client";

import { useLinkStatus } from "next/link";

//next clears pending on its own
export function NavigationProgress() {
  const { pending } = useLinkStatus();
  return pending ? <span className="navigation-progress sr-only" role="status">Loading</span> : null;
}
