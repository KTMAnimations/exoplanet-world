import Image from "next/image";
import Link from "next/link";
import type { Metadata } from "next";
import { ArrowUpRight } from "lucide-react";
import { PublicSiteShell } from "@/components/public-site-shell";
import { SUPPORT_EMAIL } from "@/lib/support";
import { HCB_DONATION_URL } from "@/lib/nonprofit";
import { SITE_URL, structuredJson } from "@/lib/public-seo";
import styles from "../home.module.css";

export const metadata: Metadata = {
  title: "School and astronomy club projects | Contact Exoplanet World",
  description: "Start an exoplanet research project at your school or astronomy club. Students, teachers and club advisers can contact Exoplanet World to plan a first activity.",
  alternates: { canonical: "/contact" },
};

export default function ContactPage() {
  return <PublicSiteShell activePage="contact">
    <main id="main" className={styles.contactPage} tabIndex={-1}>
      <script type="application/ld+json" dangerouslySetInnerHTML={{ __html: structuredJson({
        "@context": "https://schema.org",
        "@type": "Organization",
        "@id": `${SITE_URL}/#organization`,
        founder: {
          "@type": "Person",
          "@id": "https://royvaid.com/#person",
          name: "Roy Vaid",
          url: "https://royvaid.com/",
          image: `${SITE_URL}/roy-vaid.jpg`,
        },
      }) }} />
      <h1>Contact us</h1>
      <p className={styles.contactIntro}>Get help with a reduction or bring exoplanet research to your school or club.</p>
      <div className={styles.contactGrid}>
        <section className={styles.contactDetails} aria-labelledby="email-heading">
          <h2 id="email-heading">Email</h2>
          <a className={styles.contactEmail} href={`mailto:${SUPPORT_EMAIL}?subject=Exoplanet%20World`}>{SUPPORT_EMAIL}</a>
          <div className={styles.founder}>
            <Image src="/roy-vaid.jpg" alt="Roy Vaid" width={80} height={80} />
            <p><a href="https://royvaid.com/">Roy Vaid</a> founded Exoplanet World. He studies physics at UC Santa Barbara.</p>
          </div>
        </section>
        <section className={styles.contactMeeting} id="educators" aria-labelledby="educators-heading">
          <h2 id="educators-heading">Start a school or club project</h2>
          <p>Tell us how many students are interested, when you meet, and what you’d like to study. For a first meeting, try the <Link href="/guides/exoplanet-light-curve-classroom-activity">exoplanet light curve activity</Link>.</p>
          <a className={styles.textLink} href={`mailto:${SUPPORT_EMAIL}?subject=Starting%20a%20school%20or%20club%20research%20project`}>Ask about a group project <ArrowUpRight size={16} aria-hidden="true" /></a>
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
