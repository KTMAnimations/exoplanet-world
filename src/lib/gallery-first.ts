import { cache } from "react";
import { galleryCard, type GalleryCard } from "@/lib/gallery";
import { verifiedGallery } from "@/lib/gallery-server";

/**
 * The gallery cards for a page's first HTML, read once per request. A slow or
 * failed lookup returns no cards and leaves the page to load them itself.
 * `complete` is false when any light curve could not be read or verified.
 */
export const firstGallery = cache(async (wait = 2500): Promise<{ cards: GalleryCard[]; complete: boolean }> => {
  let timer: ReturnType<typeof setTimeout> | undefined, complete = true;
  try {
    const cards = verifiedGallery(() => { complete = false; }).then(items => items.map(galleryCard));
    cards.catch(() => {});
    const found = await Promise.race([cards, new Promise<null>(resolve => { timer = setTimeout(() => resolve(null), wait); })]);
    return { cards: found ?? [], complete: complete && found !== null };
  } catch {
    return { cards: [], complete: false };
  } finally {
    clearTimeout(timer);
  }
});

// Planet pages have no other copy of their content, so they wait longer than the gallery does.
export const PLANET_PAGE_WAIT = 6000;
