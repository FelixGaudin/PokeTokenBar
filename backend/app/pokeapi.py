"""PokéAPI client for species, evolution chains and the hatch candidate index.

No Pokémon data is bundled with this project — species, evolution chains and sprites
are all fetched at runtime and cached on disk.
"""

from __future__ import annotations

import asyncio
import json
import logging
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import httpx

from .balance import DITTO_SPECIES_ID, SUPPORTED_SPECIES_MAX, Rarity
from .profile import Ability, LearnMethod, MoveInfo, PokemonDetails, gender_allows

log = logging.getLogger(__name__)

REST_BASE = "https://pokeapi.co/api/v2"
GRAPHQL_URL = "https://graphql.pokeapi.co/v1beta2"
LANG_CODES = ("en", "ko", "ja-Hrkt", "ja", "es", "fr", "de")
# PokéAPI reports Japanese under two codes and only one is present per species, so a
# single-key lookup silently falls through to English. Try the variants in order.
LANG_FALLBACKS: dict[str, tuple[str, ...]] = {
    "ja": ("ja-Hrkt", "ja"),
    "ja-Hrkt": ("ja-Hrkt", "ja"),
}


def resolve_name(by_lang: dict[str, str], lang: str, species_id: int) -> str:
    for code in LANG_FALLBACKS.get(lang, (lang,)):
        name = by_lang.get(code)
        if name:
            return name
    return by_lang.get("en") or f"#{species_id}"


BASE_INDEX_TTL = 30 * 86_400
DETAILS_TTL = 30 * 86_400
FORM_NAMES_TTL = 30 * 86_400
# Moves are read from one version group so level-up tables are consistent.
MOVE_VERSION_GROUP = "black-2-white-2"
# Species after Gen 5 have no Black 2/White 2 learnset: the first of these they appear in
# is used instead, in release order, so each learns its debut games' moves.
LATER_MOVE_VERSION_GROUPS = (
    "x-y",
    "omega-ruby-alpha-sapphire",
    "sun-moon",
    "ultra-sun-ultra-moon",
    "lets-go-pikachu-lets-go-eevee",
    "sword-shield",
    "legends-arceus",
    "scarlet-violet",
)


def _move_version_group(raw_moves: list[dict[str, Any]]) -> str | None:
    present = {
        (d.get("version_group") or {}).get("name")
        for m in raw_moves
        for d in m.get("version_group_details") or []
    }
    return next((g for g in (MOVE_VERSION_GROUP, *LATER_MOVE_VERSION_GROUPS) if g in present), None)


@dataclass(frozen=True)
class BaseSpecies:
    """A hatch candidate: the start of an evolution line, plus its official rarity."""

    id: int
    capture_rate: int


@dataclass
class EvoNode:
    species_id: int
    children: list["EvoNode"] = field(default_factory=list)

    @property
    def depth(self) -> int:
        return 1 + max((c.depth for c in self.children), default=0)

    def find(self, species_id: int) -> "EvoNode | None":
        if self.species_id == species_id:
            return self
        for child in self.children:
            found = child.find(species_id)
            if found is not None:
                return found
        return None

    @property
    def final_ids(self) -> list[int]:
        if not self.children:
            return [self.species_id]
        out: list[int] = []
        for child in self.children:
            out.extend(child.final_ids)
        return out

    @property
    def all_ids(self) -> list[int]:
        out = [self.species_id]
        for child in self.children:
            out.extend(child.all_ids)
        return out

    def children_for(self, gender: str | None) -> list[EvoNode]:
        """Branches an individual of `gender` can take (None = not rolled yet: all)."""
        return [c for c in self.children if gender_allows(gender, [c.species_id])]

    def keeping_supported(self, max_id: int = SUPPORTED_SPECIES_MAX) -> EvoNode | None:
        """Drop species past `max_id` (or unsupported), and everything below them."""
        if not 1 <= self.species_id <= min(max_id, SUPPORTED_SPECIES_MAX):
            return None
        kept = [c for c in (child.keeping_supported(max_id) for child in self.children) if c]
        return EvoNode(self.species_id, kept)

    def to_dict(self) -> dict[str, Any]:
        return {"id": self.species_id, "children": [c.to_dict() for c in self.children]}

    @staticmethod
    def from_dict(raw: dict[str, Any]) -> "EvoNode":
        return EvoNode(
            int(raw["id"]),
            [EvoNode.from_dict(c) for c in raw.get("children", [])],
        )


