/**
 * Draws one moment of a celebration on a canvas: the sprite layer (egg, Pokémon, the
 * sprites' white or red silhouettes and rims) and over it the light layer, plotted on a
 * PixelGrid. The canvas is `OVERFLOW` times the sprite box, centred on it.
 */
import {
  CRACK_PATHS,
  EGG_EXTENT,
  EGG_PIVOT_Y,
  GRADUATION,
  OVERFLOW,
  RELEASE,
  SWELL,
  burst,
  converging,
  debris,
  dittoFrame,
  easeOutBack,
  easeOutCubic,
  eggPoint,
  evolutionFrame,
  graduationFrame,
  hatchFrame,
  hatchProfile,
  pullPoint,
  releaseFrame,
  releaseWalk,
  risingMotes,
  shake,
  shellMask,
  smoothstep,
  stretch,
} from "./celebration";
import type { Celebration, HatchFrame, HatchProfile, Look } from "./celebration";
import { PixelGrid, WHITE, lighten } from "./pixelGrid";
import type { RGB } from "./pixelGrid";
import type { Rarity } from "../types";

/** The rarity badge's colour, so the light matches the badge shown right after. */
const TINT: Record<Rarity, RGB> = {
  // Blue-grey rather than the badge's grey, which disappears on a light page.
  common: [0.55, 0.62, 0.76],
  uncommon: [0.239, 0.863, 0.518],
  rare: [0.298, 0.616, 1],
  legendary: [0.961, 0.718, 0.239],
};
const EVOLUTION_RIM: RGB = [0.42, 0.72, 1];
const GOLD: RGB = [1, 0.78, 0.2];
const SHINY_BLUE: RGB = [0.35, 0.7, 1];
const BALL_RED: RGB = [1, 0.16, 0.14];
const PINK: RGB = [1, 0.42, 0.6];
const DUST: RGB = [0.72, 0.64, 0.52];
const NIGHT: RGB = [0.05, 0.07, 0.19];
const DITTO_PINK: RGB = [0.8, 0.45, 0.95];
const EGG_OUTLINE: RGB = [0.2, 0.17, 0.12];

const rgba = (c: RGB, a = 1) =>
  `rgba(${Math.round(c[0] * 255)},${Math.round(c[1] * 255)},${Math.round(c[2] * 255)},${a})`;

export type SpriteSource = (look: Look) => CanvasImageSource | null;

interface Effects {
  /** Towards a white silhouette, 0..1. */
  white?: number;
  /** Towards a red silhouette, 0..1. */
  red?: number;
  rim?: RGB;
  /** Rim width in px. */
  rimWidth?: number;
  alpha?: number;
  /** A clip polygon in box-centred box units (the egg's shell halves). */
  clip?: number[][];
}

interface Scene {
  ctx: CanvasRenderingContext2D;
  /** Canvas side and sprite box side, in CSS px. */
  side: number;
  box: number;
  dpr: number;
  sprite: SpriteSource;
}

// ------------------------------------------------------------------ sprite helpers

const scratch: HTMLCanvasElement[] = [];
function scratchCanvas(n: number, size: number): CanvasRenderingContext2D {
  scratch[n] ??= document.createElement("canvas");
  const c = scratch[n];
  if (c.width !== size || c.height !== size) {
    c.width = size;
    c.height = size;
  }
  const ctx = c.getContext("2d")!;
  ctx.setTransform(1, 0, 0, 1, 0, 0);
  ctx.globalCompositeOperation = "source-over";
  ctx.globalAlpha = 1;
  ctx.clearRect(0, 0, size, size);
  ctx.imageSmoothingEnabled = false;
  return ctx;
}

function sourceSize(src: CanvasImageSource): [number, number] {
  if (src instanceof HTMLImageElement) return [src.naturalWidth, src.naturalHeight];
  if (src instanceof HTMLCanvasElement) return [src.width, src.height];
  return [1, 1];
}

