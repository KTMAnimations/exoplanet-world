import Image from "next/image";
import styles from "./brand-logo.module.css";

export function BrandLogo() {
  return (
    <Image
      src="/brand/exoplanet-world.svg?v=c6-e55a6693d8a5"
      alt="Exoplanet World"
      width={1758}
      height={258}
      className={styles.logo}
      unoptimized
    />
  );
}