@dataclass
class EvoLine:
    base_id: int
    tree: EvoNode
    rarity: Rarity
    names: dict[int, dict[str, str]]

    def display_name(self, species_id: int, lang: str = "en") -> str:
        return resolve_name(self.names.get(species_id) or {}, lang, species_id)

    def capped(self, max_id: int) -> EvoLine:
        """Without evolutions past `max_id`, so an unselected generation's forms stay out."""
        tree = self.tree.keeping_supported(max_id) or EvoNode(self.base_id)
        return EvoLine(self.base_id, tree, self.rarity, self.names)

    def to_dict(self) -> dict[str, Any]:
        return {
            "base_id": self.base_id,
            "tree": self.tree.to_dict(),
            "rarity": self.rarity.value,
            "names": {str(k): v for k, v in self.names.items()},
        }

    @staticmethod
    def from_dict(raw: dict[str, Any]) -> "EvoLine":
        return EvoLine(
            base_id=int(raw["base_id"]),
            tree=EvoNode.from_dict(raw["tree"]),
            rarity=Rarity(raw["rarity"]),
            names={int(k): v for k, v in (raw.get("names") or {}).items()},
        )


class PokeAPIClient:
    """Species / chain / index lookups with a memory + disk cache in front."""

    def __init__(self, cache_dir: Path) -> None:
        self.cache_dir = cache_dir
        self.cache_dir.mkdir(parents=True, exist_ok=True)
        self._species: dict[int, dict[str, Any]] = {}
        self._lines: dict[int, EvoLine] = {}
        self._details: dict[int, PokemonDetails] = {}
        self._form_names: dict[int, dict[str, str]] = {}
        self._base_index: list[BaseSpecies] | None = None
        self._index_lock = asyncio.Lock()
        self._rest_build_started = False
        self._client: httpx.AsyncClient | None = None
        self._load_line_cache()

    # -- lifecycle ---------------------------------------------------------

    async def http(self) -> httpx.AsyncClient:
        if self._client is None or self._client.is_closed:
            self._client = httpx.AsyncClient(
                timeout=httpx.Timeout(20.0),
                headers={"User-Agent": "poketokenbar-web/1.0 (+https://github.com/chattymin/PokeTokenBar)"},
                follow_redirects=True,
            )
        return self._client

    async def aclose(self) -> None:
        if self._client is not None and not self._client.is_closed:
            await self._client.aclose()

    # -- disk cache --------------------------------------------------------

    @property
    def _base_index_file(self) -> Path:
        return self.cache_dir / "base-index.json"

    @property
    def _line_cache_file(self) -> Path:
        return self.cache_dir / "evo-lines.json"

    def _load_line_cache(self) -> None:
        try:
            raw = json.loads(self._line_cache_file.read_text())
        except (OSError, json.JSONDecodeError, ValueError):
            return
        # Trees cached under another species bound were pruned differently (649 dropped
        # Sylveon from Eevee's line), so they are fetched again.
        if not isinstance(raw, dict) or raw.get("supported_max") != SUPPORTED_SPECIES_MAX:
            return
        for key, value in (raw.get("lines") or {}).items():
            try:
                self._lines[int(key)] = EvoLine.from_dict(value)
            except (KeyError, TypeError, ValueError):
                continue

    def _save_line_cache(self) -> None:
        payload = {
            "supported_max": SUPPORTED_SPECIES_MAX,
            "lines": {str(k): v.to_dict() for k, v in self._lines.items()},
        }
        _atomic_write_json(self._line_cache_file, payload)

    # -- species / chains --------------------------------------------------

    async def _get_json(self, url: str) -> dict[str, Any]:
        client = await self.http()
        resp = await client.get(url)
        resp.raise_for_status()
        return resp.json()

    async def species(self, species_id: int) -> dict[str, Any]:
        cached = self._species.get(species_id)
        if cached is not None:
            return cached
        data = await self._get_json(f"{REST_BASE}/pokemon-species/{species_id}")
        self._species[species_id] = data
        return data

    def _node(self, raw: dict[str, Any]) -> EvoNode:
        species_url = (raw.get("species") or {}).get("url") or ""
        species_id = _id_from_url(species_url)
        children = [self._node(c) for c in raw.get("evolves_to") or []]
        return EvoNode(species_id, children)

    async def line(self, base_species_id: int) -> EvoLine:
        cached = self._lines.get(base_species_id)
        if cached is not None:
            return cached

        base = await self.species(base_species_id)
        chain_url = ((base.get("evolution_chain") or {}).get("url")) or ""
        if not chain_url.startswith("http"):
            raise ValueError(f"species {base_species_id} has no evolution chain URL")

        chain = await self._get_json(chain_url)
        supported = self._node(chain.get("chain") or {}).keeping_supported()
        if supported is None:
            raise ValueError(f"species {base_species_id} is outside the supported range")
        tree = supported

        rarity = Rarity.classify(
            int(base.get("capture_rate") or 255),
            bool(base.get("is_legendary")),
            bool(base.get("is_mythical")),
        )

        names: dict[int, dict[str, str]] = {}
        for sid in tree.all_ids:
            sp = await self.species(sid)
            by_lang: dict[str, str] = {}
            for entry in sp.get("names") or []:
                code = ((entry.get("language") or {}).get("name")) or ""
                if code in LANG_CODES:
                    by_lang[code] = entry.get("name") or ""
            names[sid] = by_lang

        line = EvoLine(base_species_id, tree, rarity, names)
        self._lines[base_species_id] = line
        self._save_line_cache()
        return line

    # -- per-species details (stats, abilities, moves) ---------------------

    def _details_file(self, species_id: int) -> Path:
        return self.cache_dir / "pokemon-details-v1" / f"{species_id}.json"

    def cached_details(self, species_id: int) -> PokemonDetails | None:
        """Memory or disk only, never the network — safe to call from the refresh path."""
        cached = self._details.get(species_id)
        if cached is not None:
            return cached
        disk = _read_details(self._details_file(species_id))
        if disk is None:
            return None
        self._details[species_id] = disk[1]
        return disk[1]

    async def pokemon_details(self, species_id: int) -> PokemonDetails:
        cached = self._details.get(species_id)
        if cached is not None:
            return cached
        path = self._details_file(species_id)
        disk = _read_details(path)
        if disk is not None and time.time() - disk[0] < DETAILS_TTL:
            self._details[species_id] = disk[1]
            return disk[1]
        try:
            raw = await self._get_json(f"{REST_BASE}/pokemon/{species_id}")
            species = await self.species(species_id)
            details = parse_details(species_id, raw, int(species.get("gender_rate", -1)))
        except Exception:
            # A stale copy beats nothing; details are enrichment, never required.
            if disk is not None:
                self._details[species_id] = disk[1]
                return disk[1]
            raise
        _atomic_write_json(path, {"fetched_at": time.time(), "details": _details_to_dict(details)})
        self._details[species_id] = details
        return details

    # -- localized form names ----------------------------------------------

    def _form_names_file(self, form_id: int) -> Path:
        return self.cache_dir / "pokemon-forms-v1" / f"{form_id}.json"

    def cached_form_names(self, form_id: int) -> dict[str, str] | None:
        """Memory or disk only, never the network — safe to call from the refresh path."""
        cached = self._form_names.get(form_id)
        if cached is not None:
            return cached
        disk = _read_form_names(self._form_names_file(form_id))
        if disk is None:
            return None
        self._form_names[form_id] = disk[1]
        return disk[1]

    async def form_names(self, form_id: int) -> dict[str, str]:
        """A `pokemon-form` resource's names by language ("Sky Forme", "Forme Céleste")."""
        cached = self._form_names.get(form_id)
        if cached is not None:
            return cached
        path = self._form_names_file(form_id)
        disk = _read_form_names(path)
        if disk is not None and time.time() - disk[0] < FORM_NAMES_TTL:
            self._form_names[form_id] = disk[1]
            return disk[1]
        try:
            names = parse_form_names(await self._get_json(f"{REST_BASE}/pokemon-form/{form_id}"))
        except Exception:
            if disk is not None:
                self._form_names[form_id] = disk[1]
                return disk[1]
            raise
        _atomic_write_json(path, {"fetched_at": time.time(), "names": names})
        self._form_names[form_id] = names
        return names

    # -- hatch candidate index ---------------------------------------------

    async def base_species_index(self) -> list[BaseSpecies]:
        """Every gen 1-9 evolution-line start, with its capture rate.

        Memory cache, then a 30-day disk snapshot, then GraphQL. If GraphQL is down
        and there is no snapshot, a stale snapshot still wins, and a REST rebuild is
        kicked off in the background so hatching is never permanently tied to one
        endpoint staying up.
        """
        if self._base_index is not None:
            return self._base_index

        async with self._index_lock:
            if self._base_index is not None:
                return self._base_index

            disk = _read_index_snapshot(self._base_index_file)
            if disk is not None:
                fetched_at, entries = disk
                if entries and time.time() - fetched_at < BASE_INDEX_TTL:
                    self._base_index = entries
                    return entries

            try:
                entries = await self._fetch_index_graphql()
                self._base_index = entries
                _write_index_snapshot(self._base_index_file, entries)
                return entries
            except Exception as exc:  # noqa: BLE001 - any failure falls back
                if disk is not None and disk[1]:
                    log.warning("base index: GraphQL failed (%s) — using stale snapshot", exc)
                    self._base_index = disk[1]
                    return disk[1]
                log.warning("base index: GraphQL failed (%s) — starting REST rebuild", exc)
                if not self._rest_build_started:
                    self._rest_build_started = True
                    asyncio.create_task(self._build_index_via_rest())
                raise

    async def _fetch_index_graphql(self) -> list[BaseSpecies]:
        # Ditto (#132) is reserved for the disguise reveal, so it is excluded from
        # the normal hatch pool.
        query = (
            "{ pokemonspecies(where: {evolves_from_species_id: {_is_null: true}, "
            f"id: {{_lte: {SUPPORTED_SPECIES_MAX}, _neq: {DITTO_SPECIES_ID}}}}}, "
            "order_by: {id: asc}) { id capture_rate } }"
        )
        client = await self.http()
        resp = await client.post(GRAPHQL_URL, json={"query": query})
        resp.raise_for_status()
        rows = ((resp.json() or {}).get("data") or {}).get("pokemonspecies") or []
        entries = [BaseSpecies(int(r["id"]), int(r["capture_rate"])) for r in rows]
        if not entries:
            raise ValueError("GraphQL returned an empty base index")
        return entries

    async def _build_index_via_rest(self) -> None:
        """Rebuild the index one species at a time when GraphQL is unavailable.

        Once this succeeds it persists for 30 days, so later hatches are weighted and
        work offline. Concurrency is kept small out of courtesy to PokéAPI.
        """
        log.info("base index: building via REST")
        found: list[BaseSpecies] = []
        semaphore = asyncio.Semaphore(6)

        async def one(species_id: int) -> None:
            async with semaphore:
                try:
                    sp = await self.species(species_id)
                except Exception:
                    return
                if sp.get("evolves_from_species") is not None:
                    return
                if species_id == DITTO_SPECIES_ID:
                    return
                found.append(BaseSpecies(species_id, int(sp.get("capture_rate") or 255)))

        await asyncio.gather(*(one(i) for i in range(1, SUPPORTED_SPECIES_MAX + 1)))
        if not found:
            log.warning("base index: REST rebuild produced nothing")
            return

        found.sort(key=lambda e: e.id)
        self._base_index = found
        _write_index_snapshot(self._base_index_file, found)
        log.info("base index: REST rebuild complete (%d entries)", len(found))

    async def base_species(self, species_id: int) -> BaseSpecies | None:
        """One species as a hatch candidate, or None if it is not a line start."""
        try:
            sp = await self.species(species_id)
        except Exception:
            return None
        if sp.get("evolves_from_species") is not None:
            return None
        return BaseSpecies(species_id, int(sp.get("capture_rate") or 255))


