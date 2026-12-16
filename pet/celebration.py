"""Celebration sequences on the pet (upstream #496), in a reduced form.

The same queue as the web UI: every new event joins it, the pet holds the look before the
next reveal, and the callout naming the result waits for that reveal. Each kind plays a
short cairo version inside the pet window: no light outside it, no pixel grid, no sound.
Every timeline is a pure function of elapsed seconds, in box fractions with y up.
"""

from __future__ import annotations

import math
from collections.abc import Mapping
from dataclasses import dataclass, replace

QUEUE_CAP = 6
DITTO_SPECIES_ID = 132
KINDS = ("hatch", "evolve", "graduate", "ditto_reveal", "release")

RGB = tuple[float, float, float]
WHITE: RGB = (1.0, 1.0, 1.0)
# The rarity badge colours; common is blue-grey, as the web UI's light.
TINT: dict[str, RGB] = {
    "common": (0.55, 0.62, 0.76),
    "uncommon": (0.239, 0.863, 0.518),
    "rare": (0.298, 0.616, 1.0),
    "legendary": (0.961, 0.718, 0.239),
}
EVOLUTION_TINT: RGB = (0.42, 0.72, 1.0)
DITTO_TINT: RGB = (0.8, 0.45, 0.95)


@dataclass(frozen=True)
class Look:
    """A species as drawn, or the egg when `species_id` is None."""

    species_id: int | None
    shiny: bool = False
    form: str | None = None


EGG = Look(None)


@dataclass(frozen=True)
class Item:
    key: str
    kind: str
    # The tier the egg shows, the disguise's for a Ditto reveal, else the individual's.
    rarity: str
    before: Look
    after: Look
    # The concealed caption: the old stage's or the disguise's name.
    before_name: str | None
    # The callout: at the reveal, at once for a graduation, never for a farewell.
    text: str | None


@dataclass(frozen=True)
class Concealment:
    """What the pet's hover callout says instead of the result: None is the egg."""

    name: str | None
    rarity: str | None = None


def _int(value: object) -> int | None:
    return value if isinstance(value, int) and not isinstance(value, bool) else None


def _str(value: object) -> str | None:
    return value if isinstance(value, str) and value else None


def event_key(event: Mapping[str, object]) -> str:
    """An event's identity across polls; `at` keeps a backend restart's new seq 1 apart."""
    return f"{event.get('seq')}@{event.get('at')}"


def fresh_events(
    events: object, seen: set[str] | None
) -> tuple[set[str], list[Mapping[str, object]]]:
    """The feed's keys, and its events not in `seen`, oldest first.

    With no `seen` yet (the first poll) nothing is news.
    """
    feed = [
        e
        for e in (events if isinstance(events, list) else [])
        if isinstance(e, dict) and _int(e.get("seq")) is not None
    ]
    feed.sort(key=lambda e: e["seq"])
    keys = {event_key(e) for e in feed}
    if seen is None:
        return keys, []
    return keys, [e for e in feed if event_key(e) not in seen]


def item_of(event: Mapping[str, object]) -> Item | None:
    kind = event.get("kind")
    if kind not in KINDS:
        return None
    rarity = _str(event.get("rarity")) or "common"
    species = _int(event.get("species_id"))
    shiny = event.get("shiny") is True
    form = _str(event.get("form"))
    text = _str(event.get("text"))
    key = event_key(event)
    if kind == "hatch":
        if species is None:
            return None
        return Item(key, "hatch", rarity, EGG, Look(species, shiny, form), None, text)
    if kind in ("evolve", "ditto_reveal"):
        source = _int(event.get("from_species_id"))
        if source is None:
            return None
        if kind == "evolve":
            if species is None:
                return None
            before = Look(source, event.get("from_shiny") is True, _str(event.get("from_form")))
            after = Look(species, shiny, form)
            name = _str(event.get("from_name"))
        else:
            # A disguise never shows its shininess.
            before = Look(source, False, _str(event.get("from_form")))
            after = Look(species or DITTO_SPECIES_ID, shiny)
            name = _str(event.get("from_name")) or _str(event.get("disguise_name"))
        return Item(key, str(kind), rarity, before, after, name, text)
    if species is None:
        return None
    return Item(key, str(kind), rarity, Look(species, shiny, form), EGG, None, text)


