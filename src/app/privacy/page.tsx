import { PublicSiteShell } from "@/components/public-site-shell";
import { ActivityPreference } from "./preference";
import styles from "../home.module.css";

export const metadata = { title: "Site activity and privacy | Exoplanet World" };

export default function PrivacyPage() {
  return <PublicSiteShell>
    <main id="main" className={styles.contactPage} tabIndex={-1}>
      <h1>Site activity and privacy</h1>
      <div className={styles.contactGrid}>
        <section>
          <h2>Usage statistics</h2>
          <p>We count visits and record which steps people reach, where errors occur and whether submissions succeed. A random code in your browser lets us count repeat visits for 30 days.</p>
          <p>These statistics exclude IP addresses, account details, observation files and error messages. We keep up to 30 days of activity and honor Do Not Track and Global Privacy Control.</p>
          <ActivityPreference />
        </section>
        <section>
          <h2>Account security</h2>
          <p>We keep an encrypted record of each IP address your account signs in or works from, and when, for 30 days. This security record is separate from usage statistics.</p>
          <p>We keep the email address you sign in to AAVSO with alongside your observer code.</p>
        </section>
      </div>
    </main>
  </PublicSiteShell>;
}
