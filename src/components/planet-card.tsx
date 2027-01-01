/* eslint-disable @next/next/no-img-element */
import { Fragment, memo, type CSSProperties } from "react";
import Link from "next/link";
import { NavigationProgress } from "@/components/navigation-progress";
import { planetFactLinks, unitParts } from "@/lib/planet-fact-text";
import { contributionLine, counted, mixColor, planetImageAlt, planetLook, planetSky, planetStats, remainingFactRows, sizeComparison, type PlanetCatalogEntry } from "@/lib/planet-card";
import styles from "./planet-card.module.css";

type Look = ReturnType<typeof planetLook>;

//share one texture across the grid
function Thumbnail({ look }: { look: Look }) {
  const { seed, star, color, banded, glow } = look;
  const tint = ["#86bad9", "#e5ae85", "#b3bfda", "#f6dcac", "#89c8c3", "#c493a3", "#d3dbdf"][seed % 7];
  const surface = mixColor(color, tint, .19 + (seed % 13) / 33);
  const style = {
    "--surface": surface, "--star": star, "--lit": mixColor(surface, star, .52),
    "--tilt": `${seed * 37 % 97 - 48}deg`, "--phase": `${35 + seed % 37}%`,
    "--sun": `${-38 - seed % 26}% ${10 + seed * 31 % 75}%`,
    "--scale": `${.83 + (seed % 23) / 100}`, "--haze": `${8 + Math.round(glow * 16)}px`,
    "--texture": `${100 + seed % 67}% ${banded ? 18 + seed % 32 : 105 + seed % 71}%`,
    "--offset": `${seed % 97}% ${seed % 79}%`, "--band": `${8 + seed % 17}px`,
  } as CSSProperties;
  return <div aria-hidden="true" className={styles.thumbnail} style={style}>
    <div className={styles.disc} data-banded={banded || undefined} />
  </div>;
}

//unit symbols drawn, words for crawlers
function Units({ text }: { text: string }) {
  return <>{unitParts(text).map((part, index) => typeof part === "string" ? part
    : <Fragment key={index}><span aria-hidden="true">{part.letter}<sub>{part.sub}</sub></span><span className={styles.words}>{part.words}</span></Fragment>)}</>;
}
const pictureId = (name: string) => Array.from(name, letter => /[a-z0-9]/i.test(letter) ? letter : `_${letter.codePointAt(0)!.toString(36)}`).join("");

