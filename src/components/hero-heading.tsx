"use client";

import { useEffect, useState } from "react";
import styles from "@/app/home.module.css";

const AUDIENCES = ["high school students", "citizen scientists", "astronomers", "space enthusiasts", "anyone"];

/** Homepage heading whose audience changes on a loop. Every variant occupies the
 *  same grid cell, so the tallest one reserves the height and nothing below moves. */
export function HeroHeading({ id }: { id: string }) {
  const [active, setActive] = useState(0);
  useEffect(() => {
    const timer = setInterval(() => setActive(value => (value + 1) % AUDIENCES.length), 1500);
    return () => clearInterval(timer);
  }, []);
  return <h1 id={id} className={styles.heroCycle} aria-label={`Exoplanet research for ${AUDIENCES.slice(0, -1).join(", ")} and ${AUDIENCES.at(-1)}`}>
    {AUDIENCES.map((audience, index) => <span key={audience} aria-hidden="true" className={index === active ? styles.heroCycleActive : undefined}>
      <span>Exoplanet research for </span><em>{audience}</em>
    </span>)}
  </h1>;
}
