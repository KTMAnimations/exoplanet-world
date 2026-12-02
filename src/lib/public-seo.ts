import type { Metadata } from "next";

export const SITE_URL = "https://exoplanet.world";
export const PROJECT_DESCRIPTION = "Exoplanet World is a free online research project where anyone, including high school students, can use NASA’s EXOTIC software to measure exoplanet transits and submit their results to the AAVSO.";

export function publicMetadata(title: string, description: string, path: string, article = false): Metadata {
  return {
    title: `${title} | Exoplanet World`, description,
    alternates: { canonical: path },
    openGraph: { title, description, url: path, siteName: "Exoplanet World", type: article ? "article" : "website",
      images: [{ url: "/home/star-party.webp", width: 1600, height: 1067, alt: "Observers gathered around a telescope under the stars" }] },
    twitter: { card: "summary_large_image", title, description, images: ["/home/star-party.webp"] },
  };
}

export function structuredJson(value: unknown) {
  return JSON.stringify(value).replace(/</g, "\\u003c");
}
