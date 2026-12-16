/**
 * A low-resolution grid (about 48 cells per sprite box) the celebration light, particles
 * and Poké Ball are plotted on, so they read as pixel art next to the sprites. Every cell
 * holds one colour: transparency is ordered 4x4 Bayer dithering, quantized to four levels.
 *
 * Coordinates are box units (box side = 1), origin at the grid centre, y down.
 */
import { random } from "./celebration";

export type RGB = readonly [number, number, number];

export const WHITE: RGB = [1, 1, 1];

const BAYER = [0, 8, 2, 10, 12, 4, 14, 6, 3, 11, 1, 9, 15, 7, 13, 5].map((v) => (v + 0.5) / 16);

export function quantized(alpha: number): number {
  if (alpha < 0.12) return 0;
  if (alpha < 0.37) return 0.25;
  if (alpha < 0.62) return 0.5;
  if (alpha < 0.87) return 0.75;
  return 1;
}

/** Whether cell (i, j) is painted at opacity `alpha`: a fixed pattern, so it never shimmers. */
export function covers(alpha: number, i: number, j: number): boolean {
  const level = quantized(alpha);
  if (level >= 1) return true;
  if (level <= 0) return false;
  return level > BAYER[(j & 3) * 4 + (i & 3)];
}

export function lighten(c: RGB, t: number): RGB {
  return [c[0] + (1 - c[0]) * t, c[1] + (1 - c[1]) * t, c[2] + (1 - c[2]) * t];
}

/** Light intensity as solid bands (near-white core, colour, pale rim) that shrink as it fades. */
function band(a: number, core: RGB, mid: RGB, outer: RGB): [RGB, number] | null {
  const edge = 0.06;
  if (a >= 0.62) return [core, 1];
  if (a >= 0.62 - edge) return [core, 0.5];
  if (a >= 0.34) return [mid, 1];
  if (a >= 0.34 - edge) return [mid, 0.5];
  if (a >= 0.15) return [outer, 1];
  if (a >= 0.15 - edge) return [outer, 0.5];
  return null;
}

const css = (c: RGB) => `rgb(${Math.round(c[0] * 255)},${Math.round(c[1] * 255)},${Math.round(c[2] * 255)})`;

const EGG_OUTLINE: RGB = [0.2, 0.17, 0.12];
const EGG_SHELL: RGB = [0.98, 0.95, 0.84];
const EGG_SPOT: RGB = [0.49, 0.78, 0.42];

export interface Ball {
  x: number;
  y: number;
  diameter: number;
  spin: number;
  tilt: number;
  open: number;
  buttonRed: number;
  buttonDark: number;
  flash: number;
  alpha: number;
}

type Shade = (x: number, y: number, i: number, j: number) => [RGB, number] | null;

export class PixelGrid {
  readonly cells: Uint8Array;
  private palette: RGB[] = [];
  private lookup = new Map<string, number>();

  constructor(
    readonly cols: number,
    readonly rows: number,
    /** Cells per box unit. */
    readonly unit: number,
  ) {
    this.cells = new Uint8Array(Math.max(0, cols) * Math.max(0, rows));
  }

  /** Cell size for a box of `box` px: about 48 cells a side, snapped to half pixels. */
  static cellSize(box: number): number {
    return Math.max(0.5, Math.round((box / 48) * 2) / 2);
  }

  cx(x: number): number {
    return this.cols / 2 + x * this.unit;
  }
  cy(y: number): number {
    return this.rows / 2 + y * this.unit;
  }
  private boxX(i: number): number {
    return (i + 0.5 - this.cols / 2) / this.unit;
  }
  private boxY(j: number): number {
    return (j + 0.5 - this.rows / 2) / this.unit;
  }
  get cellLength(): number {
    return 1 / this.unit;
  }

  colorAt(i: number, j: number): RGB | null {
    if (i < 0 || j < 0 || i >= this.cols || j >= this.rows) return null;
    const k = this.cells[j * this.cols + i];
    return k === 0 ? null : this.palette[k - 1];
  }

  private index(c: RGB): number {
    const key = css(c);
    const known = this.lookup.get(key);
    if (known !== undefined) return known;
    if (this.palette.length >= 255) return this.palette.length;
    this.palette.push(c);
    this.lookup.set(key, this.palette.length);
    return this.palette.length;
  }

  /** One cell; outside the grid is silently dropped. */
  plot(i: number, j: number, c: RGB, alpha = 1): void {
    if (i < 0 || j < 0 || i >= this.cols || j >= this.rows || !covers(alpha, i, j)) return;
    this.cells[j * this.cols + i] = this.index(c);
  }

