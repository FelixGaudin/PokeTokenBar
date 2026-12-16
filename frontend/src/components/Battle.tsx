import { FormEvent, useCallback, useEffect, useRef, useState } from "react";
import {
  battleApi,
  byMultiplier,
  moveFacts,
  times,
  type BattleMon,
  type BattleNotice,
  type BattleSnapshot,
  type BattleStateView,
  type RosterView,
} from "../lib/battle";
import { Panel, Sprite, TypeBadges } from "./Primitives";
import "../styles/battle.css";

const TEAM_SIZE = 3;
const NAME_KEY = "ptb.battle.name";
/** A page that stops polling for 150 s counts as closed, so a busy battle polls often. */
const BUSY_POLL_MS = 1_000;
const IDLE_POLL_MS = 10_000;

const NOTICES: Record<BattleNotice, string> = {
  declined: "The opponent did not take the challenge.",
  disconnected: "The opponent disconnected.",
  engine_failed: "The battle could not be started.",
  unreachable:
    "Could not reach that address. Check it, and that the other instance's port is open on " +
    "your network.",
  incompatible: "That address does not answer as a PokeTokenBar battle lobby (another version?).",
};

export function Battle({
  active,
  onAttention,
}: {
  /** The Battle tab is showing. The component stays mounted so challenges arrive anywhere. */
  active: boolean;
  onAttention: (incoming: boolean) => void;
}) {
  const [view, setView] = useState<BattleStateView | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);
  // Kept here so "Change team" comes back to the same picks.
  const [picked, setPicked] = useState<string[]>([]);

  const load = useCallback(async () => {
    try {
      setView(await battleApi.state());
    } catch {
      /* the app-wide banner reports a lost server */
    }
  }, []);

  const phase = view?.phase ?? "idle";
  useEffect(() => {
    void load();
    const every = phase === "idle" ? IDLE_POLL_MS : BUSY_POLL_MS;
    const timer = window.setInterval(() => void load(), every);
    return () => window.clearInterval(timer);
  }, [load, phase]);

  useEffect(() => onAttention(phase === "incoming"), [onAttention, phase]);

  const act = useCallback(async (fn: () => Promise<BattleStateView>) => {
    setBusy(true);
    setError(null);
    try {
      setView(await fn());
    } catch (err) {
      setError(err instanceof Error ? err.message : String(err));
    } finally {
      setBusy(false);
    }
  }, []);

  if (!view) return <p className="empty">Loading…</p>;

  let screen: React.ReactNode;
  if (view.phase === "idle") {
    screen = (
      <TeamPicker
        view={view}
        active={active}
        busy={busy}
        act={act}
        picked={picked}
        setPicked={setPicked}
      />
    );
  } else if (view.phase === "battle" && view.snapshot) {
    screen = <BattleScreen view={view} snapshot={view.snapshot} busy={busy} act={act} />;
  } else {
    screen = <Lobby view={view} busy={busy} act={act} />;
  }
  return (
    <div className="stack battle">
      {error && <div className="banner banner--error">{error}</div>}
      {screen}
    </div>
  );
}

type Act = (fn: () => Promise<BattleStateView>) => Promise<void>;

// ---------------------------------------------------------------- team

