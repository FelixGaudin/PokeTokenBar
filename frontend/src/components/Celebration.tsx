/**
 * Plays the celebration sequences on the Home card. Each page keeps its own queue, fed with
 * the new events of every poll, and plays the front item only while the card is on screen.
 */
import { useCallback, useEffect, useRef, useState } from "react";
import { createPortal } from "react-dom";
import { spriteUrl } from "../lib/api";
import {
  OVERFLOW,
  STAGE,
  celebrationOf,
  concealment,
  cues,
  enqueue,
  facing,
  idleLook,
  plan,
  stageProgress,
  withRelease,
} from "../lib/celebration";
import type { Celebration, Concealment, Look } from "../lib/celebration";
import { drawCelebration, eggImage } from "../lib/celebrationDraw";
import { installSoundUnlock, playCues, stopSound } from "../lib/celebrationSound";
import type { CompanionEvent } from "../types";

/** The Home card's sprite size. */
export const ART_BOX = 120;
/** Drawn at the stage's full size and scaled down while it sits in the art box. */
const DRAW_BOX = ART_BOX * STAGE.scale;
const SIDE = DRAW_BOX * OVERFLOW;

/** The result, as a toast at the reveal (graduation: as soon as it arrives). */
function resultText(c: Celebration): string | null {
  const e = c.event;
  switch (c.kind) {
    case "hatch":
      if (!e.shiny) return `${e.name} hatched!`;
      return e.odds ? `A shiny ${e.name} hatched! (1 in ${e.odds})` : `A shiny ${e.name} hatched!`;
    case "evolve":
      return `Evolved into ${e.name}!`;
    case "graduate":
      return `${e.name} graduated to the Pokédex!`;
    case "ditto_reveal":
      return e.shiny
        ? `You thought it was ${e.disguise_name ?? "something else"} — it was a shiny Ditto!`
        : `${e.disguise_name ?? "It"} was a Ditto all along!`;
    case "release":
      return null;
  }
}

/** Sent instead of the result when the card is not on screen: no spoilers. */
function teaser(c: Celebration): string | null {
  switch (c.kind) {
    case "hatch":
      return "🥚 The egg is moving! What will hatch? Open it to find out.";
    case "evolve":
      return `✨ Oh…? ${c.beforeName ?? ""} is evolving! Open it to watch.`;
    case "ditto_reveal":
      return `🎭 Something's off… ${c.beforeName ?? ""} looks wobbly. Open it to see.`;
    default:
      return null;
  }
}

// ------------------------------------------------------------------ sprites

const images = new Map<string, HTMLImageElement>();
let eggCache: { dpr: number; canvas: HTMLCanvasElement } | null = null;

/** A still frame (the animated GIF only if the PNG is missing); null until it has loaded. */
function image(look: Look): HTMLImageElement | null {
  if (look.speciesId === null) return null;
  const opts = { shiny: look.shiny, form: look.form, back: look.back };
  const key = spriteUrl(look.speciesId, { ...opts, animated: false });
  let img = images.get(key);
  if (!img) {
    const created = new Image();
    const animated = spriteUrl(look.speciesId, { ...opts, animated: true });
    created.onerror = () => {
      if (created.src.endsWith(key)) created.src = animated;
    };
    created.src = key;
    images.set(key, created);
    img = created;
  }
  return img.complete && img.naturalWidth > 0 ? img : null;
}

function preload(c: Celebration, back: boolean): void {
  for (const l of [c.before, c.after]) image(facing(l, back));
  if (c.kind === "release") image({ ...c.before, back: true });
}

function spriteSource(back: boolean, dpr: number) {
  return (l: Look): CanvasImageSource | null => {
    if (l.speciesId === null) {
      if (eggCache?.dpr !== dpr) eggCache = { dpr, canvas: eggImage(DRAW_BOX, dpr) };
      return eggCache.canvas;
    }
    return image(l.back ? l : facing(l, back));
  };
}

// ------------------------------------------------------------------ the player

interface Playing {
  item: Celebration;
  /** performance.now() at its start. */
  start: number;
  reduce: boolean;
}

export interface Celebrations {
  queue: Celebration[];
  playing: Playing | null;
  /** Callback ref for the art box: the sequence plays over it while it is on screen. */
  viewer: (el: HTMLElement | null) => void;
  viewerEl: HTMLElement | null;
  backView: boolean;
}