  private cell(x: number, y: number): [number, number] {
    return [Math.floor(this.cx(x)), Math.floor(this.cy(y))];
  }

  /** Every cell in a box-unit rectangle, coloured by `shade`: the base of every shape. */
  fill(x0: number, y0: number, x1: number, y1: number, shade: Shade): void {
    const i0 = Math.max(0, Math.floor(this.cx(x0)));
    const i1 = Math.min(this.cols - 1, Math.ceil(this.cx(x1)));
    const j0 = Math.max(0, Math.floor(this.cy(y0)));
    const j1 = Math.min(this.rows - 1, Math.ceil(this.cy(y1)));
    for (let j = j0; j <= j1; j++) {
      const y = this.boxY(j);
      for (let i = i0; i <= i1; i++) {
        const hit = shade(this.boxX(i), y, i, j);
        if (hit) this.plot(i, j, hit[0], hit[1]);
      }
    }
  }

  glow(x: number, y: number, r: number, c: RGB, alpha: number): void {
    if (alpha <= 0.01 || r <= 0) return;
    const core = lighten(c, 0.8);
    const outer = lighten(c, 0.45);
    this.fill(x - r, y - r, x + r, y + r, (px, py) => {
      const d = Math.hypot(px - x, py - y) / r;
      return d < 1 ? band(alpha * (1 - d) ** 1.1, core, c, outer) : null;
    });
  }

  /** A ring of light, hollow inside: strongest at `inner`, gone at `outer`. */
  halo(x: number, y: number, inner: number, outer: number, c: RGB, alpha: number): void {
    if (alpha <= 0.01 || outer <= inner) return;
    const pale = lighten(c, 0.45);
    this.fill(x - outer, y - outer, x + outer, y + outer, (px, py) => {
      const d = Math.hypot(px - x, py - y);
      if (d < inner || d >= outer) return null;
      return band(alpha * (1 - (d - inner) / (outer - inner)), c, c, pale);
    });
  }

  ellipse(x: number, y: number, rx: number, ry: number, c: RGB, alpha = 1): void {
    if (alpha <= 0.01 || rx <= 0 || ry <= 0) return;
    this.fill(x - rx, y - ry, x + rx, y + ry, (px, py) => {
      const u = (px - x) / rx;
      const v = (py - y) / ry;
      return u * u + v * v <= 1 ? [c, alpha] : null;
    });
  }

  /** A ring that thins out as it fades (dithered rings read as dotted lines). */
  ring(x: number, y: number, radius: number, width: number, c: RGB, alpha: number): void {
    if (alpha <= 0.15 || radius <= 0) return;
    const half = Math.max((width / 2) * Math.min(1, alpha * 1.3), this.cellLength * 0.55);
    const core = width * this.unit >= 3 ? half * 0.4 : -1;
    const outer = radius + half;
    this.fill(x - outer, y - outer, x + outer, y + outer, (px, py) => {
      const off = Math.abs(Math.hypot(px - x, py - y) - radius);
      if (off > half) return null;
      return [off <= core ? WHITE : c, 1];
    });
  }

  line(x0: number, y0: number, x1: number, y1: number, c: RGB, thickness = 1, alpha0 = 1, alpha1 = 1): void {
    const dx = this.cx(x1) - this.cx(x0);
    const dy = this.cy(y1) - this.cy(y0);
    const steps = Math.max(1, Math.ceil(Math.max(Math.abs(dx), Math.abs(dy))));
    const lo = -Math.floor((thickness - 1) / 2);
    const hi = Math.floor(thickness / 2);
    let last = "";
    for (let s = 0; s <= steps; s++) {
      const u = s / steps;
      const i = Math.floor(this.cx(x0) + dx * u);
      const j = Math.floor(this.cy(y0) + dy * u);
      const key = `${i},${j}`;
      if (key === last) continue;
      last = key;
      const a = alpha0 + (alpha1 - alpha0) * u;
      for (let oj = lo; oj <= hi; oj++) for (let oi = lo; oi <= hi; oi++) this.plot(i + oi, j + oj, c, a);
    }
  }

  /** The first `upTo` (0..1, by length) of a polyline. */
  polyline(points: number[][], c: RGB, { upTo = 1, thickness = 1, alpha = 1 } = {}): void {
    if (points.length < 2 || upTo <= 0) return;
    const lengths = points.slice(1).map((b, k) => Math.hypot(b[0] - points[k][0], b[1] - points[k][1]));
    let remain = lengths.reduce((s, l) => s + l, 0) * Math.min(1, upTo);
    lengths.forEach((len, k) => {
      if (remain <= 0) return;
      const a = points[k];
      const b = points[k + 1];
      const u = Math.min(1, remain / Math.max(len, 1e-9));
      this.line(a[0], a[1], a[0] + (b[0] - a[0]) * u, a[1] + (b[1] - a[1]) * u, c, thickness, alpha, alpha);
      remain -= len;
    });
  }

