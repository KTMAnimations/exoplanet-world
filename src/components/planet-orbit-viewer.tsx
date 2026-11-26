"use client";

import { useEffect, useMemo, useRef, useState } from "react";
import { limbIntensity } from "@/lib/transit-geometry";
import { mixColor, starColor, temperatureColor } from "@/lib/planet-card";
import { anomalyAt, apoapsis, cameraBasis, discRule, earthCamera, fitScale, MERCURY_ORBIT_AU, orbitPathNear, planetPosition, ringPath, screenPoint,
  SPEED_STEPS, speedFor, speedLabel, transitWindow, viewPoint, viewWidthLabel, type Camera, type OrbitSystem, type Vector } from "@/lib/planet-orbit";
import styles from "./planet-orbit.module.css";

const RADIANS = Math.PI / 180;
const START: Camera = { azimuth: -32 * RADIANS, elevation: 30 * RADIANS };
const SKY = "#070b15", LINE = "214, 224, 245", MARKER_RADIUS = 7;
// The star's disc darkens toward its edge with the same law and coefficients the transit view starts from.
const LIMB = { u1: .3, u2: .2 };
const MERCURY = ringPath(MERCURY_ORBIT_AU);
const NAME_STAR_BELOW_PX = 6;

/** What the picture shows now. `zoom` multiplies the scale at which the whole orbit fits. */
type View = { camera: Camera; zoom: number; follow: "star" | "planet"; days: number; mercury: boolean };
type Size = { width: number; height: number };

const fit = (system: OrbitSystem, size: Size) => fitScale(apoapsis(system), size.width, size.height);
/** Zoom limits: out far enough to hold Mercury's orbit, in until the planet (or the star, when the planet has no radius) fills most of the picture. */
function zoomRange(system: OrbitSystem, size: Size): [number, number] {
  const most = .4 * Math.min(size.width, size.height) / (system.planetRadiusAu ?? system.starRadiusAu) / fit(system, size);
  return [Math.min(1, apoapsis(system) / MERCURY_ORBIT_AU) * .6, Math.max(most, 1)];
}

