import type { Metadata } from "next";
import { cache } from "react";
import { notFound, permanentRedirect } from "next/navigation";
import { DashboardPage } from "@/components/transit-dashboard";
import { galleryPlanets, planetBySlug, planetSummary } from "@/lib/gallery";
import { firstGallery, PLANET_PAGE_WAIT } from "@/lib/gallery-first";
import { newestPlotUrl, planetDataset, planetDescription } from "@/lib/planet-fact-text";
import { planetFacts } from "@/lib/planet-facts";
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

// The archive is asked once for the page and its metadata. A slow or failed lookup gives null and the page shows no facts.
const factsFor = cache((name: string) => planetFacts(name));
type Planet = NonNullable<Awaited<ReturnType<typeof planetPage>>["planet"]>;
const describe = (planet: Planet, facts: Awaited<ReturnType<typeof planetFacts>>) => planetDescription(planet.cards.length, planet.name, facts)
  ?? `${planetSummary(planet, planet.name)}. Plots, fit SNR, residual scatter and AAVSO records for each observation.`;

export async function generateMetadata(props: Props): Promise<Metadata> {
  const { slug, planet } = await planetPage(props);
  if (!planet) return { title: "Transit light curves | Exoplanet World", alternates: { canonical: `/gallery/planets/${encodeURIComponent(slug)}` }, robots: { index: false, follow: true } };
  const metadata = publicMetadata(`${planet.name} transit light curves`, describe(planet, await factsFor(planet.name)), `/gallery/planets/${planet.slug}`);
  const plot = newestPlotUrl(planet.cards, SITE_URL);
  if (!plot) return metadata;
  return { ...metadata, openGraph: { ...metadata.openGraph, images: [{ url: plot, alt: `${planet.name} transit light curve` }] },
    twitter: { ...metadata.twitter, images: [plot] } };
}

export default async function GalleryPlanetPage(props: Props) {
  const { slug, planet } = await planetPage(props);
  if (!planet) return <DashboardPage view="gallery" planet={{ slug }} />;
  const url = `${SITE_URL}/gallery/planets/${planet.slug}`;
  const facts = await factsFor(planet.name);
  const schema = { "@context": "https://schema.org", "@type": "BreadcrumbList", itemListElement: [
    { "@type": "ListItem", position: 1, name: "Home", item: SITE_URL },
    { "@type": "ListItem", position: 2, name: "Gallery", item: `${SITE_URL}/gallery` },
    { "@type": "ListItem", position: 3, name: "Planets", item: `${SITE_URL}/gallery/planets` },
    { "@type": "ListItem", position: 4, name: planet.name, item: url },
  ] };
  return <>
    <script type="application/ld+json" dangerouslySetInnerHTML={{ __html: structuredJson(schema) }} />
    <script type="application/ld+json" dangerouslySetInnerHTML={{ __html: structuredJson(planetDataset(planet, url, describe(planet, facts), SITE_URL)) }} />
    <DashboardPage view="gallery" gallery={planet.cards} planet={{ slug: planet.slug, key: planet.key, name: planet.name }} facts={facts} />
  </>;
}
