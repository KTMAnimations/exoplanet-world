import type { ReactNode } from "react";
import Link from "next/link";
import { NavigationProgress } from "@/components/navigation-progress";
import { ArrowRight, ArrowUpRight } from "lucide-react";
import { BrandLogo } from "@/components/brand-logo";
import { PublicSiteNavigation } from "@/components/public-site-navigation";
import { HCB_DONATION_URL } from "@/lib/nonprofit";
import styles from "@/app/home.module.css";

export function PublicSiteShell({ children, home = false, activePage }: { children: ReactNode; home?: boolean; activePage?: "contact" | "guides" }) {
  return <div className={styles.home}>
    <a className={styles.skipLink} href="#main">Skip to content</a>
    <header className={styles.header}>
      <Link className={styles.brand} href="/" aria-label="Exoplanet World home" aria-current={home ? "page" : undefined}><BrandLogo /><NavigationProgress /></Link>
      <PublicSiteNavigation>
        <Link href="/roman">Roman<NavigationProgress /></Link>
        <Link href="/guides" aria-current={activePage === "guides" ? "page" : undefined}>Guides<NavigationProgress /></Link>
        <Link href="/contact" aria-current={activePage === "contact" ? "page" : undefined}>Contact<NavigationProgress /></Link>
        <a className={styles.donateLink} href={HCB_DONATION_URL}>Donate <ArrowUpRight size={14} aria-hidden="true" /></a>
      </PublicSiteNavigation>
      <Link className={styles.workspaceLink} href="/gallery">Workspace <ArrowRight size={16} aria-hidden="true" /><NavigationProgress /></Link>
    </header>
    {children}
    <footer className={styles.footer}>
      <p className={styles.copyright}>© 2026 Exoplanet World · Gallery data: <a href="https://creativecommons.org/licenses/by/4.0/" rel="license">CC BY 4.0</a> · <Link href="/privacy">Privacy</Link></p>
      <Link href="/contact">Contact<NavigationProgress /></Link>
    </footer>
  </div>;
}