/** Draws one frame. Every length is au × one scale: the star's radius, the orbit and the planet's radius. */
function draw(context: CanvasRenderingContext2D, size: Size, system: OrbitSystem, view: View, name: string, starName: string) {
  const { width, height } = size, scale = fit(system, size) * view.zoom, basis = cameraBasis(view.camera);
  const E = anomalyAt(system, view.days), planet = planetPosition(system, view.days), seenPlanet = viewPoint(planet, basis);
  const centre = view.follow === "planet" ? seenPlanet : { x: 0, y: 0 };
  const place = (point: Vector) => { const seen = viewPoint(point, basis); return { ...screenPoint(seen, centre, scale, width / 2, height / 2), depth: seen.depth }; };
  context.fillStyle = SKY;
  context.fillRect(0, 0, width, height);

  // A line in two passes: the part behind the star's centre is drawn before the star, the rest after it.
  const line = (points: Vector[], front: boolean, alpha: number, dash: number[]) => {
    const placed = points.map(place);
    context.beginPath();
    for (let index = 1; index < placed.length; index++) {
      const a = placed[index - 1], b = placed[index];
      if ((a.depth + b.depth >= 0) !== front) continue;
      // Parts outside the picture are skipped, so a deep zoom never asks the canvas for far-off coordinates.
      if (Math.max(a.x, b.x) < -50 || Math.min(a.x, b.x) > width + 50 || Math.max(a.y, b.y) < -50 || Math.min(a.y, b.y) > height + 50) continue;
      context.moveTo(a.x, a.y); context.lineTo(b.x, b.y);
    }
    context.strokeStyle = `rgba(${LINE}, ${alpha})`; context.lineWidth = 1.25; context.setLineDash(dash); context.stroke(); context.setLineDash([]);
  };
  const orbit = orbitPathNear(system, E, scale);
  const lines = (front: boolean) => {
    if (view.mercury) line(MERCURY, front, front ? .34 : .2, [3, 5]);
    line(orbit, front, front ? .72 : .36, []);
  };

  const star = place([0, 0, 0]), starDisc = discRule(system.starRadiusAu, scale), light = starColor(system.starTemperatureK);
  const drawStar = () => {
    if (star.x + starDisc.radius < 0 || star.x - starDisc.radius > width || star.y + starDisc.radius < 0 || star.y - starDisc.radius > height) return;
    const shade = context.createRadialGradient(star.x, star.y, 0, star.x, star.y, Math.max(starDisc.radius, .01));
    for (const r of [0, .5, .8, .95, 1]) shade.addColorStop(r, mixColor("#000000", light, Math.max(0, Math.min(1, limbIntensity(Math.sqrt(1 - r * r), LIMB)))));
    context.fillStyle = shade;
    context.beginPath(); context.arc(star.x, star.y, starDisc.radius, 0, 2 * Math.PI); context.fill();
  };

  const body = place(planet), planetDisc = system.planetRadiusAu === undefined ? null : discRule(system.planetRadiusAu, scale);
  const drawPlanet = () => {
    if (!planetDisc) return;
    const radius = planetDisc.radius, color = temperatureColor(system.planetTemperatureK);
    if (body.x + radius < 0 || body.x - radius > width || body.y + radius < 0 || body.y - radius > height) return;
    // The lit side faces the star. From Earth in transit the viewer sees the night side.
    const distance = Math.hypot(planet[0], planet[1], planet[2]), toStar = viewPoint([-planet[0] / distance, -planet[1] / distance, -planet[2] / distance], basis);
    const facing = (toStar.depth + 1) / 2, base = mixColor("#0b0f18", color, .18 + .82 * facing);
    const shade = context.createRadialGradient(body.x + toStar.x * radius * .7, body.y - toStar.y * radius * .7, 0, body.x, body.y, Math.max(radius * 1.5, .01));
    shade.addColorStop(0, mixColor(base, light, .3 * facing + .12)); shade.addColorStop(.45, base); shade.addColorStop(1, mixColor(base, "#04060c", .8));
    context.fillStyle = shade;
    context.beginPath(); context.arc(body.x, body.y, Math.max(radius, .01), 0, 2 * Math.PI); context.fill();
  };

  lines(false);
  if (body.depth < 0) drawPlanet();
  drawStar();
  lines(true);
  if (body.depth >= 0) drawPlanet();

  // A ring marks a body too small to find. The ring is not the body: the disc inside it stays at true size.
  const marker = (at: { x: number; y: number }, label: string, alpha: number, ring = true, leftward = false) => {
    context.strokeStyle = `rgba(255, 255, 255, ${alpha})`; context.lineWidth = 1;
    context.beginPath(); context.arc(at.x, at.y, MARKER_RADIUS, 0, 2 * Math.PI);
    if (ring) context.stroke();
    context.fillStyle = `rgba(255, 255, 255, ${Math.min(1, alpha + .15)})`; context.font = "12px system-ui, sans-serif"; context.textBaseline = "middle";
    const wide = context.measureText(label).width, reach = MARKER_RADIUS + 6 + wide + 6;
    const left = leftward ? at.x - reach >= 0 : at.x + reach > width;
    context.textAlign = left ? "right" : "left";
    context.fillText(label, at.x + (left ? -1 : 1) * (MARKER_RADIUS + 6), at.y);
  };
  const hidden = body.depth < 0 && Math.hypot(body.x - star.x, body.y - star.y) < starDisc.radius;
  if (!planetDisc || planetDisc.marker) marker(body, name, hidden ? .35 : .85);
  // A star only a few pixels across is named, on the side away from the planet's name; below the marker size it gets the ring too.
  if (starDisc.radius < NAME_STAR_BELOW_PX) marker(star, starName, .6, starDisc.marker, true);
  if (view.mercury) {
    // The name sits above the ring's highest point on screen, clear of the names at the centre.
    const { azimuth, elevation } = view.camera, side = elevation < 0 ? -1 : 1;
    const at = place([side * MERCURY_ORBIT_AU * Math.sin(azimuth), -side * MERCURY_ORBIT_AU * Math.cos(azimuth), 0]);
    context.fillStyle = `rgba(${LINE}, .7)`; context.font = "12px system-ui, sans-serif"; context.textAlign = "center";
    const above = at.y > 24;
    context.textBaseline = above ? "bottom" : "top";
    if (at.x > 50 && at.x < width - 50 && at.y > -8 && at.y < height - 20) context.fillText("Mercury's orbit", at.x, at.y + (above ? -6 : 6));
  }
  return scale;
}

/**
 * The orbit drawn in three dimensions on a canvas, without perspective, so one au is
 * the same length everywhere. Loaded only when its section nears the screen.
 */
