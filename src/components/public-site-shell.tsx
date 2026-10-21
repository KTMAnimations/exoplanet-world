import type { ReactNode } from "react";
import Link from "next/link";
import { ArrowUpRight } from "lucide-react";
import { BrandLogo } from "@/components/brand-logo";
import { HomeSectionLink } from "@/components/home-section-link";
import styles from "@/app/home.module.css";

export function PublicSiteShell({ children, home = false }: { children: ReactNode; home?: boolean }) {
  return <div className={styles.home}>
    <HomeSectionLink className={styles.skipLink} section="main">Skip to content</HomeSectionLink>
    <header className={styles.header}>
      <Link className={styles.brand} href="/" aria-label="Exoplanet World home"><BrandLogo /></Link>
      <nav className={styles.nav} aria-label="Main navigation">
        <HomeSectionLink section="mission">Our mission</HomeSectionLink>
        <HomeSectionLink section="our-work">Our work</HomeSectionLink>
        <HomeSectionLink section="get-involved">Get involved</HomeSectionLink>
        <Link href="/contact" aria-current={!home ? "page" : undefined}>Contact</Link>
      </nav>
      <Link className={styles.workspaceLink} href="/observations">Workspace <ArrowUpRight size={16} aria-hidden="true" /></Link>
    </header>
    {children}
    <footer className={styles.footer}>
      <div className={styles.footerTop}>
        <Link className={styles.footerBrand} href="/" aria-label="Exoplanet World home"><BrandLogo /></Link>
        <nav aria-label="Footer navigation"><HomeSectionLink section="mission">Our mission</HomeSectionLink><HomeSectionLink section="get-involved">Get involved</HomeSectionLink><HomeSectionLink section="support">Support our work</HomeSectionLink></nav>
        <nav aria-label="Research resources"><Link href="/observations">Research workspace</Link><Link href="/gallery">Observation gallery</Link><Link href="/contact">Contact us</Link></nav>
      </div>
      <p className={styles.copyright}>© 2026 Exoplanet World</p>
    </footer>
  </div>;
}