/** `src` fitted into the box like the card's `object-fit: contain`, centred on the origin. */
function drawSprite(s: Scene, src: CanvasImageSource | null, fx: Effects = {}): void {
  if (!src || (fx.alpha ?? 1) <= 0.001) return;
  const [w, h] = sourceSize(src);
  if (w <= 0 || h <= 0) return;
  const px = Math.ceil(s.box * s.dpr);
  const base = scratchCanvas(0, px);
  const fit = Math.min(px / w, px / h);
  base.drawImage(src, (px - w * fit) / 2, (px - h * fit) / 2, w * fit, h * fit);
  const white = Math.max(fx.white ?? 0, 0.5 * (fx.red ?? 0));
  if (white > 0.001) {
    base.globalCompositeOperation = "source-atop";
    base.fillStyle = rgba(WHITE, Math.min(1, white));
    base.fillRect(0, 0, px, px);
  }
  if ((fx.red ?? 0) > 0.001) {
    base.globalCompositeOperation = "source-atop";
    base.fillStyle = rgba(BALL_RED, 0.75 * (fx.red ?? 0));
    base.fillRect(0, 0, px, px);
  }
  const { ctx, box } = s;
  ctx.save();
  ctx.globalAlpha *= fx.alpha ?? 1;
  if (fx.clip) {
    ctx.beginPath();
    fx.clip.forEach(([x, y], k) => (k === 0 ? ctx.moveTo(x * box, y * box) : ctx.lineTo(x * box, y * box)));
    ctx.closePath();
    ctx.clip();
  }
  ctx.imageSmoothingEnabled = false;
  const rim = fx.rimWidth ?? 0;
  if (fx.rim && rim > 0.2) {
    const outline = scratchCanvas(1, px);
    outline.drawImage(base.canvas, 0, 0);
    outline.globalCompositeOperation = "source-in";
    outline.fillStyle = rgba(fx.rim);
    outline.fillRect(0, 0, px, px);
    for (const [dx, dy] of [[rim, 0], [-rim, 0], [0, rim], [0, -rim]]) {
      ctx.drawImage(outline.canvas, -box / 2 + dx, -box / 2 + dy, box, box);
    }
  }
  ctx.drawImage(base.canvas, -box / 2, -box / 2, box, box);
  ctx.restore();
}

/** Runs `fn` with the origin moved to an anchor of the box (unit point), then back. */
function about(s: Scene, ax: number, ay: number, fn: () => void): void {
  const x = (ax - 0.5) * s.box;
  const y = (ay - 0.5) * s.box;
  s.ctx.translate(x, y);
  fn();
  s.ctx.translate(-x, -y);
}

function scaleAt(s: Scene, sx: number, sy: number, ax = 0.5, ay = 0.5): void {
  about(s, ax, ay, () => s.ctx.scale(Math.max(sx, 1e-4), Math.max(sy, 1e-4)));
}

function rotateAt(s: Scene, degrees: number, ax = 0.5, ay = 0.5): void {
  about(s, ax, ay, () => s.ctx.rotate((degrees * Math.PI) / 180));
}

/** Runs `fn` with the origin at the box centre plus an offset in box units. */
function inBox(s: Scene, dx: number, dy: number, fn: () => void): void {
  s.ctx.save();
  s.ctx.translate(s.side / 2 + dx * s.box, s.side / 2 + dy * s.box);
  fn();
  s.ctx.restore();
}

function grid(s: Scene, draw: (g: PixelGrid) => void, alpha = 1): void {
  const cell = PixelGrid.cellSize(s.box);
  const cols = Math.floor(s.side / cell) & ~1;
  const g = new PixelGrid(cols, cols, s.box / cell);
  draw(g);
  s.ctx.save();
  s.ctx.globalAlpha *= alpha;
  const origin = (s.side - cols * cell) / 2;
  g.paint(s.ctx, origin, origin, cell);
  s.ctx.restore();
}

const EGG_ANCHOR_Y = 0.5 + EGG_PIVOT_Y;
const lineWidth = (s: Scene) => s.box / 76;

// ------------------------------------------------------------------ shared light

function speedLines(
  g: PixelGrid,
  seed: number,
  count: number,
  u: number,
  inner: number,
  reach: number,
  thickness: number,
  color: RGB,
): void {
  if (u < 0 || u >= 0.92) return;
  let state = seed;
  const next = () => {
    state = (state * 1103515245 + 12345) >>> 0;
    return state / 4294967296;
  };
  const pale = lighten(color, 0.45);
  for (let i = 0; i < count; i++) {
    const a = (i / count) * 2 * Math.PI + (next() * 0.36 - 0.18);
    const len = 0.6 + next() * 0.4;
    const head = inner + (reach - inner) * len * easeOutCubic(u * 1.15);
    const tail = inner + (head - inner) * (0.2 + 0.7 * u);
    const mid = tail + (head - tail) * 0.45;
    const tip = Math.max(tail, head - g.cellLength * 2);
    const width = u > 0.55 ? 1 : thickness;
    const cos = Math.cos(a);
    const sin = Math.sin(a);
    g.line(tail * cos, tail * sin, mid * cos, mid * sin, pale, width);
    g.line(mid * cos, mid * sin, head * cos, head * sin, color, width);
    g.line(tip * cos, tip * sin, head * cos, head * sin, WHITE, width);
  }
}

