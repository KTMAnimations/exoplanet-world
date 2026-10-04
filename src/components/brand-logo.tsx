import Image from "next/image";
import styles from "./brand-logo.module.css";

export function BrandLogo() {
  return (
    <Image
      src="/brand/exoplanet-world.svg?v=c6"
      alt="Exoplanet World"
      width={1100}
      height={164}
      className={styles.logo}
      unoptimized
    />
  );
}
