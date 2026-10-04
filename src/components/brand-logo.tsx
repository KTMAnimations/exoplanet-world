import Image from "next/image";
import styles from "./brand-logo.module.css";

export function BrandLogo() {
  return (
    <Image
      src="/brand/exoplanet-world.svg"
      alt="Exoplanet World"
      width={1100}
      height={210}
      className={styles.logo}
      unoptimized
    />
  );
}