def _id_from_url(url: str) -> int:
    parts = [p for p in url.rstrip("/").split("/") if p]
    return int(parts[-1]) if parts and parts[-1].isdigit() else 0


def _read_index_snapshot(path: Path) -> tuple[float, list[BaseSpecies]] | None:
    try:
        raw = json.loads(path.read_text())
    except (OSError, json.JSONDecodeError, ValueError):
        return None
    # A snapshot taken under another species bound (649 before Gen 6–9) is refetched once.
    if not isinstance(raw, dict) or raw.get("supported_max") != SUPPORTED_SPECIES_MAX:
        return None
    entries = [
        BaseSpecies(int(e["id"]), int(e["capture_rate"]))
        for e in (raw.get("entries") or [])
        if "id" in e and "capture_rate" in e
    ]
    return float(raw.get("fetched_at") or 0.0), entries


def _write_index_snapshot(path: Path, entries: list[BaseSpecies]) -> None:
    _atomic_write_json(
        path,
        {
            "fetched_at": time.time(),
            "supported_max": SUPPORTED_SPECIES_MAX,
            "entries": [{"id": e.id, "capture_rate": e.capture_rate} for e in entries],
        },
    )


def _atomic_write_json(path: Path, payload: Any) -> None:
    """Write via a temp file so a crash never leaves a truncated cache behind."""
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(path.suffix + ".tmp")
    try:
        tmp.write_text(json.dumps(payload))
        tmp.replace(path)
    except OSError as exc:
        log.warning("could not write %s: %s", path, exc)
        tmp.unlink(missing_ok=True)


