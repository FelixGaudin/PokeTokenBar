"""Token economy and randomisation constants, ported from the macOS app.

Every threshold here is a balance decision, not an implementation detail — keep the
values in sync with the upstream `PokemonBalance` / `RareCandy` / `Mint` /
`ShinyCharm` / `FreshEgg` enums so saves and progression feel identical.
"""

from __future__ import annotations

import math
from enum import Enum


def round_half_up(x: float) -> int:
    """Swift's `.rounded()` for non-negative values. Python's round() is banker's."""
    return math.floor(x + 0.5)


class Rarity(str, Enum):
    COMMON = "common"
    UNCOMMON = "uncommon"
    RARE = "rare"
    LEGENDARY = "legendary"

    @property
    def sort_rank(self) -> int:
        return {"common": 0, "uncommon": 1, "rare": 2, "legendary": 3}[self.value]

    @property
    def capture_rate_ceiling(self) -> int | None:
        """Highest capture_rate that still counts as this tier or better.

        `None` for legendary: that tier is decided by the is_legendary / is_mythical
        flags, which the base-species index does not carry, so a legendary-only egg
        cannot be expressed as a capture-rate filter (and is not sold).
        """
        return {"rare": 45, "uncommon": 120, "common": 255, "legendary": None}[self.value]

    def includes(self, capture_rate: int) -> bool:
        ceiling = self.capture_rate_ceiling
        return ceiling is not None and capture_rate <= ceiling

    @staticmethod
    def classify(capture_rate: int, is_legendary: bool, is_mythical: bool) -> "Rarity":
        if is_legendary or is_mythical:
            return Rarity.LEGENDARY
        if Rarity.RARE.includes(capture_rate):
            return Rarity.RARE
        if Rarity.UNCOMMON.includes(capture_rate):
            return Rarity.UNCOMMON
        return Rarity.COMMON


# Tokens the egg must absorb before it hatches. Overflow carries into the hatchling.
EGG_HATCH_THRESHOLD = 5_000_000

_GRADUATION_TOTAL = {
    Rarity.COMMON: 750_000_000,
    Rarity.UNCOMMON: 1_875_000_000,
    Rarity.RARE: 3_000_000_000,
    Rarity.LEGENDARY: 6_000_000_000,
}


def graduation_total(rarity: Rarity) -> int:
    return _GRADUATION_TOTAL[rarity]


# A line that has graduated before grows twice as fast on every later hatch.
REPEAT_GROWTH_MULTIPLIER = 2


def phase_threshold(
    rarity: Rarity, total_forms: int, stage_index: int, growth_multiplier: int = 1
) -> int:
    """Tokens needed to leave `stage_index`, at the default difficulty.

    A line with k forms splits its graduation total T so that form i costs
    T*i / (k(k+1)/2) — the sum is exactly T, and each stage costs more than the last.
    Same rarity means the same total regardless of how many stages the line has.
    """
    k = max(1, total_forms)
    i = stage_index + 1
    denom = k * (k + 1) / 2.0
    standard = round_half_up(graduation_total(rarity) * i / denom)
    return max(1, round_half_up(standard / max(1, growth_multiplier)))


# Difficulty: two independent multipliers of the default balance. Growth scales the
# egg and stage thresholds, shop scales prices. Rare Candy XP is never scaled, or it
# would cancel against the thresholds it feeds.
DIFFICULTY_MIN = 0.1
DIFFICULTY_MAX = 2.0
DEFAULT_DIFFICULTY = 1.0


def clamp_difficulty(value: float) -> float:
    if not isinstance(value, (int, float)) or not math.isfinite(value):
        return DEFAULT_DIFFICULTY
    return min(max(float(value), DIFFICULTY_MIN), DIFFICULTY_MAX)


def scaled(base: int, difficulty: float) -> int:
    return round_half_up(base * clamp_difficulty(difficulty))


