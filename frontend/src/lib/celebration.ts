/**
 * Celebration sequences (upstream #496): the client queue, what stays hidden until the
 * reveal, and every timeline as a pure function of elapsed seconds. Drawing lives in
 * celebrationDraw.ts, sound in celebrationSound.ts.
 *
 * Coordinates are in "box units": the sprite box is 1, origin at its centre, y down.
 */
import type { CompanionEvent, Rarity } from "../types";

// ------------------------------------------------------------------ the queue

/** What a sprite box shows: a species, or the egg when `speciesId` is null. */
export interface Look {
  speciesId: number | null;
  shiny: boolean;
  form: string | null;
  back: boolean;
}

export const EGG: Look = { speciesId: null, shiny: false, form: null, back: false };

export type CelebrationKind = "hatch" | "evolve" | "graduate" | "ditto_reveal" | "release";

export interface Celebration {
  key: string;
  kind: CelebrationKind;
  event: CompanionEvent;
  /** The tier the egg cue shows, the disguise's for a Ditto reveal, else the individual's. */
  rarity: Rarity;
  /** Shown while it waits and until its reveal. */
  before: Look;
  after: Look;
  /** The concealed caption: the old stage's or the disguise's name. */
  beforeName: string | null;
}

/** Older items are dropped past this, so a long absence does not tie up the card. */
export const QUEUE_CAP = 6;
export const DITTO_SPECIES_ID = 132;

function look(speciesId: number | null, shiny: boolean, form: string | null): Look {
  return { speciesId, shiny, form, back: false };
}

export function celebrationOf(e: CompanionEvent, key: string): Celebration | null {
  const rarity = e.rarity ?? "common";
  const base = { key, event: e, rarity, beforeName: null };
  switch (e.kind) {
    case "hatch":
      if (e.species_id === null) return null;
      return { ...base, kind: "hatch", before: EGG, after: look(e.species_id, e.shiny, e.form) };
    case "evolve":
      if (e.species_id === null || e.from_species_id === null) return null;
      return {
        ...base,
        kind: "evolve",
        before: look(e.from_species_id, e.from_shiny, e.from_form),
        after: look(e.species_id, e.shiny, e.form),
        beforeName: e.from_name,
      };
    case "ditto_reveal":
      if (e.from_species_id === null) return null;
      return {
        ...base,
        kind: "ditto_reveal",
        // A disguise never shows its shininess.
        before: look(e.from_species_id, false, e.from_form),
        after: look(e.species_id ?? DITTO_SPECIES_ID, e.shiny, null),
        beforeName: e.from_name ?? e.disguise_name,
      };
    case "graduate":
    case "release":
      if (e.species_id === null) return null;
      return { ...base, kind: e.kind, before: look(e.species_id, e.shiny, e.form), after: EGG };
    default:
      return null;
  }
}

export function enqueue(queue: Celebration[], item: Celebration): Celebration[] {
  const next = [...queue, item];
  return next.length > QUEUE_CAP ? next.slice(next.length - QUEUE_CAP) : next;
}

/**
 * A shop egg released the current Pokémon: its pending items (after the last graduation
 * or farewell) are dropped, and it says goodbye with the look last seen, so an unseen
 * evolution or reveal is not spoiled. One only ever seen as an egg leaves without one.
 */
export function withRelease(queue: Celebration[], release: Celebration): Celebration[] {
  let lastEnd = -1;
  queue.forEach((c, i) => {
    if (c.kind === "graduate" || c.kind === "release") lastEnd = i;
  });
  const kept = queue.slice(0, lastEnd + 1);
  const seen = lastEnd + 1 < queue.length ? queue[lastEnd + 1].before : release.before;
  return seen.speciesId === null ? kept : enqueue(kept, { ...release, before: seen });
}

export type Concealment = { kind: "egg" } | { kind: "subject"; name: string; rarity: Rarity };

/** The first item that would name its result decides what the card shows instead. */
export function concealment(queue: Celebration[]): Concealment | null {
  for (const c of queue) {
    if (c.kind === "hatch") return { kind: "egg" };
    if (c.kind === "evolve" || c.kind === "ditto_reveal") {
      return { kind: "subject", name: c.beforeName ?? "", rarity: c.rarity };
    }
  }
  return null;
}

/** The current back-view preference applies to every species look, never to the egg. */
export function facing(l: Look, back: boolean): Look {
  return l.speciesId === null ? EGG : { ...l, back };
}

/** What a box shows while idle: the front item's starting look, else the current one. */
export function idleLook(queue: Celebration[], current: Look): Look {
  return queue.length > 0 ? facing(queue[0].before, current.back) : current;
}

/** Concealing kinds are consumed at their reveal, the others at their end. */
export function plan(c: Celebration, reduce: boolean): { consumeAt: number; duration: number } {
  switch (c.kind) {
    case "hatch": {
      const p = hatchProfile(c.rarity);
      return { consumeAt: hatchRevealTime(p, reduce), duration: hatchDuration(p, reduce) };
    }
    case "evolve":
      return { consumeAt: evolutionRevealTime(reduce), duration: evolutionDuration(reduce) };
    case "ditto_reveal":
      return { consumeAt: DITTO_REVEAL_AT, duration: dittoDuration(reduce) };
    case "graduate": {
      const d = graduationDuration(reduce);
      return { consumeAt: d, duration: d };
    }
    case "release": {
      const d = releaseDuration(reduce);
      return { consumeAt: d, duration: d };
    }
  }
}