class CelebrationQueue:
    """Waiting sequences, oldest first. Past the cap the oldest are dropped."""

    def __init__(self) -> None:
        self.items: list[Item] = []

    def feed(self, item: Item) -> None:
        if item.kind == "release":
            self._release(item)
        else:
            self._push(item)

    def _push(self, item: Item) -> None:
        self.items = [*self.items, item][-QUEUE_CAP:]

    def _release(self, item: Item) -> None:
        """A shop egg replaced the Pokémon: its unseen items go, and it says goodbye with
        the look last seen. One only ever seen as an egg leaves without a farewell."""
        last_end = max(
            (i for i, c in enumerate(self.items) if c.kind in ("graduate", "release")), default=-1
        )
        dropped = self.items[last_end + 1 :]
        self.items = self.items[: last_end + 1]
        seen = dropped[0].before if dropped else item.before
        if seen != EGG:
            self._push(replace(item, before=seen))

    def remove(self, key: str) -> None:
        self.items = [c for c in self.items if c.key != key]

    def has(self, key: str) -> bool:
        return any(c.key == key for c in self.items)

    def clear(self) -> None:
        self.items = []

    @property
    def front(self) -> Item | None:
        return self.items[0] if self.items else None

    def concealment(self) -> Concealment | None:
        """The first item that would name its result decides."""
        for c in self.items:
            if c.kind == "hatch":
                return Concealment(None)
            if c.kind in ("evolve", "ditto_reveal"):
                return Concealment(c.before_name or "", c.rarity)
        return None

    def idle_look(self, current: Look) -> Look:
        return self.items[0].before if self.items else current


# ---------------------------------------------------------------------- timelines


def clamp01(x: float) -> float:
    return min(1.0, max(0.0, x))


def smoothstep(a: float, b: float, x: float) -> float:
    if not b > a:
        return 1.0 if x >= b else 0.0
    t = clamp01((x - a) / (b - a))
    return t * t * (3 - 2 * t)


def spring_pop(t: float) -> float:
    """A damped spring from 0.6 to 1."""
    return 1 - 0.4 * math.exp(-5.5 * t) * math.cos(10 * t) if t > 0 else 0.6


def _fade(peak: float, at: float, length: float, t: float) -> float:
    """Rises over 0.15 s to `peak` at `at`, then fades over `length`."""
    if t < at:
        return peak * smoothstep(at - 0.15, at, t)
    return peak * (1 - clamp01((t - at) / length)) ** 2


@dataclass(frozen=True)
class HatchProfile:
    reveal: float
    wobbles: int
    degrees: float
    pause_before_last: float
    glow: float


HATCH: dict[str, HatchProfile] = {
    "common": HatchProfile(1.1, 1, 8, 0.0, 0.0),
    "uncommon": HatchProfile(1.6, 2, 10, 0.0, 0.5),
    "rare": HatchProfile(2.3, 3, 13, 0.0, 0.8),
    "legendary": HatchProfile(3.1, 4, 16, 0.55, 1.0),
}
WOBBLE_LENGTH = 0.36
REDUCED_REVEAL = 0.55
REDUCED_TAIL = 0.5
EVOLUTION_REVEAL = 2.55
WHITEN = (0.35, 0.85)
ALTERNATE_END = 2.35
SWAP_CYCLES = 4.5
GRADUATION = 3.5
RELEASE = 3.3
DITTO_REVEAL = 0.18


def hatch_profile(rarity: str) -> HatchProfile:
    return HATCH.get(rarity, HATCH["common"])


def wobble_starts(p: HatchProfile) -> list[float]:
    window = max(0.0, p.reveal - 0.25 - 0.15 - WOBBLE_LENGTH - p.pause_before_last)
    spacing = window / (p.wobbles - 1) if p.wobbles > 1 else 0.0
    return [
        0.15 + i * spacing + (p.pause_before_last if i == p.wobbles - 1 and i > 0 else 0.0)
        for i in range(p.wobbles)
    ]


def reveal_at(item: Item, reduce: bool) -> float:
    """When the item leaves the queue: at its reveal, or at its end without one."""
    if item.kind == "hatch":
        return REDUCED_REVEAL if reduce else hatch_profile(item.rarity).reveal
    if item.kind == "evolve":
        return REDUCED_REVEAL if reduce else EVOLUTION_REVEAL
    if item.kind == "ditto_reveal":
        return DITTO_REVEAL
    return duration(item, reduce)


