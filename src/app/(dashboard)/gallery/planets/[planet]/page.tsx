import type { Metadata } from "next";
import { notFound, permanentRedirect } from "next/navigation";
import { DashboardPage } from "@/components/transit-dashboard";
import { galleryPlanets, planetBySlug, planetSummary } from "@/lib/gallery";
import { firstGallery, PLANET_PAGE_WAIT } from "@/lib/gallery-first";
import { publicMetadata, SITE_URL, structuredJson } from "@/lib/public-seo";

type Props = { params: Promise<{ planet: string }> };

// The light curves come from the database, so the page is rendered for each request.
export const dynamic = "force-dynamic";

/** The planet for a slug. `planet` is null when the gallery could not be read in full, so a missing planet cannot be called unknown. */
async function planetPage({ params }: Props) {
  const raw = (await params).planet;
  let slug = raw;
  try { slug = decodeURIComponent(raw); } catch { /* Keep the slug as it was sent. */ }
  const { cards, complete } = await firstGallery(PLANET_PAGE_WAIT);
  const planet = planetBySlug(galleryPlanets(cards), slug);
  if (!planet && complete) notFound();
  if (!planet) return { slug, planet: null };
  // Other spellings of a planet's address lead to its one page.
  if (planet.slug !== slug) permanentRedirect(`/gallery/planets/${planet.slug}`);
  return { slug, planet };
}

export async function generateMetadata(props: Props): Promise<Metadata> {
  const { slug, planet } = await planetPage(props);
  if (!planet) return { title: "Transit light curves | Exoplanet World", alternates: { canonical: `/gallery/planets/${encodeURIComponent(slug)}` }, robots: { index: false, follow: true } };
  return publicMetadata(`${planet.name} transit light curves`,
    `${planetSummary(planet, planet.name)}. Plots, fit SNR, residual scatter and AAVSO records for each observation.`,
    `/gallery/planets/${planet.slug}`);
}

export default async function GalleryPlanetPage(props: Props) {
  const { slug, planet } = await planetPage(props);
  if (!planet) return <DashboardPage view="gallery" planet={{ slug }} />;
  const url = `${SITE_URL}/gallery/planets/${planet.slug}`;
  const schema = { "@context": "https://schema.org", "@type": "BreadcrumbList", itemListElement: [
    { "@type": "ListItem", position: 1, name: "Home", item: SITE_URL },
    { "@type": "ListItem", position: 2, name: "Gallery", item: `${SITE_URL}/gallery` },
    { "@type": "ListItem", position: 3, name: "Planets", item: `${SITE_URL}/gallery/planets` },
    { "@type": "ListItem", position: 4, name: planet.name, item: url },
  ] };
  return <>
    <script type="application/ld+json" dangerouslySetInnerHTML={{ __html: structuredJson(schema) }} />
    <DashboardPage view="gallery" gallery={planet.cards} planet={{ slug: planet.slug, key: planet.key, name: planet.name }} />
  </>;
}
