"""Gender-locked evolutions, repeat-hatch pity, hatch generations and Regional Incense."""

import dataclasses
import json
import random
from collections import Counter
from fractions import Fraction

import httpx
import pytest

from app import balance as B
from app import dex_progress as D
from app.balance import ItemKind, Rarity
from app.companion import rest_fallback_ids
from app.pokeapi import (
    BaseSpecies,
    EvoLine,
    EvoNode,
    PokeAPIClient,
    _read_index_snapshot,
    parse_details,
)
from app.profile import MAX_TOKEN_VALUE, PokemonProfile
from app.sprites import SpriteStore
from app.state import MonState, PreferenceStore, SaveState, sanitize

from .test_companion import single_stage_line, three_stage_line
from .test_game_rules import make, slowpoke


def details(species_id: int, gender_rate: int):
    return dataclasses.replace(slowpoke(), species_id=species_id, gender_rate=gender_rate)


def ralts_line() -> EvoLine:
    tree = EvoNode(280, [EvoNode(281, [EvoNode(282), EvoNode(475)])])
    names = {sid: {"en": f"Mon{sid}"} for sid in (280, 281, 282, 475)}
    return EvoLine(280, tree, Rarity.RARE, names)


def combee_line() -> EvoLine:
    return EvoLine(415, EvoNode(415, [EvoNode(416)]), Rarity.UNCOMMON, {415: {"en": "Combee"}})


def eevee_line() -> EvoLine:
    tree = EvoNode(133, [EvoNode(134), EvoNode(700)])
    return EvoLine(133, tree, Rarity.UNCOMMON, {133: {"en": "Eevee"}})


def active(line: EvoLine, path: list[int], plan: list[int], gender: str | None) -> MonState:
    profile = PokemonProfile.generate(7)
    profile.gender = gender
    return MonState(
        base_id=line.base_id,
        current_id=path[-1],
        path_ids=path,
        planned_path_ids=plan,
        stage_index=len(path) - 1,
        rarity=line.rarity,
        total_forms=len(plan),
        profile=profile,
    )


async def hatch(svc) -> None:
    svc.state.active = None
    svc.current_line = None
    svc.state.egg_usage = svc.egg_hatch_threshold
    await svc._hatch()


# ------------------------------------------------------------ #486 gender locks


def test_only_the_locked_gender_can_take_a_locked_branch():
    kirlia = ralts_line().tree.children[0]
    assert [c.species_id for c in kirlia.children_for("female")] == [282]
    assert [c.species_id for c in kirlia.children_for("male")] == [282, 475]
    assert [c.species_id for c in kirlia.children_for(None)] == [282, 475]
    assert combee_line().tree.children_for("male") == []


async def test_a_reloaded_female_kirlia_is_replanned_away_from_gallade(tmp_path):
    svc = make(tmp_path, {280: ralts_line()})
    svc.state.active = active(ralts_line(), [280, 281], [280, 281, 475], "female")
    await svc._ensure_line()
    assert svc.state.active.planned_path_ids == [280, 281, 282]
    assert svc.state.active.path_ids == [280, 281]


async def test_a_realized_gallade_is_never_rewritten(tmp_path):
    svc = make(tmp_path, {280: ralts_line()})
    svc.state.active = active(ralts_line(), [280, 281, 475], [280, 281, 475], "female")
    await svc._ensure_line()
    assert svc.state.active.current_id == 475
    assert svc.state.active.planned_path_ids == [280, 281, 475]


async def test_a_male_combee_graduates_as_combee(tmp_path):
    svc = make(tmp_path, {415: combee_line()})
    svc.state.active = active(combee_line(), [415], [415, 416], "male")
    await svc._ensure_line()
    assert svc.state.active.planned_path_ids == [415]
    assert svc.state.active.total_forms == 1
    svc.state.active.used_at_stage = B.graduation_total(Rarity.UNCOMMON)
    await svc._apply_usage(0)
    assert svc.state.active is None
    assert svc.state.dex[-1].final_id == 415
    assert svc.state.dex[-1].profile.gender == "male"