def duration(item: Item, reduce: bool) -> float:
    if item.kind == "graduate":
        return 1.1 if reduce else GRADUATION
    if item.kind == "release":
        return 1.2 if reduce else RELEASE
    if item.kind == "ditto_reveal":
        return DITTO_REVEAL + (REDUCED_TAIL if reduce else 0.85)
    tail = REDUCED_TAIL if reduce else (1.0 if item.kind == "hatch" else 0.65)
    return reveal_at(item, reduce) + tail


@dataclass(frozen=True)
class Ball:
    lift: float  # bottom above the ground line
    open: float
    tilt: float  # degrees
    alpha: float
    button: float  # red glow of the button while it wobbles


@dataclass(frozen=True)
class Frame:
    """One moment: an optional sprite, an optional egg, light behind them, a ball, a heart."""

    look: Look | None = None
    scale: float = 1.0  # about the feet
    flip: float = 1.0  # horizontal scale: below 0 it has turned around
    lift: float = 0.0
    alpha: float = 1.0
    white: float = 0.0
    red: float = 0.0
    egg: float = 0.0  # the egg's opacity
    egg_tilt: float = 0.0  # degrees, about its base
    egg_white: float = 0.0
    egg_lift: float = 0.0
    glow: float = 0.0
    tint: RGB = WHITE
    ball: Ball | None = None
    heart: float = 0.0  # its rise, 0..1


def frame(item: Item, t: float, reduce: bool) -> Frame:
    if item.kind == "hatch":
        return _hatch(item, t, reduce)
    if item.kind == "evolve":
        return _evolve(item, t, reduce)
    if item.kind == "graduate":
        return _graduate(item, t, reduce)
    if item.kind == "release":
        return _release_frame(item, t, reduce)
    return _ditto(item, t, reduce)


def _hatch(item: Item, t: float, reduce: bool) -> Frame:
    p = hatch_profile(item.rarity)
    reveal = reveal_at(item, reduce)
    tint = TINT.get(item.rarity, TINT["common"])
    flash = _fade(1.0, reveal, REDUCED_TAIL if reduce else 0.35, t)
    if t < reveal:
        if reduce:
            return Frame(egg=1, egg_white=0.5 * smoothstep(0, reveal, t), glow=flash, tint=tint)
        tilt = 0.0
        for i, start in enumerate(wobble_starts(p)):
            if start <= t <= start + WOBBLE_LENGTH:
                u = (t - start) / WOBBLE_LENGTH
                amp = p.degrees * (0.6 + 0.4 * (i + 1) / p.wobbles)
                tilt = amp * math.sin(u * 3 * math.pi) * (1 - 0.5 * u)
        heat = smoothstep(reveal - 0.37, reveal, t) ** 1.3
        glow = p.glow * smoothstep(wobble_starts(p)[0], reveal, t) ** 1.4
        return Frame(egg=1, egg_tilt=tilt, egg_white=heat, glow=max(glow, flash), tint=tint)
    since = t - reveal
    return Frame(
        look=item.after,
        scale=1.0 if reduce else spring_pop(since),
        white=1 - smoothstep(0.03, 0.3, since),
        glow=flash,
        tint=tint,
    )


def _swaps(t: float) -> float:
    """Silhouette swaps so far: 1 Hz at first, speeding up linearly."""
    start, end = WHITEN[1], ALTERNATE_END
    span = end - start
    tau = min(max(0.0, t - start), span)
    end_frequency = 2 * SWAP_CYCLES / span - 1
    return tau + (end_frequency - 1) * tau * tau / (2 * span)


def _evolve(item: Item, t: float, reduce: bool) -> Frame:
    reveal = reveal_at(item, reduce)
    flash = _fade(0.9, reveal, REDUCED_TAIL if reduce else 0.55, t)
    if reduce:
        look = item.before if t < reveal else item.after
        return Frame(look=look, white=flash, glow=flash, tint=EVOLUTION_TINT)
    if t >= reveal:
        since = t - reveal
        white = 1 - smoothstep(0, 0.3, since)
        return Frame(
            look=item.after, scale=spring_pop(since), white=white, glow=flash, tint=EVOLUTION_TINT
        )
    mix = 1.0 if t >= ALTERNATE_END else (1 - math.cos(2 * math.pi * _swaps(t))) / 2
    breathe = 1.0
    if WHITEN[1] <= t < ALTERNATE_END:
        breathe = 0.8 + 0.2 * abs(math.cos(2 * math.pi * _swaps(t)))
    return Frame(
        look=item.after if mix >= 0.5 else item.before,
        scale=breathe,
        white=smoothstep(*WHITEN, t),
        glow=max(flash, 0.6 * smoothstep(ALTERNATE_END - 0.4, reveal, t)),
        tint=EVOLUTION_TINT,
    )


