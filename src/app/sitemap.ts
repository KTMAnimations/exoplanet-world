import type { MetadataRoute } from "next";

export default function sitemap(): MetadataRoute.Sitemap {
  return [
    { url: "https://exoplanet.world" },
    { url: "https://exoplanet.world/contact" },
    { url: "https://exoplanet.world/observations" },
    { url: "https://exoplanet.world/gallery" },
  ];
}