function rays(g: PixelGrid, tint: RGB, opacity: number, angle: number): void {
  const sets: [number, number, number, RGB, number][] = [
    [12, 0.07, 1, tint, 0.65],
    [12, 0.028, -0.6, [1, 0.88, 0.45], 0.85],
  ];
  const reach = OVERFLOW / 2;
  const base = (angle * Math.PI) / 180;
  for (const [count, half, turn, color, alpha] of sets) {
    const period = (2 * Math.PI) / count;
    const pale = lighten(color, 0.45);
    const end = 0.38 + (reach * 0.95 - 0.38) * opacity * alpha;
    g.fill(-reach, -reach, reach, reach, (x, y) => {
      const r = Math.hypot(x, y);
      if (r <= 0.3 || r >= end) return null;
      let rel = (Math.atan2(y, x) - turn * base) % period;
      if (rel < 0) rel += period;
      if (Math.min(rel, period - rel) > half) return null;
      return [r < 0.38 + (end - 0.38) * 0.55 ? color : pale, r > end - 0.06 ? 0.5 : 1];
    });
  }
}

function blueSparkles(g: PixelGrid, since: number, delay: number, count: number, x: number): void {
  for (let i = 0; i < count; i++) {
    const local = since - delay - i * 0.12;
    if (local <= 0 || local >= 0.7) continue;
    const pulse = Math.sin((local / 0.7) * Math.PI);
    g.sparkle(x + (i % 2) * 0.12, -0.32 + Math.floor(i / 2) * 0.1, 0.16 + 0.1 * pulse, SHINY_BLUE, pulse);
  }
}

// ------------------------------------------------------------------ hatch

/** The egg glyph with its whitening and cracks, in one box-sized canvas. */
function crackedEgg(s: Scene, p: HatchProfile, f: HatchFrame, reduce: boolean): HTMLCanvasElement | null {
  const egg = s.sprite({ speciesId: null, shiny: false, form: null, back: false });
  if (!egg) return null;
  const px = Math.ceil(s.box * s.dpr);
  const out = scratchCanvas(2, px);
  out.drawImage(egg, 0, 0, px, px);
  if (f.eggWhite > 0.001) {
    out.globalCompositeOperation = "source-atop";
    out.fillStyle = rgba(WHITE, Math.min(1, f.eggWhite));
    out.fillRect(0, 0, px, px);
    out.globalCompositeOperation = "source-over";
  }
  const cell = PixelGrid.cellSize(s.box);
  const cols = Math.floor(s.box / cell) & ~1;
  const g = new PixelGrid(cols, cols, s.box / cell);
  const tint = TINT[p.rarity];
  for (let k = 0; k < Math.min(p.cracks, CRACK_PATHS.length); k++) {
    const grown = f.crackProgress[k] ?? 0;
    if (grown <= 0) continue;
    const pts = CRACK_PATHS[k].map(([x, y]) => [(x - 0.5) * EGG_EXTENT, (y - 0.5) * EGG_EXTENT]);
    const alpha = reduce ? grown : 1;
    const upTo = reduce ? 1 : grown;
    if (p.leaksLight) {
      g.polyline(pts, EGG_OUTLINE, { upTo, thickness: 3, alpha });
      g.polyline(pts, tint, { upTo, alpha });
      if (upTo >= 1) for (const [x, y] of pts.slice(1, -1)) g.plot(Math.floor(g.cx(x)), Math.floor(g.cy(y)), WHITE, alpha);
    } else {
      g.polyline(
        pts.map(([x, y]) => [x, y + g.cellLength]),
        WHITE,
        { upTo, alpha: alpha * 0.8 },
      );
      g.polyline(pts, EGG_OUTLINE, { upTo, thickness: p.glow > 0 ? 2 : 1, alpha });
      if (p.glow > 0) g.polyline(pts, tint, { upTo, alpha });
    }
  }
  out.setTransform(s.dpr, 0, 0, s.dpr, 0, 0);
  g.paint(out, (s.box - cols * cell) / 2, (s.box - cols * cell) / 2, cell);
  return out.canvas;
}

