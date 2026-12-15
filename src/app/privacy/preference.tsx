"use client";

import { useSyncExternalStore } from "react";
import { activityEnabled, privacySignal, setActivityEnabled } from "@/lib/activity-client";

function subscribe(update: () => void) {
  window.addEventListener("storage", update);
  window.addEventListener("activity-preference", update);
  return () => {
    window.removeEventListener("storage", update);
    window.removeEventListener("activity-preference", update);
  };
}

export function ActivityPreference() {
  const setting = useSyncExternalStore(subscribe, () => {
    try { localStorage.getItem("exoplanet-world.activity"); }
    catch { return "blocked"; }
    return privacySignal() ? "blocked" : activityEnabled() ? "on" : "off";
  }, () => "loading");
  if (setting === "loading") return null;
  if (setting === "blocked") return <p>Usage statistics are off in this browser.</p>;
  return <label><input type="checkbox" checked={setting === "on"} onChange={event => {
    setActivityEnabled(event.target.checked);
    window.dispatchEvent(new Event("activity-preference"));
  }} /> Share usage statistics in this browser</label>;
}
