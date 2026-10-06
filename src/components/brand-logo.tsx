import Image from "next/image";
import styles from "./brand-logo.module.css";

export function BrandLogo() {
  return (
    <Image
      src="/brand/exoplanet-world.svg?v=c6-cf41ae7204f2"
      alt="Exoplanet World"
      width={1904}
      height={258}
      className={styles.logo}
      unoptimized
    />
  );
}
