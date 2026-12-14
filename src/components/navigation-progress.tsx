"use client";

import { useLinkStatus } from "next/link";

// Next clears pending on completion, cancellation and superseding navigation.
export function NavigationProgress() {
  const { pending } = useLinkStatus();
  return pending ? <span className="navigation-progress sr-only" role="status">Loading</span> : null;
}
