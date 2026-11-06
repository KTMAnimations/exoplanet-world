import type { Metadata } from "next";
import { Manrope } from "next/font/google";
import { NumberInputScrollGuard } from "@/components/number-input-scroll-guard";
import { SITE_URL, structuredJson } from "@/lib/public-seo";
import { HCB_PROJECT_URL } from "@/lib/nonprofit";
import "./globals.css";

const body = Manrope({
  variable: "--font-body",
  subsets: ["latin"],
  display: "swap",
});

export const metadata: Metadata = {
  metadataBase: new URL("https://exoplanet.world"),
  title: "Exoplanet World",
  description:
    "Increasing access to astronomy and exoplanet research for high-school students through telescope data analysis and contributions to science.",
};

export default function RootLayout({ children }: LayoutProps<"/">) {
  return (
    <html lang="en" className={body.variable}>
      <body><script type="application/ld+json" dangerouslySetInnerHTML={{ __html: structuredJson({
        "@context": "https://schema.org", "@graph": [
          { "@type": "Organization", "@id": `${SITE_URL}/#organization`, name: "Exoplanet World", url: SITE_URL, sameAs: [HCB_PROJECT_URL] },
          { "@type": "WebSite", "@id": `${SITE_URL}/#website`, name: "Exoplanet World", url: SITE_URL,
            description: "Exoplanet research for students using public telescope observations.", publisher: { "@id": `${SITE_URL}/#organization` } },
        ],
      }) }} /><NumberInputScrollGuard />{children}</body>
    </html>
  );
}
