import type { Metadata } from "next";
import Image from "next/image";
import Link from "next/link";
import { ArrowRight, ArrowUpRight } from "lucide-react";
import { BrandLogo } from "@/components/brand-logo";
import { SUPPORT_EMAIL } from "@/lib/support";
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

const contact = `mailto:${SUPPORT_EMAIL}?subject=Exoplanet%20World%20getting%20involved`;

export default function Home() {
  return (
    <div className={styles.home}>
      <a className={styles.skipLink} href="#main">Skip to content</a>
      <header className={styles.header}>
        <Link className={styles.brand} href="/" aria-label="Exoplanet World home"><BrandLogo /></Link>
        <nav className={styles.nav} aria-label="Main navigation">
          <a href="#mission">Our mission</a>
          <a href="#our-work">Our work</a>
          <a href="#get-involved">Get involved</a>
        </nav>
        <Link className={styles.workspaceLink} href="/observations">Workspace <ArrowUpRight size={16} aria-hidden="true" /></Link>
      </header>

      <main id="main" tabIndex={-1}>
        <section className={styles.hero} aria-labelledby="hero-heading">
          <div className={styles.heroCopy}>
            <h1 id="hero-heading">Exoplanet research for high-school students</h1>
            <p className={styles.heroIntro}>We are working to increase accessibility of astronomy and exoplanet research for interested high-school students without access to equipment and resources.</p>
            <a className={styles.primaryLink} href="#get-involved">Get involved <ArrowRight size={18} aria-hidden="true" /></a>
            <a className={styles.heroMore} href="#mission">Our mission</a>
          </div>
          <figure className={styles.heroFigure}>
            <div className={styles.heroImage}>
              <Image src="/home/star-party.webp" alt="Observers gather around a telescope under a star-filled sky at Saint-Gaudens National Historical Park." width={1600} height={1067} sizes="100vw" preload />
            </div>
            <figcaption>Observing at Saint-Gaudens National Historical Park. <a href="https://www.nps.gov/saga/planyourvisit/star-party.htm" target="_blank" rel="noreferrer">Photo: NPS / Eli Burakian <ArrowUpRight size={11} aria-hidden="true" /></a></figcaption>
          </figure>
        </section>

        <section id="mission" className={styles.mission} aria-labelledby="mission-heading">
          <h2 id="mission-heading">Our mission</h2>
          <div className={styles.missionBody}>
            <p>Exoplanet World allows students to meaningfully contribute to scientific literature by providing data analysis methods to produce publishable light curve graphs, submitting that data for real astronomers to use, and giving students the opportunity to attain coauthorship status on professional astronomy/astrophysics papers.</p>
            <p>Coauthorship depends on each paper’s requirements and the student’s contribution.</p>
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
                <h4>Data analysis and submission</h4><p>Review frames and use EXOTIC to produce light curves in our browser workspace. After reviewing your results, submit them to AAVSO for astronomers to use in their research.</p>
              </div>
              <Link className={styles.textLink} href="/observations/new">Open the research workspace <ArrowUpRight size={17} aria-hidden="true" /></Link>
            </div>
            <figure className={styles.curveFigure}>
              <div className={styles.curveHeading}><span>WASP-39 b</span><span>Light curve</span></div>
              <div className={styles.curveImage}><Image src="/contributions/exotic-wasp-39b-2024-06-07-submitted.png" alt="Light curve of WASP-39 b observed on June 7, 2024, showing the star’s brightness decreasing during a planetary transit, with measurement uncertainties and fit residuals." width={611} height={429} sizes="(max-width: 760px) 100vw, 50vw" /></div>
              <figcaption><span>Observed 7 June 2024 · Observer RVBA</span><a href="https://apps.aavso.org/exosite/g/18957/" target="_blank" rel="noreferrer">View AAVSO record <ArrowUpRight size={13} aria-hidden="true" /></a></figcaption>
              <Link className={styles.curveLink} href="/gallery">Explore the observation gallery <ArrowRight size={17} aria-hidden="true" /></Link>
            </figure>
          </div>
          <p className={styles.scienceNote}>We use <a href="https://github.com/rzellem/EXOTIC" target="_blank" rel="noreferrer">EXOTIC</a> and data from public telescope archives, including those used by <a href="https://science.nasa.gov/citizen-science/exoplanet-watch/" target="_blank" rel="noreferrer">NASA Exoplanet Watch</a>. Exoplanet World is an independent project.</p>
        </section>

        <section id="get-involved" className={styles.involvement} aria-labelledby="involvement-heading">
          <div className={styles.sectionHead}>
            <h2 id="involvement-heading">Get involved</h2>
          </div>
          <div className={styles.involvementRows}>
            <Link href="/observations/new/archive"><span className={styles.audience}>For students</span><div><h3>Try your first observation</h3><p>Choose public telescope data and work through a reduction. Sign in with an AAVSO account to get started.</p></div><ArrowUpRight aria-hidden="true" /></Link>
            <a href={contact}><span className={styles.audience}>For educators &amp; clubs</span><div><h3>Bring exoplanet research to your students</h3><p>Contact us about using Exoplanet World with your class or astronomy club.</p></div><ArrowUpRight aria-hidden="true" /></a>
            <a href="https://github.com/KTMAnimations/exoplanet-world" target="_blank" rel="noreferrer"><span className={styles.audience}>For contributors</span><div><h3>Help build the project</h3><p>Read the code, report an issue, or contribute improvements to the research workspace.</p></div><ArrowUpRight aria-hidden="true" /></a>
          </div>
        </section>

        <section id="support" className={styles.support} aria-labelledby="support-heading">
          <div>
            <h2 id="support-heading">Support our work</h2>
          </div>
          <div className={styles.supportBody}>
            <p>If you would like to support the project or work with us, we’d like to hear from you.</p>
            <a className={styles.primaryLink} href={contact}>Get in touch <ArrowUpRight size={18} aria-hidden="true" /></a>
            <p className={styles.sponsorshipNote}>We have applied for fiscal sponsorship through HCB. Our application is in progress. <a href="https://hackclub.com/fiscal-sponsorship" target="_blank" rel="noreferrer">About HCB <ArrowUpRight size={12} aria-hidden="true" /></a></p>
          </div>
        </section>
      </main>

      <footer className={styles.footer}>
        <div className={styles.footerTop}>
          <div><Link href="/" aria-label="Exoplanet World home"><BrandLogo /></Link><p>Increasing access to astronomy<br />and exoplanet research.</p></div>
          <nav aria-label="Footer navigation"><a href="#mission">Our mission</a><a href="#get-involved">Get involved</a><a href="#support">Support our work</a></nav>
          <nav aria-label="Research resources"><Link href="/observations">Research workspace</Link><Link href="/gallery">Observation gallery</Link><a href={contact}>Contact us <ArrowUpRight size={13} aria-hidden="true" /></a></nav>
        </div>
        <div className={styles.footerBottom}><span>Exoplanet World</span><span>Independent of NASA, JPL, Caltech, and AAVSO.</span></div>
      </footer>
    </div>
  );
}
