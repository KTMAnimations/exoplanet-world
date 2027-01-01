import type { Metadata } from "next";
import { DashboardPage } from "@/components/transit-dashboard";
import { firstPlanetIndex } from "@/lib/planet-index";
import { publicMetadata, SITE_URL, structuredJson } from "@/lib/public-seo";

//render planets page per request
export const dynamic = "force-dynamic";

export async function generateMetadata(): Promise<Metadata> {
  const { rows: planets } = await firstPlanetIndex();
  const total = planets.reduce((sum, planet) => sum + planet.count, 0);
  return publicMetadata("Exoplanets with transit light curves", planets.length
    ? `${planets.length} exoplanet${planets.length === 1 ? "" : "s"} with ${total} verified transit light curve${total === 1 ? "" : "s"} submitted to AAVSO through Exoplanet World, listed by planet.`
    : "Exoplanets with verified transit light curves submitted to AAVSO through Exoplanet World, listed by planet.", "/gallery/planets");
}

export default async function GalleryPlanetsPage() {
  const schema = { "@context": "https://schema.org", "@type": "BreadcrumbList", itemListElement: [
    { "@type": "ListItem", position: 1, name: "Home", item: SITE_URL },
    { "@type": "ListItem", position: 2, name: "Gallery", item: `${SITE_URL}/gallery` },
    { "@type": "ListItem", position: 3, name: "Planets", item: `${SITE_URL}/gallery/planets` },
  ] };
  const planets = await firstPlanetIndex();
  return <>
    <script type="application/ld+json" dangerouslySetInnerHTML={{ __html: structuredJson(schema) }} />
    <DashboardPage view="gallery" planets={planets} />
  </>;
}
