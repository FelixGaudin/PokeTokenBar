"""Persisted save state, its atomic on-disk store, snapshots and preferences."""

from __future__ import annotations

import json
import logging
import os
import re
import shutil
import uuid
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from pydantic import AliasChoices, BaseModel, Field, ValidationError, field_validator

from . import balance as B
from . import dex_progress, forms
from .balance import Rarity
from .profile import MAX_TOKEN_VALUE, PokemonProfile, fnv1a64, reconstructed_growth

log = logging.getLogger(__name__)

SAVE_VERSION = 2

SNAPSHOT_PREFIX = "companion-snapshot-"
MAX_SNAPSHOTS = 10
AUTO_SNAPSHOT_INTERVAL = 12 * 3600


def _lenient_profile(value: Any) -> PokemonProfile | None:
    """A corrupt profile is regenerated; it must never drop the Pokémon it belongs to."""
    if value is None or isinstance(value, PokemonProfile):
        return value
    try:
        return PokemonProfile.model_validate(value)
    except ValidationError:
        return None


class PrayerRecord(BaseModel):
    """Prayers said over an egg. Cosmetic: no roll ever reads them."""

    count: int = 0


def _lenient_prayers(value: Any) -> PrayerRecord | None:
    """A damaged record reads as no prayers rather than dropping the save."""
    if value is None or isinstance(value, PrayerRecord):
        return value
    try:
        return PrayerRecord.model_validate(value)
    except ValidationError:
        return None


class MonState(BaseModel):
    """The Pokémon currently being raised."""

    base_id: int
    current_id: int
    # Species actually passed through so far, root first.
    path_ids: list[int] = Field(default_factory=list)
    # The full route picked at hatch time, including stages not yet reached.
    planned_path_ids: list[int] = Field(default_factory=list)
    stage_index: int = 0
    used_at_stage: int = 0
    rarity: Rarity = Rarity.COMMON
    total_forms: int = 1
    is_shiny: bool = False
    nature: str | None = None
    # A common line that is secretly a Ditto until its first evolution.
    ditto_disguise: int | None = None
    ditto_revealed: bool = False
    hatched_at: datetime | None = None
    # This line graduated before, so every stage costs half.
    has_growth_boost: bool = False
    profile: PokemonProfile | None = None
    # The individual's form for its whole line (see forms.py); saves before other
    # species had forms called it unown_form.
    form: str | None = Field(default=None, validation_alias=AliasChoices("form", "unown_form"))
    # Prayers its egg received.
    prayers: PrayerRecord | None = None

    @field_validator("profile", mode="before")
    @classmethod
    def _lenient(cls, v: Any) -> PokemonProfile | None:
        return _lenient_profile(v)

    @field_validator("prayers", mode="before")
    @classmethod
    def _lenient_prayer_record(cls, v: Any) -> PrayerRecord | None:
        return _lenient_prayers(v)

    @field_validator("form", mode="before")
    @classmethod
    def _form(cls, v: Any) -> str | None:
        return v if isinstance(v, str) else None

    @property
    def current_is_shiny(self) -> bool:
        """A disguised Ditto hides its shininess until the reveal."""
        return self.is_shiny and not (self.ditto_disguise is not None and not self.ditto_revealed)

    @property
    def phase_threshold(self) -> int:
        """This stage's cost at the default difficulty, boost included."""
        return B.phase_threshold(
            self.rarity,
            self.total_forms,
            self.stage_index,
            B.REPEAT_GROWTH_MULTIPLIER if self.has_growth_boost else 1,
        )


