import { connection } from "next/server";
import styles from "@/app/home.module.css";
import { aavsoShare } from "@/lib/aavso-share";

/** The live share, counted on the server for each visit, so the page arrives with the current figure. */
export async function AavsoShare() {
  await connection();
  const share = await aavsoShare();
  if (!share) return null;
  const date = new Date(`${share.since}T00:00:00Z`);
  const since = Number.isFinite(date.getTime()) ? date.toLocaleDateString("en-US", { day: "numeric", month: "long", year: "numeric", timeZone: "UTC" }) : null;
  return <section className={styles.share} aria-label="Exoplanet World submissions">
    <p>Since Exoplanet World was founded, we’ve contributed <strong className={styles.shareFigure} tabIndex={0} aria-describedby="aavso-share-detail">{share.percent}% of <u>global</u> light curve submissions
      <span id="aavso-share-detail" role="tooltip" className={styles.shareDetail}>
        <span><b>{share.ours.toLocaleString("en-US")}</b> from Exoplanet World</span>
        <span><b>{share.records.toLocaleString("en-US")}</b> received by AAVSO’s Exoplanet Database</span>
        {since && <span>Since {since}</span>}
      </span></strong>.</p>
  </section>;
}