// ------------------------------------------------------------------ easing and particles

/** Light layer side / sprite box side. Particles stay inside it. */
export const OVERFLOW = 2.2;
const PARTICLE_BOUND = OVERFLOW / 2 - 0.06;

/** Seeded generator (mulberry32): the same sequence always draws the same particles. */
export function random(seed: number): (a: number, b: number) => number {
  let state = (seed * 2654435761) >>> 0;
  return (a, b) => {
    state = (state + 0x6d2b79f5) >>> 0;
    let z = state;
    z = Math.imul(z ^ (z >>> 15), z | 1);
    z ^= z + Math.imul(z ^ (z >>> 7), z | 61);
    const u = ((z ^ (z >>> 14)) >>> 0) / 4294967296;
    return a + (b - a) * u;
  };
}

export const clamp01 = (x: number) => Math.min(1, Math.max(0, x));
export function smoothstep(a: number, b: number, x: number): number {
  if (!(b > a)) return x >= b ? 1 : 0;
  const t = clamp01((x - a) / (b - a));
  return t * t * (3 - 2 * t);
}
export const easeOutCubic = (x: number) => 1 - (1 - clamp01(x)) ** 3;
export const easeInCubic = (x: number) => clamp01(x) ** 3;
export function easeOutBack(x: number, s = 1.7): number {
  const u = clamp01(x) - 1;
  return 1 + (s + 1) * u * u * u + s * u * u;
}
/** Damped spring 0.6 -> 1. */
export const springPop = (t: number) => (t > 0 ? 1 - 0.4 * Math.exp(-5.5 * t) * Math.cos(10 * t) : 0.6);
/** Squash and stretch as it pops out: taller (+), then flatter (-). */
export const stretch = (t: number) => (t > 0 ? 0.2 * Math.exp(-7 * t) * Math.sin(13 * t + 0.4) : 0);

export function shake(t: number, amplitude: number, length = 0.3): { x: number; y: number } {
  if (t < 0 || t >= length || amplitude <= 0) return { x: 0, y: 0 };
  const decay = (1 - t / length) ** 2;
  return { x: amplitude * decay * Math.sin(t * 97), y: amplitude * 0.6 * decay * Math.cos(t * 73) };
}

export interface Particle {
  x: number;
  y: number;
  size: number;
  rotation: number;
  opacity: number;
}

/** Sparkles bursting outwards, slowing down, twinkling out. */
export function burst(
  seed: number,
  count: number,
  t: number,
  reach: number,
  { life = 0.9, size = [0.07, 0.13], inner = 0 }: { life?: number; size?: number[]; inner?: number } = {},
): Particle[] {
  if (t < 0 || t > life) return [];
  const r = random(seed);
  return Array.from({ length: count }, (_, i) => {
    const angle = (i / count) * 2 * Math.PI + r(-0.25, 0.25);
    const dist = Math.min(reach, PARTICLE_BOUND - 0.05) * r(0.55, 1);
    const start = Math.min(inner, dist);
    const d = start + (dist - start) * easeOutCubic(t / (life * 0.75));
    const sz = r(size[0], size[1]);
    const twinkle = 0.75 + 0.25 * Math.sin(t * 26 + i);
    const fade = 1 - smoothstep(life * 0.45, life, t);
    return {
      x: d * Math.cos(angle),
      y: d * Math.sin(angle) - 0.05,
      size: sz * (1 - (0.35 * t) / life),
      rotation: t * 3 + i,
      opacity: fade * twinkle,
    };
  });
}

/** Debris under gravity and drag (shell shards, stars), thrown upwards in a fan. */
export function debris(
  seed: number,
  count: number,
  t: number,
  opts: {
    speed: number[];
    spread?: number;
    gravity?: number;
    drag?: number;
    life?: number;
    origin?: number[];
    size?: number[];
  },
): Particle[] {
  const { speed, spread = 1.3, gravity = 2.4, drag = 3.2, life = 1, origin = [0, -0.1], size = [0.06, 0.11] } = opts;
  if (t < 0 || t > life) return [];
  const r = random(seed);
  return Array.from({ length: count }, (_, i) => {
    const angle = -Math.PI / 2 + (i / Math.max(1, count - 1) - 0.5) * 2 * spread + r(-0.18, 0.18);
    const v = r(speed[0], speed[1]);
    const travel = (v / drag) * (1 - Math.exp(-drag * t));
    let x = origin[0] + travel * Math.cos(angle);
    let y = origin[1] + travel * Math.sin(angle) + 0.5 * gravity * t * t;
    const dist = Math.hypot(x, y);
    const edgeFade = 1 - smoothstep(PARTICLE_BOUND - 0.2, PARTICLE_BOUND, dist);
    if (dist > PARTICLE_BOUND) {
      x *= PARTICLE_BOUND / dist;
      y *= PARTICLE_BOUND / dist;
    }
    const fade = 1 - smoothstep(life * 0.6, life, t);
    return {
      x,
      y,
      size: r(size[0], size[1]),
      rotation: r(-3, 3) + t * r(-9, 9),
      opacity: fade * edgeFade,
    };
  });
}