function drawHatch(s: Scene, c: Celebration, t: number, reduce: boolean): void {
  const p = hatchProfile(c.rarity);
  const f = hatchFrame(p, t, reduce);
  const tint = TINT[p.rarity];
  const egg = s.sprite({ speciesId: null, shiny: false, form: null, back: false });
  const sh = reduce ? { x: 0, y: 0 } : shake(f.sinceBreak, 0.025 + 0.012 * p.rank);

  inBox(s, sh.x, sh.y, () => {
    if (f.revealed) {
      const st = reduce ? 0 : stretch(f.sinceBreak);
      s.ctx.save();
      scaleAt(s, f.hatchlingScale * (1 - 0.6 * st), f.hatchlingScale * (1 + st), 0.5, 0.85);
      drawSprite(s, s.sprite(c.after), { white: f.hatchWhite, rim: tint, rimWidth: 1.6 * lineWidth(s) * f.hatchWhite });
      s.ctx.restore();
      if (!reduce && f.sinceBreak < 0.6) {
        const bt = f.sinceBreak;
        s.ctx.save();
        s.ctx.translate(0, s.box * 0.18 * bt * bt * 4);
        scaleAt(s, 1 + SWELL, 1 + SWELL);
        drawSprite(s, egg, {
          white: 1 - smoothstep(0, 0.12, bt),
          alpha: 1 - smoothstep(0.08, 0.26, bt),
          clip: shellMask(false),
        });
        s.ctx.restore();
      }
    } else {
      s.ctx.save();
      rotateAt(s, f.tilt, 0.5, EGG_ANCHOR_Y);
      scaleAt(s, f.eggScale, f.eggScale);
      scaleAt(s, 1 + 0.05 * f.tap, 1 - 0.06 * f.tap, 0.5, EGG_ANCHOR_Y);
      drawSprite(s, crackedEgg(s, p, f, reduce), { rim: tint, rimWidth: 1.8 * lineWidth(s) * f.glow });
      s.ctx.restore();
    }
  });

  // Light behind and around the egg.
  grid(s, (g) => {
    if (f.glow > 0 && !f.revealed) g.halo(0, 0.03, 0.27, 0.6, tint, f.glow * 0.55);
    if (f.rays > 0 && !reduce) rays(g, tint, f.rays, f.rayAngle);
    if (p.leaksLight && !f.revealed && !reduce) {
      const [ox, oy] = eggPoint(0.5, 0.55, f.eggScale, f.tilt);
      for (let k = 0; k < Math.min(p.cracks, CRACK_PATHS.length); k++) {
        const grown = f.crackProgress[k] ?? 0;
        if (grown <= 0.3) continue;
        const pts = CRACK_PATHS[k];
        [Math.floor(pts.length / 2), pts.length - 1].forEach((idx, j) => {
          const [x, y] = eggPoint(pts[idx][0], pts[idx][1], f.eggScale, f.tilt);
          const angle = Math.atan2(y - oy, x - ox) + (j === 0 ? -0.25 : 0.2);
          const flicker = 0.8 + 0.2 * Math.sin(t * 23 + k * 3 + j);
          const len = (0.22 + 0.3 * f.glow) * flicker * smoothstep(0.3, 1, grown);
          g.beam(x, y, angle, len, 0.08 + 0.06 * f.glow, tint, 0.95 * flicker);
        });
      }
    }
    if (p.motes > 0 && !reduce) {
      for (const m of risingMotes(31, p.motes, t, 0.4, p.revealAt + 0.4)) {
        g.sparkle(m.x, m.y, m.size * 1.8, [1, 0.7, 0.12], m.opacity);
      }
    }
  });

  // The cap flies off, above everything, unclipped by the box.
  if (f.revealed && !reduce && f.sinceBreak < 0.7) {
    const bt = f.sinceBreak;
    const rise = (1 - Math.exp(-6 * bt)) / 6;
    inBox(s, 0.9 * bt, -3.4 * rise + 2.4 * bt * bt, () => {
      rotateAt(s, -200 * bt, 0.5 - 0.15 * EGG_EXTENT, 0.5 - 0.05 * EGG_EXTENT);
      scaleAt(s, 1 + SWELL, 1 + SWELL);
      drawSprite(s, egg, {
        white: 1 - smoothstep(0, 0.12, bt),
        alpha: 1 - smoothstep(0.5, 0.7, bt),
        clip: shellMask(true),
      });
    });
  }

  // The burst: a hot core, speed lines, rings, shell shards, sparkles.
  grid(s, (g) => {
    if (f.flash > 0) {
      const grow = f.revealed && !reduce ? easeOutCubic(f.sinceBreak / 0.3) : 0;
      g.glow(0, 0.02, 0.42 + 0.2 * grow, tint, f.flash * 0.8);
      g.glow(0, 0.02, 0.26 + 0.08 * grow, WHITE, f.flash);
    }
    if (!f.revealed || reduce) return;
    const bt = f.sinceBreak;
    const reach = p.burst / 2;
    speedLines(g, 41, p.sparkles + 4, bt / 0.42, 0.44, reach, p.rank >= 2 ? 2 : 1, tint);
    if (bt < 0.5) {
      const u = bt / 0.5;
      g.ring(0, 0, 0.46 + (reach - 0.5) * easeOutCubic(u), 0.07 * (1 - u) + 0.02, tint, 1 - u * u);
    }
    if (p.rank >= 3 && bt > 0.08 && bt < 0.6) {
      const u = (bt - 0.08) / 0.52;
      g.ring(0, 0, 0.44 + (reach * 0.8 - 0.44) * easeOutCubic(u), 0.04 * (1 - u) + 0.02, tint, 1 - u * u);
    }
    debris(11 + p.fragments, p.fragments, bt, {
      speed: [1.1, 2.2], spread: 1.45, gravity: 2.6, drag: 3, life: 0.95, origin: [0, -0.04], size: [0.08, 0.14],
    }).forEach((d, i) => g.shard(d.x, d.y, d.size, d.rotation, i, d.opacity));
    for (const b of burst(53 + p.sparkles, p.sparkles, bt - 0.06, reach * 0.85, { life: 0.95, size: [0.1, 0.18], inner: 0.4 })) {
      g.sparkle(b.x, b.y, b.size, tint, b.opacity);
    }
    // Shiny is its own surprise after the reveal, not part of the tier cue.
    if (c.after.shiny) blueSparkles(g, bt, 0.35, 4, 0.28);
  });
}

