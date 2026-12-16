import { useCallback, useEffect, useRef, useState } from "react";
import { api } from "./lib/api";
import { tokens } from "./lib/format";
import { Bag } from "./components/Bag";
import { Battle } from "./components/Battle";
import { Collection } from "./components/Collection";
import { Home } from "./components/Home";
import { Settings } from "./components/Settings";
import { Shop } from "./components/Shop";
import { Sprite } from "./components/Primitives";
import { CelebrationStage, cardView, useCelebrations } from "./components/Celebration";
import { EGG } from "./lib/celebration";
import type { CompanionEvent, GrowthView, Rarity, StateView } from "./types";
import "./styles/controls.css";

const TABS = ["Home", "Shop", "Bag", "Collection", "Battle", "Settings"] as const;
type Tab = (typeof TABS)[number];

const POLL_MS = 5_000;
/** Ignore reconnects closer together than this (a flapping link). */
const RECONNECT_COOLDOWN_MS = 5_000;

interface Toast {
  id: number;
  message: string;
  tone: "ok" | "error";
}

/** An event's identity across polls; `at` keeps a backend restart's new seq 1 apart. */
function eventKey(e: CompanionEvent): string {
  return `${e.seq}@${e.at}`;
}

function growthText(growth: GrowthView): string {
  return `${growth.kind === "hatch" ? "Hatch" : "Growth"} ${growth.percent}%`;
}