/** Golden motes rising and swaying (legendary hatch). */
export function risingMotes(seed: number, count: number, t: number, start: number, end: number): Particle[] {
  const r = random(seed);
  const out: Particle[] = [];
  for (let i = 0; i < count; i++) {
    const born = r(start, Math.max(start, end - 0.6));
    const x0 = r(-0.75, 0.75);
    const speed = r(0.45, 0.75);
    const sway = r(0.03, 0.07);
    const size = r(0.035, 0.07);
    const age = t - born;
    const life = 1.3;
    if (age < 0 || age > life) continue;
    const y = Math.min(PARTICLE_BOUND, 0.75) - speed * age;
    const alpha = smoothstep(0, 0.25, age) * (1 - smoothstep(life * 0.6, life, age));
    out.push({
      x: x0 + sway * Math.sin(age * 5 + i),
      y: Math.max(-PARTICLE_BOUND, y),
      size,
      rotation: 0,
      opacity: alpha * (0.7 + 0.3 * Math.sin(age * 18)),
    });
  }
  return out;
}

/** Light swirling in towards the centre (evolution). */
export function converging(
  seed: number,
  count: number,
  t: number,
  start: number,
  end: number,
  radius = 0.95,
): Particle[] {
  const r = random(seed);
  const out: Particle[] = [];
  for (let i = 0; i < count; i++) {
    const born = r(start, Math.max(start, end - 0.7));
    const travel = r(0.55, 0.8);
    const theta0 = r(0, 2 * Math.PI);
    const size = r(0.04, 0.08);
    const r0 = Math.min(radius, PARTICLE_BOUND - 0.05) * r(0.8, 1);
    const u = (t - born) / travel;
    if (u < 0 || u > 1) continue;
    const dist = r0 * (1 - easeInCubic(u) * 0.92);
    const theta = theta0 + 2.4 * u;
    out.push({
      x: dist * Math.cos(theta),
      y: dist * Math.sin(theta),
      size: size * (1 - 0.4 * u),
      rotation: 0,
      opacity: smoothstep(0, 0.2, u) * (1 - smoothstep(0.85, 1, u)),
    });
  }
  return out;
}

// ------------------------------------------------------------------ hatch

/** Every cue grows with rarity, so the tier can be read off the egg before it opens. */
export interface HatchProfile {
  rarity: Rarity;
  rank: number;
  wobbles: number;
  revealAt: number;
  wobbleDegrees: number;
  cracks: number;
  glow: number;
  leaksLight: boolean;
  rays: boolean;
  motes: number;
  pauseBeforeLast: number;
  flashPeak: number;
  fragments: number;
  sparkles: number;
  burst: number;
}

const HATCH_TAIL = 1;
export const WOBBLE_LENGTH = 0.36;
const LEAD = 0.15;
const BUILD_UP = 0.25;
const REDUCED_REVEAL = 0.55;
const REDUCED_TAIL = 0.5;
/** How much the egg swells just before it bursts. */
export const SWELL = 0.04;
const CRACK_GROWTH = 0.18;
const TAP_LENGTH = 0.14;

const PROFILES: Record<Rarity, Omit<HatchProfile, "rarity" | "rank">> = {
  common: {
    wobbles: 1, revealAt: 1.1, wobbleDegrees: 8, cracks: 1, glow: 0, leaksLight: false, rays: false,
    motes: 0, pauseBeforeLast: 0, flashPeak: 0.85, fragments: 6, sparkles: 6, burst: 1.3,
  },
  uncommon: {
    wobbles: 2, revealAt: 1.6, wobbleDegrees: 10, cracks: 3, glow: 0.5, leaksLight: false, rays: false,
    motes: 0, pauseBeforeLast: 0, flashPeak: 0.9, fragments: 9, sparkles: 10, burst: 1.6,
  },
  rare: {
    wobbles: 3, revealAt: 2.3, wobbleDegrees: 13, cracks: 4, glow: 0.8, leaksLight: true, rays: false,
    motes: 0, pauseBeforeLast: 0, flashPeak: 0.95, fragments: 12, sparkles: 14, burst: 1.9,
  },
  legendary: {
    wobbles: 4, revealAt: 3.1, wobbleDegrees: 16, cracks: 6, glow: 1, leaksLight: true, rays: true,
    motes: 18, pauseBeforeLast: 0.55, flashPeak: 1, fragments: 16, sparkles: 22, burst: 2.2,
  },
};
const RANK: Record<Rarity, number> = { common: 0, uncommon: 1, rare: 2, legendary: 3 };

export function hatchProfile(rarity: Rarity): HatchProfile {
  return { rarity, rank: RANK[rarity], ...PROFILES[rarity] };
}

