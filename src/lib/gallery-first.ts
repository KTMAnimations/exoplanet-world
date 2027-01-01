import { cache } from "react";
import { galleryCard, type GalleryCard } from "@/lib/gallery";
import { verifiedGallery } from "@/lib/gallery-server";

type Result = { cards: GalleryCard[]; complete: boolean };
type State = { pending?: Promise<Result>; saved?: Result; until?: number };
declare global {
  var __exoplanetWorldGalleryCards: State | undefined;
}

//share page and api verification
export function galleryCards(fresh = false) {
  const state: State = globalThis.__exoplanetWorldGalleryCards ??= {};
  if (!fresh && state.saved && Date.now() < (state.until ?? 0)) return Promise.resolve(state.saved);
  if (state.pending) return state.pending;
  let complete = true;
  state.pending = verifiedGallery(() => { complete = false; }).then(items => {
    const result = { cards: items.map(galleryCard), complete };
    if (complete) {
      state.saved = result;
      state.until = Date.now() + 30_000;
    }
    return result;
  }).finally(() => { state.pending = undefined; });
  return state.pending;
}

//first gallery cards, empty if lookup fails
export const firstGallery = cache(async (wait = 2500): Promise<Result> => {
  let timer: ReturnType<typeof setTimeout> | undefined;
  try {
    const found = await Promise.race([galleryCards(), new Promise<null>(resolve => { timer = setTimeout(() => resolve(null), wait); })]);
    return found ?? { cards: [], complete: false };
  } catch {
    return { cards: [], complete: false };
  } finally {
    clearTimeout(timer);
  }
});

//planet pages wait longer than gallery
export const PLANET_PAGE_WAIT = 6000;