class DexEntry(BaseModel):
    """A graduated or released Pokémon, kept permanently."""

    id: str = Field(default_factory=lambda: str(uuid.uuid4()))
    base_id: int
    final_id: int
    chain_order: list[int] = Field(default_factory=list)
    rarity: Rarity = Rarity.COMMON
    caught_at: datetime | None = None
    # Set when it was sent off for an egg instead of graduating.
    released_at: datetime | None = None
    is_shiny: bool = False
    nature: str | None = None
    names: dict[str, dict[str, str]] = Field(default_factory=dict)
    profile: PokemonProfile | None = None
    form: str | None = Field(default=None, validation_alias=AliasChoices("form", "unown_form"))
    prayers: PrayerRecord | None = None

    @field_validator("profile", mode="before")
    @classmethod
    def _lenient(cls, v: Any) -> PokemonProfile | None:
        return _lenient_profile(v)

    @field_validator("prayers", mode="before")
    @classmethod
    def _lenient_prayer_record(cls, v: Any) -> PrayerRecord | None:
        return _lenient_prayers(v)

    @field_validator("form", mode="before")
    @classmethod
    def _form(cls, v: Any) -> str | None:
        return v if isinstance(v, str) else None

    @property
    def is_released(self) -> bool:
        return self.released_at is not None


class SaveState(BaseModel):
    version: int = SAVE_VERSION

    # The install baseline is only set once real provider data arrives, so usage
    # logged before this app existed is never retroactively credited.
    install_baseline_set: bool = False
    claimed_today_by_provider: dict[str, int] | None = None
    last_date: str | None = None

    # Lifetime tokens observed since install: the growth meter and the shop's income.
    used_since_install: int = 0
    # Lifetime shop spend. Wallet balance is used_since_install - spent_tokens.
    spent_tokens: int = 0

    egg_usage: int = 0
    egg_tier: Rarity | None = None
    egg_prefetch_base_id: int | None = None
    # Prayers over the current egg; they move onto the Pokémon when it hatches.
    egg_prayers: PrayerRecord | None = None
    # The burning Regional Incense's region: set from the Bag, spent by the hatch it biases.
    pending_incense: str | None = None
    # Hatches in a row from lines already graduated; at the pity threshold the next egg
    # is drawn from lines not graduated yet.
    repeat_hatch_streak: int = 0

    active: MonState | None = None
    dex: list[DexEntry] = Field(default_factory=list)
    # "baseID:finalID" pairs already graduated — steers branch choice toward new forms.
    collected_finals: list[str] = Field(default_factory=list)

    inventory: dict[str, int] = Field(default_factory=dict)
    candy_grant_tier: dict[str, int] = Field(default_factory=dict)
    # Reset marker last seen per window; a new one re-arms that window's grant.
    candy_window_epoch: dict[str, str] = Field(default_factory=dict)
    candy_feature_seeded: bool = False
    # Additional accounts' windows only pay once they have been seen below 100%.
    armed_candy_windows: list[str] = Field(default_factory=list)

    # Daily token totals kept beyond the current month, for the usage recap.
    token_ledger: dict[str, int] = Field(default_factory=dict)
    token_ledger_since: str | None = None

    # Dex completion badges already announced. Badges themselves are computed from the
    # collection; this only keeps one from being announced twice.
    notified_dex_completions: list[str] = Field(default_factory=list)
    dex_completions_seeded: bool = False

    language: str = "en"
    created_at: datetime = Field(default_factory=lambda: datetime.now(timezone.utc))

    @field_validator("egg_prayers", mode="before")
    @classmethod
    def _lenient_egg_prayers(cls, v: Any) -> PrayerRecord | None:
        return _lenient_prayers(v)

    @field_validator("pending_incense", mode="before")
    @classmethod
    def _lenient_incense(cls, v: Any) -> str | None:
        # An unknown region is no incense: never a bias nobody bought.
        return v if v in B.INCENSE_REGIONS else None

    @field_validator("repeat_hatch_streak", mode="before")
    @classmethod
    def _lenient_streak(cls, v: Any) -> int:
        return v if isinstance(v, int) and not isinstance(v, bool) else 0

    @field_validator("notified_dex_completions", mode="before")
    @classmethod
    def _lenient_notified(cls, v: Any) -> list[str]:
        return sorted({k for k in v if isinstance(k, str)}) if isinstance(v, list) else []

    @field_validator("dex_completions_seeded", mode="before")
    @classmethod
    def _lenient_seeded(cls, v: Any) -> bool:
        return v if isinstance(v, bool) else False


