import Link from "next/link";
import { ArrowRight, ArrowUpRight } from "lucide-react";
import { PublicSiteShell } from "@/components/public-site-shell";
import { researchGuides } from "@/lib/guides";
import { publicMetadata } from "@/lib/public-seo";
import styles from "./guides.module.css";

export const metadata = publicMetadata("Exoplanet research guides", "Practical guides for students and astronomy clubs: analyze public telescope data with EXOTIC and submit an exoplanet transit light curve to AAVSO.", "/guides");

export default function GuidesPage() {
  return <PublicSiteShell activePage="guides">
    <main id="main" className={styles.index} tabIndex={-1}>
      <header className={styles.intro}><h1>Exoplanet research guides</h1><p>Working on your own? Start with one night of telescope data. If you’re organizing a group, <Link href="/contact#educators">ask about research at your school or club</Link>.</p></header>
      <ol className={styles.guideList}>{researchGuides.map((guide) => <li key={guide.slug}>
        <Link href={`/guides/${guide.slug}`}><div><span className={styles.eyebrow}>{guide.category}</span><h2>{guide.title}</h2><p>{guide.description}</p></div><ArrowUpRight className={styles.rowArrow} aria-hidden="true" /></Link>
      </li>)}</ol>
      <section className={styles.start}><div><h2>See what an observation produces</h2><p>Explore submitted light curves and their AAVSO records in the gallery, or open the workspace to start your own reduction.</p></div><div><Link href="/gallery">Explore the gallery <ArrowRight size={16} aria-hidden="true" /></Link><Link href="/observations/new">Start a reduction <ArrowRight size={16} aria-hidden="true" /></Link></div></section>
    </main>
  </PublicSiteShell>;
}
