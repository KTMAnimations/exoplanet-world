import type { Metadata } from "next";
import Image from "next/image";
import Link from "next/link";
import { ArrowRight, ArrowUpRight } from "lucide-react";
import { PublicSiteShell } from "@/components/public-site-shell";
import { HomeSectionLink } from "@/components/home-section-link";
import { HCB_DONATION_URL, HCB_PROJECT_URL } from "@/lib/nonprofit";
import styles from "./home.module.css";

export const metadata: Metadata = {
  title: "Exoplanet World | Exoplanet Research for Students",
  description:
    "We are working to increase accessibility of astronomy and exoplanet research for interested high-school students without access to equipment and resources.",
  alternates: { canonical: "/" },
  openGraph: {
    title: "Exoplanet World | Exoplanet Research for Students",
    description: "Helping high-school students analyze telescope data, produce light curves, and contribute to exoplanet research.",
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
            <h1 id="hero-heading">Exoplanet research for high-school students</h1>
            <p className={styles.heroIntro}>We are working to increase accessibility of astronomy and exoplanet research for interested high-school students without access to equipment and resources.</p>
            <Link className={styles.primaryLink} href="/observations">Get involved <ArrowRight size={18} aria-hidden="true" /></Link>
            <HomeSectionLink className={styles.heroMore} section="mission">Our mission</HomeSectionLink>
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

        <section id="mission" className={styles.mission} aria-labelledby="mission-heading">
          <h2 id="mission-heading">Our mission</h2>
          <div className={styles.missionBody}>
            <p>Exoplanet World allows students to meaningfully contribute to scientific literature by providing data analysis methods to produce publishable light curve graphs, submitting that data for real astronomers to use, and giving students the opportunity to attain coauthorship status on professional astronomy/astrophysics papers.</p>
          </div>
        </section>

        <section id="our-work" className={styles.work} aria-labelledby="work-heading">
          <div className={styles.sectionHead}>
            <h2 id="work-heading">Our work</h2>
          </div>
          <div className={styles.workGrid}>
            <div className={styles.workCopy}>
              <h3>Analyze observations of an exoplanet transit</h3>
              <p>When a planet passes in front of its star, we can measure a small dip in the star’s brightness. Students use these measurements to help astronomers study planets beyond our solar system.</p>
              <div className={styles.researchSteps}>
                <h4>Access to telescope data</h4><p>Use public telescope data or upload observations of your own. You can start without owning a telescope.</p>
                <h4>Data analysis and submission</h4><p>Review frames and use <a href="https://github.com/rzellem/EXOTIC" target="_blank" rel="noreferrer">EXOTIC</a> to produce light curves in our browser workspace. After reviewing your results, submit them to AAVSO for astronomers to use in their research.</p>
              </div>
              <Link className={styles.textLink} href="/observations">Open the research workspace <ArrowUpRight size={17} aria-hidden="true" /></Link>
            </div>
            <figure className={styles.curveFigure}>
              <div className={styles.curveImage}><Image src="/contributions/exotic-wasp-39b-2024-06-07-submitted.png" alt="Light curve of WASP-39 b showing the star’s brightness decreasing during a planetary transit, with measurement uncertainties and fit residuals." width={611} height={429} sizes="(max-width: 760px) 100vw, 50vw" /></div>
              <Link className={styles.curveLink} href="/gallery">Explore the observation gallery <ArrowRight size={17} aria-hidden="true" /></Link>
            </figure>
          </div>
        </section>

        <section id="get-involved" className={styles.involvement} aria-labelledby="involvement-heading">
          <div className={styles.sectionHead}>
            <h2 id="involvement-heading">Get involved</h2>
          </div>
          <div className={styles.involvementRows}>
            <Link href="/observations"><span className={styles.audience}>For students</span><div><h3>Try your first observation</h3><p>Choose public telescope data and work through a reduction. Sign in with an AAVSO account to get started.</p></div><ArrowUpRight aria-hidden="true" /></Link>
            <Link href="/contact"><span className={styles.audience}>For schools &amp; clubs</span><div><h3>Set up Exoplanet World for your school or club</h3><p>Schedule a meeting to get your students started with exoplanet research.</p></div><ArrowRight aria-hidden="true" /></Link>
          </div>
        </section>

        <section id="support" className={styles.support} aria-labelledby="support-heading">
          <div>
            <h2 id="support-heading">Support our work</h2>
          </div>
          <div className={styles.supportBody}>
            <p>Donations support access to astronomy and exoplanet research for high-school students.</p>
            <div className={styles.supportActions}>
              <a className={styles.primaryLink} href={HCB_DONATION_URL}>Donate via HCB <ArrowUpRight size={18} aria-hidden="true" /></a>
              <a className={styles.textLink} href={HCB_PROJECT_URL}>View public finances <ArrowUpRight size={16} aria-hidden="true" /></a>
            </div>
            <p className={styles.donationDetails}>Give once or monthly. HCB emails a receipt for your tax records.</p>
          </div>
        </section>
      </main>

    </PublicSiteShell>
  );
}
