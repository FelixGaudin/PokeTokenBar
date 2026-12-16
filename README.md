# PokeTokenBar Web

A browser port of [PokeTokenBar](https://github.com/chattymin/PokeTokenBar) by chattymin,
which is macOS-only. Same idea: your AI coding token usage incubates an egg, hatches a
Pokémon, evolves it through its real evolution tree, and graduates it into a permanent
Pokédex — while giving you precise numbers on what you actually spent.

Runs in Docker on any platform. Nothing leaves your machine except PokéAPI lookups,
sprite downloads, (optionally) the official limits call and the daily Claude price
catalog download, and — only if you battle — the
simulator download and the battle itself with the friend you challenge.

```
┌─ Home ────────────────────────────────────────────────┐
│  [sprite]  Tentacruel   RARE   ✨ Shiny   Quirky      │
│            Final form                                  │
│            ▓▓▓▓▓▓▓▓▓░░░░░░  1.01B to graduation       │
│            Today's work is piling up.                  │
│                                                        │
│  Today's tokens                                        │
│  265.8M   265,800,000                        $49.25   │
│  This week 1.33B    This month 5.32B    Burn 87K/min  │
│                                                        │
│  Limits (official)                                Ultra│
│  5-hour session                                   62%  │
│  Weekly                                           31%  │
└────────────────────────────────────────────────────────┘
```

## Quick start

```bash
cp .env.example .env      # set PTB_TZ, and PTB_UID/PTB_GID if your uid is not 1000
docker compose up -d
open http://localhost:8420
```

That's it. Your save, the PokéAPI cache and the sprite cache land in `./data/`.

**The uid matters.** Claude Code's logs are mode `600` inside a `700` directory, so the
container has to run as the user that owns them. Check with `id -u` / `id -g` and set
`PTB_UID` / `PTB_GID` in `.env` if they aren't 1000.

**The Claude mount is optional.** Without it the app still starts and serves normally — it
just has nothing to count, and says so in a banner rather than showing a silent zero. To run
with no access to your Claude config at all, point `PTB_CLAUDE_DIR` at an empty directory:

```bash
mkdir -p /tmp/empty && PTB_CLAUDE_DIR=/tmp/empty docker compose up -d
```

You get the UI, the shop and the Pokédex; token tracking stays idle until a real log
directory is mounted. The distinction is reported at `/api/state` under `meta`:
`log_roots_present`, `log_files_found` and `source_warning`.

Confirm it found your logs:

```bash
curl -s localhost:8420/api/health | python3 -m json.tool
```

## What it tracks

Claude Code, read from `~/.claude/projects/**/*.jsonl`. The parser keeps
`type: "assistant"` lines and their four token counts, then prices them per model.

Session resume and sidechains write the same turn into more than one file, so entries are
de-duplicated on `(message.id, requestId)`. Streaming also re-logs a message as it grows —
`cache_read` and `input` stay fixed while `output` climbs — so the largest total wins.
Keeping the first occurrence would badly under-count cost.

| Window | How it's derived |
| --- | --- |
| Today | Local calendar day in `PTB_TZ` |
| This week | Monday-based week to date |
| This month | Calendar month to date |
| 5-hour block | Rolling window, used for the burn rate |
| Burn rate | Block tokens ÷ minutes since the block's first turn |

Forked sessions replay earlier turns under a later timestamp. When the same turn shows up
more than once, the earliest time is kept, so a fork never drags old usage into today.

**Costs.** Claude Code appends `type: "cost-state"` ledgers to each session file. When one
is present, its per-model `costUSD` is what you see: it is spread over that model's turns in
proportion to tokens, and the last ledger in a file wins. Turns with no ledger are priced
from the table below (USD per million tokens; cache writes at the 5-minute rate). Current
Claude models serve their 1M context at standard rates, except Haiku 5.5: a request whose
prompt (input, cache writes and cache reads together) is over 100,000 tokens pays its
second row.

| Model                                          | Input | Output | Cache write | Cache read |
| ---------------------------------------------- | ----: | -----: | ----------: | ---------: |
| `claude-opus-5-5`                              |    $4 |    $20 |       $5.00 |      $0.20 |
| `claude-opus-5`, `claude-opus-4-8/4-7/4-6/4-5` |    $5 |    $25 |       $6.25 |      $0.50 |
| `claude-sonnet-5-5`                            |    $2 |    $10 |       $2.50 |      $0.10 |
| `claude-sonnet-5`                              |    $2 |    $10 |       $2.50 |      $0.20 |
| `claude-sonnet-4-6`, `-4-5`, `-4`              |    $3 |    $15 |       $3.75 |      $0.30 |
| `claude-opus-4` (2025-05-14)                   |   $15 |    $75 |      $18.75 |      $1.50 |
| `claude-haiku-5-5` (prompt up to 100K)         | $0.10 |  $0.50 |      $0.125 |      $0.01 |
| `claude-haiku-5-5` (prompt over 100K)          | $0.50 |  $2.50 |      $0.625 |      $0.05 |
| `claude-haiku-4-5`                             |    $1 |     $5 |       $1.25 |      $0.10 |
| `claude-fable-5`                               |   $10 |    $50 |      $12.50 |      $1.00 |
| `claude-fable-5-1`                             |   $10 |    $50 |      $12.50 |      $0.25 |

A model the table doesn't list yet is priced from the public [models.dev](https://models.dev)
catalog: its `anthropic` section, exact ids only. The order is Claude Code's own ledger, then
the table, then the catalog. Table rows always win, and a catalog row that disagrees with
the table is logged as a warning. The catalog is fetched after a usage pass at most once a
day (an hour after a failure), and the last good copy is kept in
`data/cache/model-prices.json`. The request sends no usage, model names or credentials. A
failed or invalid download keeps the prices in use. Set `PTB_PRICE_CATALOG_ENABLED=0` to
skip the request, and costs then come from the table alone.

There is no family fallback: an unknown model id has no price rather than borrowing a
guess. Its cost reads **Unavailable** (logged once per model so a missing row gets
noticed), and a total that is only partly priced shows the known part.

The Home tab has an activity row and a **usage recap** for any calendar week, month or
year. Logs only cover recent weeks, so each refresh copies daily totals into a ledger kept
in the save (this year and last year), which also records the first day it covers — "no
usage" and "not recorded yet" are told apart.

- **Daily bars.** Pick the last 7, 14 or 21 days, or this month, from the chart's title
  (also in Settings → Display). Hover a day for its total and cost.
- **16-week grid.** Click the row to switch to a GitHub-style grid of daily totals, Monday
  first, shaded by quarter of the peak. Days before recording began stay blank. The choice
  is remembered.
- **Streak.** A flame next to the recap button counts consecutive days with usage, from
  two. It stays gray until today's first usage extends the run.
- **Growth %.** Settings → Display can put "Growth 42%" (or "Hatch 40%" for an egg) in the
  top bar and the browser tab title, floored exactly like the Home card.

### Adding another provider

The upstream app also reads Codex, Gemini CLI, Cursor, OpenCode and others. Only Claude
Code is implemented here (it's what this machine had). To add one, write a reader in
`backend/app/readers/` that returns `Entry` objects and register it in
`AppRuntime.refresh`'s provider map — the companion ledger is already per-provider, so
nothing else needs to change.

## Official limits

Optional, on by default. The container reads `~/.claude/.credentials.json` (mounted
read-only), takes the OAuth access token, and calls
`https://api.anthropic.com/api/oauth/usage` for your real 5-hour and weekly percentages
plus your plan label. The plan name comes from your profile when it has one; otherwise
the credential's tier is used, with Max 5x and Max 20x shown as **Max** and **Ultra**. A
plan without a 5-hour limit just shows its weekly row.

Set `PTB_LIMITS_ENABLED=0` to skip the credential read and the outbound call entirely. The
rolling 5-hour block is computed from local logs either way, so you keep a usable
burn-rate view.

Failures degrade quietly and never affect token accounting. A rejected or expired token
surfaces as "run `/login`" in the UI, and a 429 backs off using the server's `Retry-After`.
The credentials file is re-read on every fetch, so a `/login` to another account shows up on
the next poll; if the file disappears, the last good token is used until it expires.

Each bar carries a **pace marker**: where an even burn across the window would sit now. Its
colour follows how far ahead or behind that pace you are (six tiers, from "Well under pace"
to "Very fast"); hover a row for the details. Settings has a **Used / Remaining** switch.
The account the limits belong to is read from `/api/oauth/profile` and shown next to the
plan.

### Several Claude accounts

Claude Code run with `CLAUDE_CONFIG_DIR=/path` keeps a whole login in that folder. Mount
each extra folder read-only and it gets its own tab of limits, its own Rare Candy grants,
and its `projects/` joins the token scan:

```yaml
    volumes:
      - ${HOME}/.claude-work:/host/accounts/.claude-work:ro
    environment:
      PTB_CLAUDE_ACCOUNTS_ROOT: /host/accounts   # .claude-* / .claude_* folders with a login
      # or list them explicitly, optionally labelled: work=/host/accounts/.claude-work
      # PTB_CLAUDE_ACCOUNT_DIRS: work=/host/accounts/.claude-work
```

An account's id is a hash of its mount path (and label), so keep mount points stable. A
folder holding the same login as another tab is listed once. An extra account only earns
candy after it has been seen below 100%, so mounting one that is already full pays nothing.
The companion looks worn out when any account is at its limit.

### Why not an API key?

The 5-hour and weekly windows are a **subscription** measurement, and no API key can read
them:

| Credential | Gets you |
| --- | --- |
| OAuth token (what this uses) | 5-hour + weekly utilization, plan label |
| Standard key (`sk-ant-api...`) | Inference only — there is no "my usage" endpoint |
| Admin key (`sk-ant-admin01-...`) | Org usage and cost reports, incl. a Claude Code per-user endpoint that does cover subscription plans — but daily buckets with a ~1h lag, and no limit percentages |

The Admin API is worth knowing about if you run Claude Code on **several machines**, since
local logs only ever see the machine they are on. It is too coarse to drive the game (the
companion needs per-minute deltas), but it would work as a reconciliation source. Not
implemented here.

## The game

Progression is driven purely by tokens. The balance constants are ported verbatim from the
macOS app so a save feels the same.

| Step | Cost |
| --- | --- |
| Egg hatches | 5M tokens (overflow carries into the hatchling) |
| Graduation total | 750M common · 1.875B uncommon · 3B rare · 6B legendary |

Within a line of *k* forms, form *i* costs `T·i / (k(k+1)/2)`. That sums to exactly `T`, so
the same rarity costs the same whether it has one stage or three — later stages just cost
more than earlier ones.

- **Rarity** comes from the species' real `capture_rate`, which is also the hatch weight.
  Caterpie (255) is 85× likelier than Mewtwo (3); the legendary group lands near 0.8%. A
  base whose finals you've already collected is weighted at half, nudging toward new
  species without closing off shiny hunting.
- **Hatch generations.** Eggs hatch from any Gen 1–5 line by default. Settings → **Hatch
  generations** narrows the pool or opts into Gen 6–9, which use still sprites. A line
  belongs to its first species' generation, and an evolution from a later generation
  (Sylveon, Annihilape…) only appears once that generation is on.
- **Shiny** is 1/64 at hatch, 1/48 with the Shiny Charm. Decided once and kept through
  every evolution.
- **Nature** is one of 25, rolled at hatch, cosmetic, re-rollable with a Mint.
- **Ditto** — a common multi-stage hatch has a 1/128 chance of being a disguised Ditto. It
  looks ordinary (shininess included) until its first evolution threshold, where it drops
  the disguise instead of evolving.
- **Branches** (Eevee, Tyrogue…) pick one route at hatch and stick to it, preferring a
  branch that still leads to a final form you don't have. Gender-locked evolutions follow
  the games: only a male Kirlia becomes Gallade, only a female Combee evolves (a male one
  graduates as Combee).
- **Rare Candy** is granted free when you fill a limit window — 1 for a session window, 5
  for a weekly one. Edge-triggered, so it pays once per crossing and re-arms when the
  window drops below 100% or its reset time changes. The Bag feeds several at once, with a
  preview of what that does (evolve, carry-over, graduate, leftover XP).
- **Repeat hatches** of a line you have already graduated grow **2×** as fast. After five
  of them in a row, the next egg comes from a line you haven't graduated yet whenever one is
  available — still weighted by capture rate, so legendaries stay rare.
- **Individuals.** Every Pokémon gets persistent IVs, gender, ability, level (5 at hatch, 100
  at graduation) and its last four level-up moves. Click a Pokédex cell for its detail page:
  actual stats, species data and the complete move list, from PokéAPI. Its **Evolution**
  card shows the line the individual went through (the one being raised shows the Home
  card's line); a page where no individual ends, such as Ivysaur's once it became Venusaur,
  shows a recorded line through that species. Click another stage to open its page.
- **Forms.** Species with alternate forms that all have an animated Black/White sprite
  (Unown's 28 letters, Castform, Deoxys, Burmy/Wormadam, Cherrim, Shellos/Gastrodon, Rotom,
  Giratina, Shaymin, Arceus, Basculin, Darmanitan, Deerling/Sawsbuck, the forces of nature,
  Kyurem, Keldeo, Meloetta, Genesect) hatch in one of them; uncollected forms are twice as
  likely. The form is drawn once for the whole line, so a Darumaka egg already knows its
  Darmanitan, and a species without it shows its default (a Sandy Burmy becomes Mothim).
  The Pokédex counts forms per species (`3/4`) and the detail page lists them all. Types,
  stats and moves stay the default form's.
- **Gigantamax.** Eggs of the 13 Gen 1–5 lines with a Gigantamax form (Venusaur, Charizard,
  Blastoise, Butterfree, Pikachu, Meowth, Machamp, Gengar, Kingler, Lapras, Eevee, Snorlax,
  Garbodor) have a 1 in 8 chance to carry the Gigantamax Factor, 1 in 16 once you own that
  Gigantamax appearance. Only the species that has the form shows it: a Gigantamax
  Charmander looks as usual until it becomes Charizard, and Pichu eggs carry it for Pikachu.
  Its animation comes from Pokémon Showdown, since Black/White has none.
- **Difficulty.** Settings has two multipliers, 10%–200%: growth (egg and stage
  thresholds) and shop prices. Changing growth keeps the fraction you have earned and never
  evolves or hatches on the spot. It is a preference, not part of the save.

- **Regional Pokédex.** The Pokédex filters by Kanto, Johto, Hoenn, Sinnoh or Unova (plus
  each later region you opt into) and counts what you own of each (forms count once).
  Completing a region, its shiny set, all 28 Unown forms or the national collection (649
  species, extended through the newest generation you opt into) earns a cosmetic badge,
  announced once per save. Old completions are not announced again after an update or an
  import.
- **Prayers.** Click the egg on the floating pet to pray over it. Prayers are counted, carry
  over to the Pokémon and its Pokédex entry ("Born after 31 prayers"), and never change
  any roll.
- **Sulking.** After three hours without token usage, a hatched Pokémon turns its back on
  you until you get back to work. Settings → Display can show the back view all the time.
- **Celebrations.** Hatching, evolving, graduating, a Ditto reveal and releasing a Pokémon
  for a shop egg each play a short pixel-art sequence over the Home card: the egg wobbles
  and cracks (longer, brighter and noisier the rarer it is), an evolution alternates the
  old and new silhouettes, a graduation pulls the Pokémon into a Poké Ball, a release
  waves goodbye. Every open page plays each new event once, in order, while the Home card
  is on screen; a page opened after the event has left the feed (2 minutes) skips it.
  Nothing is spoiled: until the reveal the card, the top-bar sprite and the floating pet
  keep the old look and hide the name, and a toast elsewhere only teases ("🥚 The egg is
  moving!"). Synthesized chiptune sounds play along unless Settings → Display turns them
  off; browsers stay silent until you have clicked or typed on the page. Reduced motion
  (`prefers-reduced-motion`) gets short cross-fades instead.

### Shop

Every token you have ever spent is currency. Buying only draws down the wallet — it never
touches your growth meter or your usage stats.

| Item | Price | Effect |
| --- | --- | --- |
| Rare Candy | 500M | +100M growth. Deliberately smaller than the cheapest evolution, so one candy can never chain two stages. |
| Mint | 100M | Re-rolls nature. |
| Shiny Charm | 3B | Held. Shiny odds 1/64 → 1/48 on all future hatches. |
| Regional Incense | 1B | Kanto, Johto, Hoenn, Sinnoh or Unova. Burned from the Bag, it makes 80% of the next hatch's odds come from that region. |
| Egg | 1B | Releases your current Pokémon, starts a fresh egg. |
| Fine Egg | 2.5B | Guarantees Uncommon or better. |
| Prime Egg | 4B | Guarantees Rare or better (~10% Legendary). |

Eggs can only be bought while a Pokémon is active — an egg always means sending the current
one off. A released Pokémon stays in the Pokédex (marked Released) but does not count as
graduated: it keeps full hatch odds and earns no repeat boost. Sending off a shiny or a
legendary asks twice. There's no legendary-only egg: that tier is decided by the
`is_legendary` flag, which can't be expressed as a capture-rate floor.

One incense burns at a time, over the egg or for the egg after your current Pokémon. It
stacks with a graded egg and keeps capture-rate odds inside and outside the region. If no
Pokémon from its region can hatch from an egg (a Prime Egg with nothing rare there, a repeat
streak's guarantee, or the region switched off), that egg hatches normally and the incense
keeps burning for the next one.

### LAN battles

The **Battle** tab fights another PokeTokenBar Web instance 3-vs-3 with Pokémon from your
Pokédex, at their real levels, with their IVs, nature, gender, ability and moves (no EVs or
items; forms are cosmetic). Released Pokémon and the one you are raising cannot battle.
Battles are cosmetic: no rewards, and your save is never touched.

The rules are the [Pokémon Showdown](https://github.com/smogon/pokemon-showdown) simulator
with Gen 5 mechanics. Whoever is challenged hosts the battle and runs the only simulator;
the challenger only sends its choices and shows what the host sends back. Move buttons show
the type multiplier against the opponent on the field, hovering one shows its power,
accuracy, priority and effect, and **Type matchups** lists what hits both Pokémon on the
field for how much (type chart only, abilities are not counted). Chat shares the battle log.

To battle a friend on your network:

1. Both of you open **Battle**, pick up to three Pokémon (the first one leads) and a name,
   then **Find opponents**. The first time, this downloads the simulator (about 4 MB, 13 MB
   unpacked, see below), so it needs internet access once.
2. One of you reads **Your address** in the lobby and gives it to the other. It is the
   address your browser uses to reach the app, so open the page through your machine's LAN
   address (`http://192.168.1.20:8420`, find it with `ip -4 addr` or
   `ipconfig getifaddr en0`), or set `PTB_BATTLE_ADDRESS`. `localhost` is not shown, because
   your friend cannot use it.
3. The other types it into **Their address** (`192.168.1.20`, `192.168.1.20:8420` or a URL)
   and challenges; the first one accepts.

Both machines must reach each other's app port (`PTB_PORT`, 8420 by default; only the
challenger needs to reach the host, really): allow it in your firewall if needed. Leave the
tab open while you battle: when no page has looked at the battle for 2.5 minutes, the
instance leaves the lobby or the battle, as if you had closed the window.

**Security.** The two backends talk plain HTTP on the app's port, with no TLS or pairing:
fine between friends on a home network, not across the internet. The host treats everything
the challenger sends as untrusted: the team is clamped (level 1–100, IVs 0–31, three
Pokémon, four known moves, short names), choices must be `move N` / `switch N` and are
checked by the simulator, chat is capped at 200 characters and messages at 64 KiB. After
the challenge, every message carries a random token the host issued. Keep in mind that the
port Docker publishes serves the whole app, not only battles, to anyone who can reach it.

**The simulator is downloaded, not bundled.** Like PokéAPI data, it is fetched on first use
from `registry.npmjs.org` (`@pkmn/sim` 0.11.0 and the five packages it loads, all MIT),
each archive checked against the SHA-512 npm publishes for it, and cached in
`data/battle-engine-v1/`. A mismatch is refused. The image carries a pinned Node.js to run
it, one process per battle, with Node's permission model limiting it to reading that cache.

Not ported from the macOS app: finding players automatically (Bonjour, and the VPN subnet
search). Neither works from inside Docker's bridge network, so you type the address.

## Backups

Every 12 hours, once there is progress, the save is copied to
`data/.snapshots/state.json/` (the newest 10 are kept). Settings lists them and can take one
now or restore one; restoring first snapshots the current state. If `state.json` is ever
unreadable at startup, it is moved to `state.json.corrupt` and the newest snapshot is
restored. Migrating a save from before individual values also writes a one-time
`state.pre-profiles-v1.json`.

## Configuration

Every value has a working default.

| Variable | Default | Purpose |
| --- | --- | --- |
| `PTB_PORT` | `8420` | Host port |
| `PTB_UID` / `PTB_GID` | `1000` | Must own `~/.claude` |
| `PTB_TZ` | `UTC` | Decides which tokens count as "today" |
| `PTB_POLL_INTERVAL` | `60` | Seconds between log re-scans |
| `PTB_LIMITS_ENABLED` | `1` | Official limits on/off |
| `PTB_LIMITS_INTERVAL` | `300` | Seconds between limit fetches |
| `PTB_PRICE_CATALOG_ENABLED` | `1` | Daily models.dev price download on/off |
| `PTB_CLAUDE_DIR` | `~/.claude` | If your Claude config lives elsewhere |
| `PTB_CLAUDE_ROOTS` | — | Comma-separated log roots (set by compose) |
| `PTB_CLAUDE_ACCOUNTS_ROOT` | — | Folder searched for extra `.claude-*` account folders |
| `PTB_CLAUDE_ACCOUNT_DIRS` | — | Extra account folders, `label=path`, comma-separated |
| `PTB_DEFAULT_CLAUDE_JSON` | — | `~/.claude.json`, to name the default account offline |
| `PTB_DATA_DIR` | `/data` | Save, preferences, snapshots + caches |
| `PTB_BATTLE_ADDRESS` | — | Address shown to battle opponents, e.g. `192.168.1.20:8420` (comma-separated) |
| `PTB_NODE` | `node` on `PATH` | Node.js (20 or later) that runs the battle simulator |

## How it fits together

The refresh loop runs **server-side**, so your Pokémon keeps incubating and evolving
whether or not the page is open. The browser just polls `/api/state` every 5 seconds.

```
~/.claude/projects/**/*.jsonl ──► reader ──► usage windows ──┐
                                                             ├──► companion ──► ./data/state.json
api.anthropic.com/api/oauth/usage ──► limits ────────────────┘         │
                                                                       ▼
PokéAPI (species, chains) ─────────────────────────────► ./data/cache/
models.dev (Claude prices) ────────────────────────────► ./data/cache/
PokeAPI/sprites ───────────────────────────────────────► ./data/sprites/
```

Usage is credited as a **delta**: the loop compares each provider's cumulative daily total
against the last observation and banks only the growth. Consequences worth knowing:

- Usage logged before you first ran this app is never retroactively credited. The first
  refresh sets a baseline, so you start from a cold egg rather than an instant Pokédex.
- A new day credits that whole day (totals from different days aren't comparable).
- If a provider's total drops (a pruned log), only that provider's mark is rebased.
- An empty or stale refresh can't move the ledger, so a failed scan never awards tokens.

Sprites are proxied and cached, so the browser only ever talks to this server — the page
works offline once a sprite has been seen. Animated Gen-V art only exists up to national
dex #649; beyond that (Gen 6–9) it falls back to the static PNG automatically. The refresh loop also
fetches the rest of the current Pokémon's planned evolution path into the cache ahead of
time (front and back, animated and static, plus the shiny variants of a shiny), so an
evolution sequence never waits on the network.

Parsed log entries are cached per file, keyed on mtime and size. A file that only grew is
read on from where the last scan stopped, so the active session is never re-parsed from the
start. A cold scan of 82 session files takes ~0.8s; warm scans are ~25ms.

## API

| Endpoint                                                           | Purpose                                                         |
| ------------------------------------------------------------------ | --------------------------------------------------------------- |
| `GET /api/state?agent_after=`                                      | Everything the UI renders; agent events after a sequence number |
| `GET /api/health`                                                  | Log roots found, credential mounted, last refresh               |
| `POST /api/refresh`                                                | Force a re-scan now                                             |
| `POST /api/shop/item` · `/api/shop/egg`                            | Purchases                                                       |
| `POST /api/bag/candy` (`{count}`) · `/api/bag/mint` · `/incense`   | Use an item                                                     |
| `POST /api/companion/pray`                                         | Pray over the egg (the floating pet's click)                    |
| `POST /api/agent?state=&label=&message=`                           | A coding agent's state, for the floating pet                    |
| `GET /api/pokemon/{id}?form=`                                      | Detail page: stats, moves, individuals, evolution lines         |
| `GET /api/recap?scope=week\|month\|year&offset=`                   | Usage recap                                                     |
| `POST /api/settings/difficulty` · `/limit-display`                 | Preferences                                                     |
| `POST /api/settings/trend-window` · `/activity-view`               | Activity row preferences                                        |
| `POST /api/settings/growth-in-title` · `/back-view`                | Display preferences                                             |
| `POST /api/settings/hatch-region` (`{region, enabled}`)            | Hatch generations                                               |
| `POST /api/settings/celebration-sounds`                            | Sound effects for the celebration sequences                     |
| `GET` / `POST /api/snapshots` · `POST /api/snapshots/{id}/restore` | Backups                                                         |
| `GET` / `POST /api/save`                                           | Export / import your save                                       |
| `GET /api/sprite/{id}?animated=&shiny=&form=&back=`                | Cached sprite proxy; 503 means retry later                      |
| `GET /api/battle` · `/api/battle/roster`                           | Battle state (polled) · Pokémon that can battle                 |
| `POST /api/battle/team` · `/challenge` · `/accept` · `/choose`     | Battle actions, also `cancel`, `decline`, `forfeit`, `say` …    |
| `/api/battle/peer/*`                                               | Instance-to-instance protocol (another backend, untrusted)      |
| `GET /docs`                                                        | Interactive OpenAPI schema                                      |

Importing a save re-seeds the usage baseline from *this* machine's logs, so today's
existing tokens aren't credited twice.

## Development

```bash
# backend
python3 -m venv .venv && .venv/bin/pip install -e 'backend[dev]'
cd backend && PTB_DATA_DIR=./devdata PTB_STATIC_DIR= PTB_TZ=Europe/Brussels \
  ../.venv/bin/python -m uvicorn app.main:app --reload --port 8000

# frontend (proxies /api to :8000)
cd frontend && npm install && npm run dev
```

```bash
cd backend && ../.venv/bin/python -m pytest -q
cd frontend && npm run typecheck
```

The test suite covers the parts worth pinning down: log parsing and de-duplication, window
boundaries (month start, midnight), the delta ledger's edge cases, threshold arithmetic,
the full hatch → evolve → graduate path against a stubbed PokéAPI, shop and wallet rules,
edge-triggered candy grants, and pricing.

## Attribution

A port of [PokeTokenBar](https://github.com/chattymin/PokeTokenBar) by chattymin (MIT).
Released under the same MIT license — see [LICENSE](LICENSE).

Unofficial, non-commercial fan project. No affiliation with Nintendo, Game Freak,
Creatures Inc. or The Pokémon Company. Pokémon data and sprites are fetched from
[PokéAPI](https://pokeapi.co) at runtime and cached locally — none are bundled here.
