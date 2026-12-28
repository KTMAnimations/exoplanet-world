import type { Metadata } from "next";
import Image from "next/image";
import Link from "next/link";
import { Suspense } from "react";
import { NavigationProgress } from "@/components/navigation-progress";
import { ArrowRight, ArrowUpRight } from "lucide-react";
import { AavsoShare } from "@/components/aavso-share";
import { ExampleCurves } from "@/components/example-curves";
import { HeroHeading } from "@/components/hero-heading";
import { HomeFilm } from "@/components/home-film";
import { PublicSiteShell } from "@/components/public-site-shell";
import { HCB_DONATION_URL } from "@/lib/nonprofit";
import { PROJECT_DESCRIPTION } from "@/lib/public-seo";
import styles from "./home.module.css";

export const metadata: Metadata = {
  title: "Exoplanet Research with Public Telescope Data | Exoplanet World",
  description: PROJECT_DESCRIPTION,
  alternates: { canonical: "/" },
  openGraph: {
    title: "Exoplanet Research with Public Telescope Data | Exoplanet World",
    description: "Analyze telescope data on your own schedule, contribute a light curve to research, or start a project with your school astronomy club.",
    url: "/",
    type: "website",
    images: [{ url: "/home/star-party.webp", width: 1600, height: 1067, alt: "A telescope under the stars at Saint-Gaudens National Historical Park" }],
  },
};

export default function Home() {
  return (
    <PublicSiteShell home>
      <main id="main" tabIndex={-1}>
        <section className={styles.hero} aria-labelledby="hero-heading">
          <div className={styles.heroCopy}>
            <HeroHeading id="hero-heading" />
            <p className={styles.heroIntro}>{PROJECT_DESCRIPTION}</p>
            <div className={styles.heroActions}>
              <Link className={styles.primaryLink} href="/observations/new">Start your first project <ArrowRight size={18} aria-hidden="true" /><NavigationProgress /></Link>
              <Link className={styles.heroMore} href="/contact#educators">Start a school or club project<NavigationProgress /></Link>
              <HomeFilm />
            </div>
          </div>
          <figure className={styles.heroFigure}>
            <div className={styles.heroImage}>
              {/*static file stays cached at edge*/}
              <Image src="/home/star-party.webp" alt="Observers gather around a telescope under a star-filled sky at Saint-Gaudens National Historical Park." width={1600} height={1067} loading="eager" fetchPriority="high" unoptimized />
            </div>
            <figcaption><a href="https://www.nps.gov/saga/planyourvisit/star-party.htm" target="_blank" rel="noreferrer">Photo: NPS / Eli Burakian <ArrowUpRight size={11} aria-hidden="true" /></a></figcaption>
          </figure>
        </section>

        <section className={styles.affiliations} aria-label="NASA, AAVSO, Las Cumbres Observatory, UC Santa Barbara, and SciStarter">
          <div className={styles.affiliationLogos}>
            <a href="https://science.nasa.gov/citizen-science/exoplanet-watch/" target="_blank" rel="noreferrer"><Image className={styles.nasa} src="/affiliations/nasa.svg" alt="NASA" width={110} height={92} unoptimized /></a>
            <a href="https://aavso.org/" target="_blank" rel="noreferrer"><Image className={styles.aavso} src="/affiliations/aavso.webp" alt="AAVSO" width={1920} height={582} unoptimized /></a>
            <a href="https://lco.global/" target="_blank" rel="noreferrer"><Image className={styles.lco} src="/affiliations/lco.jpg" alt="Las Cumbres Observatory" width={1280} height={227} unoptimized /></a>
            <a href="https://www.ucsb.edu/" target="_blank" rel="noreferrer"><Image className={styles.ucsb} src="/affiliations/ucsb.svg" alt="UC Santa Barbara" width={197} height={14} unoptimized /></a>
            <a href="https://scistarter.org/exoplanet-world" target="_blank" rel="noreferrer"><Image className={styles.scistarter} src="/affiliations/scistarter.svg" alt="Exoplanet World on SciStarter" width={289} height={69} unoptimized /></a>
          </div>
        </section>

        <Suspense fallback={null}><AavsoShare /></Suspense>

        <section id="our-work" className={styles.work} aria-labelledby="work-heading">
          <ExampleCurves headingId="work-heading" />
        </section>

        <section id="support" className={styles.support} aria-labelledby="support-heading">
          <div>
            <h2 id="support-heading">Support our work</h2>
          </div>
          <div className={styles.supportBody}>
            <p>Donations support access to astronomy and exoplanet research for high school students. Exoplanet World operates under 501(c)(3) nonprofit status.</p>
            <a className={styles.primaryLink} href={HCB_DONATION_URL}>Donate <ArrowUpRight size={18} aria-hidden="true" /></a>
          </div>
        </section>
      </main>

    </PublicSiteShell>
  );
}
