import type { MetadataRoute } from "next";
import { researchGuides } from "@/lib/guides";
import { SITE_URL } from "@/lib/public-seo";

export default function sitemap(): MetadataRoute.Sitemap {
  return [
    { url: `${SITE_URL}/`, lastModified: "2026-11-17" },
    { url: `${SITE_URL}/contact`, lastModified: "2026-11-17" },
    { url: "https://exoplanet.world/gallery" },
    { url: `${SITE_URL}/guides`, lastModified: "2026-11-17" },
    ...researchGuides.map(guide => ({ url: `${SITE_URL}/guides/${guide.slug}`, lastModified: guide.updated })),
  ];
}