export const hatchRevealTime = (p: HatchProfile, reduce: boolean) => (reduce ? REDUCED_REVEAL : p.revealAt);
export const hatchDuration = (p: HatchProfile, reduce: boolean) =>
  reduce ? REDUCED_REVEAL + REDUCED_TAIL : p.revealAt + HATCH_TAIL;

export function wobbleStarts(p: HatchProfile): number[] {
  const window = Math.max(0, p.revealAt - BUILD_UP - LEAD - WOBBLE_LENGTH - p.pauseBeforeLast);
  const spacing = p.wobbles > 1 ? window / (p.wobbles - 1) : 0;
  return Array.from({ length: p.wobbles }, (_, i) => {
    const pause = i === p.wobbles - 1 && i > 0 ? p.pauseBeforeLast : 0;
    return LEAD + i * spacing + pause;
  });
}

/** Each crack lands mid-wobble, when the wobble "knocks" the shell. */
export function crackTimes(p: HatchProfile): number[] {
  const starts = wobbleStarts(p);
  const perWobble = new Map<number, number>();
  return Array.from({ length: p.cracks }, (_, k) => {
    const w = Math.min(starts.length - 1, Math.floor((k * starts.length) / Math.max(1, p.cracks)));
    const order = perWobble.get(w) ?? 0;
    perWobble.set(w, order + 1);
    return starts[w] + WOBBLE_LENGTH * 0.45 + order * 0.08;
  });
}

export interface HatchFrame {
  tilt: number;
  crackProgress: number[];
  glow: number;
  rays: number;
  rayAngle: number;
  flash: number;
  revealed: boolean;
  eggScale: number;
  hatchlingScale: number;
  sinceBreak: number;
  /** The egg heating white before it bursts. */
  eggWhite: number;
  /** The hatchling's white silhouette fading to its colours. */
  hatchWhite: number;
  /** The egg flinching as a crack appears. */
  tap: number;
}

function flash(peak: number, reveal: number, fade: number, t: number): number {
  if (t < reveal) return peak * smoothstep(reveal - 0.15, reveal, t);
  const x = clamp01((t - reveal) / fade);
  return peak * (1 - x) * (1 - x);
}

export function hatchFrame(p: HatchProfile, t: number, reduce = false): HatchFrame {
  const reveal = hatchRevealTime(p, reduce);
  const f: HatchFrame = {
    tilt: 0, crackProgress: [], glow: 0, rays: 0, rayAngle: 0, flash: 0, revealed: t >= reveal,
    eggScale: 1, hatchlingScale: 1, sinceBreak: t - reveal, eggWhite: 0, hatchWhite: 0, tap: 0,
  };
  if (reduce) {
    const appear = smoothstep(0, reveal * 0.6, t);
    f.crackProgress = Array(p.cracks).fill(f.revealed ? 0 : appear);
    f.glow = p.glow * (f.revealed ? 1 - smoothstep(reveal, reveal + REDUCED_TAIL, t) : smoothstep(0, reveal, t));
    f.flash = flash(p.flashPeak, reveal, REDUCED_TAIL, t);
    return f;
  }
  const starts = wobbleStarts(p);
  starts.forEach((start, i) => {
    if (t < start || t > start + WOBBLE_LENGTH) return;
    const u = (t - start) / WOBBLE_LENGTH;
    const amp = p.wobbleDegrees * (0.6 + (0.4 * (i + 1)) / p.wobbles);
    f.tilt = amp * Math.sin(u * 3 * Math.PI) * (1 - 0.5 * u);
  });
  const cracks = crackTimes(p);
  f.crackProgress = f.revealed ? Array(p.cracks).fill(0) : cracks.map((at) => clamp01((t - at) / CRACK_GROWTH));
  f.tap = Math.max(0, ...cracks.map((at) => (t - at < 0 || t - at > TAP_LENGTH ? 0 : Math.sin(((t - at) / TAP_LENGTH) * Math.PI))));
  const firstStart = starts[0] ?? 0;
  if (f.revealed) {
    f.glow = p.glow * (1 - smoothstep(reveal, reveal + HATCH_TAIL * 0.7, t));
    f.rays = p.rays ? 1 - smoothstep(reveal, reveal + 0.25, t) : 0;
    f.hatchlingScale = springPop(t - reveal);
    f.hatchWhite = 1 - smoothstep(reveal + 0.03, reveal + 0.24, t);
  } else {
    f.glow = p.glow * smoothstep(firstStart, reveal, t) ** 1.4;
    f.rays = p.rays ? smoothstep(firstStart + 0.3, reveal - 0.2, t) : 0;
    f.eggScale = 1 + SWELL * smoothstep(reveal - BUILD_UP, reveal, t);
    const heat = smoothstep(reveal - BUILD_UP - 0.12, reveal, t);
    f.eggWhite = heat ** 1.3 * (0.72 + 0.28 * Math.cos(((reveal - t) / 0.11) * 2 * Math.PI));
  }
  f.rayAngle = t * 40;
  f.flash = flash(p.flashPeak, reveal, 0.35, t);
  return f;
}