async def test_a_late_female_roll_replans_the_route(tmp_path):
    # NoDisguiseRNG always picks the second branch: Gallade.
    svc = make(tmp_path, {280: ralts_line()}, index=[BaseSpecies(280, 45)])
    await hatch(svc)
    assert svc.state.active.planned_path_ids == [280, 281, 475]
    assert svc.state.active.profile.gender is None
    svc.poke.details[280] = details(280, gender_rate=8)
    assert svc.enrich_dex(280)
    assert svc.state.active.profile.gender == "female"
    assert svc.state.active.planned_path_ids == [280, 281, 282]


async def test_a_hatch_rolls_the_gender_before_it_can_evolve(tmp_path):
    svc = make(tmp_path, {280: ralts_line()}, index=[BaseSpecies(280, 45)])
    svc.poke.details[280] = details(280, gender_rate=8)
    await hatch(svc)
    assert svc.state.active.profile.gender == "female"
    assert svc.state.active.planned_path_ids == [280, 281, 282]


# ------------------------------------------------------------------ #493 pity


def pity_service(tmp_path, index, lines=None, **kw):
    lines = lines or {e.id: single_stage_line(e.id, Rarity.COMMON) for e in index}
    return make(tmp_path, lines, index=index, **kw)


async def test_the_streak_counts_repeat_hatches_and_resets_on_a_new_line(tmp_path):
    svc = pity_service(tmp_path, [BaseSpecies(1, 255)])
    await hatch(svc)
    assert svc.state.repeat_hatch_streak == 0
    svc.state.collected_finals = ["1:1"]
    await hatch(svc)
    await hatch(svc)
    assert svc.state.repeat_hatch_streak == 2
    svc.state.collected_finals = []
    await hatch(svc)
    assert svc.state.repeat_hatch_streak == 0


async def test_a_hatch_discarded_below_its_tier_leaves_the_streak(tmp_path):
    # The index says rare, the line says common: the tier gate re-rolls.
    svc = make(tmp_path, {1: three_stage_line()}, index=[BaseSpecies(1, 45)])
    svc.state.repeat_hatch_streak = 3
    svc.state.egg_tier = Rarity.RARE
    await hatch(svc)
    assert svc.state.active is None
    assert svc.state.repeat_hatch_streak == 3


async def test_pity_starts_at_exactly_the_threshold(tmp_path):
    svc = pity_service(tmp_path, [BaseSpecies(1, 255), BaseSpecies(2, 3)])
    svc.state.collected_finals = ["1:1"]
    svc.state.repeat_hatch_streak = B.REPEAT_HATCH_PITY_THRESHOLD - 1
    assert (await svc._choose_base()).base_id == 1
    svc.state.repeat_hatch_streak = B.REPEAT_HATCH_PITY_THRESHOLD
    assert (await svc._choose_base()).base_id == 2


async def test_pity_is_still_weighted_by_capture_rate(tmp_path):
    index = [BaseSpecies(1, 255), BaseSpecies(2, 3), BaseSpecies(3, 200)]
    svc = pity_service(tmp_path, index, rng=random.Random(7))
    svc.state.collected_finals = ["1:1"]
    svc.state.repeat_hatch_streak = 9
    rolls = Counter([(await svc._choose_base()).base_id for _ in range(500)])
    assert rolls[1] == 0
    assert rolls[3] > rolls[2] * 10


async def test_pity_with_nothing_left_draws_normally_and_keeps_counting(tmp_path):
    svc = pity_service(tmp_path, [BaseSpecies(1, 255)])
    svc.state.collected_finals = ["1:1"]
    svc.state.repeat_hatch_streak = 7
    await hatch(svc)
    assert svc.state.active.base_id == 1
    assert svc.state.repeat_hatch_streak == 8


async def test_pity_keeps_the_egg_tier(tmp_path):
    index = [BaseSpecies(1, 255), BaseSpecies(2, 45), BaseSpecies(3, 3)]
    svc = pity_service(tmp_path, index)
    svc.state.collected_finals = ["2:2"]
    svc.state.repeat_hatch_streak = 5
    svc.state.egg_tier = Rarity.RARE
    assert (await svc._choose_base()).base_id == 3


