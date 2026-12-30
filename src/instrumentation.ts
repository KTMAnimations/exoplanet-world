export async function register() {
  if (process.env.NEXT_RUNTIME === "nodejs" && process.env.NODE_ENV === "production"
    && process.env.NEXT_PUBLIC_APP_URL === "https://exoplanet.world") {
    const { expireActivity } = await import("@/lib/activity-log");
    const pruneActivity = () => expireActivity().catch(() => console.error("Activity expiry will retry."));
    void pruneActivity();
    setInterval(pruneActivity, 60 * 60 * 1000).unref();
    const { expireSignIns } = await import("@/lib/sign-in-audit");
    const clean = () => expireSignIns().catch(() => console.error("Sign-in history expiry will retry."));
    void clean();
    setInterval(clean, 60 * 60 * 1000).unref();
  }
  if (process.env.NEXT_RUNTIME === "nodejs" && process.env.DATABASE_URL
    && process.env.EXOPLANET_WORLD_WORKER_TOKEN) {
    const { startInputMaintenance } = await import("@/lib/input-maintenance");
    startInputMaintenance();
    const { startJobSync } = await import("@/lib/job-sync");
    startJobSync();
    const { startGalleryIndexNow } = await import("@/lib/gallery-indexnow");
    startGalleryIndexNow();
  }
  if (process.env.NEXT_RUNTIME === "nodejs" && process.env.NODE_ENV === "production"
    && process.env.EXOPLANET_WORLD_WORKER_TOKEN) {
    const { startWatchReports } = await import("@/lib/roman-watch-publish");
    startWatchReports();
  }
}