/** Crack polylines in box coordinates 0..1, drawn for upstream's egg sprite. */
export const CRACK_PATHS: number[][][] = [
  [[0.34, 0.5], [0.4, 0.43], [0.45, 0.51], [0.51, 0.42], [0.56, 0.52], [0.61, 0.44], [0.66, 0.51]],
  [[0.34, 0.5], [0.28, 0.44], [0.23, 0.51], [0.19, 0.46]],
  [[0.66, 0.51], [0.72, 0.45], [0.77, 0.52], [0.81, 0.47]],
  [[0.4, 0.43], [0.37, 0.35], [0.42, 0.29], [0.39, 0.22]],
  [[0.56, 0.52], [0.6, 0.6], [0.55, 0.67], [0.59, 0.74]],
  [[0.72, 0.45], [0.69, 0.37], [0.74, 0.31]],
];

/**
 * This port's egg is the 🥚 glyph the Home card shows, smaller than upstream's egg sprite:
 * crack paths and the shell split are scaled by `EGG_EXTENT` about the box centre, and the
 * egg rocks about its own bottom, `EGG_PIVOT_Y` below the centre.
 */
export const EGG_EXTENT = 0.62;
export const EGG_PIVOT_Y = 0.26;

/** Where a crack point lands with the egg's current scale and tilt (box-centred units). */
export function eggPoint(px: number, py: number, scale: number, tilt: number): [number, number] {
  const x = (px - 0.5) * EGG_EXTENT * scale;
  const y = (py - 0.5) * EGG_EXTENT * scale - EGG_PIVOT_Y;
  const a = (tilt * Math.PI) / 180;
  return [x * Math.cos(a) - y * Math.sin(a), EGG_PIVOT_Y + x * Math.sin(a) + y * Math.cos(a)];
}

/** The zigzag the egg splits along, as a polygon of its top or bottom (box-centred units). */
export function shellMask(top: boolean): number[][] {
  const zig: number[][] = [];
  for (let i = 0; i <= 12; i++) zig.push([(-0.6 + i * 0.1) * EGG_EXTENT, (-0.02 + (i % 2 === 0 ? 0.04 : -0.04)) * EGG_EXTENT]);
  const edge = top ? -0.6 : 0.6;
  return [...zig, [0.6, edge], [-0.6, edge]];
}

// ------------------------------------------------------------------ evolution

export const EVOLUTION = {
  whitenStart: 0.35,
  whitenEnd: 0.85,
  alternateEnd: 2.35,
  revealAt: 2.55,
  tail: 0.65,
  cycles: 4.5,
  startFrequency: 1,
  reducedRevealAt: 0.5,
  reducedTail: 0.5,
};

export const evolutionRevealTime = (reduce: boolean) => (reduce ? EVOLUTION.reducedRevealAt : EVOLUTION.revealAt);
export const evolutionDuration = (reduce: boolean) =>
  reduce ? EVOLUTION.reducedRevealAt + EVOLUTION.reducedTail : EVOLUTION.revealAt + EVOLUTION.tail;

export interface EvolutionFrame {
  mix: number;
  oldScale: number;
  newScale: number;
  whiteness: number;
  dim: number;
  gather: number;
  flash: number;
  revealed: boolean;
  popScale: number;
  sinceReveal: number;
}

/** Silhouette swaps so far: starts at 1 Hz and speeds up linearly. */
function swapCycles(t: number): number {
  const { whitenEnd, alternateEnd, cycles, startFrequency } = EVOLUTION;
  const span = alternateEnd - whitenEnd;
  const tau = Math.min(Math.max(0, t - whitenEnd), span);
  const endFrequency = (2 * cycles) / span - startFrequency;
  return startFrequency * tau + ((endFrequency - startFrequency) * tau * tau) / (2 * span);
}

export function evolutionFrame(t: number, reduce = false): EvolutionFrame {
  const reveal = evolutionRevealTime(reduce);
  const f: EvolutionFrame = {
    mix: 0, oldScale: 1, newScale: 1, whiteness: 0, dim: 0, gather: 0, flash: 0,
    revealed: t >= reveal, popScale: 1, sinceReveal: t - reveal,
  };
  if (reduce) {
    f.mix = smoothstep(0, reveal, t);
    f.flash = t < reveal
      ? 0.85 * smoothstep(reveal - 0.15, reveal, t)
      : 0.85 * (1 - clamp01((t - reveal) / EVOLUTION.reducedTail)) ** 2;
    return f;
  }
  f.dim = smoothstep(0, 0.45, t) * (1 - smoothstep(reveal + 0.05, reveal + 0.5, t));
  if (f.revealed) {
    f.mix = 1;
    f.whiteness = 1 - smoothstep(reveal, reveal + 0.3, t);
    f.popScale = springPop(t - reveal);
    f.flash = (1 - clamp01((t - reveal) / (EVOLUTION.tail * 0.85))) ** 2;
    return f;
  }
  const { whitenStart, whitenEnd, alternateEnd } = EVOLUTION;
  f.whiteness = smoothstep(whitenStart, whitenEnd, t);
  f.mix = t >= alternateEnd ? 1 : (1 - Math.cos(2 * Math.PI * swapCycles(t))) / 2;
  const breathe =
    t >= whitenEnd && t < alternateEnd ? 0.8 + 0.2 * Math.abs(Math.cos(2 * Math.PI * swapCycles(t))) : 1;
  f.oldScale = breathe;
  f.newScale = breathe;
  f.gather = smoothstep(alternateEnd - 0.4, reveal, t);
  f.flash = smoothstep(alternateEnd, reveal, t);
  return f;
}