// ------------------------------------------------------------------ evolution

function drawEvolution(s: Scene, c: Celebration, t: number, reduce: boolean): void {
  const f = evolutionFrame(t, reduce);
  if (f.dim > 0) {
    grid(
      s,
      (g) =>
        g.fill(-0.74, -0.74, 0.74, 0.74, (x, y) => {
          const r = Math.hypot(x, y);
          return r < 0.6 ? [NIGHT, 1] : r < 0.67 ? [NIGHT, 0.5] : r < 0.73 ? [NIGHT, 0.25] : null;
        }),
      f.dim,
    );
  }
  const swap = f.revealed ? 1 : reduce ? f.mix : smoothstep(0.44, 0.56, f.mix);
  const st = reduce || !f.revealed ? 0 : stretch(f.sinceReveal);
  const sh = reduce ? { x: 0, y: 0 } : shake(f.sinceReveal, 0.03);
  const rim = 1.8 * lineWidth(s) * f.whiteness;
  inBox(s, sh.x, sh.y, () => {
    scaleAt(s, f.popScale * (1 - 0.6 * st), f.popScale * (1 + st), 0.5, 0.85);
    s.ctx.save();
    scaleAt(s, f.oldScale, f.oldScale);
    drawSprite(s, s.sprite(c.before), { white: f.whiteness, rim: EVOLUTION_RIM, rimWidth: rim, alpha: 1 - swap });
    s.ctx.restore();
    const scale = f.revealed ? 1 : f.newScale;
    scaleAt(s, scale, scale);
    drawSprite(s, s.sprite(c.after), { white: f.whiteness, rim: EVOLUTION_RIM, rimWidth: rim, alpha: swap });
  });

  grid(s, (g) => {
    const pale = EVOLUTION_RIM;
    if (!reduce) {
      for (const m of converging(7, 30, t, 0.05, 1.9, 0.78)) {
        if (m.opacity <= 0.3) continue;
        const r = Math.hypot(m.x, m.y);
        const theta = Math.atan2(m.y, m.x) - 0.22;
        const tr = r + (Math.min(1.04, r * 1.4 + 0.04) - r) * m.opacity;
        g.line(tr * Math.cos(theta), tr * Math.sin(theta), m.x, m.y, pale);
        g.plot(Math.floor(g.cx(m.x)), Math.floor(g.cy(m.y)), WHITE);
      }
      if (f.gather > 0) g.glow(0, 0, 0.3 + 0.2 * f.gather, pale, f.gather * 0.8);
    }
    if (f.flash > 0) {
      const grow = f.revealed && !reduce ? easeOutCubic(f.sinceReveal / 0.3) : 0;
      g.glow(0, 0, 0.46 + 0.2 * grow, pale, f.flash * 0.85);
      g.glow(0, 0, 0.3 + 0.1 * grow, WHITE, f.flash);
    }
    if (!f.revealed || reduce) return;
    const rt = f.sinceReveal;
    speedLines(g, 29, 20, rt / 0.45, 0.36, 1.02, 2, pale);
    if (rt < 0.5) {
      const u = rt / 0.5;
      g.ring(0, 0, 0.4 + 0.58 * easeOutCubic(u), 0.07 * (1 - u) + 0.02, pale, 1 - u * u);
    }
    if (rt > 0.1 && rt < 0.6) {
      const u = (rt - 0.1) / 0.5;
      g.ring(0, 0, 0.36 + 0.42 * easeOutCubic(u), 0.04 * (1 - u) + 0.02, GOLD, 1 - u * u);
    }
    burst(19, 16, rt - 0.06, 0.9, { life: 0.8, size: [0.1, 0.17], inner: 0.36 }).forEach((b, i) =>
      g.sparkle(b.x, b.y, b.size, i % 2 === 0 ? GOLD : pale, b.opacity),
    );
  });
}

