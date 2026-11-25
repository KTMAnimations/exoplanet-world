import type { Metadata } from "next";
import Image from "next/image";
import Link from "next/link";
import { ArrowRight, ArrowUpRight } from "lucide-react";
import { HeroHeading } from "@/components/hero-heading";
import { PublicSiteShell } from "@/components/public-site-shell";
import { HCB_DONATION_URL } from "@/lib/nonprofit";
import styles from "./home.module.css";

export const metadata: Metadata = {
  title: "High School Astronomy Research with Exoplanet Data | Exoplanet World",
  description:
    "Study planets outside our solar system on your own schedule. Use public telescope images to measure a transit and share the result with astronomers.",
  alternates: { canonical: "/" },
  openGraph: {
    title: "High School Astronomy Research with Exoplanet Data | Exoplanet World",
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
            <p className={styles.heroIntro}>Use telescope images to measure when a planet crosses its star. Work online on your own schedule, or bring a research project to your astronomy club.</p>
            <Link className={styles.primaryLink} href="/guides/exoplanet-research-without-a-telescope">Start your first project <ArrowRight size={18} aria-hidden="true" /></Link>
            <Link className={styles.heroMore} href="/contact#educators">Start a school or club project</Link>
          </div>
          <figure className={styles.heroFigure}>
            <div className={styles.heroImage}>
              <Image src="/home/star-party.webp" alt="Observers gather around a telescope under a star-filled sky at Saint-Gaudens National Historical Park." width={1600} height={1067} sizes="100vw" preload />
            </div>
            <figcaption><a href="https://www.nps.gov/saga/planyourvisit/star-party.htm" target="_blank" rel="noreferrer">Photo: NPS / Eli Burakian <ArrowUpRight size={11} aria-hidden="true" /></a></figcaption>
          </figure>
        </section>

        <section className={styles.affiliations} aria-label="NASA, AAVSO, Las Cumbres Observatory, Caltech, and UC Santa Barbara">
          <div className={styles.affiliationLogos}>
            <a href="https://science.nasa.gov/citizen-science/exoplanet-watch/" target="_blank" rel="noreferrer"><Image className={styles.nasa} src="/affiliations/nasa.svg" alt="NASA" width={110} height={92} unoptimized /></a>
            <a href="https://aavso.org/" target="_blank" rel="noreferrer"><Image className={styles.aavso} src="/affiliations/aavso.webp" alt="AAVSO" width={1920} height={582} unoptimized /></a>
            <a href="https://lco.global/" target="_blank" rel="noreferrer"><Image className={styles.lco} src="/affiliations/lco.jpg" alt="Las Cumbres Observatory" width={1280} height={227} unoptimized /></a>
            <a href="https://www.caltech.edu/" target="_blank" rel="noreferrer"><Image className={styles.caltech} src="/affiliations/caltech.png" alt="Caltech" width={450} height={110} unoptimized /></a>
            <a href="https://www.ucsb.edu/" target="_blank" rel="noreferrer"><Image className={styles.ucsb} src="/affiliations/ucsb.svg" alt="UC Santa Barbara" width={197} height={14} unoptimized /></a>
          </div>
        </section>

        <section id="get-involved" className={styles.involvement} aria-labelledby="involvement-heading">
          <div className={styles.sectionHead}>
            <h2 id="involvement-heading">Choose a research project</h2>
          </div>
          <div className={styles.involvementRows}>
            <Link href="/guides/exoplanet-research-without-a-telescope"><span className={styles.audience}>Independent students</span><div><h3>Analyze a transit from home</h3><p>Pick one night of public data. Measure the dip in starlight in your browser, even if you’ve never used a telescope.</p></div><ArrowRight aria-hidden="true" /></Link>
            <Link href="/guides/exoplanet-research-paper"><span className={styles.audience}>Student researchers</span><div><h3>Work toward an astronomy paper</h3><p>Contribute a light curve that other researchers can use, or study a question of your own across several observing nights.</p></div><ArrowRight aria-hidden="true" /></Link>
            <Link href="/contact#educators"><span className={styles.audience}>Club leaders and teachers</span><div><h3>Start research at your school or club</h3><p>Starting a club yourself or planning a class project? Get in touch about a first observing night for your group to analyze.</p></div><ArrowRight aria-hidden="true" /></Link>
          </div>
        </section>

        <section id="our-work" className={styles.work} aria-labelledby="work-heading">
          <div className={styles.sectionHead}>
            <h2 id="work-heading">A submitted observation</h2>
          </div>
          <div className={styles.workGrid}>
            <div className={styles.workCopy}>
              <h3>WASP-39 b on 7 June 2024</h3>
              <p>Each point on this plot comes from an observation of the star. The 558 measurements show the dip as WASP-39 b crossed in front of it.</p>
              <div className={styles.researchSteps}>
                <h4>Access to telescope data</h4><p>Use public telescope data or upload observations of your own. You can start without owning a telescope.</p>
                <h4>Data analysis and submission</h4><p>Review frames and use <a href="https://github.com/rzellem/EXOTIC" target="_blank" rel="noreferrer">EXOTIC</a> to produce light curves in our browser workspace. After reviewing your results, submit them to AAVSO for astronomers to use in their research.</p>
              </div>
              <Link className={styles.textLink} href="/observations/new">Analyze an observation <ArrowUpRight size={17} aria-hidden="true" /></Link>
            </div>
            <figure className={styles.curveFigure}>
              <div className={styles.curveImage}><Image src="/contributions/exotic-wasp-39b-2024-06-07-submitted.png" alt="Light curve of WASP-39 b showing the star’s brightness decreasing during a planetary transit, with measurement uncertainties and fit residuals." width={611} height={429} sizes="(max-width: 760px) 100vw, 50vw" /></div>
              <Link className={styles.curveLink} href="https://apps.aavso.org/exosite/g/18957/">View the WASP-39 b observation at AAVSO <ArrowRight size={17} aria-hidden="true" /></Link>
            </figure>
          </div>
        </section>

        <section id="support" className={styles.support} aria-labelledby="support-heading">
          <div>
            <h2 id="support-heading">Support our work</h2>
          </div>
          <div className={styles.supportBody}>
            <p>Donations support access to astronomy and exoplanet research for high-school students.</p>
            <a className={styles.primaryLink} href={HCB_DONATION_URL}>Donate <ArrowUpRight size={18} aria-hidden="true" /></a>
          </div>
        </section>
      </main>

    </PublicSiteShell>
  );
}