/** The moments the silhouette flips between the old and the new form. */
export function evolutionSwaps(): number[] {
  const out: number[] = [];
  let previous = evolutionFrame(EVOLUTION.whitenEnd).mix;
  for (let t = EVOLUTION.whitenEnd; t <= EVOLUTION.alternateEnd + 1e-9; t += 0.005) {
    const m = evolutionFrame(t).mix;
    if ((previous - 0.5) * (m - 0.5) < 0) out.push(t);
    previous = m;
  }
  return out;
}

// ------------------------------------------------------------------ graduation

export const GRADUATION = {
  duration: 3.5,
  reducedDuration: 1.1,
  ballY: 0.27,
  ballDiameter: 0.38,
  hoverY: -0.34,
  throwLength: 0.3,
  throwFrom: [0.98, -0.95],
  wobbleStarts: [1.8, 2.15, 2.5],
  wobbleLength: 0.22,
  wobbleDegrees: 18,
  clickAt: 2.8,
};

export const graduationDuration = (reduce: boolean) =>
  reduce ? GRADUATION.reducedDuration : GRADUATION.duration;

export interface GraduationFrame {
  ballScale: number;
  ballOpacity: number;
  ballX: number;
  ballDrop: number;
  ballSpin: number;
  ballOpen: number;
  ballTilt: number;
  buttonRed: number;
  buttonDark: number;
  closeFlash: number;
  lightCone: number;
  monWhite: number;
  monRed: number;
  monScale: number;
  monPull: number;
  monOpacity: number;
  beam: number;
  eggOpacity: number;
  eggScale: number;
}

/** The curved path from the Pokémon into the hovering ball's mouth (quadratic Bézier). */
export function pullPoint(u: number): [number, number] {
  const c = [0.36, -0.04];
  const end = [0, GRADUATION.hoverY + GRADUATION.ballDiameter * 0.05];
  const b = 2 * (1 - u) * u;
  const d = u * u;
  return [b * c[0] + d * end[0], b * c[1] + d * end[1]];
}

export function graduationFrame(t: number, reduce = false): GraduationFrame {
  const f: GraduationFrame = {
    ballScale: 0, ballOpacity: 0, ballX: 0, ballDrop: 0, ballSpin: 0, ballOpen: 0, ballTilt: 0,
    buttonRed: 0, buttonDark: 0, closeFlash: 0, lightCone: 0, monWhite: 0, monRed: 0, monScale: 1,
    monPull: 0, monOpacity: 1, beam: 0, eggOpacity: 0, eggScale: 1,
  };
  if (reduce) {
    f.ballScale = 1;
    f.ballOpacity = smoothstep(0, 0.2, t) * (1 - smoothstep(0.8, 1.1, t));
    f.monRed = smoothstep(0.2, 0.5, t);
    f.monWhite = 0.4 * f.monRed;
    f.monOpacity = 1 - smoothstep(0.2, 0.7, t);
    f.eggOpacity = smoothstep(0.8, 1.1, t);
    return f;
  }
  const G = GRADUATION;
  f.ballScale = 1 - 0.4 * smoothstep(3.15, 3.5, t);
  f.ballOpacity = smoothstep(0, 0.05, t) * (1 - smoothstep(3.15, 3.45, t));
  const hover = G.hoverY - G.ballY;
  if (t < G.throwLength) {
    const u = 1 - (1 - t / G.throwLength) ** 2;
    f.ballX = G.throwFrom[0] * (1 - u);
    const y = G.throwFrom[1] + (G.hoverY - G.throwFrom[1]) * u - 0.25 * Math.sin(Math.PI * u);
    f.ballDrop = y - G.ballY;
    f.ballSpin = -720 * (1 - u);
  } else if (t < 1.3) {
    const bob = t < 0.46 ? -0.04 * Math.sin((Math.PI * (t - G.throwLength)) / 0.16) : 0;
    f.ballDrop = hover + bob;
  } else if (t < 1.48) {
    const u = (t - 1.3) / 0.18;
    f.ballDrop = hover * (1 - u * u);
  } else if (t < 1.72) {
    f.ballDrop = -0.06 * Math.sin(((t - 1.48) / 0.24) * Math.PI);
  }
  f.ballOpen = easeOutBack(clamp01((t - 0.3) / 0.14), 1.2) * (1 - smoothstep(1.18, 1.28, t));
  f.closeFlash = t >= 1.22 ? Math.max(0, 1 - (t - 1.22) / 0.25) : 0;
  f.lightCone = smoothstep(0.32, 0.4, t) * (1 - smoothstep(0.6, 0.78, t));
  f.monWhite = smoothstep(0.32, 0.45, t) * (1 - 0.45 * smoothstep(0.5, 0.7, t));
  f.monRed = smoothstep(0.5, 0.72, t);
  const pull = clamp01((t - 0.72) / 0.48);
  f.monPull = easeInCubic(pull) * 0.7 + pull * 0.3;
  f.monScale = 1 - 0.95 * f.monPull;
  f.monOpacity = t < 1.2 ? 1 : 0;
  f.beam = smoothstep(0.66, 0.78, t) * (1 - smoothstep(1.12, 1.25, t));
  for (const start of G.wobbleStarts) {
    if (t < start || t > start + G.wobbleLength) continue;
    const u = (t - start) / G.wobbleLength;
    f.ballTilt = G.wobbleDegrees * Math.sin(u * 2 * Math.PI) * (1 - 0.3 * u);
    f.buttonRed = Math.sin(u * Math.PI);
  }
  f.buttonDark = smoothstep(G.clickAt, G.clickAt + 0.06, t);
  f.eggOpacity = smoothstep(3.2, 3.45, t);
  f.eggScale = 0.85 + 0.15 * easeOutBack((t - 3.2) / 0.3);
  return f;
}

