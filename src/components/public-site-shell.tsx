import type { ReactNode } from "react";
import Link from "next/link";
import { ArrowUpRight } from "lucide-react";
import { BrandLogo } from "@/components/brand-logo";
import styles from "@/app/home.module.css";

export function PublicSiteShell({ children, home = false }: { children: ReactNode; home?: boolean }) {
  const section = (id: string) => `${home ? "" : "/"}#${id}`;
  return <div className={styles.home}>
    <a className={styles.skipLink} href="#main">Skip to content</a>
    <header className={styles.header}>
      <Link className={styles.brand} href="/" aria-label="Exoplanet World home"><BrandLogo /></Link>
      <nav className={styles.nav} aria-label="Main navigation">
        <Link href={section("mission")}>Our mission</Link>
        <Link href={section("our-work")}>Our work</Link>
        <Link href={section("get-involved")}>Get involved</Link>
        <Link href="/contact" aria-current={!home ? "page" : undefined}>Contact</Link>
      </nav>
      <Link className={styles.workspaceLink} href="/observations">Workspace <ArrowUpRight size={16} aria-hidden="true" /></Link>
    </header>
    {children}
    <footer className={styles.footer}>
      <div className={styles.footerTop}>
        <Link className={styles.footerBrand} href="/" aria-label="Exoplanet World home"><BrandLogo /></Link>
        <nav aria-label="Footer navigation"><Link href={section("mission")}>Our mission</Link><Link href={section("get-involved")}>Get involved</Link><Link href={section("support")}>Support our work</Link></nav>
        <nav aria-label="Research resources"><Link href="/observations">Research workspace</Link><Link href="/gallery">Observation gallery</Link><Link href="/contact">Contact us</Link></nav>
      </div>
      <p className={styles.copyright}>© 2026 Exoplanet World</p>
    </footer>
  </div>;
}
