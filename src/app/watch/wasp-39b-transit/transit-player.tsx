"use client";

import { useEffect, useRef, type ReactNode } from "react";
import { Play } from "lucide-react";
import { chapters, film } from "@/lib/transit-film";
import styles from "./watch.module.css";

export function TransitPlayer({ children }: { children: ReactNode }) {
  const player = useRef<HTMLVideoElement>(null);

  useEffect(() => {
    const start = Number(new URLSearchParams(window.location.search).get("t"));
    if (player.current && start > 0 && start < film.seconds) player.current.currentTime = start;
  }, []);

  function playFrom(start: number) {
    const video = player.current;
    if (!video) return;
    video.currentTime = start;
    video.focus({ preventScroll: true });
    video.scrollIntoView({ block: "nearest" });
    video.play().catch(() => { /* Native playback controls remain available. */ });
  }

  return (
    <>
      <video ref={player} className={styles.video} controls playsInline preload="metadata"
        aria-label={film.name} width="1920" height="1080" poster={film.thumbnailUrl} src={film.contentUrl}>
        <a href={film.contentUrl}>Watch the film</a>
      </video>
      {children}
      <h2>Chapters</h2>
      <ol className={styles.chapters}>
        {chapters.map(({ start, name, text }) => (
          <li key={start}>
            <button type="button" onClick={() => playFrom(start)}>
              <span><Play size={13} aria-hidden="true" fill="currentColor" />0:{String(start).padStart(2, "0")}</span>
              {name}
            </button>
            <p>{text}</p>
          </li>
        ))}
      </ol>
    </>
  );
}
