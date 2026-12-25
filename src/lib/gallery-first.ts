import { cache } from "react";
import { galleryCard, type GalleryCard } from "@/lib/gallery";
import { verifiedGallery } from "@/lib/gallery-server";

//first gallery cards, empty if lookup fails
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

//planet pages wait longer than gallery
export const PLANET_PAGE_WAIT = 6000;
