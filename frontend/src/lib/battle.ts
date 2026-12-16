import { request } from "./api";

export type BattlePhase = "idle" | "lobby" | "challenging" | "incoming" | "battle";
export type BattleNotice =
  | "declined"
  | "disconnected"
  | "engine_failed"
  | "unreachable"
  | "incompatible";

export interface BattleMon {
  name: string;
  species: string;
  dex: number;
  sprite: string;
  shiny: boolean;
  level: number;
  /** Exact for your own team; a 0–100 percentage for the opponent. */
  hp: number;
  maxhp: number;
  status: string;
  fainted: boolean;
  active: boolean;
  types: string[] | null;
  /** Only for a Pokémon on the field; ×1 entries are left out. */
  defense: Record<string, number> | null;
  offense: Record<string, Record<string, number>> | null;
}

export interface BattleSide {
  name: string;
  team: BattleMon[];
  /** Opponent only: Pokémon still able to fight, including unrevealed ones. */
  left: number | null;
}

export interface BattleMove {
  slot: number;
  name: string;
  type: string;
  pp: number;
  maxpp: number;
  disabled: boolean;
  category: string | null;
  power: number | null;
  /** 0 = never misses. */
  accuracy: number | null;
  priority: number | null;
  desc: string | null;
  /** Type multiplier against the opponent on the field; null for status moves. */
  effect: number | null;
}

export interface BattleRequest {
  kind: "move" | "switch" | "wait";
  moves: BattleMove[] | null;
  /** 1-based team slots that may switch in. */
  switches: number[] | null;
}

export interface BattleSnapshot {
  turn: number;
  ended: boolean;
  winner: "" | "me" | "foe" | "tie";
  log: string[];
  me: BattleSide;
  foe: BattleSide;
  request: BattleRequest;
}

export interface BattleLine {
  text: string;
  author: string | null;
}

export interface BattleStateView {
  phase: BattlePhase;
  role: "host" | "guest" | null;
  opponent: string | null;
  player: string | null;
  notice: BattleNotice | null;
  rejection: string | null;
  snapshot: BattleSnapshot | null;
  log: BattleLine[];
  addresses: string[];
  node_available: boolean;
}

export interface RosterEntry {
  id: string;
  species_id: number;
  name: string;
  level: number;
  is_shiny: boolean;
  form: string | null;
  types: string[];
}

export interface RosterView {
  entries: RosterEntry[];
  loading: number;
}

const post = (path: string, body?: unknown) =>
  request<BattleStateView>(`/api/battle/${path}`, {
    method: "POST",
    body: body === undefined ? undefined : JSON.stringify(body),
  });

export const battleApi = {
  state: () => request<BattleStateView>("/api/battle"),
  roster: () => request<RosterView>("/api/battle/roster"),
  team: (name: string, entryIds: string[]) => post("team", { name, entry_ids: entryIds }),
  challenge: (address: string) => post("challenge", { address }),
  cancel: () => post("cancel"),
  accept: () => post("accept"),
  decline: () => post("decline"),
  choose: (choice: string) => post("choose", { choice }),
  forfeit: () => post("forfeit"),
  say: (text: string) => post("say", { text }),
  leave: () => post("leave"),
  stop: () => post("stop"),
};

/** 4 → "×4", 0.5 → "×½". */
export function times(multiplier: number): string {
  if (multiplier === 0.5) return "×½";
  if (multiplier === 0.25) return "×¼";
  return `×${multiplier}`;
}

/** The hovered move's numbers: "Grass · Physical · Power 35 · Accuracy 100%". */
export function moveFacts(move: BattleMove): string {
  const facts = [move.type];
  if (move.category) facts.push(move.category);
  if (move.power) facts.push(`Power ${move.power}`);
  if (move.accuracy) facts.push(`Accuracy ${move.accuracy}%`);
  if (move.priority) facts.push(`Priority ${move.priority > 0 ? "+" : ""}${move.priority}`);
  return facts.join(" · ");
}

/** Multipliers grouped strongest first: [[2, ["Fire", "Ice"]], [0.5, [...]]]. */
export function byMultiplier(multipliers: Record<string, number>): [number, string[]][] {
  const groups = new Map<number, string[]>();
  for (const [type, m] of Object.entries(multipliers)) {
    groups.set(m, [...(groups.get(m) ?? []), type]);
  }
  return [...groups.entries()]
    .sort((a, b) => b[0] - a[0])
    .map(([m, types]) => [m, types.sort()]);
}