export default function App() {
  const [state, setState] = useState<StateView | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [tab, setTabState] = useState<Tab>("Home");
  // The Collection tab's open Pokédex entry. It lives here so Home sprites can open it;
  // leaving the tab drops it.
  const [dexEntry, setDexEntry] = useState<number | null>(null);
  const [busy, setBusy] = useState(false);
  const [toasts, setToasts] = useState<Toast[]>([]);
  const [battleChallenge, setBattleChallenge] = useState(false);
  const toastId = useRef(0);
  // Events already shown, or present when the page loaded (those are not news).
  const seenEvents = useRef<Set<string> | null>(null);

  const notify = useCallback((message: string, tone: "ok" | "error" = "ok") => {
    const id = ++toastId.current;
    setToasts((prev) => [...prev, { id, message, tone }]);
    window.setTimeout(() => setToasts((prev) => prev.filter((t) => t.id !== id)), 4200);
  }, []);

  const celebrations = useCelebrations({
    notify,
    sounds: state?.meta.celebration_sounds ?? true,
    backView: state?.meta.always_faces_back ?? false,
  });
  const { feed: playEvents, clear: clearCelebrations } = celebrations;

  const load = useCallback(
    async (force = false) => {
      try {
        const next = force ? await api.refresh() : await api.state();
        setState(next);
        setError(null);
        // Every client reads the same recent events, so each is shown once per page.
        const feed = next.companion.events;
        const seen = seenEvents.current;
        seenEvents.current = new Set(feed.map(eventKey));
        if (seen !== null) {
          const fresh = feed.filter((ev) => !seen.has(eventKey(ev)));
          for (const e of fresh) {
            if (e.kind === "dex_completion") notify(`${e.title ?? ""} ${e.text}`.trim());
            else if (e.kind === "incense_kept") notify(e.text);
          }
          playEvents(fresh);
        }
      } catch (err) {
        setError(err instanceof Error ? err.message : String(err));
      }
    },
    [notify, playEvents],
  );

  useEffect(() => {
    void load();
    const timer = window.setInterval(() => void load(), POLL_MS);
    return () => window.clearInterval(timer);
  }, [load]);

  // Refresh on network reconnect: only an offline -> online transition counts, and
  // the state the page loaded with is not a transition.
  useEffect(() => {
    let online: boolean | null = null;
    let lastTriggered = 0;
    const update = () => {
      const prev = online;
      online = navigator.onLine;
      if (prev === null || prev || !online) return;
      const now = Date.now();
      if (lastTriggered && now - lastTriggered < RECONNECT_COOLDOWN_MS) return;
      lastTriggered = now;
      void load(true);
    };
    online = navigator.onLine;
    window.addEventListener("online", update);
    window.addEventListener("offline", update);
    return () => {
      window.removeEventListener("online", update);
      window.removeEventListener("offline", update);
    };
  }, [load]);

  const titleGrowth = state?.meta.growth_in_title ? growthText(state.companion.growth) : null;
  useEffect(() => {
    // The tab title stands in for the menu bar: the growth text first, so it survives
    // truncation in a crowded tab strip.
    document.title = titleGrowth ? `${titleGrowth} · PokeTokenBar` : "PokeTokenBar";
  }, [titleGrowth]);

  const setTab = useCallback((next: Tab) => {
    setTabState(next);
    setDexEntry(null);
  }, []);

  const openDexEntry = useCallback((speciesId: number) => {
    setTabState("Collection");
    setDexEntry(speciesId);
  }, []);

  const act = useCallback(
    async (fn: () => Promise<{ message: string | null }>) => {
      setBusy(true);
      try {
        const result = await fn();
        if (result.message) notify(result.message);
        await load();
      } catch (err) {
        notify(err instanceof Error ? err.message : String(err), "error");
      } finally {
        setBusy(false);
      }
    },
    [load, notify],
  );

  if (!state) {
    return (
      <div className="boot">
        <span className="boot__egg" aria-hidden="true">
          🥚
        </span>
        <p>{error ? `Cannot reach the server: ${error}` : "Reading your token logs…"}</p>
      </div>
    );
  }

  const active = state.companion.active;
  // Held at the look before the next reveal, like the card.
  const mark = cardView(
    celebrations,
    active ? { speciesId: active.species_id, shiny: active.is_shiny, form: active.form, back: false } : EGG,
  ).look;
  const wallet = state.wallet.available_tokens;
  const bagCount = state.bag.reduce((sum, item) => sum + (item.passive ? 0 : item.count), 0);

  return (
    <div className="app">
      <header className="topbar">
        <div className="topbar__brand">
          <span className="topbar__mark" aria-hidden="true">
            {mark.speciesId !== null ? (
              <Sprite speciesId={mark.speciesId} shiny={mark.shiny} form={mark.form} size={34} />
            ) : (
              "🥚"
            )}
          </span>
          <span>
            <strong>PokeTokenBar</strong>
            <small>
              {tokens(state.usage.today.total_tokens)} today
              {titleGrowth && ` · ${titleGrowth}`}
            </small>
          </span>
        </div>

        <nav className="tabs" role="tablist">
          {TABS.map((name) => (
            <button
              key={name}
              role="tab"
              aria-selected={tab === name}
              className={`tabs__btn ${tab === name ? "is-active" : ""}`}
              onClick={() => setTab(name)}
            >
              {name}
              {name === "Bag" && bagCount > 0 && <span className="tabs__count">{bagCount}</span>}
              {name === "Collection" && state.collection.total > 0 && (
                <span className="tabs__count">{state.collection.total}</span>
              )}
              {name === "Battle" && battleChallenge && tab !== "Battle" && (
                <span className="tabs__count" title="Someone challenges you">
                  !
                </span>
              )}
            </button>
          ))}
        </nav>

        <div className="topbar__right">
          <span className="topbar__wallet" title="Spendable tokens">
            💰 {tokens(wallet)}
          </span>
          <button
            className="btn btn--ghost"
            disabled={busy}
            onClick={() => void load(true)}
            title="Re-scan the logs now"
          >
            Refresh
          </button>
        </div>
      </header>

      {error && (
        <div className="banner banner--error">
          Lost contact with the server ({error}). Retrying every {POLL_MS / 1000}s.
        </div>
      )}

      {state.meta.source_warning && (
        <div className="banner banner--warn">{state.meta.source_warning}</div>
      )}

      <main className="content">
        {tab === "Home" && (
          <Home state={state} celebrations={celebrations} onOpenDexEntry={openDexEntry} />
        )}
        {tab === "Shop" && (
          <Shop
            state={state}
            busy={busy}
            onBuyItem={(kind, count) => void act(() => api.buyItem(kind, count))}
            onBuyEgg={(tier: Rarity | null) => void act(() => api.buyEgg(tier))}
          />
        )}
        {tab === "Bag" && (
          <Bag
            state={state}
            busy={busy}
            onUseCandy={(count) => void act(() => api.useCandy(count))}
            onUseMint={() => void act(() => api.useMint())}
            onBurnIncense={(kind) => void act(() => api.burnIncense(kind))}
            onShop={() => setTab("Shop")}
          />
        )}
        {tab === "Collection" && (
          <Collection state={state} openId={dexEntry} onOpen={setDexEntry} />
        )}
        {/* Always mounted: a challenge can arrive while another tab is open. */}
        <div hidden={tab !== "Battle"}>
          <Battle active={tab === "Battle"} onAttention={setBattleChallenge} />
        </div>
        {tab === "Settings" && (
          <Settings
            state={state}
            busy={busy}
            onLanguage={(code) => void act(() => api.setLanguage(code))}
            onDifficulty={(growth, shop) => void act(() => api.setDifficulty(growth, shop))}
            onLimitDisplay={(mode) => void act(() => api.setLimitDisplay(mode))}
            onTrendWindow={(window) => void act(() => api.setTrendWindow(window))}
            onGrowthInTitle={(enabled) => void act(() => api.setGrowthInTitle(enabled))}
            onBackView={(enabled) => void act(() => api.setBackView(enabled))}
            onHatchRegion={(region, enabled) => void act(() => api.setHatchRegion(region, enabled))}
            onCelebrationSounds={(enabled) => void act(() => api.setCelebrationSounds(enabled))}
            onImported={() => {
              clearCelebrations();
              void load();
            }}
            notify={notify}
          />
        )}
      </main>

      <CelebrationStage c={celebrations} />

      <div className="toasts" aria-live="polite">
        {toasts.map((t) => (
          <div key={t.id} className={`toast toast--${t.tone}`}>
            {t.message}
          </div>
        ))}
      </div>
    </div>
  );
}