def migrate_profiles(state: SaveState) -> bool:
    """Give every Pokémon without one a deterministic profile. Returns True if changed.

    No network: seeds come from stable fields, and growth is reconstructed from what
    the save already records.
    """
    changed = False
    a = state.active
    if a is not None and a.profile is None:
        seed = fnv1a64(f"active:{a.base_id}:{','.join(map(str, a.path_ids))}:{state.last_date}")
        a.profile = PokemonProfile.generate(seed)
        changed = True
    for entry in state.dex:
        if entry.profile is not None:
            continue
        if entry.is_released:
            forms = max(1, len(entry.chain_order))
            completed = max(0, len(entry.chain_order) - 1)
            growth = reconstructed_growth(entry.rarity, forms, completed, 0)
        else:
            growth = B.graduation_total(entry.rarity)
        profile = PokemonProfile.generate(
            fnv1a64(f"dex:{entry.id}:{entry.final_id}"), growth, instance_id=entry.id
        )
        profile.advance_growth(growth, entry.rarity)
        entry.profile = profile
        changed = True
    return changed


def sanitize(state: SaveState) -> None:
    """Normalise everything an imported or recovered save could have hand-edited."""
    state.used_since_install = min(MAX_TOKEN_VALUE, max(0, state.used_since_install))
    state.spent_tokens = min(MAX_TOKEN_VALUE, max(0, state.spent_tokens))
    state.egg_usage = min(MAX_TOKEN_VALUE, max(0, state.egg_usage))
    state.repeat_hatch_streak = min(MAX_TOKEN_VALUE, max(0, state.repeat_hatch_streak))
    # Prayers belong to an egg: a hatched save has none left over.
    if state.active is not None:
        state.egg_prayers = None
    elif state.egg_prayers is not None:
        state.egg_prayers.count = min(MAX_TOKEN_VALUE, max(0, state.egg_prayers.count))
    if state.active is not None:
        a = state.active
        a.form = forms.resolve_line(a.base_id, a.form)
        # A hand-edited chain can repeat a species; keep its first appearance only.
        a.path_ids = _deduped(a.path_ids)
        a.planned_path_ids = _deduped(a.planned_path_ids)
        if a.current_id in a.path_ids:
            a.stage_index = a.path_ids.index(a.current_id)
        if state.active.profile is not None:
            state.active.profile.sanitize()
    for entry in state.dex:
        # A naive timestamp would break every sort against the aware ones.
        if entry.caught_at is not None and entry.caught_at.tzinfo is None:
            entry.caught_at = entry.caught_at.replace(tzinfo=timezone.utc)
        if entry.released_at is not None and entry.released_at.tzinfo is None:
            entry.released_at = entry.released_at.replace(tzinfo=timezone.utc)
        entry.form = forms.resolve_line(entry.base_id, entry.form)
        entry.chain_order = _deduped(entry.chain_order)
        if entry.profile is not None:
            entry.profile.sanitize()


def _deduped(ids: list[int]) -> list[int]:
    return list(dict.fromkeys(ids))


def parse_save(raw: Any) -> SaveState:
    """Accept both a bare state and an export envelope `{format, state, ...}`."""
    if isinstance(raw, dict) and raw.get("format") == "poketokenbar.save" and "state" in raw:
        raw = raw["state"]
    return SaveState.model_validate(raw)


class SnapshotInfo(BaseModel):
    id: str
    created_at: datetime
    dex_count: int
    lifetime_tokens: int
    current_species_id: int | None
    current_is_shiny: bool
    current_form: str | None = None


_STAMP = re.compile(r"^companion-snapshot-(\d{4}-\d{2}-\d{2}-\d{6})(?:-\d+)?\.json$")


