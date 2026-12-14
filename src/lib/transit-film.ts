import { SITE_URL } from "@/lib/public-seo";

export const filmPath = "/watch/wasp-39b-transit";
export const film = {
  url: SITE_URL + filmPath,
  name: "How to measure an exoplanet transit",
  description: "Follow WASP-39 b from telescope images to a transit light curve. See how students fit the data with EXOTIC and submit their results to AAVSO.",
  contentUrl: "https://royvaid.com/exoplanet-world/wasp-39b.mp4",
  thumbnailUrl: SITE_URL + "/home/transit.webp",
  uploadDate: "2026-12-14T00:38:24-05:00",
  seconds: 60,
};

export const chapters = [
  {
    start: 0, name: "WASP-39 b crosses its star",
    text: "The planet blocks some of the light reaching Earth. We can measure the dip in brightness even though the telescope cannot resolve the planet itself.",
  },
  {
    start: 12, name: "A telescope records the transit",
    text: "On June 7, 2024 UTC, a Las Cumbres Observatory telescope on Haleakalā in Hawaiʻi captured a series of images. Each dot on the graph represents one brightness measurement.",
  },
  {
    start: 24, name: "A student selects a comparison star",
    text: "The student opens the public images in Exoplanet World and compares WASP-39 with another star in the same field. This helps account for changes in observing conditions.",
  },
  {
    start: 35, name: "EXOTIC fits the light curve",
    text: "The green line traces the fit across 558 measurements. The final EXOTIC plot shows the model in red and grouped measurements in blue. The lower panel shows how far the measurements fall from the model.",
  },
  {
    start: 40, name: "The student submits the result to AAVSO",
    text: "The student sends the light curve to the AAVSO Exoplanet Database. The paper illustrates how researchers could credit a contributor. The student and paper are fictional.",
  },
  {
    start: 50, name: "Contributions from Exoplanet World",
    text: "At the time of filming, 272 of the 2,170 light curves submitted to the database since the project began came through Exoplanet World.",
  },
];