def parse_details(species_id: int, raw: dict[str, Any], gender_rate: int) -> PokemonDetails:
    types = [
        (t.get("type") or {}).get("name") or ""
        for t in sorted(raw.get("types") or [], key=lambda t: t.get("slot") or 0)
    ]
    stats = {
        (s.get("stat") or {}).get("name") or "": int(s.get("base_stat") or 0)
        for s in raw.get("stats") or []
    }
    abilities = sorted(
        (
            Ability(
                name=(a.get("ability") or {}).get("name") or "",
                slot=int(a.get("slot") or 0),
                is_hidden=bool(a.get("is_hidden")),
            )
            for a in raw.get("abilities") or []
        ),
        key=lambda a: a.slot,
    )
    moves: list[MoveInfo] = []
    raw_moves = raw.get("moves") or []
    group = _move_version_group(raw_moves)
    for m in raw_moves:
        methods = [
            LearnMethod(
                method=(d.get("move_learn_method") or {}).get("name") or "",
                level=int(d.get("level_learned_at") or 0),
            )
            for d in m.get("version_group_details") or []
            if (d.get("version_group") or {}).get("name") == group
        ]
        if methods:
            name = (m.get("move") or {}).get("name") or ""
            moves.append(MoveInfo(name=name, learn_methods=methods))
    moves.sort(key=lambda m: m.name)
    return PokemonDetails(
        species_id=species_id,
        name=raw.get("name") or "",
        height=int(raw.get("height") or 0),
        weight=int(raw.get("weight") or 0),
        base_experience=raw.get("base_experience"),
        gender_rate=gender_rate,
        types=[t for t in types if t],
        base_stats=stats,
        abilities=abilities,
        moves=moves,
    )