function TeamPicker({
  view,
  active,
  busy,
  act,
  picked,
  setPicked,
}: {
  view: BattleStateView;
  active: boolean;
  busy: boolean;
  act: Act;
  picked: string[];
  setPicked: (update: (prev: string[]) => string[]) => void;
}) {
  const [roster, setRoster] = useState<RosterView | null>(null);
  const [name, setName] = useState(() => localStorage.getItem(NAME_KEY) ?? "");

  // Types come with the species details, fetched in the background the first time.
  const loading = roster?.loading ?? 0;
  useEffect(() => {
    if (!active) return;
    let cancelled = false;
    const fetchRoster = () =>
      battleApi
        .roster()
        .then((r) => !cancelled && setRoster(r))
        .catch(() => undefined);
    void fetchRoster();
    const timer = loading > 0 ? window.setInterval(fetchRoster, 2_000) : undefined;
    return () => {
      cancelled = true;
      window.clearInterval(timer);
    };
  }, [active, loading > 0]);

  const toggle = (id: string) =>
    setPicked((prev) =>
      prev.includes(id)
        ? prev.filter((p) => p !== id)
        : prev.length < TEAM_SIZE
          ? [...prev, id]
          : prev,
    );

  const enter = () => {
    localStorage.setItem(NAME_KEY, name.trim());
    void act(() => battleApi.team(name, chosen));
  };

  const entries = roster?.entries ?? [];
  const chosen = picked.filter((id) => entries.some((e) => e.id === id));
  return (
    <Panel title="LAN battle" aside="3 vs 3 · Pokémon Showdown rules, Gen 5">
      {!view.node_available && (
        <div className="banner banner--warn">
          Node.js is not available to this server, so it cannot host or join battles.
        </div>
      )}
      <p className="note battle__lead">
        {roster === null
          ? "Loading your Pokédex…"
          : entries.length === 0
            ? "No Pokémon to battle with yet. Hatch an egg first."
            : "Pick up to 3 Pokémon. The first one leads."}
      </p>
      <div className="battleRoster">
        {entries.map((entry) => {
          const order = picked.indexOf(entry.id);
          return (
            <button
              key={entry.id}
              type="button"
              className={`battleRoster__cell ${order >= 0 ? "is-picked" : ""}`}
              aria-pressed={order >= 0}
              onClick={() => toggle(entry.id)}
            >
              {order >= 0 && <span className="battleRoster__order">{order + 1}</span>}
              <Sprite
                speciesId={entry.species_id}
                shiny={entry.is_shiny}
                form={entry.form}
                size={56}
                alt={entry.name}
              />
              <span className="battleRoster__name">{entry.name}</span>
              <span className="battleRoster__meta">
                <TypeBadges types={entry.types} />
                <span>Lv. {entry.level}</span>
              </span>
            </button>
          );
        })}
      </div>
      <form
        className="battle__bar"
        onSubmit={(e) => {
          e.preventDefault();
          enter();
        }}
      >
        <label className="battleField__label">
          Your name
          <input
            className="battleInput"
            value={name}
            maxLength={24}
            placeholder="Trainer"
            onChange={(e) => setName(e.target.value)}
          />
        </label>
        <button
          type="submit"
          className="btn btn--primary"
          disabled={chosen.length === 0 || busy || !view.node_available}
        >
          Find opponents
        </button>
      </form>
      {busy && <p className="note">Preparing the battle engine…</p>}
    </Panel>
  );
}

// ---------------------------------------------------------------- lobby

