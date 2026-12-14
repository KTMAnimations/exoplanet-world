import type { Metadata } from "next";
import Link from "next/link";
import { ArrowRight } from "lucide-react";
import { PublicSiteShell } from "@/components/public-site-shell";
import { SITE_URL, structuredJson } from "@/lib/public-seo";
import { chapters, film, filmPath } from "@/lib/transit-film";
import { TransitPlayer } from "./transit-player";
import styles from "./watch.module.css";

const title = `${film.name} | Exoplanet World`;
const thumbnail = { url: film.thumbnailUrl, width: 1600, height: 900, alt: "WASP-39 b in front of its star" };

export const metadata: Metadata = {
  title, description: film.description,
  alternates: { canonical: filmPath },
  robots: { googleBot: { "max-video-preview": -1, "max-image-preview": "large" } },
  openGraph: {
    type: "video.other", url: film.url, title, description: film.description, siteName: "Exoplanet World",
    images: [thumbnail],
    videos: [{ url: film.contentUrl, type: "video/mp4", width: 1920, height: 1080 }],
  },
  twitter: { card: "summary_large_image", title, description: film.description, images: [thumbnail] },
};

const video = {
  "@context": "https://schema.org", "@type": "VideoObject", "@id": film.url + "#video",
  mainEntityOfPage: film.url, name: film.name, description: film.description,
  contentUrl: film.contentUrl, thumbnailUrl: film.thumbnailUrl, uploadDate: film.uploadDate,
  duration: `PT${film.seconds}S`, encodingFormat: "video/mp4", inLanguage: "en", isAccessibleForFree: true,
  publisher: { "@id": SITE_URL + "/#organization" },
  hasPart: chapters.map(({ start, name }, i) => ({
    "@type": "Clip", name, startOffset: start, endOffset: chapters[i + 1]?.start ?? film.seconds,
    url: `${film.url}?t=${start}`,
  })),
};

export default function WatchPage() {
  return (
    <PublicSiteShell>
      <main id="main" tabIndex={-1} className={styles.page}>
        <script type="application/ld+json" dangerouslySetInnerHTML={{ __html: structuredJson(video) }} />
        <h1>{film.name}</h1>
        <TransitPlayer>
          <div className={styles.summary}>
            <p>{film.description}</p>
            <Link className={styles.start} href="/observations/new">Start your first project <ArrowRight size={17} aria-hidden="true" /></Link>
          </div>
        </TransitPlayer>
        <nav className={styles.resources} aria-label="Film resources">
          <Link href="/guides/exoplanet-light-curve-classroom-activity">Read the WASP-39 b light curve</Link>
          <a href="https://apps.aavso.org/exosite/g/18957/">View the AAVSO observation</a>
          <a href="/home/film.txt">Transcript and credits</a>
        </nav>
      </main>
    </PublicSiteShell>
  );
}