// ------------------------------------------------------------------ release

export const RELEASE = {
  duration: 3.3,
  reducedDuration: 1.2,
  hopStarts: [0.05, 0.4],
  hopLength: 0.3,
  turnStart: 0.82,
  turnLength: 0.22,
  walkStart: 1.08,
  walkEnd: 2.45,
  farY: -0.3,
  farScale: 0.26,
  step: 0.2,
  twinkleAt: 2.42,
  eggDropStart: 2.6,
  eggLand: 2.9,
  eggDropFrom: -0.6,
};

export const releaseDuration = (reduce: boolean) => (reduce ? RELEASE.reducedDuration : RELEASE.duration);

export interface ReleaseFrame {
  monX: number;
  monY: number;
  monScale: number;
  monSquashX: number;
  monSquashY: number;
  monTilt: number;
  monOpacity: number;
  facingAway: boolean;
  heart: number;
  eggOpacity: number;
  eggY: number;
  eggSquashX: number;
  eggSquashY: number;
}

export function releaseHop(t: number): { lift: number; squash: number } {
  for (let k = 0; k < RELEASE.hopStarts.length; k++) {
    const u = (t - RELEASE.hopStarts[k]) / RELEASE.hopLength;
    if (u < 0 || u > 1.25) continue;
    const height = k === 0 ? 0.11 : 0.08;
    if (u <= 1) return { lift: -height * Math.sin(Math.PI * u), squash: u < 0.12 ? ((0.12 - u) / 0.12) * 0.6 : 0 };
    return { lift: 0, squash: Math.sin((Math.PI * (u - 1)) / 0.25) };
  }
  return { lift: 0, squash: 0 };
}

/** How far it has walked off, 0..1: a slow start, then a steady pace. */
export function releaseWalk(t: number): number {
  const u = clamp01((t - RELEASE.walkStart) / (RELEASE.walkEnd - RELEASE.walkStart));
  return u < 0.15 ? (u * u) / 0.3 : (u - 0.075) / 0.925;
}

export function releaseFrame(t: number, reduce = false): ReleaseFrame {
  const f: ReleaseFrame = {
    monX: 0, monY: 0, monScale: 1, monSquashX: 1, monSquashY: 1, monTilt: 0, monOpacity: 1,
    facingAway: false, heart: 0, eggOpacity: 0, eggY: 0, eggSquashX: 1, eggSquashY: 1,
  };
  const R = RELEASE;
  if (reduce) {
    f.heart = smoothstep(0, 0.3, t) * (1 - smoothstep(0.6, 0.8, t));
    f.monOpacity = 1 - smoothstep(0.3, 0.8, t);
    f.eggOpacity = smoothstep(0.8, 1.1, t);
    return f;
  }
  const h = releaseHop(t);
  f.monY = h.lift;
  f.monSquashX = 1 + 0.08 * h.squash;
  f.monSquashY = 1 - 0.1 * h.squash;
  f.heart = t < R.hopStarts[0] ? 0 : clamp01(t - R.hopStarts[0]);
  const turn = clamp01((t - R.turnStart) / R.turnLength);
  if (t >= R.turnStart) {
    f.monSquashX *= Math.max(0.08, Math.abs(Math.cos(Math.PI * turn)));
    f.facingAway = turn >= 0.5;
  }
  const w = releaseWalk(t);
  if (t >= R.walkStart) {
    const phase = (t - R.walkStart) / R.step;
    f.monY = R.farY * w - 0.025 * Math.abs(Math.sin(Math.PI * phase)) * (1 - w);
    f.monScale = 1 - (1 - R.farScale) * w;
    f.monTilt = 7 * Math.sin(Math.PI * phase) * (1 - 0.5 * w);
    f.monOpacity = 1 - smoothstep(R.walkEnd - 0.2, R.walkEnd + 0.15, t);
  }
  if (t >= R.eggDropStart) {
    f.eggOpacity = smoothstep(R.eggDropStart, R.eggDropStart + 0.08, t);
    if (t < R.eggLand) {
      const u = (t - R.eggDropStart) / (R.eggLand - R.eggDropStart);
      f.eggY = R.eggDropFrom * (1 - u * u);
    } else {
      const after = t - R.eggLand;
      f.eggY = after < 0.22 ? -0.05 * Math.sin((Math.PI * after) / 0.22) : 0;
      const squash = after < 0.1 ? Math.sin((Math.PI * after) / 0.1) : 0;
      f.eggSquashX = 1 + 0.12 * squash;
      f.eggSquashY = 1 - 0.14 * squash;
    }
  }
  return f;
}

