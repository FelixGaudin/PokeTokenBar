/**
 * Chiptune sounds for the celebrations, synthesized in code (no sound files, no original
 * Pokémon sounds). A sequence's cues are rendered into one buffer and played once, so they
 * keep the drawing's timetable to the sample even when the page is busy.
 *
 * Browsers only allow audio after a user gesture: the AudioContext is created on the
 * first click or key press, and a sequence before that plays silently.
 */
import { random } from "./celebration";
import type { Cue, Sound } from "./celebration";

const SAMPLE_RATE = 44_100;
const MASTER_VOLUME = 0.22;

type Wave = { square: number } | "triangle";
type Samples = Float32Array<ArrayBuffer>;

function envelope(t: number, duration: number, decay: number): number {
  const attack = Math.min(1, t / 0.002);
  const release = Math.min(1, Math.max(0, (duration - t) / 0.005));
  return attack * release * (decay > 0 ? Math.exp(-decay * t) : 1);
}

function tone(
  duration: number,
  f0: number,
  f1: number,
  wave: Wave,
  decay: number,
  { vibrato = 0, gain = 1 } = {},
): Samples {
  const n = Math.floor(duration * SAMPLE_RATE);
  const out = new Float32Array(n);
  let phase = 0;
  for (let i = 0; i < n; i++) {
    const t = i / SAMPLE_RATE;
    let f = f0 * (f1 / f0) ** (i / Math.max(1, n - 1));
    if (vibrato > 0) f *= 1 + 0.02 * Math.sin(2 * Math.PI * vibrato * t);
    phase += f / SAMPLE_RATE;
    const p = phase - Math.floor(phase);
    const v = wave === "triangle" ? 4 * Math.abs(p - 0.5) - 1 : p < wave.square ? 1 : -1;
    out[i] = v * envelope(t, duration, decay) * gain;
  }
  return out;
}

function noise(
  duration: number,
  seed: number,
  decay: number,
  { highpass = false, swell = false, gain = 1 } = {},
): Samples {
  const n = Math.floor(duration * SAMPLE_RATE);
  const out = new Float32Array(n);
  const rng = random(seed);
  let previous = 0;
  let low = 0;
  for (let i = 0; i < n; i++) {
    const t = i / SAMPLE_RATE;
    const raw = rng(-1, 1);
    let v: number;
    if (highpass) {
      v = raw - previous;
      previous = raw;
    } else {
      // A wind that gets brighter.
      low += (raw - low) * (swell ? 0.05 + (0.25 * t) / duration : 0.3);
      v = low * 2;
    }
    const env = swell ? Math.sin((Math.PI * t) / duration) : envelope(t, duration, decay);
    out[i] = v * env * gain;
  }
  return out;
}

function add(a: Float32Array, b: Float32Array, offset = 0): Samples {
  const out = new Float32Array(Math.max(a.length, offset + b.length));
  out.set(a);
  for (let k = 0; k < b.length; k++) out[offset + k] += b[k];
  return out;
}

/** The C-major pentatonic from C6. */
function note(n: number): number {
  const steps = [0, 2, 4, 7, 9];
  const semis = 12 * Math.floor(n / steps.length) + steps[n % steps.length];
  return 1046.5 * 2 ** (semis / 12);
}

const at = (seconds: number) => Math.floor(seconds * SAMPLE_RATE);
const square = (duty: number): Wave => ({ square: duty });