class StateStore:
    """Loads the save on start and writes it back atomically."""

    def __init__(self, path: Path) -> None:
        self.path = path
        self.state = self._load()

    @property
    def snapshot_dir(self) -> Path:
        return self.path.parent / ".snapshots" / self.path.name

    @property
    def corrupt_path(self) -> Path:
        return self.path.with_name(self.path.name + ".corrupt")

    def _load(self) -> SaveState:
        try:
            text = self.path.read_text()
        except FileNotFoundError:
            log.info("no save at %s — starting fresh", self.path)
            return SaveState()
        except OSError as exc:
            log.error("save at %s is unreadable (%s)", self.path, exc)
            return self._recover()

        try:
            raw = json.loads(text)
            state = parse_save(raw)
        except (json.JSONDecodeError, ValueError) as exc:
            log.error("save at %s is corrupt (%s)", self.path, exc)
            return self._recover()

        sanitize(state)
        if migrate_profiles(state):
            # One copy of the pre-migration save, never overwritten.
            backup = self.path.with_name(self.path.stem + ".pre-profiles-v1.json")
            if not backup.exists():
                try:
                    shutil.copyfile(self.path, backup)
                except OSError as exc:
                    log.warning("could not back up save before migrating: %s", exc)
            state.version = SAVE_VERSION
            self.state = state
            self.save()
        return state

    def _recover(self) -> SaveState:
        """Move the bad file aside, so the next save cannot destroy it, then restore."""
        try:
            self.corrupt_path.unlink(missing_ok=True)
            self.path.replace(self.corrupt_path)
            log.error("moved the unreadable save to %s", self.corrupt_path)
        except OSError as exc:
            log.error("could not move the unreadable save aside: %s", exc)
        for info in self.list_snapshots():
            try:
                state = self.read_snapshot(info.id)
            except (OSError, ValueError):
                continue
            sanitize(state)
            migrate_profiles(state)
            log.warning("recovered the save from snapshot %s", info.id)
            self.state = state
            self.save()
            return state
        return SaveState()

    def save(self) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        tmp = self.path.with_suffix(".tmp")
        try:
            tmp.write_text(self.state.model_dump_json())
            os.replace(tmp, self.path)
        except OSError as exc:
            log.error("could not write save to %s: %s", self.path, exc)
            tmp.unlink(missing_ok=True)

    def replace(self, state: SaveState) -> None:
        self.state = state
        self.save()

    # -- snapshots ---------------------------------------------------------

    def list_snapshots(self) -> list[SnapshotInfo]:
        out: list[SnapshotInfo] = []
        try:
            names = os.listdir(self.snapshot_dir)
        except OSError:
            return []
        for name in names:
            if not (name.startswith(SNAPSHOT_PREFIX) and name.endswith(".json")):
                continue
            path = self.snapshot_dir / name
            try:
                state = parse_save(json.loads(path.read_text()))
            except (OSError, ValueError):
                continue
            out.append(
                SnapshotInfo(
                    id=name,
                    created_at=_snapshot_date(path),
                    dex_count=len(state.dex),
                    lifetime_tokens=state.used_since_install,
                    current_species_id=state.active.current_id if state.active else None,
                    current_is_shiny=state.active.current_is_shiny if state.active else False,
                    current_form=state.active.form if state.active else None,
                )
            )
        out.sort(key=lambda s: (s.created_at, s.id), reverse=True)
        return out

    def read_snapshot(self, snapshot_id: str) -> SaveState:
        if snapshot_id not in {s.id for s in self.list_snapshots()}:
            raise ValueError("no such snapshot")
        return parse_save(json.loads((self.snapshot_dir / snapshot_id).read_text()))

    def create_snapshot(self, now: datetime | None = None) -> SnapshotInfo:
        now = now or datetime.now().astimezone()
        self.snapshot_dir.mkdir(parents=True, exist_ok=True)
        stem = SNAPSHOT_PREFIX + now.strftime("%Y-%m-%d-%H%M%S")
        path = self.snapshot_dir / f"{stem}.json"
        n = 1
        while path.exists():
            path = self.snapshot_dir / f"{stem}-{n}.json"
            n += 1
        tmp = path.with_suffix(".tmp")
        tmp.write_text(self.state.model_dump_json())
        os.replace(tmp, path)
        os.utime(path, (now.timestamp(), now.timestamp()))
        infos = self.list_snapshots()
        for stale in infos[MAX_SNAPSHOTS:]:
            (self.snapshot_dir / stale.id).unlink(missing_ok=True)
        return next((s for s in infos if s.id == path.name), infos[0])

    def auto_snapshot(self, now: datetime | None = None) -> bool:
        """Take a snapshot every 12 hours, once there is something worth keeping."""
        s = self.state
        if s.used_since_install <= 0 and not s.dex and s.active is None:
            return False
        now = now or datetime.now().astimezone()
        newest = self.list_snapshots()[:1]
        if newest and (now - newest[0].created_at).total_seconds() < AUTO_SNAPSHOT_INTERVAL:
            return False
        try:
            self.create_snapshot(now)
        except OSError as exc:
            log.warning("automatic snapshot failed: %s", exc)
            return False
        return True


