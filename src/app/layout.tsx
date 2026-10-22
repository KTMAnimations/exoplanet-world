import type { Metadata } from "next";
import { Manrope } from "next/font/google";
import { NumberInputScrollGuard } from "@/components/number-input-scroll-guard";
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
      <body><NumberInputScrollGuard />{children}</body>
    </html>
  );
}
