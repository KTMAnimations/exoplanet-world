import type { ReactNode } from "react";
import Link from "next/link";
import { ArrowUpRight } from "lucide-react";
import { BrandLogo } from "@/components/brand-logo";
import { HomeSectionLink } from "@/components/home-section-link";
import { FISCAL_SPONSOR_EIN, HCB_DONATION_URL, HCB_PROJECT_URL } from "@/lib/nonprofit";
import styles from "@/app/home.module.css";

export function PublicSiteShell({ children, home = false, activePage }: { children: ReactNode; home?: boolean; activePage?: "contact" | "guides" }) {
  return <div className={styles.home}>
    <a className={styles.skipLink} href="#main">Skip to content</a>
    <header className={styles.header}>
      <Link className={styles.brand} href="/" aria-label="Exoplanet World home" aria-current={home ? "page" : undefined}><BrandLogo /></Link>
      <nav className={styles.nav} aria-label="Main navigation">
        <HomeSectionLink section="mission">Our mission</HomeSectionLink>
        <HomeSectionLink section="our-work">Our work</HomeSectionLink>
        <HomeSectionLink section="get-involved">Get involved</HomeSectionLink>
        <Link href="/guides" aria-current={activePage === "guides" ? "page" : undefined}>Guides</Link>
        <Link href="/contact" aria-current={activePage === "contact" ? "page" : undefined}>Contact</Link>
        <a className={styles.donateLink} href={HCB_DONATION_URL}>Donate <ArrowUpRight size={14} aria-hidden="true" /></a>
      </nav>
      <Link className={styles.workspaceLink} href="/observations">Workspace <ArrowUpRight size={16} aria-hidden="true" /></Link>
    </header>
    {children}
    <footer className={styles.footer}>
      <nav aria-label="Footer navigation">
        <HomeSectionLink section="mission">Our mission</HomeSectionLink>
        <HomeSectionLink section="get-involved">Get involved</HomeSectionLink>
        <a href={HCB_DONATION_URL}>Donate</a>
        <a href={HCB_PROJECT_URL}>Public finances</a>
        <Link href="/observations">Research workspace</Link>
        <Link href="/gallery">Observation gallery</Link>
        <Link href="/guides">Research guides</Link>
        <Link href="/contact">Contact us</Link>
      </nav>
      <p className={styles.fiscalNotice}>Exoplanet World is fiscally sponsored by The Hack Foundation (d.b.a. Hack Club), a 501(c)(3) nonprofit (EIN: {FISCAL_SPONSOR_EIN}), through <a href={HCB_PROJECT_URL}>HCB</a>.</p>
      <p className={styles.copyright}>© 2026 Exoplanet World</p>
    </footer>
  </div>;
}