export function useCelebrations({
  notify,
  sounds,
  backView,
}: {
  notify: (message: string) => void;
  sounds: boolean;
  backView: boolean;
}): Celebrations & { feed: (events: CompanionEvent[]) => void; clear: () => void } {
  const [queue, setQueue] = useState<Celebration[]>([]);
  const [playing, setPlaying] = useState<Playing | null>(null);
  const [viewerEl, setViewerEl] = useState<HTMLElement | null>(null);
  const [visible, setVisible] = useState(document.visibilityState === "visible");
  const watching = viewerEl !== null && visible;
  const watchingRef = useRef(watching);
  watchingRef.current = watching;
  const soundsRef = useRef(sounds);
  soundsRef.current = sounds;
  const backRef = useRef(backView);
  backRef.current = backView;
  const queueRef = useRef(queue);
  queueRef.current = queue;
  // Items whose reveal already played, so an interruption after it does not replay them.
  const consumed = useRef(new Set<string>());
  // Graduations queued behind a concealed item: their toast would name its result.
  const toastAtEnd = useRef(new Set<string>());

  useEffect(installSoundUnlock, []);

  useEffect(() => {
    const update = () => setVisible(document.visibilityState === "visible");
    document.addEventListener("visibilitychange", update);
    return () => document.removeEventListener("visibilitychange", update);
  }, []);

  const feed = useCallback(
    (events: CompanionEvent[]) => {
      let pending = queueRef.current;
      for (const e of events) {
        const c = celebrationOf(e, `${e.seq}@${e.at}`);
        if (!c) continue;
        preload(c, backRef.current);
        const add = (q: Celebration[]) => (c.kind === "release" ? withRelease(q, c) : enqueue(q, c));
        const spoils = concealment(pending) !== null;
        pending = add(pending);
        setQueue(add);
        if (c.kind === "graduate" && spoils) toastAtEnd.current.add(c.key);
        const text =
          c.kind === "graduate" ? (spoils ? null : resultText(c)) : watchingRef.current ? null : teaser(c);
        if (text) notify(text);
      }
    },
    [notify],
  );

  const clear = useCallback(() => {
    stopSound();
    setQueue([]);
    setPlaying(null);
  }, []);

  // Start the front item once someone is watching.
  useEffect(() => {
    if (playing || !watching || queue.length === 0) return;
    const item = queue[0];
    const reduce = window.matchMedia("(prefers-reduced-motion: reduce)").matches;
    setPlaying({ item, start: performance.now(), reduce });
    if (soundsRef.current) playCues(cues(item, reduce), plan(item, reduce).duration, 0);
  }, [playing, watching, queue]);

  // Nobody watching: before its reveal it stays queued and replays, after it the rest is lost.
  useEffect(() => {
    if (watching || !playing) return;
    stopSound();
    setPlaying(null);
  }, [watching, playing]);

  useEffect(() => {
    if (!playing) return;
    const { item, start, reduce } = playing;
    const { consumeAt, duration } = plan(item, reduce);
    const elapsed = (performance.now() - start) / 1000;
    const consume = () => {
      if (consumed.current.has(item.key)) return;
      consumed.current.add(item.key);
      setQueue((q) => q.filter((c) => c.key !== item.key));
      const text = item.kind !== "graduate" || toastAtEnd.current.has(item.key) ? resultText(item) : null;
      if (text) notify(text);
    };
    const consumeTimer = window.setTimeout(consume, Math.max(0, consumeAt - elapsed) * 1000);
    const endTimer = window.setTimeout(() => {
      consume();
      setPlaying(null);
    }, Math.max(0, duration - elapsed) * 1000);
    return () => {
      window.clearTimeout(consumeTimer);
      window.clearTimeout(endTimer);
    };
  }, [playing, notify]);

  // A queued item can also leave without playing (the cap, a farewell, a save import).
  useEffect(() => {
    if (playing && !consumed.current.has(playing.item.key) && !queue.some((c) => c.key === playing.item.key)) {
      stopSound();
      setPlaying(null);
    }
  }, [queue, playing]);

  return { queue, playing, viewer: setViewerEl, viewerEl, backView, feed, clear };
}

/** What the card shows while idle, and what it hides until the next reveal. */
export function cardView(c: Celebrations, current: Look): { look: Look; hidden: Concealment | null } {
  return { look: idleLook(c.queue, current), hidden: concealment(c.queue) };
}

// ------------------------------------------------------------------ the stage

/**
 * The playing sequence, on a canvas over the art box: it moves out to the middle of the
 * card at 1.5x and back (below the box when the card is one column).
 */
export function CelebrationStage({ c }: { c: Celebrations }) {
  const canvas = useRef<HTMLCanvasElement>(null);
  const { playing, viewerEl, backView } = c;

  useEffect(() => {
    const el = canvas.current;
    const ctx = el?.getContext("2d");
    if (!playing || !viewerEl || !el || !ctx) return;
    const { item, start, reduce } = playing;
    const { duration } = plan(item, reduce);
    const narrow = window.matchMedia("(max-width: 620px)");
    let frame = 0;
    const tick = () => {
      const t = Math.min(duration, (performance.now() - start) / 1000);
      const dpr = window.devicePixelRatio || 1;
      const px = Math.ceil(SIDE * dpr);
      if (el.width !== px) {
        el.width = px;
        el.height = px;
      }
      const p = stageProgress(t, duration, reduce);
      const [tx, ty] = narrow.matches ? [0, 0.75] : [1.26, 0.45];
      const rect = viewerEl.getBoundingClientRect();
      const x = rect.left + rect.width / 2 + tx * ART_BOX * p;
      const y = rect.top + rect.height / 2 + ty * ART_BOX * p;
      el.style.transform = `translate(${x - SIDE / 2}px, ${y - SIDE / 2}px) scale(${(1 + (STAGE.scale - 1) * p) / STAGE.scale})`;
      drawCelebration(ctx, item, t, reduce, DRAW_BOX, dpr, spriteSource(backView, dpr));
      frame = requestAnimationFrame(tick);
    };
    tick();
    return () => cancelAnimationFrame(frame);
  }, [playing, viewerEl, backView]);

  if (!playing) return null;
  return createPortal(
    <canvas ref={canvas} className="celebrationStage" style={{ width: SIDE, height: SIDE }} aria-hidden="true" />,
    document.body,
  );
}