// ------------------------------------------------------------------ graduation

function drawGraduation(s: Scene, c: Celebration, t: number, reduce: boolean): void {
  const f = graduationFrame(t, reduce);
  const G = GRADUATION;
  inBox(s, 0, 0, () => {
    s.ctx.save();
    scaleAt(s, f.eggScale, f.eggScale);
    drawSprite(s, s.sprite(c.after), { alpha: f.eggOpacity });
    s.ctx.restore();
    const [px, py] = pullPoint(f.monPull);
    s.ctx.translate(px * s.box, py * s.box);
    scaleAt(s, f.monScale, f.monScale);
    drawSprite(s, s.sprite(c.before), {
      white: f.monWhite,
      red: f.monRed,
      rim: BALL_RED,
      rimWidth: 1.6 * f.monRed * lineWidth(s),
      alpha: f.monOpacity,
    });
  });

  grid(s, (g) => {
    const ballY = G.ballY + f.ballDrop;
    const ground = G.ballY + G.ballDiameter * 0.5;
    const height = Math.max(0, -f.ballDrop);
    if (f.ballOpacity > 0 && f.ballX < 0.3 && height < 0.3) {
      const w = G.ballDiameter * 0.42 * (1 - 0.5 * Math.min(1, height / 0.6));
      g.ellipse(f.ballX, ground, w, w * 0.24, [0.15, 0.15, 0.15], f.ballOpacity * 0.45 * (1 - 0.6 * Math.min(1, height / 0.6)));
    }
    if (!reduce && f.lightCone > 0) {
      const top = G.hoverY + 0.02;
      const bottom = 0.42;
      g.polygon([[-0.1, top], [0.1, top], [0.42, bottom], [-0.42, bottom]], [1, 0.93, 0.75], f.lightCone * 0.85, (_x, y) => 1 - (y - top) / (bottom - top));
    }
    if (!reduce && f.monRed > 0 && f.monOpacity > 0) {
      for (const b of burst(77, 8, t - 0.5, 0.5, { life: 0.5, size: [0.07, 0.11] })) g.sparkle(b.x, b.y, b.size, BALL_RED, b.opacity);
    }
    if (!reduce && f.beam > 0) {
      const from = f.monPull;
      const bodyWidth = 0.06 + 0.26 * f.monScale;
      for (const [scale, color] of [[1, BALL_RED], [0.45, [1, 0.55, 0.5]], [0.16, WHITE]] as [number, RGB][]) {
        for (let i = 0; i <= 40; i++) {
          const u = i / 40;
          const [qx, qy] = pullPoint(from + (1 - from) * u);
          const w = Math.max(((bodyWidth + (0.035 - bodyWidth) * u) * scale) / 2, g.cellLength * 0.5);
          g.ellipse(qx, qy, w, w, color, f.beam);
        }
      }
      for (let i = 0; i < 9; i++) {
        const phase = (t * 2.4 + i / 9) % 1;
        const u = from + (1 - from) * phase;
        const [qx, qy] = pullPoint(u);
        const [tx, ty] = pullPoint(Math.max(from, u - 0.1));
        g.line(tx, ty, qx, qy, WHITE, 1, 0.3 * f.beam, f.beam);
      }
    }
    if (!reduce && f.buttonRed > 0) g.glow(f.ballX, ballY, 0.16, BALL_RED, f.buttonRed * 0.9);
    g.pokeBall({
      x: f.ballX, y: ballY, diameter: G.ballDiameter * f.ballScale, spin: f.ballSpin, tilt: f.ballTilt,
      open: f.ballOpen, buttonRed: f.buttonRed, buttonDark: f.buttonDark, flash: f.closeFlash, alpha: f.ballOpacity,
    });
    if (reduce) return;
    if (f.closeFlash > 0) {
      const u = 1 - f.closeFlash;
      g.ring(f.ballX, ballY, 0.24 + 0.3 * easeOutCubic(u), 0.05 * (1 - u) + 0.02, BALL_RED, f.closeFlash);
    }
    const ct = t - G.clickAt;
    if (ct < 0) return;
    const top = ballY - G.ballDiameter * 0.55;
    if (ct < 0.3) g.ring(f.ballX, ballY, 0.24 + 0.2 * easeOutCubic(ct / 0.3), 0.025, [1, 0.78, 0.15], 1 - ct / 0.3);
    for (const d of debris(5, 3, ct, { speed: [1.6, 1.9], spread: 0.8, gravity: 2.6, drag: 2.6, life: 0.7, origin: [f.ballX, top], size: [0.17, 0.2] })) {
      g.star(d.x, d.y, d.size, d.rotation * 0.3, d.opacity);
    }
    for (const b of burst(9, 6, ct - 0.05, 0.32, { life: 0.45, size: [0.07, 0.1] })) {
      g.sparkle(b.x, b.y + top, b.size, [1, 0.72, 0.1], b.opacity);
    }
  });
}

