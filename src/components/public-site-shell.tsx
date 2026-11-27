import type { ReactNode } from "react";
import Link from "next/link";
import { ArrowUpRight } from "lucide-react";
import { BrandLogo } from "@/components/brand-logo";
import { PublicSiteNavigation } from "@/components/public-site-navigation";
import { HCB_DONATION_URL } from "@/lib/nonprofit";
import styles from "@/app/home.module.css";

export function PublicSiteShell({ children, home = false, activePage }: { children: ReactNode; home?: boolean; activePage?: "contact" | "guides" }) {
  return <div className={styles.home}>
    <a className={styles.skipLink} href="#main">Skip to content</a>
    <header className={styles.header}>
      <Link className={styles.brand} href="/" aria-label="Exoplanet World home" aria-current={home ? "page" : undefined}><BrandLogo /></Link>
      <PublicSiteNavigation>
        <Link href="/guides" aria-current={activePage === "guides" ? "page" : undefined}>Guides</Link>
        <Link href="/contact" aria-current={activePage === "contact" ? "page" : undefined}>Contact</Link>
        <a className={styles.donateLink} href={HCB_DONATION_URL}>Donate <ArrowUpRight size={14} aria-hidden="true" /></a>
      </PublicSiteNavigation>
      <Link className={styles.workspaceLink} href="/gallery">Workspace <ArrowUpRight size={16} aria-hidden="true" /></Link>
    </header>
    {children}
    <footer className={styles.footer}>
      <p className={styles.copyright}>© 2026 Exoplanet World · Gallery data: <a href="https://creativecommons.org/licenses/by/4.0/" rel="license">CC BY 4.0</a></p>
      <Link href="/contact">Contact</Link>
    </footer>
  </div>;
}