export default function PlanetOrbitViewer({ system, name, star, summaryId }: { system: OrbitSystem; name: string; star: string; summaryId: string }) {
  const canvas = useRef<HTMLCanvasElement>(null);
  const view = useRef<View>({ camera: START, zoom: 1, follow: "star", days: -system.periodDays * .3, mercury: false });
  const size = useRef<Size>({ width: 0, height: 0 });
  const redraw = useRef<() => void>(() => {});
  const [playing, setPlaying] = useState(() => !window.matchMedia("(prefers-reduced-motion: reduce)").matches);
  const [speed, setSpeed] = useState(() => speedFor(system.periodDays * 24, 10));
  const [mercury, setMercury] = useState(false);
  const [following, setFollowing] = useState(false);
  const [extent, setExtent] = useState("");
  const transit = useMemo(() => transitWindow(system), [system]);

  useEffect(() => {
    const element = canvas.current, context = element?.getContext("2d");
    if (!element || !context) return;
    let frame = 0, last = 0, onScreen = true, shownExtent = "";
    const paint = (now: number) => {
      frame = 0;
      const moving = playing && onScreen && !document.hidden;
      if (moving && last) view.current.days += Math.min(.1, (now - last) / 1000) * SPEED_STEPS[speed] / 24;
      last = moving ? now : 0;
      const { width, height } = size.current;
      if (width && height) {
        const ratio = element.width / width;
        context.setTransform(ratio, 0, 0, ratio, 0, 0);
        const label = viewWidthLabel(width, draw(context, size.current, system, view.current, name, star));
        if (label !== shownExtent) { shownExtent = label; setExtent(label); }
      }
      if (moving) frame = requestAnimationFrame(paint);
    };
    const request = () => { if (!frame) frame = requestAnimationFrame(paint); };
    redraw.current = request;
    const resize = () => {
      const box = element.getBoundingClientRect(), ratio = Math.min(window.devicePixelRatio || 1, 3);
      size.current = { width: box.width, height: box.height };
      element.width = Math.max(1, Math.round(box.width * ratio)); element.height = Math.max(1, Math.round(box.height * ratio));
      request();
    };
    const resizes = new ResizeObserver(resize), sight = new IntersectionObserver(entries => { onScreen = entries.some(entry => entry.isIntersecting); request(); });
    resizes.observe(element); sight.observe(element);
    document.addEventListener("visibilitychange", request);
    resize();
    return () => { cancelAnimationFrame(frame); resizes.disconnect(); sight.disconnect(); document.removeEventListener("visibilitychange", request); };
  }, [system, name, star, playing, speed]);

  // Drag, pinch, wheel and keys change the view and ask for one frame.
  useEffect(() => {
    const element = canvas.current;
    if (!element) return;
    const pointers = new Map<number, { x: number; y: number }>();
    const zoomBy = (factor: number) => {
      const [least, most] = zoomRange(system, size.current);
      view.current.zoom = Math.min(most, Math.max(least, view.current.zoom * factor));
      redraw.current();
    };
    const turn = (dx: number, dy: number) => {
      const { azimuth, elevation } = view.current.camera;
      view.current.camera = { azimuth: azimuth - dx, elevation: Math.max(-Math.PI / 2, Math.min(Math.PI / 2, elevation + dy)) };
      redraw.current();
    };
    const down = (event: PointerEvent) => { pointers.set(event.pointerId, { x: event.clientX, y: event.clientY }); element.setPointerCapture(event.pointerId); };
    const move = (event: PointerEvent) => {
      const before = pointers.get(event.pointerId);
      if (!before) return;
      const others = [...pointers].filter(([id]) => id !== event.pointerId).map(([, at]) => at);
      if (others.length === 1) zoomBy(Math.hypot(event.clientX - others[0].x, event.clientY - others[0].y) / Math.max(1, Math.hypot(before.x - others[0].x, before.y - others[0].y)));
      else if (!others.length) turn((event.clientX - before.x) * .008, (event.clientY - before.y) * .008);
      pointers.set(event.pointerId, { x: event.clientX, y: event.clientY });
    };
    const up = (event: PointerEvent) => { pointers.delete(event.pointerId); };
    // The wheel zooms once the picture has focus or on a trackpad pinch; otherwise it scrolls the page.
    const wheel = (event: WheelEvent) => {
      if (!event.ctrlKey && document.activeElement !== element) return;
      event.preventDefault();
      zoomBy(Math.exp(-event.deltaY * (event.ctrlKey ? .01 : .0015)));
    };
    const key = (event: KeyboardEvent) => {
      const step = 5 * RADIANS;
      if (event.key === "ArrowLeft") turn(step, 0); else if (event.key === "ArrowRight") turn(-step, 0);
      else if (event.key === "ArrowUp") turn(0, step); else if (event.key === "ArrowDown") turn(0, -step);
      else if (event.key === "+" || event.key === "=") zoomBy(1.25); else if (event.key === "-" || event.key === "_") zoomBy(.8);
      else return;
      event.preventDefault();
    };
    element.addEventListener("pointerdown", down); element.addEventListener("pointermove", move);
    element.addEventListener("pointerup", up); element.addEventListener("pointercancel", up);
    element.addEventListener("wheel", wheel, { passive: false }); element.addEventListener("keydown", key);
    return () => {
      element.removeEventListener("pointerdown", down); element.removeEventListener("pointermove", move);
      element.removeEventListener("pointerup", up); element.removeEventListener("pointercancel", up);
      element.removeEventListener("wheel", wheel); element.removeEventListener("keydown", key);
    };
  }, [system]);

  const change = (next: Partial<View>) => { Object.assign(view.current, next); setFollowing(view.current.follow === "planet"); redraw.current(); };
  const wholeOrbit = (withMercury: boolean) => withMercury ? Math.min(1, apoapsis(system) / MERCURY_ORBIT_AU) : 1;
  const fromEarth = () => {
    if (system.inclinationDeg === undefined) return;
    const { width, height } = size.current;
    // The star's disc takes about half the picture's smaller side. A moving planet starts just before it reaches the disc; a paused one is put at mid-transit.
    const zoom = .24 * Math.min(width, height) / system.starRadiusAu / fit(system, size.current);
    change({ camera: earthCamera(system.inclinationDeg), follow: "star", zoom: Math.min(zoom, zoomRange(system, size.current)[1]),
      days: transit && playing ? transit.ingressDays * 1.5 : 0 });
    if (transit) setSpeed(Math.min(speed, speedFor(transit.durationHours, 6)));
  };
  const toPlanet = () => {
    if (system.planetRadiusAu === undefined) return;
    const { width, height } = size.current;
    change({ follow: "planet", zoom: .2 * Math.min(width, height) / system.planetRadiusAu / fit(system, size.current) });
  };
  const reset = () => { change({ camera: START, follow: "star", zoom: wholeOrbit(mercury) }); setSpeed(speedFor(system.periodDays * 24, 10)); };
  const showMercury = (shown: boolean) => {
    setMercury(shown);
    // Mercury's orbit is zoomed into view when it is larger than the picture.
    change({ mercury: shown, ...(shown && view.current.follow === "star" && view.current.zoom > wholeOrbit(true) ? { zoom: wholeOrbit(true) } : {}) });
  };

  return <>
    <div className={styles.stage}>
    <canvas ref={canvas} className={styles.canvas} tabIndex={0} aria-describedby={summaryId}
      aria-label={`${name} and its star in three dimensions, drawn to scale. Drag or use the arrow keys to rotate. Plus and minus zoom.`} />
    {extent && <p className={styles.extent}>{extent}</p>}
    </div>
    <div className={styles.controls}>
      <div className={styles.group}>
        <button type="button" className="secondary-button" onClick={() => setPlaying(!playing)}>{playing ? "Pause" : "Play"}</button>
        <button type="button" className="secondary-button" disabled={speed === 0} onClick={() => setSpeed(speed - 1)}>Slower</button>
        <button type="button" className="secondary-button" disabled={speed === SPEED_STEPS.length - 1} onClick={() => setSpeed(speed + 1)}>Faster</button>
        <span className={styles.speed} role="status">{speedLabel(SPEED_STEPS[speed])}</span>
      </div>
      <div className={styles.group}>
        {system.inclinationDeg !== undefined && <button type="button" className="secondary-button" onClick={fromEarth}>View from Earth</button>}
        {system.planetRadiusAu !== undefined && <button type="button" className="secondary-button" aria-pressed={following} onClick={toPlanet}>Zoom to planet</button>}
        <button type="button" className="secondary-button" onClick={reset}>Reset view</button>
        <label className={styles.toggle}><input type="checkbox" checked={mercury} onChange={event => showMercury(event.target.checked)} />Mercury&apos;s orbit ({MERCURY_ORBIT_AU} au)</label>
      </div>
    </div>
  </>;
}
