"""LAN battle shapes: what a team is built from, the instance-to-instance protocol, the UI view.

The host treats everything a guest sends as untrusted: the models below clamp and cap it before
the simulator bridge clamps it again.
"""

from __future__ import annotations

import ipaddress
import re
from typing import Literal
from urllib.parse import urlsplit

from pydantic import BaseModel, Field, field_validator

from . import forms
from .balance import ANIMATED_SPECIES_MAX
from .pokeapi import resolve_name
from .state import DexEntry, SaveState

# Not wire-compatible with the macOS app: its TCP protocol is version 2.
PROTOCOL_VERSION = 1
TEAM_SIZE = 3
MAX_NAME = 24
MAX_CHAT = 200
MAX_REASON = 200
MAX_LOG_LINES = 300
DEFAULT_PORT = 8420
DEFAULT_PLAYER = "Trainer"
IV_KEYS = ("hp", "atk", "def", "spa", "spd", "spe")

_CHOICE = re.compile(r"(move|switch) [1-6]")
_HOST = re.compile(r"[A-Za-z0-9.\-:]+")


def _clip(value: object, limit: int) -> str:
    return value[:limit] if isinstance(value, str) else ""


def _clamp(value: object, lo: int, hi: int) -> int:
    if isinstance(value, bool) or not isinstance(value, int | float):
        return lo
    try:
        return min(hi, max(lo, int(value)))
    except (OverflowError, ValueError):
        return lo


class BattleTeamMember(BaseModel):
    """One Pokémon as it enters a battle; also what a guest sends, so every field is clamped."""

    dex: int
    name: str = ""
    level: int = 5
    # "M" / "F" / "N" / "" (unknown: the simulator rolls one).
    gender: str = ""
    shiny: bool = False
    nature: str = ""
    ability: str = ""
    moves: list[str] = Field(default_factory=list)
    ivs: dict[str, int] = Field(default_factory=dict)
    # The resolved form id: cosmetic, echoed back in snapshots to pick the sprite.
    sprite: str = ""

    @field_validator("dex", mode="before")
    @classmethod
    def _dex(cls, v: object) -> int:
        return _clamp(v, 0, 100_000)

    @field_validator("name", mode="before")
    @classmethod
    def _name(cls, v: object) -> str:
        return _clip(v, MAX_NAME)

    @field_validator("level", mode="before")
    @classmethod
    def _level(cls, v: object) -> int:
        return _clamp(v, 1, 100)

    @field_validator("gender", mode="before")
    @classmethod
    def _gender(cls, v: object) -> str:
        return v if v in ("M", "F", "N") else ""

    @field_validator("shiny", mode="before")
    @classmethod
    def _shiny(cls, v: object) -> bool:
        return v is True

    @field_validator("nature", mode="before")
    @classmethod
    def _nature(cls, v: object) -> str:
        return _clip(v, 20)

    @field_validator("ability", mode="before")
    @classmethod
    def _ability(cls, v: object) -> str:
        return _clip(v, 40)

    @field_validator("moves", mode="before")
    @classmethod
    def _moves(cls, v: object) -> list[str]:
        moves = v[:4] if isinstance(v, list) else []
        return [m[:40] for m in moves if isinstance(m, str) and m]

    @field_validator("ivs", mode="before")
    @classmethod
    def _ivs(cls, v: object) -> dict[str, int]:
        raw = v if isinstance(v, dict) else {}
        return {k: _clamp(raw.get(k), 0, 31) for k in IV_KEYS}

    @field_validator("sprite", mode="before")
    @classmethod
    def _sprite(cls, v: object) -> str:
        return _clip(v, 40)


class BattlePlayer(BaseModel):
    name: str
    team: list[BattleTeamMember]

    @field_validator("name", mode="before")
    @classmethod
    def _name(cls, v: object) -> str:
        return clean_name(v) or DEFAULT_PLAYER

    @field_validator("team", mode="before")
    @classmethod
    def _team(cls, v: object) -> list[object]:
        return v[:TEAM_SIZE] if isinstance(v, list) else []


# -- snapshots (produced by battle-bridge.js; a guest receives its own from the host) --------