def collection_weight(weight: int, collected: bool) -> int:
    """Halve the pull of something already owned, without ever reaching zero."""
    return max(1, weight // 2) if collected else max(1, weight)


class ItemKind(str, Enum):
    RARE_CANDY = "rareCandy"
    MINT = "mint"
    SHINY_CHARM = "shinyCharm"
    # One kind per region, so the value stays the inventory key.
    KANTO_INCENSE = "kantoIncense"
    JOHTO_INCENSE = "johtoIncense"
    HOENN_INCENSE = "hoennIncense"
    SINNOH_INCENSE = "sinnohIncense"
    UNOVA_INCENSE = "unovaIncense"

    @property
    def incense_region(self) -> str | None:
        """The region key a Regional Incense biases the next hatch toward."""
        return _INCENSE_REGIONS.get(self.value)

    @staticmethod
    def incense(region: str) -> ItemKind | None:
        return next((k for k in ItemKind if k.incense_region == region), None)

    @property
    def sprite_name(self) -> str | None:
        # PokéAPI has no mint sprite (gen-8 item) — the UI falls back to the emoji.
        # Incenses borrow canon art only; the canon names are never shown.
        return {
            "rareCandy": "rare-candy",
            "mint": None,
            "shinyCharm": "shiny-charm",
            "kantoIncense": "full-incense",
            "johtoIncense": "luck-incense",
            "hoennIncense": "wave-incense",
            "sinnohIncense": "pure-incense",
            "unovaIncense": "rock-incense",
        }[self.value]

    @property
    def emoji(self) -> str:
        if self.incense_region is not None:
            return "🪔"
        return {"rareCandy": "🍬", "mint": "🌿", "shinyCharm": "✨"}[self.value]

    @property
    def is_passive(self) -> bool:
        """Held items apply while owned instead of being consumed; bought once."""
        return self is ItemKind.SHINY_CHARM

    @property
    def shop_price(self) -> int:
        if self.incense_region is not None:
            return INCENSE_PRICE
        return {
            "rareCandy": RARE_CANDY_PRICE,
            "mint": MINT_PRICE,
            "shinyCharm": SHINY_CHARM_PRICE,
        }[self.value]


_INCENSE_REGIONS = {
    "kantoIncense": "kanto",
    "johtoIncense": "johto",
    "hoennIncense": "hoenn",
    "sinnohIncense": "sinnoh",
    "unovaIncense": "unova",
}
INCENSE_REGIONS = tuple(_INCENSE_REGIONS.values())


# Rare candy: XP injected into the active Pokémon. Smaller than the cheapest first
# evolution (common 1-form = 125M) so one candy can never chain two stages.
RARE_CANDY_XP = 100_000_000
# Granted when a weekly limit window fills up (a session window grants 1).
RARE_CANDY_WEEKLY_GRANT = 5
# Priced at 5x its XP value so the free grant is always the better deal.
RARE_CANDY_PRICE = 500_000_000

# Nature re-roll. Purely cosmetic, so the price is a feel value — a fifth of a candy.
MINT_PRICE = 100_000_000

# Permanent luck upgrade, priced at one rare graduation.
SHINY_CHARM_PRICE = 3_000_000_000

# Fresh egg: discards the active Pokémon and re-incubates from zero.
FRESH_EGG_PRICE = 1_000_000_000
# Tiers on sale. No legendary-only egg: that tier cannot be expressed as a
# capture-rate floor, and the top tier is not sold as a guarantee.
FRESH_EGG_SHOP_TIERS: list[Rarity | None] = [None, Rarity.UNCOMMON, Rarity.RARE]
# Guaranteed-tier prices reuse the graduation-total ratios (1 : 2.5 : 4).
_FRESH_EGG_TIER_PRICE = {
    None: FRESH_EGG_PRICE,
    Rarity.UNCOMMON: 2_500_000_000,
    Rarity.RARE: 4_000_000_000,
}


def fresh_egg_price(tier: Rarity | None) -> int:
    return _FRESH_EGG_TIER_PRICE[tier]


# Regional Incense: priced like a plain egg. Rerolling plain eggs until a region comes up
# costs 3.98 (Unova) to 7.93 (Sinnoh) eggs on average; incense plus egg lands 80% of the
# time, so 2.5B expected: cheaper for every region, never trivially so.
INCENSE_PRICE = 1_000_000_000
# A fixed share, not a multiplier, so it means the same for every region and egg grade.
INCENSE_IN_REGION_SHARE_PERCENT = 80


def incense_weights(weights: list[int], in_region: list[bool]) -> list[int] | None:
    """Rescale so in-region candidates hold exactly the incense share of the total.

    Ratios inside each group are kept, so capture rate, the collected half and the egg
    tier still decide the species. None when no candidate is in the region.
    """
    in_total = sum(w for w, inside in zip(weights, in_region, strict=True) if inside)
    out_total = sum(w for w, inside in zip(weights, in_region, strict=True) if not inside)
    if in_total <= 0:
        return None
    if out_total <= 0:
        return list(weights)
    in_scale = INCENSE_IN_REGION_SHARE_PERCENT * out_total
    out_scale = (100 - INCENSE_IN_REGION_SHARE_PERCENT) * in_total
    return [
        w * (in_scale if inside else out_scale)
        for w, inside in zip(weights, in_region, strict=True)
    ]


# After this many hatches in a row from lines already graduated, the next egg is drawn
# only from lines not graduated yet (still capture-rate weighted), when one is left.
REPEAT_HATCH_PITY_THRESHOLD = 5


# Shiny odds. The charm lowers the denominator (1/64 -> 1/48, about +33%).
SHINY_DENOMINATOR = 64
SHINY_DENOMINATOR_WITH_CHARM = 48


def shiny_denominator(charm_owned: bool) -> int:
    return SHINY_DENOMINATOR_WITH_CHARM if charm_owned else SHINY_DENOMINATOR


# Odds of a factor form (Gigantamax) at hatch. Like `collection_weight`, the chance is
# doubled while the line's factor is missing from the collection.
FACTOR_FORM_DENOMINATOR = 8
FACTOR_FORM_DENOMINATOR_COLLECTED = 16

# A hatched companion turns its back after this long without token usage.
SULK_AFTER_IDLE = 3 * 3600

# A common multi-stage hatch has this chance of secretly being a disguised Ditto.
DITTO_DISGUISE_DENOMINATOR = 128
DITTO_SPECIES_ID = 132

# PokéAPI only ships animated Gen-V sprites up to national dex #649.
ANIMATED_SPECIES_MAX = 649
# Gen 1–9; species past the animated range use static sprites.
SUPPORTED_SPECIES_MAX = 1025

NATURES = [
    "hardy", "lonely", "brave", "adamant", "naughty",
    "bold", "docile", "relaxed", "impish", "lax",
    "timid", "hasty", "serious", "jolly", "naive",
    "modest", "mild", "quiet", "bashful", "rash",
    "calm", "gentle", "sassy", "careful", "quirky",
]

NATURE_LABELS = {
    "hardy": "Hardy", "lonely": "Lonely", "brave": "Brave", "adamant": "Adamant",
    "naughty": "Naughty", "bold": "Bold", "docile": "Docile", "relaxed": "Relaxed",
    "impish": "Impish", "lax": "Lax", "timid": "Timid", "hasty": "Hasty",
    "serious": "Serious", "jolly": "Jolly", "naive": "Naive", "modest": "Modest",
    "mild": "Mild", "quiet": "Quiet", "bashful": "Bashful", "rash": "Rash",
    "calm": "Calm", "gentle": "Gentle", "sassy": "Sassy", "careful": "Careful",
    "quirky": "Quirky",
}


def has_animated_sprite(species_id: int) -> bool:
    return 1 <= species_id <= ANIMATED_SPECIES_MAX