  /** Even-odd polygon fill; `alphaAt` can vary the opacity per cell. */
  polygon(points: number[][], c: RGB, alpha = 1, alphaAt?: (x: number, y: number) => number): void {
    if (points.length < 3 || alpha <= 0.01) return;
    const xs = points.map((p) => p[0]);
    const ys = points.map((p) => p[1]);
    this.fill(Math.min(...xs), Math.min(...ys), Math.max(...xs), Math.max(...ys), (px, py) => {
      let inside = false;
      for (let n = 0, k = points.length - 1; n < points.length; k = n++) {
        const [xi, yi] = points[n];
        const [xk, yk] = points[k];
        if (yi > py !== yk > py && px < ((xk - xi) * (py - yi)) / (yk - yi) + xi) inside = !inside;
      }
      return inside ? [c, alpha * (alphaAt ? alphaAt(px, py) : 1)] : null;
    });
  }

  /** A beam from a point: a thin white root widening into colour, shorter as it fades. */
  beam(x: number, y: number, angle: number, length: number, width: number, c: RGB, alpha: number): void {
    if (alpha <= 0.01 || length <= 0) return;
    const dx = Math.cos(angle);
    const dy = Math.sin(angle);
    const r = length + width;
    const minHalf = this.cellLength * 0.5;
    const pale = lighten(c, 0.45);
    this.fill(x - r, y - r, x + r, y + r, (px, py) => {
      const along = (px - x) * dx + (py - y) * dy;
      if (along < 0 || along > length) return null;
      const t = along / length;
      const across = Math.abs(-(px - x) * dy + (py - y) * dx);
      if (across > Math.max(minHalf, (width / 2) * (0.15 + 0.85 * t)) || t > alpha) return null;
      return [t < 0.2 ? WHITE : t < 0.65 ? c : pale, t > alpha - 0.08 ? 0.5 : 1];
    });
  }

  /** A cross-shaped sparkle that shrinks rather than fades. */
  sparkle(x: number, y: number, size: number, c: RGB, opacity: number): void {
    if (opacity <= 0.05) return;
    const [i, j] = this.cell(x, y);
    const arm = Math.round(((size * this.unit) / 2) * 1.3 * Math.min(1, opacity * 1.2));
    this.plot(i, j, WHITE);
    if (arm < 1) return;
    for (let k = 1; k <= arm; k++) {
      const col = k <= Math.max(1, Math.floor(arm / 2)) ? WHITE : c;
      this.plot(i + k, j, col);
      this.plot(i - k, j, col);
      this.plot(i, j + k, col);
      this.plot(i, j - k, col);
    }
    if (arm >= 3) for (const [oi, oj] of [[1, 1], [1, -1], [-1, 1], [-1, -1]]) this.plot(i + oi, j + oj, c);
  }

  /** A five-pointed yellow star with an orange rim. */
  star(x: number, y: number, size: number, rotation: number, opacity: number): void {
    if (opacity <= 0.05) return;
    const points = (r: number) =>
      Array.from({ length: 10 }, (_, k) => {
        const a = -Math.PI / 2 + (k * Math.PI) / 5 + rotation;
        const len = k % 2 === 0 ? r : r * 0.45;
        return [x + len * Math.cos(a), y + len * Math.sin(a)];
      });
    const r = (size / 2) * Math.min(1, opacity * 1.3);
    this.polygon(points(r), [0.78, 0.42, 0.02]);
    this.polygon(points(Math.max(0, r - this.cellLength * 1.2)), [1, 0.86, 0.2]);
    const [i, j] = this.cell(x, y - r * 0.2);
    this.plot(i, j, [1, 0.98, 0.75]);
  }

  /** An eggshell shard: cream (sometimes a green spot) inside a dark outline. */
  shard(x: number, y: number, size: number, rotation: number, seed: number, opacity: number): void {
    if (opacity <= 0.05) return;
    const r0 = random(seed);
    const corners = 3 + (seed % 2);
    const jitter = Array.from({ length: corners }, () => [r0(-0.35, 0.35), r0(0.7, 1.15)]);
    const points = (r: number) =>
      jitter.map(([da, dr], k) => {
        const a = rotation + (k / corners) * 2 * Math.PI + da;
        return [x + r * dr * Math.cos(a), y + r * dr * Math.sin(a)];
      });
    const r = (size / 2) * Math.min(1, opacity * 1.5);
    this.polygon(points(r), EGG_OUTLINE);
    this.polygon(points(Math.max(0, r - this.cellLength)), seed % 3 === 0 ? EGG_SPOT : EGG_SHELL);
  }

