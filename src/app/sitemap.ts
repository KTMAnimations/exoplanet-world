import type { MetadataRoute } from "next";
import { galleryPlanets } from "@/lib/gallery";
import { firstGallery } from "@/lib/gallery-first";
import { researchGuides } from "@/lib/guides";
import { SITE_URL } from "@/lib/public-seo";
import { film } from "@/lib/transit-film";

// Planet pages follow the gallery, so the sitemap is built for each request, never at build time.
export const dynamic = "force-dynamic";

/** One entry per planet page. No entries when the gallery cannot be read. */
async function planetEntries(): Promise<MetadataRoute.Sitemap> {
  try {
    return galleryPlanets((await firstGallery(8000)).cards).map(planet => {
      const changed = planet.cards.flatMap(card => [card.submittedAt, card.observedAt])
        .flatMap(value => /^\d{4}-\d{2}-\d{2}/.test(value ?? "") ? [value!.slice(0, 10)] : []).sort().at(-1);
      return { url: `${SITE_URL}/gallery/planets/${planet.slug}`, ...(changed ? { lastModified: changed } : {}) };
    });
  } catch {
    return [];
  }
}

export default async function sitemap(): Promise<MetadataRoute.Sitemap> {
  const planets = await planetEntries();
  return [
    { url: `${SITE_URL}/`, lastModified: "2026-12-14" },
    {
      url: film.url, lastModified: "2026-12-14",
      videos: [{
        title: film.name, description: film.description, thumbnail_loc: film.thumbnailUrl,
        content_loc: film.contentUrl, duration: film.seconds, publication_date: film.uploadDate,
      }],
    },
    { url: `${SITE_URL}/contact`, lastModified: "2026-11-17" },
    { url: "https://exoplanet.world/gallery" },
    { url: `${SITE_URL}/gallery/planets`, ...(planets.some(planet => planet.lastModified) ? { lastModified: planets.map(planet => String(planet.lastModified ?? "")).sort().at(-1) } : {}) },
    ...planets,
    { url: `${SITE_URL}/guides`, lastModified: "2026-11-17" },
    ...researchGuides.map(guide => ({ url: `${SITE_URL}/guides/${guide.slug}`, lastModified: guide.updated })),
  ];
}