// ------------------------------------------------------------------ release

function heart(g: PixelGrid, x: number, y: number, size: number): void {
  if (size <= 0.01) return;
  const shape = (r: number, c: RGB) => {
    g.ellipse(x - r * 0.5, y - r * 0.15, r * 0.58, r * 0.55, c);
    g.ellipse(x + r * 0.5, y - r * 0.15, r * 0.58, r * 0.55, c);
    g.polygon([[x - r * 1.07, y], [x + r * 1.07, y], [x, y + r * 1.1]], c);
  };
  shape(size + g.cellLength, [0.7, 0.12, 0.3]);
  shape(size, PINK);
  g.ellipse(x - size * 0.5, y - size * 0.3, g.cellLength * 0.9, g.cellLength * 0.9, WHITE);
}

function puffs(g: PixelGrid, t: number, x: number, y: number, scale: number): void {
  if (t < 0 || t >= 0.35) return;
  const u = t / 0.35;
  for (const side of [-1, 1]) {
    const r = 0.045 * scale * (1 - u);
    if (r <= g.cellLength * 0.4) continue;
    g.ellipse(x + side * (0.05 + 0.1 * easeOutCubic(u)) * scale, y - 0.03 * u * scale, r, r * 0.8, DUST);
  }
}

function drawRelease(s: Scene, c: Celebration, t: number, reduce: boolean): void {
  const f = releaseFrame(t, reduce);
  const R = RELEASE;
  inBox(s, 0, f.eggY, () => {
    scaleAt(s, f.eggSquashX, f.eggSquashY, 0.5, EGG_ANCHOR_Y);
    drawSprite(s, s.sprite(c.after), { alpha: f.eggOpacity });
  });
  inBox(s, f.monX, f.monY, () => {
    scaleAt(s, f.monScale, f.monScale, 0.5, 0.9);
    rotateAt(s, f.monTilt, 0.5, 0.9);
    scaleAt(s, f.monSquashX, f.monSquashY, 0.5, 0.9);
    drawSprite(s, s.sprite(f.facingAway ? { ...c.before, back: true } : c.before), { alpha: f.monOpacity });
  });

  grid(s, (g) => {
    if (f.heart > 0 && f.heart < 1) {
      const rise = easeOutCubic(f.heart);
      const hx = 0.16 + 0.03 * Math.sin(f.heart * 9);
      const hy = -0.3 - 0.22 * rise;
      heart(g, hx, hy, 0.075 * (f.heart < 0.75 ? 1 : 1 - (f.heart - 0.75) / 0.25));
      if (!reduce && f.heart < 0.4) g.sparkle(hx + 0.1, hy - 0.05, 0.07, PINK, 1 - f.heart / 0.4);
    }
    if (reduce) return;
    const feet = 0.33;
    for (const start of R.hopStarts) puffs(g, t - start - R.hopLength, 0, feet, 1);
    if (t >= R.walkStart && t < R.walkEnd) {
      const n = Math.floor((t - R.walkStart) / R.step);
      for (let k = Math.max(0, n - 2); k <= n; k++) {
        const at = R.walkStart + k * R.step;
        const w = releaseWalk(at);
        const scale = 1 - (1 - R.farScale) * w;
        puffs(g, t - at, 0.08 * (k % 2 === 0 ? -1 : 1) * scale, R.farY * w + feet * scale, 0.6 * scale);
      }
    }
    const tw = t - R.twinkleAt;
    if (tw >= 0 && tw < 0.4) {
      const u = tw / 0.4;
      g.sparkle(0, R.farY + 0.05, 0.16 * Math.sin(Math.PI * u) + 0.02, PINK, 1 - u * 0.5);
    }
    if (f.eggOpacity > 0) {
      const near = 1 - Math.min(1, -f.eggY / 0.9);
      const rx = 0.08 + 0.12 * near;
      g.ellipse(0, 0.33, rx, rx * 0.25, [0.15, 0.15, 0.15], 0.25 + 0.3 * near);
    }
  });
}