async def test_five_repeat_hatches_then_an_uncollected_line(tmp_path):
    svc = pity_service(tmp_path, [BaseSpecies(1, 255), BaseSpecies(50, 3)])
    svc.state.collected_finals = ["1:1"]
    for streak in range(1, 6):
        await hatch(svc)
        assert (svc.state.active.base_id, svc.state.repeat_hatch_streak) == (1, streak)
    await hatch(svc)
    assert svc.state.active.base_id == 50
    assert svc.state.repeat_hatch_streak == 0


def test_the_streak_loads_from_old_saves_and_is_clamped():
    assert SaveState.model_validate({}).repeat_hatch_streak == 0
    assert SaveState.model_validate({"repeat_hatch_streak": "x"}).repeat_hatch_streak == 0
    state = SaveState(repeat_hatch_streak=4)
    assert SaveState.model_validate_json(state.model_dump_json()).repeat_hatch_streak == 4
    for raw, clamped in ((-3, 0), (MAX_TOKEN_VALUE * 2, MAX_TOKEN_VALUE)):
        state.repeat_hatch_streak = raw
        sanitize(state)
        assert state.repeat_hatch_streak == clamped


# ------------------------------------------------------ #506 hatch generations


def test_the_dex_ceiling_never_drops_below_gen_5():
    kalos = D.region_by_key("kalos")
    assert D.dex_ceiling([D.REGIONS[0]]) == 649
    assert D.dex_ceiling([D.REGIONS[0], kalos]) == 721
    assert D.dex_ceiling(D.REGIONS) == B.SUPPORTED_SPECIES_MAX


def test_chips_and_the_national_dex_follow_the_ceiling():
    state = SaveState(active=MonState(base_id=700, current_id=700, path_ids=[700]))
    ceiling = D.state_ceiling(state, D.DEFAULT_HATCH_REGIONS)
    assert ceiling == 721
    chips = D.region_completions(D.owned_species(state), ceiling)
    assert [c.region.key for c in chips][-1] == "kalos"
    assert len(D.region_completions({}, 649)) == 5


def test_the_national_badge_moves_with_the_ceiling():
    every = {i: False for i in range(1, 650)}
    assert "national" in [b.key for b in D.earned_badges(every, 0, 649)]
    assert "national" not in [b.key for b in D.earned_badges(every, 0, 721)]
    badge = D.earned_badges({i: False for i in range(1, 722)}, 0, 721)[-1]
    assert badge.key == "national" and "Gen 1–6" in badge.body


def test_hatch_regions_default_to_gen_1_to_5_and_persist(tmp_path):
    svc = make(tmp_path, {})
    assert svc.hatch_regions == list(D.DEFAULT_HATCH_REGIONS)
    svc.set_hatch_region("kalos", True)
    svc.set_hatch_region("kanto", False)
    reloaded = PreferenceStore(tmp_path / "preferences.json").prefs.hatch_regions
    assert reloaded == ["johto", "hoenn", "sinnoh", "unova", "kalos"]
    (tmp_path / "preferences.json").write_text(json.dumps({"hatch_regions": []}))
    assert PreferenceStore(tmp_path / "preferences.json").prefs.hatch_regions == [
        r.key for r in D.DEFAULT_HATCH_REGIONS
    ]


def test_the_last_selected_region_stays_on(tmp_path):
    svc = make(tmp_path, {})
    for key in ("kanto", "johto", "hoenn", "sinnoh"):
        svc.set_hatch_region(key, False)
    with pytest.raises(ValueError):
        svc.set_hatch_region("unova", False)
    with pytest.raises(ValueError):
        svc.set_hatch_region("orre", True)
    assert [r.key for r in svc.hatch_regions] == ["unova"]