def _snapshot_date(path: Path) -> datetime:
    m = _STAMP.match(path.name)
    if m:
        try:
            return datetime.strptime(m.group(1), "%Y-%m-%d-%H%M%S").astimezone()
        except ValueError:
            pass
    try:
        return datetime.fromtimestamp(path.stat().st_mtime).astimezone()
    except OSError:
        return datetime.now().astimezone()


TREND_WINDOWS = ("7d", "14d", "21d", "month")
ACTIVITY_VIEWS = ("monthlyBars", "recentHeatmap")


class Preferences(BaseModel):
    """Per-install settings. Kept out of the save so an import never changes them."""

    growth_difficulty: float = B.DEFAULT_DIFFICULTY
    shop_difficulty: float = B.DEFAULT_DIFFICULTY
    limit_display: str = "used"  # "used" | "remaining"
    # The daily bar chart's window, and whether the activity row shows bars or the grid.
    daily_trend_window: str = "14d"
    activity_view: str = "monthlyBars"
    # Growth % in the top bar and the browser tab title (upstream's menu bar item).
    growth_in_title: bool = False
    # Always show the companion from behind, not only while it sulks.
    always_faces_back: bool = False
    # Chiptune sounds during the hatch, evolution, graduation and farewell sequences.
    celebration_sounds: bool = True
    # Generations eggs hatch from, by region key. Gen 6–9 are opt-in.
    hatch_regions: list[str] = Field(
        default_factory=lambda: [r.key for r in dex_progress.DEFAULT_HATCH_REGIONS]
    )

    @field_validator("hatch_regions", mode="before")
    @classmethod
    def _lenient_hatch_regions(cls, v: Any) -> list[str]:
        keys = v if isinstance(v, list) else []
        return [r.key for r in dex_progress.hatch_regions(k for k in keys if isinstance(k, str))]


class PreferenceStore:
    def __init__(self, path: Path) -> None:
        self.path = path
        self.prefs = Preferences()
        try:
            raw = json.loads(path.read_text())
            self.prefs = Preferences.model_validate(raw)
        except FileNotFoundError:
            pass
        except (OSError, ValueError) as exc:
            log.warning("ignoring unreadable preferences %s: %s", path, exc)
        # Clamped on read: hand edits can put 0, negatives or NaN here.
        self.prefs.growth_difficulty = B.clamp_difficulty(self.prefs.growth_difficulty)
        self.prefs.shop_difficulty = B.clamp_difficulty(self.prefs.shop_difficulty)
        if self.prefs.limit_display not in ("used", "remaining"):
            self.prefs.limit_display = "used"
        if self.prefs.daily_trend_window not in TREND_WINDOWS:
            self.prefs.daily_trend_window = "14d"
        if self.prefs.activity_view not in ACTIVITY_VIEWS:
            self.prefs.activity_view = "monthlyBars"

    def save(self) -> None:
        try:
            self.path.parent.mkdir(parents=True, exist_ok=True)
            tmp = self.path.with_suffix(".tmp")
            tmp.write_text(self.prefs.model_dump_json(indent=2))
            os.replace(tmp, self.path)
        except OSError as exc:
            log.warning("could not save preferences: %s", exc)