//generated planet picture when no nasa image
function PlanetIllustration({ id, look }: { id: string; look: Look }) {
  const { color, star, banded, seed, glow } = look;
  const lit = mixColor(color, "#ffffff", .38), shade = mixColor(color, "#04060c", .62);
  const sky = planetSky(seed);
  return <svg className={styles.illustration} viewBox="0 0 400 300" preserveAspectRatio="xMidYMid slice" aria-hidden="true" focusable="false">
    <defs>
      <radialGradient id={`${id}-star`} cx="0" cy=".5" r="1">
        <stop offset="0" stopColor={star} stopOpacity=".42" /><stop offset=".35" stopColor={star} stopOpacity=".12" /><stop offset="1" stopColor={star} stopOpacity="0" />
      </radialGradient>
      <radialGradient id={`${id}-sun`} cx=".5" cy=".5" r=".5">
        <stop offset="0" stopColor="#ffffff" /><stop offset=".8" stopColor={mixColor(star, "#ffffff", .45)} /><stop offset="1" stopColor={star} />
      </radialGradient>
      <radialGradient id={`${id}-body`} cx=".3" cy=".36" r=".8">
        <stop offset="0" stopColor={lit} /><stop offset=".5" stopColor={color} /><stop offset="1" stopColor={shade} />
      </radialGradient>
      <radialGradient id={`${id}-night`} cx=".22" cy=".4" r=".86">
        <stop offset=".3" stopColor="#03050b" stopOpacity="0" /><stop offset=".68" stopColor="#03050b" stopOpacity=".55" /><stop offset="1" stopColor="#03050b" stopOpacity=".96" />
      </radialGradient>
      <radialGradient id={`${id}-light`} cx=".08" cy=".42" r=".7">
        <stop offset="0" stopColor={star} stopOpacity=".5" /><stop offset="1" stopColor={star} stopOpacity="0" />
      </radialGradient>
      <filter id={`${id}-pale`} x="0" y="0" width="100%" height="100%" colorInterpolationFilters="sRGB">
        <feTurbulence type="fractalNoise" baseFrequency={banded ? "0.004 0.06" : "0.02"} numOctaves={banded ? 3 : 4} seed={seed} />
        <feColorMatrix values="0 0 0 0 1  0 0 0 0 1  0 0 0 0 1  2.6 0 0 0 -1.05" />
      </filter>
      <filter id={`${id}-dark`} x="0" y="0" width="100%" height="100%" colorInterpolationFilters="sRGB">
        <feTurbulence type="fractalNoise" baseFrequency={banded ? "0.005 0.045" : "0.014"} numOctaves={banded ? 3 : 5} seed={seed + 17} />
        <feColorMatrix values="0 0 0 0 0  0 0 0 0 0  0 0 0 0 0  0 2.8 0 0 -1.15" />
      </filter>
      <filter id={`${id}-blur`} x="-30%" y="-30%" width="160%" height="160%"><feGaussianBlur stdDeviation="9" /></filter>
      <clipPath id={`${id}-disc`}><circle cx="222" cy="154" r="92" /></clipPath>
    </defs>
    {sky.map((dot, index) => <circle key={index} cx={dot.x.toFixed(1)} cy={dot.y.toFixed(1)} r={dot.r.toFixed(2)} fill="#dfe8ff" opacity={dot.o.toFixed(2)} />)}
    <rect x="0" y="-60" width="330" height="420" fill={`url(#${id}-star)`} />
    <circle cx="-172" cy="150" r="222" fill={star} opacity=".7" filter={`url(#${id}-blur)`} />
    <circle cx="-172" cy="150" r="216" fill={`url(#${id}-sun)`} />
    <circle cx="222" cy="154" r="95" fill={glow > 0 ? mixColor(color, "#ffffff", .2) : mixColor(color, star, .5)} opacity={(.3 + glow * .45).toFixed(2)} filter={`url(#${id}-blur)`} />
    <circle cx="222" cy="154" r="92" fill={`url(#${id}-body)`} />
    <g clipPath={`url(#${id}-disc)`}>
      <g transform="rotate(-14 222 154)">
        <rect x="92" y="24" width="262" height="262" filter={`url(#${id}-pale)`} opacity={banded ? .5 : .34} />
        <rect x="92" y="24" width="262" height="262" filter={`url(#${id}-dark)`} opacity={banded ? .42 : .5} />
      </g>
      <circle cx="222" cy="154" r="92" fill={`url(#${id}-light)`} />
      <circle cx="222" cy="154" r="92" fill={`url(#${id}-night)`} />
    </g>
  </svg>;
}

type CardProps = {
  //name shown in gallery
  name: string;
  //catalog data for the planet
  entry?: PlanetCatalogEntry | null;
  lightCurves: number; observers: number;
  firstObserved?: string | null; lastObserved?: string | null;
};

function Artwork({ name, entry, look, id, hero }: { name: string; entry?: PlanetCatalogEntry | null; look: Look; id: string; hero: boolean }) {
  const image = entry?.image?.generic ? undefined : entry?.image;
  const shown = image && (hero ? image.hero : image.grid);
  //grid keeps still pictures, viewer is heavy
  const viewer = hero ? entry?.facts?.eyesUrl : undefined;
  return <div className={styles.art}>
    {!hero && <Thumbnail look={look} />}
    {viewer ? <iframe src={viewer} title={`${name} in NASA Eyes on Exoplanets`} loading="lazy" allow="fullscreen" referrerPolicy="no-referrer"
        sandbox="allow-scripts allow-same-origin allow-popups allow-popups-to-escape-sandbox" />
      : image && shown
      ? <img src={shown.url} width={shown.width} height={shown.height} alt={planetImageAlt(name, image, entry?.type)} loading={hero ? "eager" : "lazy"} decoding="async" referrerPolicy="no-referrer"
          onError={hero ? undefined : event => { event.currentTarget.style.visibility = "hidden"; }} />
      : hero && <PlanetIllustration id={id} look={look} />}
  </div>;
}

//grid of small cards
export function PlanetGrid({ children }: { children: React.ReactNode }) {
  return <section className={styles.grid} aria-label="Planets">{children}</section>;
}

