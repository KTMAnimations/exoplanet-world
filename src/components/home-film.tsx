"use client";

import { useRef, useState } from "react";
import { flushSync } from "react-dom";
import { Play, X } from "lucide-react";
import { SITE_URL } from "@/lib/public-seo";
import styles from "@/app/home.module.css";

const film = { contentUrl: "https://royvaid.com/exoplanet-world/wasp-39b.mp4", thumbnailUrl: SITE_URL + "/home/transit.webp" };

export function HomeFilm() {
  const dialog = useRef<HTMLDialogElement>(null);
  const player = useRef<HTMLVideoElement>(null);
  const resumeAt = useRef(0);
  const [showPlayer, setShowPlayer] = useState(false);

  function openFilm() {
    // Mount only on demand and keep play() in the original click gesture.
    flushSync(() => setShowPlayer(true));
    dialog.current?.showModal();
    const video = player.current;
    if (!video) return;
    if (resumeAt.current) video.currentTime = resumeAt.current;
    // The native controls remain available if the browser blocks playback.
    video.play().catch(() => {});
  }

  function closeFilm() {
    const video = player.current;
    if (video) {
      video.pause();
      resumeAt.current = video.ended ? 0 : video.currentTime;
    }
    setShowPlayer(false);
  }

  return (
    <>
      <button className={styles.watch} type="button" aria-haspopup="dialog" onClick={openFilm}>
        <Play size={14} fill="currentColor" aria-hidden="true" />
        Watch the film <span>1:00</span>
      </button>
      <dialog className={styles.film} ref={dialog} aria-label="Exoplanet World film"
        onClose={closeFilm}
        onClick={event => { if (event.target === event.currentTarget) dialog.current?.close(); }}>
        <div className={styles.filmBar}>
          <a href="/home/film.txt" target="_blank" rel="noreferrer">Transcript and credits</a>
          <button type="button" aria-label="Close film" onClick={() => dialog.current?.close()}><X size={22} /></button>
        </div>
        {showPlayer && (
          <video ref={player} aria-label="Measuring the transit of WASP-39 b" controls playsInline
            width="1920" height="1080" preload="none" poster={film.thumbnailUrl} src={film.contentUrl}>
            <a href={film.contentUrl}>Watch the film</a>
          </video>
        )}
      </dialog>
    </>
  );
}