  /**
   * A Poké Ball rasterized through the inverse of its tilt and spin, so it stays crisp
   * while it moves. The lid lifts and flattens as it opens over a glowing mouth.
   */
  pokeBall(b: Ball): void {
    if (b.alpha <= 0.01 || b.diameter <= 0) return;
    const r = b.diameter / 2;
    const o = this.cellLength / r;
    const lift = 0.85 * b.open;
    const squash = 1 - 0.45 * b.open;
    const reach = r * (1.25 + lift);
    const tilt = (b.tilt * Math.PI) / 180;
    const spin = (b.spin * Math.PI) / 180;
    const black: RGB = [0.09, 0.09, 0.09];
    const redLight: RGB = [1, 0.45, 0.4];
    const red: RGB = [0.9, 0.1, 0.13];
    const redDark: RGB = [0.55, 0.03, 0.06];
    const gray: RGB = [0.74, 0.75, 0.8];
    this.fill(b.x - reach, b.y - reach, b.x + reach, b.y + reach, (px, py, i, j) => {
      let u = (px - b.x) / r;
      let v = (py - b.y) / r - 1;
      [u, v] = [u * Math.cos(-tilt) - v * Math.sin(-tilt), u * Math.sin(-tilt) + v * Math.cos(-tilt)];
      v += 1;
      [u, v] = [u * Math.cos(-spin) - v * Math.sin(-spin), u * Math.sin(-spin) + v * Math.cos(-spin)];
      const shell = (su: number, sv: number, top: boolean): RGB => {
        const d = Math.hypot(su, sv);
        if (d > 1 - o * 1.1 || Math.abs(sv) < 0.13) return black;
        if (top && ((su + 0.4) / 0.2) ** 2 + ((sv + 0.55) / 0.11) ** 2 <= 1) return WHITE;
        const lit = -0.6 * su - 0.8 * sv;
        if (top) return lit > 0.55 ? redLight : lit < -0.15 ? redDark : red;
        return lit < -0.45 || (lit < -0.2 && covers(0.5, i, j)) ? gray : WHITE;
      };
      const button = (su: number, sv: number): RGB | null => {
        const d = Math.hypot(su, sv);
        if (d > 0.36) return null;
        if (d > 0.27) return black;
        if (d > 0.17) return WHITE;
        if (covers(b.buttonDark, i, j)) return [0.42, 0.42, 0.42];
        return covers(b.buttonRed, i, j) ? [1, 0.18, 0.18] : WHITE;
      };
      let c: RGB | null = null;
      if (b.open > 0.01) {
        const vl = (v + lift) / squash;
        const mouth = (u / 0.88) ** 2 + (v / (0.32 * b.open + 0.01)) ** 2;
        if (vl <= 0 && u * u + vl * vl <= 1) {
          c = shell(u, vl, true);
        } else {
          c = button(u, v);
          if (!c && mouth <= 1) {
            const d = Math.sqrt(mouth);
            c = d > 0.86 ? black : d < 0.4 ? WHITE : d < 0.7 ? [1, 0.6, 0.55] : redDark;
          } else if (!c && v >= 0 && u * u + v * v <= 1) {
            c = shell(u, v, false);
          }
        }
      } else if (u * u + v * v <= 1) {
        c = button(u, v) ?? shell(u, v, v < 0);
      }
      if (!c) return null;
      return [covers(b.flash, i, j) ? WHITE : c, b.alpha];
    });
  }

  /** Paints the grid, merging horizontal runs of one colour into one rectangle each. */
  paint(ctx: CanvasRenderingContext2D, originX: number, originY: number, cell: number): void {
    const runs: number[][] = this.palette.map(() => []);
    for (let j = 0; j < this.rows; j++) {
      let i = 0;
      while (i < this.cols) {
        const k = this.cells[j * this.cols + i];
        if (k === 0) {
          i++;
          continue;
        }
        let end = i + 1;
        while (end < this.cols && this.cells[j * this.cols + end] === k) end++;
        runs[k - 1].push(i, j, end - i);
        i = end;
      }
    }
    runs.forEach((rects, k) => {
      if (rects.length === 0) return;
      ctx.fillStyle = css(this.palette[k]);
      ctx.beginPath();
      for (let n = 0; n < rects.length; n += 3) {
        ctx.rect(originX + rects[n] * cell, originY + rects[n + 1] * cell, rects[n + 2] * cell, cell);
      }
      ctx.fill();
    });
  }
}