async def test_only_the_selected_generations_hatch(tmp_path):
    index = [BaseSpecies(1, 255), BaseSpecies(650, 45)]
    svc = pity_service(tmp_path, index, rng=random.Random(3))
    assert {(await svc._choose_base()).base_id for _ in range(50)} == {1}
    svc.set_hatch_region("kalos", True)
    svc.set_hatch_region("kanto", False)
    for key in ("johto", "hoenn", "sinnoh", "unova"):
        svc.set_hatch_region(key, False)
    assert {(await svc._choose_base()).base_id for _ in range(50)} == {650}


async def test_an_empty_selection_pool_keeps_the_egg(tmp_path):
    svc = pity_service(tmp_path, [BaseSpecies(1, 255), BaseSpecies(650, 255)])
    svc.state.egg_tier = Rarity.RARE
    svc.set_hatch_region("kalos", True)
    assert await svc._choose_base() is None


async def test_later_generation_evolutions_need_their_generation(tmp_path):
    svc = make(tmp_path, {133: eevee_line()}, index=[BaseSpecies(133, 45)])
    await hatch(svc)
    assert svc.current_line.tree.final_ids == [134]
    svc.set_hatch_region("kalos", True)
    await hatch(svc)
    assert svc.current_line.tree.final_ids == [134, 700]


async def test_a_reload_keeps_a_planned_later_evolution(tmp_path):
    svc = make(tmp_path, {133: eevee_line()})
    svc.state.active = active(eevee_line(), [133], [133, 700], None)
    await svc._ensure_line()
    assert svc.state.active.planned_path_ids == [133, 700]
    assert 700 in svc.current_line.tree.all_ids


async def test_a_reload_replans_inside_the_selected_generations(tmp_path):
    # NoDisguiseRNG would pick the second branch, Sylveon, from the uncapped tree.
    svc = make(tmp_path, {133: eevee_line()})
    svc.state.active = active(eevee_line(), [133], [133], None)
    await svc._ensure_line()
    assert svc.state.active.planned_path_ids == [133, 134]


def test_the_rest_fallback_draws_from_the_selected_generations():
    kanto, kalos = D.REGIONS[0], D.region_by_key("kalos")
    assert rest_fallback_ids(D.DEFAULT_HATCH_REGIONS, None, in_region=False) == list(
        range(1, 650)
    )
    assert rest_fallback_ids([kanto, kalos], None, in_region=False) == [
        *range(1, 152),
        *range(650, 722),
    ]
    assert rest_fallback_ids([kanto, kalos], kanto, in_region=True) == list(range(1, 152))
    assert rest_fallback_ids([kanto, kalos], kanto, in_region=False) == list(range(650, 722))
    assert rest_fallback_ids([kanto], kanto, in_region=False) == list(range(1, 152))


def test_caches_from_the_gen_5_bound_are_refetched(tmp_path):
    lines = tmp_path / "evo-lines.json"
    lines.write_text(json.dumps({"133": eevee_line().to_dict()}))
    assert PokeAPIClient(tmp_path)._lines == {}
    client = PokeAPIClient(tmp_path)
    client._lines[133] = eevee_line()
    client._save_line_cache()
    assert PokeAPIClient(tmp_path)._lines[133].tree.final_ids == [134, 700]

    index = tmp_path / "base-index.json"
    index.write_text(json.dumps({"fetched_at": 1, "entries": [{"id": 1, "capture_rate": 45}]}))
    assert _read_index_snapshot(index) is None


async def test_a_gen_6_species_is_served_as_a_still_sprite(tmp_path):
    store = SpriteStore(tmp_path)
    (tmp_path / "700-s.png").write_bytes(b"still")
    async with httpx.AsyncClient() as client:
        data, media = await store.pokemon(client, 700, animated=True, shiny=False)
    assert (data, media) == (b"still", "image/png")


# ----------------------------------------------------------- #491 Regional Incense


def test_incense_weights_give_the_region_exactly_its_share():
    weights = [10, 30, 60, 5]
    inside = [True, False, False, True]
    biased = B.incense_weights(weights, inside)
    in_total = sum(w for w, i in zip(biased, inside, strict=True) if i)
    assert Fraction(in_total, sum(biased)) == Fraction(B.INCENSE_IN_REGION_SHARE_PERCENT, 100)
    assert biased[0] * 5 == biased[3] * 10 and biased[1] * 60 == biased[2] * 30
    assert B.incense_weights(weights, [False] * 4) is None
    assert B.incense_weights(weights, [True] * 4) == weights


