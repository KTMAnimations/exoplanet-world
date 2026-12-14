import Image from "next/image";
import Link from "next/link";
import { notFound } from "next/navigation";
import { ArrowLeft, ArrowRight, ArrowUpRight } from "lucide-react";
import { PublicSiteShell } from "@/components/public-site-shell";
import { researchGuide, researchGuides } from "@/lib/guides";
import { publicMetadata, SITE_URL, structuredJson } from "@/lib/public-seo";
import { filmPath } from "@/lib/transit-film";
import styles from "../guides.module.css";

type Props = { params: Promise<{ slug: string }> };
export const dynamicParams = false;
export function generateStaticParams() { return researchGuides.map(guide => ({ slug: guide.slug })); }

export async function generateMetadata({ params }: Props) {
  const guide = researchGuide((await params).slug);
  if (!guide) notFound();
  return publicMetadata(guide.title, guide.description, `/guides/${guide.slug}`, true);
}

const guidePlots = {
  wasp39: { file: "exotic-wasp-39b-2024-06-07-submitted.png", width: 611, record: 18957,
    alt: "WASP-39 b light curve. The red fit dips from 1.00 to about 0.97 near phase zero. The lower panel shows residuals.",
    caption: "WASP-39 b, 7 June 2024. 558 measurements from the LCO OGG 2m0a telescope. Submitted by RVBA." },
  wasp10: { file: "exotic-wasp-10b-2010-10-14-submitted.png", width: 619, record: 20134,
    alt: "WASP-10 b transit fit dropping from 1.000 to 0.967 in relative brightness. Residual scatter is 0.26%.",
    caption: "WASP-10 b, 14 October 2010. 1,188 measurements from the Liverpool Telescope." },
};

function GuidePlot({ plot }: { plot: typeof guidePlots[keyof typeof guidePlots] }) {
  return <figure className={styles.example}>
    <Image src={`/contributions/${plot.file}`} width={plot.width} height={429} sizes="(max-width: 700px) 92vw, 619px" alt={plot.alt} />
    <figcaption>
      {plot.caption} <a href={`https://apps.aavso.org/exosite/g/${plot.record}/`}>View the observation at AAVSO</a>.
      {plot === guidePlots.wasp39 && <> <Link href={filmPath}>Watch how the WASP-39 b light curve was measured</Link>.</>}
    </figcaption>
  </figure>;
}

export default async function GuidePage({ params }: Props) {
  const guide = researchGuide((await params).slug);
  if (!guide) notFound();
  const next = researchGuide(guide.next)!;
  const url = `${SITE_URL}/guides/${guide.slug}`;
  const schema = { "@context": "https://schema.org", "@graph": [
    { "@type": "Article", "@id": `${url}#article`, headline: guide.title, description: guide.description,
      mainEntityOfPage: url, datePublished: guide.published ?? guide.updated, dateModified: guide.updated, inLanguage: "en",
      author: { "@type": "Organization", name: "Exoplanet World", url: SITE_URL },
      publisher: { "@id": `${SITE_URL}/#organization` }, citation: guide.sources.map(source => source.url) },
    { "@type": "BreadcrumbList", itemListElement: [
      { "@type": "ListItem", position: 1, name: "Home", item: SITE_URL },
      { "@type": "ListItem", position: 2, name: "Guides", item: `${SITE_URL}/guides` },
      { "@type": "ListItem", position: 3, name: guide.title, item: url },
    ] },
  ] };
  return <PublicSiteShell activePage="guides">
    <main id="main" className={styles.article} tabIndex={-1}>
      <script type="application/ld+json" dangerouslySetInnerHTML={{ __html: structuredJson(schema) }} />
      <Link className={styles.back} href="/guides"><ArrowLeft size={15} aria-hidden="true" />All guides</Link>
      <header className={styles.articleHeader}><h1>{guide.title}</h1><p>{guide.description}</p><div className={styles.byline}>Exoplanet World <span aria-hidden="true">·</span> Updated <time dateTime={guide.updated}>{new Date(`${guide.updated}T00:00:00Z`).toLocaleDateString("en-GB", { day: "numeric", month: "long", year: "numeric", timeZone: "UTC" })}</time></div></header>
      <div className={styles.articleLayout}>
        <nav className={styles.contents} aria-label="On this page"><p className={styles.eyebrow}>On this page</p>{guide.sections.map(section => <a key={section.id} href={`#${section.id}`}>{section.title}</a>)}</nav>
        <article className={styles.prose} aria-label={guide.title}>
          {guide.sections.map(section => <section id={section.id} key={section.id}>
            <h2>{section.title}</h2>
            {section.examplePlot && <GuidePlot plot={guidePlots[section.examplePlot]} />}
            {section.paragraphs.map(paragraph => <p key={paragraph}>{paragraph}</p>)}
          </section>)}
          <section className={styles.references} aria-labelledby="sources-heading"><details><summary id="sources-heading">Sources</summary><ul>{guide.sources.map(source => <li key={source.url}><a href={source.url} target="_blank" rel="noreferrer">{source.title} <ArrowUpRight size={14} aria-hidden="true" /></a></li>)}</ul></details></section>
          <div className={styles.next}><Link href={`/guides/${next.slug}`}>{next.title}<ArrowRight size={18} aria-hidden="true" /></Link></div>
          <Link className={styles.workspace} href={guide.action?.href ?? "/observations/new"}>{guide.action?.label ?? "Analyze an observation"} <ArrowRight size={17} aria-hidden="true" /></Link>
        </article>
      </div>
    </main>
  </PublicSiteShell>;
}