function samples(sound: Sound): Samples {
  switch (sound.name) {
    case "tap":
      return tone(0.05, 260, 170, "triangle", 40);
    case "crack":
      return add(
        noise(0.04, 3, 70, { highpass: true }),
        tone(0.018, 1900, 1500, square(0.25), 90, { gain: 0.5 }),
      );
    case "pop":
      return tone(0.07, 380, 1250, square(0.5), 30, { gain: 0.8 });
    case "chime": {
      let out: Samples = new Float32Array(0);
      for (let i = 0; i < sound.notes; i++) {
        const last = i === sound.notes - 1;
        const duration = last ? (sound.notes >= 5 ? 0.6 : 0.26) : 0.1;
        const f = note(i * 2);
        const n = tone(duration, f, f, square(0.25), last ? 5 : 18, {
          vibrato: last && sound.notes >= 5 ? 6 : 0,
          gain: 0.7,
        });
        out = add(out, n, at(i * 0.075));
      }
      return out;
    }
    case "blip": {
      const f = note(sound.step);
      return tone(0.06, f, f, square(0.5), 35, { gain: 0.45 });
    }
    case "fanfare": {
      let out: Samples = new Float32Array(0);
      [0, 2, 3, 5].forEach((n, i) => {
        out = add(out, tone(0.09, note(n), note(n), square(0.25), 12, { gain: 0.6 }), at(i * 0.07));
      });
      const hold = add(
        tone(0.55, note(5), note(5), "triangle", 4, { vibrato: 5 }),
        tone(0.55, note(7), note(7), square(0.25), 5, { gain: 0.35 }),
      );
      return add(out, hold, at(0.28));
    }
    case "whoosh":
      return noise(0.3, 9, 0, { swell: true, gain: 0.5 });
    case "zap":
      return tone(0.45, 300, 1500, square(0.5), 3, { vibrato: 18, gain: 0.35 });
    case "click":
      return add(
        tone(0.02, 2100, 1800, square(0.5), 120, { gain: 0.7 }),
        noise(0.012, 5, 200, { highpass: true, gain: 0.6 }),
      );
    case "thud":
      return tone(0.13, 110, 55, "triangle", 22, { gain: 1.2 });
    case "tick":
      return tone(0.04, 340, 300, "triangle", 55, { gain: 0.8 });
    case "twinkle":
      return add(
        tone(0.08, note(7), note(7), square(0.25), 25, { gain: 0.5 }),
        tone(0.18, note(9), note(9), square(0.25), 14, { gain: 0.5 }),
        at(0.07),
      );
    case "boing":
      return tone(0.26, 620, 240, square(0.5), 8, { vibrato: 14, gain: 0.5 });
    case "chirp":
      return add(
        tone(0.07, note(4), note(6), "triangle", 18, { gain: 0.7 }),
        tone(0.11, note(5), note(3), "triangle", 16, { gain: 0.6 }),
        at(0.07),
      );
    case "step":
      return tone(0.03, 520, 430, "triangle", 70, { gain: 0.35 });
    case "plop":
      return tone(0.09, 300, 520, "triangle", 30, { gain: 0.8 });
  }
}

function render(cues: Cue[], length: number): Samples {
  const mix = new Float32Array(Math.max(0, at(length)));
  for (const cue of cues) {
    const start = at(cue.at);
    const s = samples(cue.sound);
    for (let k = 0; k < s.length && start + k < mix.length; k++) if (start + k >= 0) mix[start + k] += s[k];
  }
  for (let i = 0; i < mix.length; i++) mix[i] = Math.max(-1, Math.min(1, mix[i] * MASTER_VOLUME));
  return mix;
}

let context: AudioContext | null = null;
let source: AudioBufferSourceNode | null = null;

function unlock(): void {
  if (!context) {
    const Ctor = window.AudioContext ?? (window as { webkitAudioContext?: typeof AudioContext }).webkitAudioContext;
    if (!Ctor) return;
    context = new Ctor();
  }
  if (context.state === "suspended") void context.resume();
}

/** Arms audio on the first user gesture. Call once at start-up. */
export function installSoundUnlock(): void {
  window.addEventListener("pointerdown", unlock, { capture: true });
  window.addEventListener("keydown", unlock, { capture: true });
}

/** Plays a sequence's cues from `elapsed` seconds in, replacing whatever was playing. */
export function playCues(cues: Cue[], duration: number, elapsed: number): void {
  stopSound();
  if (!context || context.state !== "running") return;
  const ahead = cues.filter((c) => c.at >= elapsed).map((c) => ({ at: c.at - elapsed, sound: c.sound }));
  if (ahead.length === 0) return;
  const mix = render(ahead, Math.max(0.1, duration - elapsed + 0.7));
  const buffer = context.createBuffer(1, mix.length, SAMPLE_RATE);
  buffer.copyToChannel(mix, 0);
  source = context.createBufferSource();
  source.buffer = buffer;
  source.connect(context.destination);
  source.start();
}

export function stopSound(): void {
  if (!source) return;
  try {
    source.stop();
  } catch {
    // Already ended.
  }
  source.disconnect();
  source = null;
}
