export async function register() {
  if (process.env.NEXT_RUNTIME === "nodejs" && process.env.DATABASE_URL
    && (process.env.EXOPLANET_WORLD_WORKER_TOKEN ?? process.env.EXORELAY_WORKER_TOKEN)) {
    const { startInputMaintenance } = await import("@/lib/input-maintenance");
    startInputMaintenance();
    const { startGalleryIndexNow } = await import("@/lib/gallery-indexnow");
    startGalleryIndexNow();
  }
}