class SnapshotMon(BaseModel):
    name: str
    species: str
    dex: int
    sprite: str = ""
    shiny: bool = False
    level: int
    # Exact for the viewer's own team; a 0...100 percentage for the opponent.
    hp: int
    maxhp: int
    status: str = ""
    fainted: bool
    active: bool
    types: list[str] | None = None
    # Only for a Pokémon on the field. Multipliers by attacking type against it (`defense`) and
    # by defending type for each of its own types (`offense`); x1 entries are left out.
    defense: dict[str, float] | None = None
    offense: dict[str, dict[str, float]] | None = None


class SnapshotSide(BaseModel):
    name: str
    team: list[SnapshotMon]
    # Opponent only: Pokémon still able to fight, including ones not yet revealed.
    left: int | None = None


class SnapshotMove(BaseModel):
    slot: int
    name: str
    type: str
    pp: int
    maxpp: int
    disabled: bool
    category: str | None = None
    power: int | None = None
    # 0 = never misses.
    accuracy: int | None = None
    priority: int | None = None
    desc: str | None = None
    # Type multiplier against the opponent on the field; absent for status moves.
    effect: float | None = None


class SnapshotRequest(BaseModel):
    # "move" (pick a move or switch), "switch" (forced replacement) or "wait".
    kind: Literal["move", "switch", "wait"]
    moves: list[SnapshotMove] | None = None
    # 1-based team slots that may switch in.
    switches: list[int] | None = None


class BattleSnapshot(BaseModel):
    """What one side is allowed to see after the simulator advanced."""

    turn: int
    ended: bool
    winner: Literal["", "me", "foe", "tie"]
    # New log lines since the previous snapshot, phrased for this viewer.
    log: list[str]
    me: SnapshotSide
    foe: SnapshotSide
    request: SnapshotRequest


# -- instance to instance -------------------------------------------------------------------


class PeerHello(BaseModel):
    version: int
    player: BattlePlayer


class PeerHelloReply(BaseModel):
    version: int
    token: str
    name: str


class PeerEvent(BaseModel):
    seq: int
    kind: Literal["snapshot", "rejected", "chat"]
    snapshot: BattleSnapshot | None = None
    text: str | None = None


class PeerEvents(BaseModel):
    events: list[PeerEvent]


class PeerChoice(BaseModel):
    choice: str


class PeerChat(BaseModel):
    text: str


# -- browser ---------------------------------------------------------------------------------


Phase = Literal["idle", "lobby", "challenging", "incoming", "battle"]
Notice = Literal["declined", "disconnected", "engine_failed", "unreachable", "incompatible"]


class BattleLine(BaseModel):
    text: str
    # Set for chat messages.
    author: str | None = None


class BattleStateView(BaseModel):
    phase: Phase
    role: Literal["host", "guest"] | None
    # Who is being challenged, or who challenges.
    opponent: str | None
    player: str | None
    notice: Notice | None
    # The simulator's explanation of why the last choice was refused.
    rejection: str | None
    snapshot: BattleSnapshot | None
    log: list[BattleLine]
    # What the other player types to challenge this instance.
    addresses: list[str]
    node_available: bool


class RosterEntryView(BaseModel):
    id: str
    species_id: int
    name: str
    level: int
    is_shiny: bool
    form: str | None
    types: list[str]


class RosterView(BaseModel):
    entries: list[RosterEntryView]
    # Species whose details (types, moves) are still being fetched.
    loading: int


class TeamRequest(BaseModel):
    name: str = ""
    entry_ids: list[str]


class ChallengeRequest(BaseModel):
    address: str


class ChoiceRequest(BaseModel):
    choice: str


class ChatRequest(BaseModel):
    text: str


# -- rules -----------------------------------------------------------------------------------


def clean_name(value: object) -> str:
    return " ".join(_clip(value, 200).split())[:MAX_NAME]


def clean_chat(value: object) -> str:
    return _clip(value, 10 * MAX_CHAT).strip()[:MAX_CHAT]


def is_choice(value: str) -> bool:
    return _CHOICE.fullmatch(value) is not None