// ------------------------------------------------------------------ Ditto reveal

function drawDitto(s: Scene, c: Celebration, t: number, reduce: boolean): void {
  const f = dittoFrame(t, reduce);
  inBox(s, 0, 0, () => {
    if (f.revealed) {
      scaleAt(s, f.popScale, f.popScale, 0.5, 0.8);
      drawSprite(s, s.sprite(c.after));
    } else {
      drawSprite(s, s.sprite(c.before));
    }
  });
  grid(s, (g) => {
    if (f.flash > 0) {
      const grow = f.revealed && !reduce ? easeOutCubic(f.sinceReveal / 0.3) : 0;
      g.glow(0, 0, 0.42 + 0.35 * grow, DITTO_PINK, f.flash * 0.8);
      g.glow(0, 0, 0.3 + 0.2 * grow, WHITE, f.flash);
    }
    if (!f.revealed || reduce) return;
    if (f.sinceReveal < 0.45) {
      const u = f.sinceReveal / 0.45;
      g.ring(0, 0, 0.38 + 0.4 * easeOutCubic(u), 0.05 * (1 - u) + 0.02, DITTO_PINK, 1 - u * u);
    }
    for (const b of burst(23, 9, f.sinceReveal, 0.7, { life: 0.7, inner: 0.3 })) {
      g.sparkle(b.x, b.y, b.size * 1.3, DITTO_PINK, b.opacity);
    }
    if (c.after.shiny) blueSparkles(g, f.sinceReveal, 0.25, 3, 0.3);
  });
  // 🎭 pops above the box (an emoji cannot be plotted on the grid).
  const mt = f.sinceReveal - 0.05;
  if (f.revealed && !reduce && mt > 0 && mt < 0.85) {
    const pop = easeOutBack(mt / 0.25);
    inBox(s, 0, -0.58 - 0.08 * easeOutCubic(mt / 0.85), () => {
      s.ctx.globalAlpha *= 1 - smoothstep(0.6, 0.85, mt);
      s.ctx.scale(Math.max(pop, 1e-4), Math.max(pop, 1e-4));
      s.ctx.font = `${s.box * 0.34}px ${EMOJI_FONT}`;
      s.ctx.textAlign = "center";
      s.ctx.textBaseline = "middle";
      s.ctx.fillText("🎭", 0, 0);
    });
  }
}

// ------------------------------------------------------------------ entry points

export const EMOJI_FONT = '"Apple Color Emoji","Segoe UI Emoji","Noto Color Emoji",sans-serif';
/** The card's egg glyph is half the sprite box tall. */
const EGG_GLYPH = 0.5;

/** The 🥚 glyph the Home card shows, as an image for the sprite layer. */
export function eggImage(box: number, dpr: number): HTMLCanvasElement {
  const px = Math.ceil(box * dpr);
  const canvas = document.createElement("canvas");
  canvas.width = px;
  canvas.height = px;
  const ctx = canvas.getContext("2d")!;
  ctx.font = `${px * EGG_GLYPH}px ${EMOJI_FONT}`;
  ctx.textAlign = "center";
  ctx.textBaseline = "middle";
  ctx.fillText("🥚", px / 2, px / 2);
  return canvas;
}

export function drawCelebration(
  ctx: CanvasRenderingContext2D,
  c: Celebration,
  t: number,
  reduce: boolean,
  box: number,
  dpr: number,
  sprite: SpriteSource,
): void {
  const side = box * OVERFLOW;
  ctx.setTransform(dpr, 0, 0, dpr, 0, 0);
  ctx.clearRect(0, 0, side, side);
  ctx.imageSmoothingEnabled = false;
  const s: Scene = { ctx, side, box, dpr, sprite };
  switch (c.kind) {
    case "hatch":
      return drawHatch(s, c, t, reduce);
    case "evolve":
      return drawEvolution(s, c, t, reduce);
    case "graduate":
      return drawGraduation(s, c, t, reduce);
    case "release":
      return drawRelease(s, c, t, reduce);
    case "ditto_reveal":
      return drawDitto(s, c, t, reduce);
  }
}
