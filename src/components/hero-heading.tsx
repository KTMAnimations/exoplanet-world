"use client";

import { useEffect, useState } from "react";
import styles from "@/app/home.module.css";

const AUDIENCES = ["high school students", "college students", "teachers", "astronomy clubs", "citizen scientists",
  "amateur astronomers", "astronomers", "stargazers", "space enthusiasts", "anyone"];

/** Homepage heading whose audience changes on a loop. The audience has a line
 *  of its own and every audience fits on it, so the heading never changes height. */
export function HeroHeading({ id }: { id: string }) {
  const [active, setActive] = useState(0);
  useEffect(() => {
    const timer = setInterval(() => setActive(value => (value + 1) % AUDIENCES.length), 1500);
    return () => clearInterval(timer);
  }, []);
  return <h1 id={id} className={styles.heroCycle} aria-label={`Exoplanet research for ${AUDIENCES.slice(0, -1).join(", ")} and ${AUDIENCES.at(-1)}`}>
    <span aria-hidden="true">Exoplanet <br />research for</span>
    <span aria-hidden="true" className={styles.heroAudience}>
      {AUDIENCES.map((audience, index) => <em key={audience} className={index === active ? styles.heroAudienceActive : undefined}>{audience}</em>)}
    </span>
  </h1>;
}
