import Link from "next/link";
import type { Metadata } from "next";
import { ArrowUpRight } from "lucide-react";
import { PublicSiteShell } from "@/components/public-site-shell";
import { SUPPORT_EMAIL } from "@/lib/support";
import { HCB_DONATION_URL } from "@/lib/nonprofit";
import styles from "../home.module.css";

export const metadata: Metadata = {
  title: "Contact | Exoplanet World",
  description: "Contact Exoplanet World for help with a reduction, to set up the workspace for your school or club, or to support the project.",
  alternates: { canonical: "/contact" },
};

export default function ContactPage() {
  return <PublicSiteShell activePage="contact">
    <main id="main" className={styles.contactPage} tabIndex={-1}>
      <h1>Contact us</h1>
      <p className={styles.contactIntro}>Get help with a reduction or bring exoplanet research to your school or club.</p>
      <div className={styles.contactGrid}>
        <section className={styles.contactDetails} aria-labelledby="email-heading">
          <h2 id="email-heading">Email</h2>
          <a className={styles.contactEmail} href={`mailto:${SUPPORT_EMAIL}?subject=Exoplanet%20World`}>{SUPPORT_EMAIL}</a>
        </section>
        <section className={styles.contactMeeting} id="educators" aria-labelledby="educators-heading">
          <h2 id="educators-heading">For schools and clubs</h2>
          <p>Try the <Link href="/guides/exoplanet-light-curve-classroom-activity">exoplanet light curve activity</Link> with your class or astronomy club. Email us if you need help setting up the workspace.</p>
          <a className={styles.textLink} href={`mailto:${SUPPORT_EMAIL}?subject=Schedule%20an%20Exoplanet%20World%20meeting`}>Schedule a meeting <ArrowUpRight size={16} aria-hidden="true" /></a>
        </section>
        <section className={styles.contactTopic} id="students" aria-labelledby="students-heading"><h2 id="students-heading">Help with a reduction</h2><p>Include the planet name and a link to your observation when you email us.</p></section>
        <section className={styles.contactTopic} id="support" aria-labelledby="contact-support-heading">
          <h2 id="contact-support-heading">Donations and collaboration</h2>
          <p>Donate through HCB, or email us about equipment, institutional funding, or research collaboration.</p>
          <a className={styles.textLink} href={HCB_DONATION_URL}>Donate <ArrowUpRight size={16} aria-hidden="true" /></a>
        </section>
      </div>
    </main>
  </PublicSiteShell>;
}
