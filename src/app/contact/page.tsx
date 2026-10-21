import type { Metadata } from "next";
import { PublicSiteShell } from "@/components/public-site-shell";
import { SUPPORT_EMAIL } from "@/lib/support";
import styles from "../home.module.css";

export const metadata: Metadata = {
  title: "Contact | Exoplanet World",
  description: "Contact Exoplanet World about student research, using the workspace with a class or club, contributing, or supporting the project.",
  alternates: { canonical: "/contact" },
};

export default function ContactPage() {
  return <PublicSiteShell>
    <main id="main" className={styles.contactPage} tabIndex={-1}>
      <h1>Contact us</h1>
      <p className={styles.contactIntro}>Questions about Exoplanet World, using the workspace, or getting involved?</p>
      <div className={styles.contactGrid}>
        <div className={styles.contactDetails}>
          <h2>Email</h2>
          <a className={styles.contactEmail} href={`mailto:${SUPPORT_EMAIL}?subject=Exoplanet%20World`}>{SUPPORT_EMAIL}</a>
        </div>
        <div className={styles.contactTopics}>
          <section id="students" aria-labelledby="students-heading"><h2 id="students-heading">Students</h2><p>For help with a reduction, include the planet name and a link to your observation.</p></section>
          <section id="educators" aria-labelledby="educators-heading"><h2 id="educators-heading">Educators and clubs</h2><p>Tell us about your class or club and how you want to use Exoplanet World.</p></section>
          <section id="contribute" aria-labelledby="contribute-heading"><h2 id="contribute-heading">Contribute to the project</h2><p>Tell us what you would like to work on, such as software, data analysis, or educational material.</p></section>
          <section id="support" aria-labelledby="contact-support-heading"><h2 id="contact-support-heading">Support and collaboration</h2><p>Contact us about funding, equipment, or research collaboration.</p></section>
        </div>
      </div>
    </main>
  </PublicSiteShell>;
}
