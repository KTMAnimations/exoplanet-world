"use client";

import { useRef } from "react";
import { Play, X } from "lucide-react";
import { film, filmPath } from "@/lib/transit-film";
import styles from "@/app/home.module.css";

export function HomeFilm() {
  const dialog = useRef<HTMLDialogElement>(null);
  const player = useRef<HTMLVideoElement>(null);

  function openFilm() {
    dialog.current?.showModal();
    // The native controls remain available if the browser blocks playback.
    player.current?.play().catch(() => {});
  }

  return (
    <>
      <button className={styles.watch} type="button" aria-haspopup="dialog" onClick={openFilm}>
        <Play size={14} fill="currentColor" aria-hidden="true" />
        Watch the film <span>1:00</span>
      </button>
      <dialog className={styles.film} ref={dialog} aria-label="Exoplanet World film"
        onClose={() => player.current?.pause()}
        onClick={event => { if (event.target === event.currentTarget) dialog.current?.close(); }}>
        <div className={styles.filmBar}>
          <a href={filmPath}>Film and chapters</a>
          <a href="/home/film.txt" target="_blank" rel="noreferrer">Transcript and credits</a>
          <button type="button" aria-label="Close film" onClick={() => dialog.current?.close()}><X size={22} /></button>
        </div>
        <video ref={player} aria-label="Measuring the transit of WASP-39 b" controls playsInline
          width="1920" height="1080" preload="none" poster={film.thumbnailUrl} src={film.contentUrl}>
          <a href={film.contentUrl}>Watch the film</a>
        </video>
      </dialog>
    </>
  );
}