// ------------------------------------------------------------------ Ditto reveal

export const DITTO_REVEAL_AT = 0.18;
const DITTO_TAIL = 0.85;
const DITTO_REDUCED_TAIL = 0.5;
export const dittoDuration = (reduce: boolean) => DITTO_REVEAL_AT + (reduce ? DITTO_REDUCED_TAIL : DITTO_TAIL);

export interface DittoFrame {
  revealed: boolean;
  flash: number;
  popScale: number;
  sinceReveal: number;
}

export function dittoFrame(t: number, reduce = false): DittoFrame {
  const f: DittoFrame = { revealed: t >= DITTO_REVEAL_AT, flash: 0, popScale: 1, sinceReveal: t - DITTO_REVEAL_AT };
  if (!f.revealed) {
    f.flash = 0.9 * smoothstep(0, DITTO_REVEAL_AT, t);
    return f;
  }
  const tau = t - DITTO_REVEAL_AT;
  f.flash = 0.9 * (1 - clamp01(tau / (reduce ? DITTO_REDUCED_TAIL : DITTO_TAIL * 0.7))) ** 2;
  f.popScale = reduce ? 1 : springPop(tau);
  return f;
}

// ------------------------------------------------------------------ the stage

/**
 * A sequence leaves the art box for the middle of the card at 1.5x, then comes back
 * into the box, so the effect is not squeezed into a few pixels. Never with reduce motion.
 */
export const STAGE = { scale: 1.5, enter: 0.32, exit: 0.38 };

export function stageProgress(t: number, duration: number, reduce: boolean): number {
  if (reduce) return 0;
  const enter = easeOutBack(t / STAGE.enter, 1.1);
  const exit = 1 - smoothstep(duration - STAGE.exit, duration, t);
  return Math.min(enter, exit);
}

// ------------------------------------------------------------------ sound cues

export type Sound =
  | { name: "tap" | "crack" | "pop" | "fanfare" | "whoosh" | "zap" | "click" | "thud" | "tick" }
  | { name: "twinkle" | "boing" | "chirp" | "step" | "plop" }
  | { name: "chime"; notes: number }
  | { name: "blip"; step: number };

export interface Cue {
  at: number;
  sound: Sound;
}

/** The walk-off footsteps, on the drawing's beat. */
export function releaseSteps(): number[] {
  const out: number[] = [];
  for (let t = RELEASE.walkStart; t < RELEASE.walkEnd - 0.1 - 1e-9; t += RELEASE.step) out.push(t);
  return out;
}

/** What sounds when, on the same timetable as the drawing. */
export function cues(c: Celebration, reduce: boolean): Cue[] {
  const out: Cue[] = [];
  const at = (t: number, sound: Sound) => out.push({ at: t, sound });
  switch (c.kind) {
    case "hatch": {
      const p = hatchProfile(c.rarity);
      const reveal = hatchRevealTime(p, reduce);
      if (!reduce) {
        wobbleStarts(p).forEach((t) => at(t + WOBBLE_LENGTH * 0.2, { name: "tap" }));
        crackTimes(p).forEach((t) => at(t, { name: "crack" }));
      }
      at(reveal, { name: "pop" });
      // The number of notes is the tier cue: common 2 ... legendary 5 with a long tail.
      at(reveal + 0.05, { name: "chime", notes: 2 + p.rank });
      break;
    }
    case "evolve":
      if (!reduce) evolutionSwaps().forEach((t, k) => at(t, { name: "blip", step: k }));
      at(evolutionRevealTime(reduce), { name: "fanfare" });
      break;
    case "graduate":
      if (reduce) {
        at(0.8, { name: "click" });
        break;
      }
      at(0, { name: "whoosh" });
      at(0.3, { name: "pop" });
      at(0.72, { name: "zap" });
      at(1.22, { name: "click" });
      at(1.48, { name: "thud" });
      GRADUATION.wobbleStarts.forEach((t) => at(t + 0.04, { name: "tick" }));
      at(GRADUATION.clickAt, { name: "click" });
      at(GRADUATION.clickAt + 0.08, { name: "twinkle" });
      break;
    case "ditto_reveal":
      at(DITTO_REVEAL_AT, { name: "boing" });
      break;
    case "release":
      if (reduce) {
        at(0.05, { name: "chirp" });
        at(0.85, { name: "plop" });
        break;
      }
      RELEASE.hopStarts.forEach((t) => at(t, { name: "chirp" }));
      releaseSteps().forEach((t) => at(t, { name: "step" }));
      at(RELEASE.twinkleAt, { name: "twinkle" });
      at(RELEASE.eggLand, { name: "plop" });
      break;
  }
  return out.sort((a, b) => a.at - b.at);
}