HOVER = 0.55  # the open ball's height above the ground, in boxes: inside the window


def _graduate(item: Item, t: float, reduce: bool) -> Frame:
    if reduce:
        red = smoothstep(0.2, 0.5, t)
        ball = Ball(0.0, 0.0, 0.0, smoothstep(0, 0.2, t) * (1 - smoothstep(0.8, 1.1, t)), 0.0)
        return Frame(
            look=item.before,
            red=red,
            white=0.4 * red,
            alpha=1 - smoothstep(0.2, 0.7, t),
            egg=smoothstep(0.8, 1.1, t),
            ball=ball,
        )
    if t < 0.3:
        lift = HOVER + 0.6 * (1 - t / 0.3) ** 2
    elif t < 1.3:
        lift = HOVER
    elif t < 1.48:
        lift = HOVER * (1 - ((t - 1.3) / 0.18) ** 2)
    else:
        lift = 0.0
    tilt = button = 0.0
    for start in (1.8, 2.15, 2.5):
        if start <= t <= start + 0.22:
            u = (t - start) / 0.22
            tilt = 18 * math.sin(u * 2 * math.pi) * (1 - 0.3 * u)
            button = math.sin(u * math.pi)
    ball = Ball(
        lift=lift,
        open=clamp01((t - 0.3) / 0.14) * (1 - smoothstep(1.18, 1.28, t)),
        tilt=tilt,
        alpha=smoothstep(0, 0.05, t) * (1 - smoothstep(3.15, 3.45, t)),
        button=button,
    )
    pull = clamp01((t - 0.72) / 0.48)
    pull = pull**3 * 0.7 + pull * 0.3
    return Frame(
        look=item.before if t < 1.2 else None,
        scale=1 - 0.95 * pull,
        lift=pull * HOVER,
        white=smoothstep(0.32, 0.45, t) * (1 - 0.45 * smoothstep(0.5, 0.7, t)),
        red=smoothstep(0.5, 0.72, t),
        egg=smoothstep(3.2, 3.45, t),
        glow=0.5 * (1 - clamp01((t - 2.8) / 0.4)) if t >= 2.8 else 0.0,
        tint=(1.0, 0.78, 0.2),
        ball=ball,
    )


def _release_frame(item: Item, t: float, reduce: bool) -> Frame:
    if reduce:
        return Frame(
            look=item.before,
            alpha=1 - smoothstep(0.3, 0.8, t),
            heart=smoothstep(0, 0.6, t) if t < 0.8 else 0.0,
            egg=smoothstep(0.8, 1.1, t),
        )
    lift = 0.0
    for k, start in enumerate((0.05, 0.4)):
        u = (t - start) / 0.3
        if 0 <= u <= 1:
            lift = (0.11 if k == 0 else 0.08) * math.sin(math.pi * u)
    turn = clamp01((t - 0.82) / 0.22)
    walk = clamp01((t - 1.08) / (2.45 - 1.08))
    egg_lift = 0.0
    if 2.6 <= t < 2.9:
        egg_lift = 0.6 * (1 - ((t - 2.6) / 0.3) ** 2)
    return Frame(
        look=item.before if t < 2.6 else None,
        flip=math.cos(math.pi * turn) if t >= 0.82 else 1.0,
        lift=lift + 0.3 * walk,
        scale=1 - 0.74 * walk,
        alpha=1 - smoothstep(2.25, 2.6, t),
        heart=clamp01(t - 0.05) if 0.05 <= t < 1.05 else 0.0,
        egg=smoothstep(2.6, 2.68, t),
        egg_lift=egg_lift,
    )


def _ditto(item: Item, t: float, reduce: bool) -> Frame:
    flash = _fade(0.9, DITTO_REVEAL, REDUCED_TAIL if reduce else 0.6, t)
    if t < DITTO_REVEAL:
        return Frame(look=item.before, white=flash, glow=flash, tint=DITTO_TINT)
    scale = 1.0 if reduce else spring_pop(t - DITTO_REVEAL)
    return Frame(look=item.after, scale=scale, white=flash, glow=flash, tint=DITTO_TINT)