def _details_to_dict(d: PokemonDetails) -> dict[str, Any]:
    return {
        "species_id": d.species_id,
        "name": d.name,
        "height": d.height,
        "weight": d.weight,
        "base_experience": d.base_experience,
        "gender_rate": d.gender_rate,
        "types": d.types,
        "base_stats": d.base_stats,
        "abilities": [
            {"name": a.name, "slot": a.slot, "is_hidden": a.is_hidden} for a in d.abilities
        ],
        "moves": [
            {
                "name": m.name,
                "methods": [{"method": x.method, "level": x.level} for x in m.learn_methods],
            }
            for m in d.moves
        ],
    }


def parse_form_names(raw: dict[str, Any]) -> dict[str, str]:
    # Forms report Japanese as "ja-hrkt" where species say "ja-Hrkt".
    codes = {c.lower(): c for c in LANG_CODES}
    names: dict[str, str] = {}
    for entry in raw.get("form_names") or []:
        code = codes.get((((entry.get("language") or {}).get("name")) or "").lower())
        if code and entry.get("name"):
            names[code] = entry["name"]
    return names


def _read_form_names(path: Path) -> tuple[float, dict[str, str]] | None:
    try:
        raw = json.loads(path.read_text())
        names = {str(k): str(v) for k, v in (raw["names"] or {}).items()}
    except (OSError, json.JSONDecodeError, ValueError, KeyError, TypeError, AttributeError):
        return None
    return float(raw.get("fetched_at") or 0.0), names


def _read_details(path: Path) -> tuple[float, PokemonDetails] | None:
    try:
        raw = json.loads(path.read_text())
        d = raw["details"]
        details = PokemonDetails(
            species_id=int(d["species_id"]),
            name=d.get("name") or "",
            height=int(d.get("height") or 0),
            weight=int(d.get("weight") or 0),
            base_experience=d.get("base_experience"),
            gender_rate=int(d.get("gender_rate", -1)),
            types=list(d.get("types") or []),
            base_stats={k: int(v) for k, v in (d.get("base_stats") or {}).items()},
            abilities=[
                Ability(a["name"], int(a["slot"]), bool(a["is_hidden"]))
                for a in d.get("abilities") or []
            ],
            moves=[
                MoveInfo(
                    m["name"],
                    [LearnMethod(x["method"], int(x["level"])) for x in m.get("methods") or []],
                )
                for m in d.get("moves") or []
            ],
        )
        return float(raw.get("fetched_at") or 0.0), details
    except (OSError, json.JSONDecodeError, ValueError, KeyError, TypeError):
        return None
