import type { Metadata } from "next";
import { SiteActivity } from "@/components/site-activity";
import { Manrope } from "next/font/google";
import { NumberInputScrollGuard } from "@/components/number-input-scroll-guard";
import { PROJECT_DESCRIPTION, SITE_URL, structuredJson } from "@/lib/public-seo";
import "./globals.css";

const body = Manrope({
  variable: "--font-body",
  subsets: ["latin"],
  display: "swap",
});

export const metadata: Metadata = {
  metadataBase: new URL("https://exoplanet.world"),
  title: "Exoplanet World",
  icons: {
    icon: { url: "/brand/favicon.png", type: "image/png", sizes: "192x192" },
    apple: { url: "/apple-icon.png", sizes: "180x180" },
  },
  description:
    "Measure exoplanet transits in public telescope images and contribute the light curves to research.",
};

export default function RootLayout({ children }: LayoutProps<"/">) {
  return (
    <html lang="en" className={body.variable}>
      <body><script type="application/ld+json" dangerouslySetInnerHTML={{ __html: structuredJson({
        "@context": "https://schema.org", "@graph": [
          {
            "@type": "Organization",
            "@id": `${SITE_URL}/#organization`,
            name: "Exoplanet World",
            url: SITE_URL,
            description: PROJECT_DESCRIPTION,
            logo: `${SITE_URL}/brand/exoplanet-world.svg`,
            sameAs: ["https://www.linkedin.com/company/exoplanet-world/"],
          },
          { "@type": "WebSite", "@id": `${SITE_URL}/#website`, name: "Exoplanet World", url: SITE_URL,
            description: "Exoplanet research for students using public telescope observations.", publisher: { "@id": `${SITE_URL}/#organization` } },
        ],
      }) }} /><NumberInputScrollGuard /><SiteActivity />{children}</body>
    </html>
  );
}