function Lobby({ view, busy, act }: { view: BattleStateView; busy: boolean; act: Act }) {
  const [address, setAddress] = useState("");
  const challenge = (e: FormEvent) => {
    e.preventDefault();
    if (address.trim()) void act(() => battleApi.challenge(address));
  };

  let body: React.ReactNode;
  if (view.phase === "incoming") {
    body = (
      <div className="battleLobby__challenge">
        <h3>{view.opponent} challenges you to a battle!</h3>
        <div className="battle__buttons">
          <button
            className="btn btn--primary"
            disabled={busy}
            onClick={() => void act(battleApi.accept)}
          >
            Accept
          </button>
          <button className="btn" disabled={busy} onClick={() => void act(battleApi.decline)}>
            Decline
          </button>
        </div>
      </div>
    );
  } else if (view.phase === "challenging") {
    body = (
      <div className="battle__waiting">
        <span className="battle__spinner" aria-hidden="true" />
        <span>Waiting for {view.opponent} to answer…</span>
        <button className="btn" disabled={busy} onClick={() => void act(battleApi.cancel)}>
          Cancel
        </button>
      </div>
    );
  } else {
    body = (
      <>
        <div className="battle__waiting">
          <span className="battle__spinner" aria-hidden="true" />
          <span>Waiting in the lobby. Another player can challenge you now.</span>
        </div>
        {view.addresses.length > 0 ? (
          <p className="battleLobby__address">
            Your address: <code>{view.addresses.join(", ")}</code>
          </p>
        ) : (
          <p className="note">
            Your address is not known here. Open this page through your machine's network address
            (e.g. <code>http://192.168.1.20:8420</code>) or set <code>PTB_BATTLE_ADDRESS</code>.
          </p>
        )}
        <form className="battle__bar" onSubmit={challenge}>
          <input
            className="battleInput"
            value={address}
            placeholder="Their address, e.g. 192.168.1.21:8420"
            aria-label="Their address"
            onChange={(e) => setAddress(e.target.value)}
          />
          <button type="submit" className="btn btn--primary" disabled={busy || !address.trim()}>
            Challenge
          </button>
        </form>
        <p className="note">
          The other player must open Battle in their PokeTokenBar and pick a team too. Whoever is
          challenged hosts the battle.
        </p>
      </>
    );
  }

  return (
    <Panel title="Lobby" aside={view.player ? `Playing as ${view.player}` : undefined}>
      {view.notice && (
        <div className="banner banner--warn battle__notice">{NOTICES[view.notice]}</div>
      )}
      {body}
      <div className="battle__footer">
        <button className="btn btn--ghost" disabled={busy} onClick={() => void act(battleApi.stop)}>
          Change team
        </button>
      </div>
    </Panel>
  );
}

// ---------------------------------------------------------------- battle

function BattleScreen({
  view,
  snapshot,
  busy,
  act,
}: {
  view: BattleStateView;
  snapshot: BattleSnapshot;
  busy: boolean;
  act: Act;
}) {
  const [showTypes, setShowTypes] = useState(false);
  const me = snapshot.me.team.find((m) => m.active) ?? null;
  const foe = snapshot.foe.team.find((m) => m.active) ?? null;

  return (
    <div className="battleScreen">
      <div className="stack">
        <Panel className="battleArena">
          <div className="battleArena__row">
            {foe && <MonStatus mon={foe} owner={snapshot.foe.name} exact={false} />}
            <BattleSprite mon={foe} back={false} />
          </div>
          <div className="battleArena__row">
            <BattleSprite mon={me} back />
            {me && <MonStatus mon={me} owner={snapshot.me.name} exact />}
          </div>
          <button
            type="button"
            className="btn btn--ghost battleArena__types"
            aria-expanded={showTypes}
            onClick={() => setShowTypes((s) => !s)}
          >
            Type matchups
          </button>
          {showTypes && <TypeChart mons={[me, foe]} />}
        </Panel>
        <Controls view={view} snapshot={snapshot} busy={busy} act={act} />
      </div>
      <BattleLog view={view} act={act} />
    </div>
  );
}

function BattleSprite({ mon, back }: { mon: BattleMon | null; back: boolean }) {
  return (
    <div className={`battleArena__sprite ${mon && !mon.fainted ? "" : "is-fainted"}`}>
      {mon && (
        <Sprite
          speciesId={mon.dex}
          shiny={mon.shiny}
          form={mon.sprite || null}
          back={back}
          size={96}
          alt={mon.name}
        />
      )}
    </div>
  );
}

function MonStatus({ mon, owner, exact }: { mon: BattleMon; owner: string; exact: boolean }) {
  const fraction = mon.hp / Math.max(1, mon.maxhp);
  const tone = fraction > 0.5 ? "high" : fraction > 0.2 ? "mid" : "low";
  return (
    <div className="monStatus">
      <span className="monStatus__owner">{owner}</span>
      <span className="monStatus__title">
        <strong>{mon.name}</strong>
        <span className="monStatus__level">Lv. {mon.level}</span>
        {(mon.fainted || mon.status) && (
          <span className="monStatus__condition">
            {mon.fainted ? "FNT" : mon.status.toUpperCase()}
          </span>
        )}
      </span>
      <span className="hpBar" role="progressbar" aria-valuenow={Math.round(fraction * 100)}>
        <span
          className={`hpBar__fill hpBar__fill--${tone}`}
          style={{ width: `${fraction * 100}%` }}
        />
      </span>
      <span className="monStatus__hp">{exact ? `${mon.hp} / ${mon.maxhp}` : `${mon.hp}%`}</span>
    </div>
  );
}

/** Both Pokémon on the field: what hits them for how much, and what their own types hit. */
function TypeChart({ mons }: { mons: (BattleMon | null)[] }) {
  return (
    <div className="typeChart">
      {mons
        .filter((m): m is BattleMon => m !== null)
        .map((mon) => (
          <div key={`${mon.dex}-${mon.name}`} className="typeChart__mon">
            <div className="typeChart__head">
              <strong>{mon.name}</strong>
              <TypeBadges types={mon.types ?? []} />
            </div>
            <Matchups title="Takes damage from" multipliers={mon.defense ?? {}} />
            {(mon.types ?? [])
              .filter((t) => Object.keys(mon.offense?.[t] ?? {}).length > 0)
              .map((t) => (
                <Matchups key={t} title={`${t} moves hit`} multipliers={mon.offense?.[t] ?? {}} />
              ))}
          </div>
        ))}
      <p className="note">Type chart only; abilities are not counted.</p>
    </div>
  );
}

function Matchups({ title, multipliers }: { title: string; multipliers: Record<string, number> }) {
  return (
    <div className="typeChart__group">
      <span className="typeChart__title">{title}</span>
      {byMultiplier(multipliers).map(([m, types]) => (
        <div key={m} className={`typeChart__row ${m > 1 ? "is-strong" : ""}`}>
          <span className="typeChart__times">{times(m)}</span>
          <TypeBadges types={types} />
        </div>
      ))}
    </div>
  );
}

function Controls({
  view,
  snapshot,
  busy,
  act,
}: {
  view: BattleStateView;
  snapshot: BattleSnapshot;
  busy: boolean;
  act: Act;
}) {
  const [hovered, setHovered] = useState<number | null>(null);
  const request = snapshot.request;

  if (snapshot.ended) {
    const result =
      snapshot.winner === "me"
        ? "You won!"
        : snapshot.winner === "foe"
          ? "You lost…"
          : "It's a tie";
    return (
      <Panel className="battleControls">
        <p className="battleControls__result">{result}</p>
        <button className="btn btn--primary" onClick={() => void act(battleApi.leave)}>
          Back to lobby
        </button>
      </Panel>
    );
  }

  const choose = (choice: string) => void act(() => battleApi.choose(choice));
  const switches = (request.switches ?? []).filter((slot) => snapshot.me.team[slot - 1]);
  const switchRow = switches.length > 0 && (
    <div className="battleControls__switches">
      <span className="battleControls__label">Switch</span>
      {switches.map((slot) => {
        const mon = snapshot.me.team[slot - 1];
        return (
          <button
            key={slot}
            className="btn"
            disabled={busy}
            onClick={() => choose(`switch ${slot}`)}
          >
            <TypeBadges types={mon.types ?? []} />
            {mon.name} {mon.hp}/{mon.maxhp}
          </button>
        );
      })}
    </div>
  );
  const detail = request.moves?.find((m) => m.slot === hovered);

  return (
    <Panel className="battleControls">
      {view.rejection && <p className="battleControls__rejection">{view.rejection}</p>}
      {request.kind === "move" && (
        <>
          <div className="battleMoves">
            {(request.moves ?? []).map((move) => (
              <button
                key={move.slot}
                className="battleMoves__move"
                disabled={busy || move.disabled}
                onClick={() => choose(`move ${move.slot}`)}
                onMouseEnter={() => setHovered(move.slot)}
                onFocus={() => setHovered(move.slot)}
                onMouseLeave={() => setHovered((h) => (h === move.slot ? null : h))}
                onBlur={() => setHovered((h) => (h === move.slot ? null : h))}
              >
                <span className="battleMoves__name">{move.name}</span>
                <span className="battleMoves__meta">
                  {move.type} · {move.pp}/{move.maxpp}
                  {move.effect !== null && move.effect !== 1 && (
                    <span className={`battleMoves__effect ${move.effect > 1 ? "is-strong" : ""}`}>
                      {" "}
                      · {times(move.effect)}
                    </span>
                  )}
                </span>
              </button>
            ))}
          </div>
          {/* Reserved height so the buttons never jump. */}
          <div className="battleMoves__detail">
            {detail && (
              <>
                <strong>{moveFacts(detail)}</strong>
                <span>{detail.desc}</span>
              </>
            )}
          </div>
          {switchRow}
        </>
      )}
      {request.kind === "switch" && (
        <>
          <p className="battleControls__prompt">Choose your next Pokémon.</p>
          {switchRow}
        </>
      )}
      {request.kind === "wait" && (
        <div className="battle__waiting">
          <span className="battle__spinner" aria-hidden="true" />
          <span>Waiting for the opponent…</span>
        </div>
      )}
      <div className="battle__footer">
        <button
          className="btn btn--ghost battleControls__forfeit"
          disabled={busy}
          onClick={() => {
            if (window.confirm("Forfeit this battle?")) void act(battleApi.forfeit);
          }}
        >
          Forfeit
        </button>
      </div>
    </Panel>
  );
}

/** Chat shares the battle log, so it reads in order with the moves it comments on. */
function BattleLog({ view, act }: { view: BattleStateView; act: Act }) {
  const [draft, setDraft] = useState("");
  const lines = useRef<HTMLDivElement>(null);
  useEffect(() => {
    if (lines.current) lines.current.scrollTop = lines.current.scrollHeight;
  }, [view.log.length]);

  return (
    <Panel className="battleLog" title={`Turn ${view.snapshot?.turn ?? 0}`}>
      <div className="battleLog__lines" ref={lines}>
        {view.log.map((line, i) =>
          line.author ? (
            <p key={i} className="battleLog__chat">
              <strong>{line.author}:</strong> {line.text}
            </p>
          ) : (
            <p key={i} className={line.text.startsWith("==") ? "battleLog__turn" : undefined}>
              {line.text}
            </p>
          ),
        )}
      </div>
      <form
        className="battle__bar"
        onSubmit={(e) => {
          e.preventDefault();
          if (!draft.trim()) return;
          void act(() => battleApi.say(draft));
          setDraft("");
        }}
      >
        <input
          className="battleInput"
          value={draft}
          maxLength={200}
          placeholder="Send a message"
          aria-label="Send a message"
          onChange={(e) => setDraft(e.target.value)}
        />
      </form>
    </Panel>
  );
}
