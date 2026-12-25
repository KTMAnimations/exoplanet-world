"use client";

import { useCallback, useSyncExternalStore } from "react";

//spread frames across night, on by default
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
    try { window.localStorage.setItem(KEY, value ? "1" : "0"); } catch { /*choice lasts until page closes*/ }
    for (const listener of [...listeners]) listener();
  }, []);
  return { spreadFrames: forced || chosen, setSpreadFrames };
}