def region_index() -> list[BaseSpecies]:
    firsts = [r.first for r in D.DEFAULT_HATCH_REGIONS]
    return [BaseSpecies(sid + k, 45) for sid in firsts for k in range(3)]


async def test_every_incense_shifts_hatches_toward_its_region(tmp_path):
    for region in D.DEFAULT_HATCH_REGIONS:
        svc = pity_service(tmp_path, region_index(), rng=random.Random(11))
        control = Counter([region.contains((await svc._choose_base()).base_id) for _ in range(400)])
        svc.state.pending_incense = region.key
        rolls = [await svc._choose_base() for _ in range(400)]
        biased = Counter(region.contains(r.base_id) for r in rolls)
        assert all(r.incense == region.key for r in rolls)
        assert 0.72 < biased[True] / 400 < 0.88, region.key
        assert control[True] / 400 < 0.35, region.key


async def test_incense_stacks_with_the_egg_grade(tmp_path):
    index = [BaseSpecies(1, 255), BaseSpecies(2, 45), BaseSpecies(152, 45)]
    svc = pity_service(tmp_path, index, rng=random.Random(5))
    svc.state.egg_tier = Rarity.RARE
    svc.state.pending_incense = "johto"
    rolls = Counter([(await svc._choose_base()).base_id for _ in range(400)])
    assert rolls[1] == 0
    assert 0.72 < rolls[152] / 400 < 0.88


async def test_burning_spends_one_and_only_one_can_burn(tmp_path):
    svc = make(tmp_path, {})
    svc.state.inventory = {"kantoIncense": 2, "johtoIncense": 1}
    assert svc.burn_incense(ItemKind.KANTO_INCENSE) == "Kanto Incense burning"
    assert svc.state.pending_incense == "kanto"
    assert svc.item_count(ItemKind.KANTO_INCENSE) == 1
    with pytest.raises(ValueError, match="Kanto Incense is already burning"):
        svc.burn_incense(ItemKind.JOHTO_INCENSE)
    assert svc.item_count(ItemKind.JOHTO_INCENSE) == 1


def test_burning_needs_stock_an_incense_and_its_region(tmp_path):
    svc = make(tmp_path, {})
    with pytest.raises(ValueError):
        svc.burn_incense(ItemKind.HOENN_INCENSE)
    svc.state.inventory = {"mint": 1, "hoennIncense": 1}
    with pytest.raises(ValueError):
        svc.burn_incense(ItemKind.MINT)
    svc.set_hatch_region("hoenn", False)
    with pytest.raises(ValueError, match="Turn on Hoenn"):
        svc.burn_incense(ItemKind.HOENN_INCENSE)
    assert svc.state.pending_incense is None
    assert svc.item_count(ItemKind.HOENN_INCENSE) == 1


def test_the_burning_incense_keeps_its_region_on(tmp_path):
    svc = make(tmp_path, {})
    svc.state.inventory = {"unovaIncense": 1}
    svc.burn_incense(ItemKind.UNOVA_INCENSE)
    with pytest.raises(ValueError, match="Unova Incense is burning"):
        svc.set_hatch_region("unova", False)
    assert D.region_by_key("unova") in svc.hatch_regions
    svc.set_hatch_region("kanto", False)
    assert D.region_by_key("kanto") not in svc.hatch_regions


async def test_the_hatch_it_biased_spends_the_incense(tmp_path):
    svc = pity_service(tmp_path, [BaseSpecies(1, 255), BaseSpecies(152, 255)])
    svc.state.pending_incense = "johto"
    await hatch(svc)
    assert svc.state.pending_incense is None
    assert not any(e.kind == "incense_kept" for e in svc.recent_events())


