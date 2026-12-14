import type { Metadata } from "next";
import { DashboardPage } from "@/components/transit-dashboard";
import { galleryPlanets } from "@/lib/gallery";
import { firstGallery, PLANET_PAGE_WAIT } from "@/lib/gallery-first";
import { planetCatalog } from "@/lib/planet-catalog";
import { publicMetadata, SITE_URL, structuredJson } from "@/lib/public-seo";

// The planets come from the database, so the page is rendered for each request.
export const dynamic = "force-dynamic";

export async function generateMetadata(): Promise<Metadata> {
  const { cards } = await firstGallery(PLANET_PAGE_WAIT), planets = galleryPlanets(cards);
  return publicMetadata("Exoplanets with transit light curves", planets.length
    ? `${planets.length} exoplanet${planets.length === 1 ? "" : "s"} with ${cards.length} verified transit light curve${cards.length === 1 ? "" : "s"} submitted to AAVSO through Exoplanet World, listed by planet.`
    : "Exoplanets with verified transit light curves submitted to AAVSO through Exoplanet World, listed by planet.", "/gallery/planets");
}

export default async function GalleryPlanetsPage() {
  const schema = { "@context": "https://schema.org", "@type": "BreadcrumbList", itemListElement: [
    { "@type": "ListItem", position: 1, name: "Home", item: SITE_URL },
    { "@type": "ListItem", position: 2, name: "Gallery", item: `${SITE_URL}/gallery` },
    { "@type": "ListItem", position: 3, name: "Planets", item: `${SITE_URL}/gallery/planets` },
  ] };
  const { cards, complete } = await firstGallery(PLANET_PAGE_WAIT);
  // Saved catalog data only. Planets without it are looked up in the background and show their name, counts and a generated picture until then.
  const catalog = await planetCatalog(galleryPlanets(cards).map(planet => planet.name));
  return <>
    <script type="application/ld+json" dangerouslySetInnerHTML={{ __html: structuredJson(schema) }} />
    <DashboardPage view="gallery" gallery={cards} complete={complete} planets catalog={catalog} />
  </>;
}
