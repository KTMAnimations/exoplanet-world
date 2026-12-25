"use client";

import { useCallback, useSyncExternalStore } from "react";

/** Whether the across-frame check of suggested stars reads an even spread of the frames, kept in this browser.
 *  On unless switched off; consecutive frames of one night are nearly identical. */
const KEY = "exoplanet-world:spread-frames";
const listeners = new Set<() => void>();
function subscribe(listener: () => void) {
  listeners.add(listener);
  window.addEventListener("storage", listener);
  return () => { listeners.delete(listener); window.removeEventListener("storage", listener); };
}
function read() {
  try { return window.localStorage.getItem(KEY); } catch { return null; }
}

export function useSpreadFrames(forced = false) {
  const chosen = useSyncExternalStore(subscribe, () => read() !== "0", () => true);
  const setSpreadFrames = useCallback((value: boolean) => {
    try { window.localStorage.setItem(KEY, value ? "1" : "0"); } catch { /* The choice lasts until the page closes. */ }
    for (const listener of [...listeners]) listener();
  }, []);
  return { spreadFrames: forced || chosen, setSpreadFrames };
}