async def test_an_empty_region_keeps_the_incense_and_says_so(tmp_path):
    svc = pity_service(tmp_path, [BaseSpecies(1, 255)])
    svc.state.pending_incense = "johto"
    await hatch(svc)
    assert svc.state.active.base_id == 1
    assert svc.state.pending_incense == "johto"
    kept, hatched = svc.recent_events()[-2:]
    assert kept.kind == "incense_kept" and "Johto Incense keeps burning" in kept.text
    assert hatched.kind == "hatch" and svc.event is hatched


async def test_a_grade_that_empties_the_region_keeps_it_for_the_next_egg(tmp_path):
    svc = pity_service(tmp_path, [BaseSpecies(1, 45), BaseSpecies(152, 255)])
    svc.poke.lines[1] = single_stage_line(1, Rarity.RARE)
    svc.state.egg_tier = Rarity.RARE
    svc.state.pending_incense = "johto"
    await hatch(svc)
    assert (svc.state.active.base_id, svc.state.pending_incense) == (1, "johto")
    await hatch(svc)
    assert svc.state.pending_incense is None


async def test_a_grade_gate_reroll_keeps_the_incense(tmp_path):
    svc = make(tmp_path, {152: three_stage_line(152)}, index=[BaseSpecies(152, 45)])
    svc.state.egg_tier = Rarity.RARE
    svc.state.pending_incense = "johto"
    await hatch(svc)
    assert svc.state.active is None
    assert svc.state.pending_incense == "johto"


async def test_pity_outranks_the_incense(tmp_path):
    svc = pity_service(tmp_path, [BaseSpecies(1, 255), BaseSpecies(2, 255), BaseSpecies(152, 3)])
    svc.state.collected_finals = ["152:152"]
    svc.state.repeat_hatch_streak = 5
    svc.state.pending_incense = "johto"
    await hatch(svc)
    assert svc.state.active.base_id in (1, 2)
    assert svc.state.pending_incense == "johto"


def test_the_incense_survives_saves_and_rejects_unknown_regions():
    assert SaveState.model_validate({}).pending_incense is None
    assert SaveState.model_validate({"pending_incense": "orre"}).pending_incense is None
    state = SaveState(pending_incense="unova")
    assert SaveState.model_validate_json(state.model_dump_json()).pending_incense == "unova"


def test_burning_over_an_incubating_egg_discards_the_roll_in_flight(tmp_path):
    svc = make(tmp_path, {})
    svc.state.inventory = {"kantoIncense": 1}
    generation = svc._generation
    svc.burn_incense(ItemKind.KANTO_INCENSE)
    assert svc._generation != generation


def test_incense_items_cost_a_plain_egg_and_borrow_canon_art(tmp_path):
    svc = make(tmp_path, {}, shop=2.0)
    incenses = [k for k in ItemKind if k.incense_region]
    assert [k.incense_region for k in incenses] == list(B.INCENSE_REGIONS)
    assert all(k.shop_price == B.FRESH_EGG_PRICE and not k.is_passive for k in incenses)
    assert svc.price(ItemKind.KANTO_INCENSE) == svc.egg_price(None)
    assert [k.sprite_name for k in incenses] == [
        "full-incense",
        "luck-incense",
        "wave-incense",
        "pure-incense",
        "rock-incense",
    ]
    assert ItemKind.incense("sinnoh") is ItemKind.SINNOH_INCENSE
    assert ItemKind.incense("kalos") is None


def test_species_past_gen_5_learn_moves_from_their_debut_games():
    def move(name: str, *groups: str) -> dict[str, object]:
        return {
            "move": {"name": name},
            "version_group_details": [
                {
                    "move_learn_method": {"name": "level-up"},
                    "level_learned_at": 5,
                    "version_group": {"name": group},
                }
                for group in groups
            ],
        }

    froakie = {
        "moves": [move("bubble", "x-y", "sword-shield"), move("water-pulse", "sword-shield")]
    }
    assert [m.name for m in parse_details(656, froakie, 1).moves] == ["bubble"]
    pikachu = {"moves": [move("thunder-shock", "black-2-white-2", "x-y"), move("nuzzle", "x-y")]}
    assert [m.name for m in parse_details(25, pikachu, 4).moves] == ["thunder-shock"]
