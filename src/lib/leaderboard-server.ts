import { verifiedGallery } from "@/lib/gallery-server";
import { leaderboard, type Leaderboard } from "@/lib/leaderboard";

let saved: Leaderboard | undefined;
let pending: Promise<Leaderboard> | undefined;

async function refresh() {
  let partial = false;
  const items = await verifiedGallery(() => { partial = true; });
  const result = leaderboard(items, new Date());
  if (partial) return saved ? { ...saved, stale: true } : { ...result, partial: true };
  //retry missing counts next refresh
  if (!result.periods.all.some(row => row.missingFrames)) saved = result;
  return result;
}

//share one refresh across visitors
export async function observerLeaderboard() {
  if (saved && Date.now() - Date.parse(saved.asOf) < 60_000 &&
      saved.asOf.slice(0, 10) === new Date().toISOString().slice(0, 10)) return saved;
  pending ??= refresh().finally(() => { pending = undefined; });
  let timer: ReturnType<typeof setTimeout> | undefined;
  try {
    return await Promise.race([pending, new Promise<never>((_, reject) => {
      timer = setTimeout(() => reject(new Error("Leaderboard timeout")), 25_000);
    })]);
  } catch (error) {
    if (saved) return { ...saved, stale: true };
    throw error;
  } finally {
    clearTimeout(timer);
  }
}