def eligible(state: SaveState) -> list[DexEntry]:
    """Pokédex entries that can battle: kept, with a profile, and known to Gen 5 rules."""
    entries = [
        e
        for e in state.dex
        if e.profile is not None and not e.is_released and e.final_id <= ANIMATED_SPECIES_MAX
    ]
    return sorted(
        entries, key=lambda e: (e.final_id, e.caught_at.isoformat() if e.caught_at else "")
    )


def entry_name(entry: DexEntry, lang: str) -> str:
    form = forms.resolve_line(entry.base_id, entry.form)
    name = resolve_name(entry.names.get(str(entry.final_id)) or {}, lang, entry.final_id)
    return forms.display_name(name, entry.final_id, form)


def team_member(entry: DexEntry, name: str) -> BattleTeamMember:
    profile = entry.profile
    gender = {"male": "M", "female": "F", "genderless": "N"}.get(
        (profile.gender if profile else None) or "", ""
    )
    ivs = profile.ivs if profile else None
    return BattleTeamMember(
        dex=entry.final_id,
        name=name,
        level=profile.level if profile else 5,
        gender=gender,
        shiny=entry.is_shiny,
        nature=entry.nature or "",
        ability=(profile.ability_name if profile else None) or "",
        moves=[m.name for m in profile.moves] if profile else [],
        ivs={
            "hp": ivs.hp if ivs else 0,
            "atk": ivs.attack if ivs else 0,
            "def": ivs.defense if ivs else 0,
            "spa": ivs.special_attack if ivs else 0,
            "spd": ivs.special_defense if ivs else 0,
            "spe": ivs.speed if ivs else 0,
        },
        sprite=forms.resolve(entry.final_id, entry.form) or "",
    )


def pick_team(state: SaveState, entry_ids: list[str]) -> list[DexEntry]:
    """The picked entries in battle order; raises ValueError for anything not allowed."""
    if not 1 <= len(entry_ids) <= TEAM_SIZE:
        raise ValueError(f"pick 1 to {TEAM_SIZE} Pokémon")
    if len(set(entry_ids)) != len(entry_ids):
        raise ValueError("a Pokémon can only be picked once")
    by_id = {e.id: e for e in eligible(state)}
    missing = [i for i in entry_ids if i not in by_id]
    if missing:
        raise ValueError("that Pokémon cannot battle")
    return [by_id[i] for i in entry_ids]


def peer_url(text: str) -> str | None:
    """`host`, `host:port` or an http(s) URL → the base URL of that instance, or None."""
    text = text.strip()
    if not text or len(text) > 255 or any(c.isspace() for c in text):
        return None
    has_scheme = "://" in text
    parts = urlsplit(text if has_scheme else f"http://{text}")
    if (
        parts.scheme not in ("http", "https")
        or parts.username is not None
        or parts.password is not None
        or parts.query
        or parts.fragment
        or parts.path not in ("", "/")
        or parts.netloc.endswith(":")
    ):
        return None
    try:
        port = parts.port
    except ValueError:
        return None
    host = parts.hostname
    if not host or not _HOST.fullmatch(host):
        return None
    if port is None and not has_scheme:
        port = DEFAULT_PORT
    netloc = f"[{host}]" if ":" in host else host
    return f"{parts.scheme}://{netloc}" + (f":{port}" if port is not None else "")


def _is_loopback(host: str) -> bool:
    if host == "localhost" or host.endswith(".localhost"):
        return True
    try:
        return ipaddress.ip_address(host).is_loopback
    except ValueError:
        return False


def reachable_addresses(configured: str | None, base_url: str) -> list[str]:
    """What another player types to reach this instance.

    `PTB_BATTLE_ADDRESS` when set; otherwise the address the browser used, unless that is
    loopback (inside Docker this instance cannot see the host's LAN address on its own).
    """
    if configured and configured.strip():
        return [a.strip() for a in configured.split(",") if a.strip()]
    parts = urlsplit(base_url)
    host = parts.hostname
    if not host or _is_loopback(host):
        return []
    try:
        port = parts.port
    except ValueError:
        return []
    if parts.scheme == "http" and port is not None:
        netloc = f"[{host}]" if ":" in host else host
        return [f"{netloc}:{port}"]
    return [f"{parts.scheme}://{parts.netloc}"]