//heading above planet light curves
export function PlanetSectionHeading({ children }: { children: React.ReactNode }) {
  return <h2 className={styles.heading}>{children}</h2>;
}

//small card linking to planet page
export const PlanetCardLink = memo(function PlanetCardLink({ name, entry, lightCurves, href }: Pick<CardProps, "name" | "entry" | "lightCurves"> & { href: string }) {
  const look = planetLook(name, entry), stats = planetStats(entry?.facts, 2);
  return <Link prefetch={false} href={href} className={`${styles.card} ${styles.small}`}>
    <Artwork name={name} entry={entry} look={look} id={`pi-${pictureId(name)}`} hero={false} />
    <div className={styles.body}>
      <h2 className={styles.name}>{name}</h2>
      {entry?.type && <p className={styles.kind}>{entry.type}</p>}
      {stats.length > 0 && <dl className={styles.stats}>{stats.map(stat => <div key={stat.key}><dt>{stat.label}</dt><dd>{stat.value} <small><Units text={stat.unit} /></small></dd></div>)}</dl>}
      <p className={styles.ours}>{counted(lightCurves, "light curve")}</p>
    </div>
  <NavigationProgress /></Link>;
});

//large card opening planet page
export function PlanetCard({ name, entry, lightCurves, observers, firstObserved, lastObserved }: CardProps) {
  const facts = entry?.facts ?? null, look = planetLook(name, entry), stats = planetStats(facts);
  const size = sizeComparison(facts), rows = facts ? remainingFactRows(facts, name) : [];
  const links = facts ? planetFactLinks(facts) : [];
  const disc = (color: string) => `radial-gradient(circle at 32% 32%, ${mixColor(color, "#ffffff", .3)}, ${color} 55%, ${mixColor(color, "#04060c", .5)})`;
  return <article className={`${styles.card} ${styles.large}`} aria-labelledby="planet-card-name">
    <div className={styles.top}>
      <Artwork name={name} entry={entry} look={look} id={`ph-${pictureId(name)}`} hero />
      <div className={styles.body}>
        <h1 className={styles.name} id="planet-card-name">{name}</h1>
        {(entry?.type || facts?.host) && <p className={styles.kind}>{entry?.type}{facts?.host && <>{entry?.type ? " orbiting " : "Orbits "}{facts.host}</>}</p>}
        {entry?.subtitle && <p className={styles.subtitle}>{entry.subtitle} <cite>NASA</cite></p>}
        {stats.length > 0 && <dl className={styles.stats}>{stats.map(stat => <div key={stat.key}>
          <dt>{stat.label}</dt><dd>{stat.value} <small><Units text={stat.unit} /></small>{stat.detail && <span>{stat.detail}</span>}</dd>
        </div>)}</dl>}
        <p className={styles.ours}>{contributionLine(lightCurves, observers, firstObserved, lastObserved)}</p>
      </div>
    </div>
    {(size || entry?.description) && <div className={styles.learn}>
      {size && <div className={styles.sizes}>
        <span><i style={{ width: `${(size.planet * 100).toFixed(1)}%`, background: disc(look.color) }} /><b>{name}</b></span>
        <span><i style={{ width: `${(size.reference * 100).toFixed(1)}%`, background: disc(size.body === "Jupiter" ? "#c9a57c" : "#5f93d6") }} /><b>{size.body}</b></span>
      </div>}
      {entry?.description && <div className={styles.about}>
        <p>{entry.description}</p>
        <p className={styles.source}>{facts?.catalogUrl ? <a href={facts.catalogUrl} target="_blank" rel="noreferrer">NASA Exoplanet Catalog</a> : "NASA"}</p>
      </div>}
    </div>}
    {facts && <div className={styles.foot}>
      {rows.length > 0 && <details className={styles.more}>
        <summary>More data</summary>
        <dl>{rows.map(([label, value]) => <div key={label}><dt>{label}</dt><dd><Units text={value} /></dd></div>)}</dl>
      </details>}
      <p className={styles.source}>Planet data: {links.map((link, index) => <Fragment key={link.href}>{index > 0 && " · "}<a href={link.href} target="_blank" rel="noreferrer">{link.label}</a></Fragment>)}</p>
    </div>}
  </article>;
}
