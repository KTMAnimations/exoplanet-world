import type { MetadataRoute } from "next";
import { researchGuides } from "@/lib/guides";
import { SITE_URL } from "@/lib/public-seo";

export default function sitemap(): MetadataRoute.Sitemap {
  return [
    { url: "https://exoplanet.world" },
    { url: "https://exoplanet.world/contact" },
    { url: "https://exoplanet.world/gallery" },
    { url: `${SITE_URL}/guides` },
    ...researchGuides.map(guide => ({ url: `${SITE_URL}/guides/${guide.slug}`, lastModified: guide.updated })),
  ];
}
