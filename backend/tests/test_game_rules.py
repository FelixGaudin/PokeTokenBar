import json
import math
from datetime import UTC, datetime, timedelta

import pytest

from app import balance as B
from app import forms
from app.balance import ItemKind, Rarity
from app.companion import CandyWindow, CompanionService
from app.pokeapi import BaseSpecies, EvoLine, EvoNode
from app.profile import (
    Ability,
    LearnMethod,
    MoveInfo,
    PokemonDetails,
    PokemonProfile,
    actual_stat,
    stat_bar_scale,
)
from app.state import (
    DexEntry,
    MonState,
    PreferenceStore,
    SaveState,
    StateStore,
    migrate_profiles,
)

from .test_companion import (
    AlwaysDisguiseRNG,
    NoDisguiseRNG,
    StubPoke,
    ditto_line,
    feed,
    single_stage_line,
    three_stage_line,
)

COMMON_STAGE_0 = 125_000_000


def make(tmp_path, lines, index=None, rng=None, growth=1.0, shop=1.0) -> CompanionService:
    store = StateStore(tmp_path / "state.json")
    prefs = PreferenceStore(tmp_path / "preferences.json")
    prefs.prefs.growth_difficulty = growth
    prefs.prefs.shop_difficulty = shop
    return CompanionService(
        store, StubPoke(lines, index), rng=rng or NoDisguiseRNG(1234), prefs=prefs
    )


async def hatched(tmp_path, **kw) -> CompanionService:
    svc = make(tmp_path, {1: three_stage_line(), B.DITTO_SPECIES_ID: ditto_line()}, **kw)
    await feed(svc, 1_000)
    await feed(svc, 1_000 + svc.egg_hatch_threshold)
    assert svc.state.active is not None
    return svc


# ---------------------------------------------------------------- difficulty


def test_clamp_and_rounding():
    assert B.clamp_difficulty(0) == B.DIFFICULTY_MIN
    assert B.clamp_difficulty(-5) == B.DIFFICULTY_MIN
    assert B.clamp_difficulty(20) == B.DIFFICULTY_MAX
    for bad in (math.nan, math.inf, -math.inf):
        assert B.clamp_difficulty(bad) == 1.0
    assert B.round_half_up(2.5) == 3  # Python's round() would give 2


async def test_half_difficulty_halves_the_threshold(tmp_path):
    svc = await hatched(tmp_path, growth=0.5)
    assert svc.stage_threshold == COMMON_STAGE_0 // 2
    svc.state.active.used_at_stage = COMMON_STAGE_0 // 2 - 1
    await svc._apply_usage(0)
    assert svc.state.active.stage_index == 0
    await svc._apply_usage(1)
    assert svc.state.active.stage_index == 1


async def test_egg_hatches_at_the_scaled_threshold(tmp_path):
    svc = make(tmp_path, {1: three_stage_line()}, growth=0.5)
    await feed(svc, 1_000)
    await feed(svc, 1_000 + 2_500_000)
    assert svc.state.active is not None


async def test_shop_difficulty_scales_prices_independently(tmp_path):
    svc = make(tmp_path, {1: three_stage_line()}, growth=0.1, shop=0.5)
    svc.state.used_since_install = B.RARE_CANDY_PRICE // 2
    svc.buy_item(ItemKind.RARE_CANDY)
    assert svc.state.spent_tokens == 250_000_000
    assert svc.egg_price(None) == 500_000_000
    assert svc.egg_price(Rarity.RARE) / svc.egg_price(None) == pytest.approx(4.0)


async def test_changing_difficulty_keeps_the_earned_fraction_and_never_evolves(tmp_path):
    svc = await hatched(tmp_path)
    svc.state.active.used_at_stage = COMMON_STAGE_0 // 2
    lifetime = svc.state.used_since_install
    for d in (0.1, 2.0, 0.5, 1.0):
        svc.set_growth_difficulty(d)
        a = svc.state.active
        assert a.stage_index == 0
        assert a.used_at_stage / svc.stage_threshold == pytest.approx(0.5, abs=1e-6)
    assert svc.state.used_since_install == lifetime


async def test_lowering_difficulty_never_completes_a_stage(tmp_path):
    svc = await hatched(tmp_path)
    svc.state.active.used_at_stage = COMMON_STAGE_0 - 1
    svc.set_growth_difficulty(0.5)
    assert svc.stage_threshold - svc.state.active.used_at_stage == 1
    await svc._apply_usage(0)
    assert svc.state.active.stage_index == 0
    await svc._apply_usage(1)
    assert svc.state.active.stage_index == 1


def test_preferences_stay_out_of_the_save(tmp_path):
    prefs = PreferenceStore(tmp_path / "preferences.json")
    prefs.prefs.growth_difficulty = 0.3
    prefs.save()
    assert PreferenceStore(tmp_path / "preferences.json").prefs.growth_difficulty == 0.3
    assert "growth_difficulty" not in SaveState().model_dump()


# ---------------------------------------------------------------- repeat boost


def test_boosted_thresholds_are_half_rounded_up():
    for rarity in Rarity:
        for k in (1, 2, 3):
            for i in range(k):
                standard = B.phase_threshold(rarity, k, i)
                assert B.phase_threshold(rarity, k, i, 2) == B.round_half_up(standard / 2)
    assert B.phase_threshold(Rarity.COMMON, 3, 0, 2) == 62_500_000


async def test_a_repeat_hatch_of_a_graduated_line_grows_twice_as_fast(tmp_path):
    svc = await hatched(tmp_path)
    assert not svc.state.active.has_growth_boost
    await feed(svc, 50 * B.graduation_total(Rarity.COMMON))
    assert svc.state.collected_finals == ["1:3"]
    await feed(svc, 50 * B.graduation_total(Rarity.COMMON) + B.EGG_HATCH_THRESHOLD)
    a = svc.state.active
    assert a is not None and a.has_growth_boost
    assert svc.stage_threshold == 62_500_000


def test_legacy_saves_have_no_boost():
    s = SaveState.model_validate({"active": {"base_id": 1, "current_id": 1, "total_forms": 3}})
    assert s.active.has_growth_boost is False
    assert s.active.phase_threshold == COMMON_STAGE_0


async def test_a_boosted_disguise_reveals_at_the_boosted_threshold_then_drops_it(tmp_path):
    svc = make(
        tmp_path,
        {1: three_stage_line(), B.DITTO_SPECIES_ID: ditto_line()},
        rng=AlwaysDisguiseRNG(7),
    )
    svc.state.collected_finals = ["1:3"]
    await feed(svc, 1_000)
    await feed(svc, 1_000 + B.EGG_HATCH_THRESHOLD)
    a = svc.state.active
    assert a.has_growth_boost and a.ditto_disguise is not None
    await feed(svc, 1_000 + B.EGG_HATCH_THRESHOLD + 62_500_000)
    a = svc.state.active
    assert a.ditto_revealed and not a.has_growth_boost
    assert a.used_at_stage == 0
    assert svc.stage_threshold == 3_000_000_000


async def test_revealing_an_already_graduated_ditto_grants_the_repeat_boost(tmp_path):
    svc = make(
        tmp_path,
        {1: three_stage_line(), B.DITTO_SPECIES_ID: ditto_line()},
        rng=AlwaysDisguiseRNG(7),
    )
    svc.state.collected_finals = [f"{B.DITTO_SPECIES_ID}:{B.DITTO_SPECIES_ID}"]
    await feed(svc, 1_000)
    await feed(svc, 1_000 + B.EGG_HATCH_THRESHOLD)
    a = svc.state.active
    assert not a.has_growth_boost and a.ditto_disguise is not None
    await feed(svc, 1_000 + B.EGG_HATCH_THRESHOLD + COMMON_STAGE_0)
    a = svc.state.active
    assert a.ditto_revealed and a.has_growth_boost
    assert svc.stage_threshold == 1_500_000_000


# ---------------------------------------------------------------- release


async def test_a_mid_chain_release_keeps_only_reached_forms(tmp_path):
    svc = await hatched(tmp_path)
    await svc._apply_usage(COMMON_STAGE_0)
    assert svc.state.active.stage_index == 1
    svc.state.used_since_install = 5_000_000_000
    svc.buy_fresh_egg(Rarity.RARE)
    entry = svc.state.dex[0]
    assert entry.chain_order == [1, 2] and entry.final_id == 2 and entry.is_released
    assert svc.state.collected_finals == []


async def test_releasing_a_disguised_shiny_ditto_does_not_reveal_it(tmp_path):
    svc = make(tmp_path, {1: three_stage_line()}, rng=AlwaysDisguiseRNG(7))
    await feed(svc, 1_000)
    await feed(svc, 1_000 + B.EGG_HATCH_THRESHOLD)
    assert svc.state.active.is_shiny and svc.state.active.ditto_disguise is not None
    assert not svc.is_high_value_companion, "a disguise is never precious before the reveal"
    svc.state.used_since_install = 5_000_000_000
    svc.buy_fresh_egg(None)
    assert svc.state.dex[0].is_shiny is False


def test_legacy_dex_entries_are_not_released():
    e = DexEntry.model_validate(
        {"base_id": 1, "final_id": 3, "chain_order": [1, 2, 3], "rarity": "common"}
    )
    assert e.released_at is None and not e.is_released


async def test_high_value_companions(tmp_path):
    svc = await hatched(tmp_path)
    a = svc.state.active
    assert not svc.is_high_value_companion
    a.is_shiny = True
    assert svc.is_high_value_companion
    a.is_shiny, a.rarity = False, Rarity.LEGENDARY
    assert svc.is_high_value_companion
    a.rarity = Rarity.RARE
    assert not svc.is_high_value_companion


# ---------------------------------------------------------------- bulk candy


async def test_bulk_candy_plans_and_carries_over(tmp_path):
    svc = await hatched(tmp_path)
    svc.state.active.used_at_stage = 100_000_000
    svc.state.inventory[ItemKind.RARE_CANDY.value] = 10
    assert svc.max_candy_use == 7
    plan = svc.plan_candy_use(3)
    assert plan.evolves and not plan.graduates
    assert plan.carryover == 25_000_000 and plan.discarded == 0
    lifetime = svc.state.used_since_install
    assert await svc.use_rare_candy(3) == "evolved"
    a = svc.state.active
    assert a.stage_index == 2 and a.used_at_stage == 25_000_000
    assert svc.item_count(ItemKind.RARE_CANDY) == 7
    assert svc.state.used_since_install == lifetime


async def test_bulk_candy_caps_at_graduation_and_reports_leftover(tmp_path):
    svc = make(
        tmp_path, {50: single_stage_line(rarity=Rarity.COMMON)}, index=[BaseSpecies(50, 255)]
    )
    await feed(svc, 1_000)
    await feed(svc, 1_000 + B.EGG_HATCH_THRESHOLD)
    svc.state.active.used_at_stage = 750_000_000 - 250_000_000
    svc.state.inventory[ItemKind.RARE_CANDY.value] = 5
    assert svc.max_candy_use == 3
    plan = svc.plan_candy_use(5)
    assert plan.count == 3 and plan.graduates and plan.discarded == 50_000_000
    assert await svc.use_rare_candy(5) == "graduated"
    assert svc.item_count(ItemKind.RARE_CANDY) == 2
    assert len(svc.state.dex) == 1


async def test_invalid_candy_counts_do_nothing(tmp_path):
    svc = await hatched(tmp_path)
    svc.state.inventory[ItemKind.RARE_CANDY.value] = 1
    for bad in (0, -1):
        assert svc.plan_candy_use(bad) is None
        with pytest.raises(ValueError):
            await svc.use_rare_candy(bad)
    assert svc.item_count(ItemKind.RARE_CANDY) == 1
    assert await svc.use_rare_candy(10**9) == "progressed"
    assert svc.state.active.used_at_stage == 100_000_000


async def test_candy_on_a_disguise_stops_at_the_reveal(tmp_path):
    svc = make(
        tmp_path,
        {1: three_stage_line(), B.DITTO_SPECIES_ID: ditto_line()},
        rng=AlwaysDisguiseRNG(7),
    )
    await feed(svc, 1_000)
    await feed(svc, 1_000 + B.EGG_HATCH_THRESHOLD)
    svc.state.active.used_at_stage = 100_000_000
    svc.state.inventory[ItemKind.RARE_CANDY.value] = 5
    await svc.use_rare_candy(5)
    assert svc.item_count(ItemKind.RARE_CANDY) == 4
    a = svc.state.active
    assert a.ditto_revealed and a.used_at_stage == 75_000_000


# ---------------------------------------------------------------- candy epochs


def test_a_new_reset_marker_rearms_the_grant():
    tier: dict[str, int] = {}
    epochs: dict[str, str] = {}
    w1 = CandyWindow("session", "5-hour", "session", 100.0, epoch="2026-09-17T10:00:00Z")
    assert len(CompanionService.evaluate_candy_grants([w1], tier, epochs)) == 1
    assert CompanionService.evaluate_candy_grants([w1], tier, epochs) == []
    w2 = CandyWindow("session", "5-hour", "session", 100.0, epoch="2026-09-17T15:00:00Z")
    assert len(CompanionService.evaluate_candy_grants([w2], tier, epochs)) == 1
    assert epochs["session"] == "2026-09-17T15:00:00Z"


def test_a_first_epoch_on_an_old_save_does_not_regrant():
    tier = {"session": 1}
    epochs: dict[str, str] = {}
    w = CandyWindow("session", "5-hour", "session", 100.0, epoch="E1")
    assert CompanionService.evaluate_candy_grants([w], tier, epochs) == []
    assert epochs == {"session": "E1"} and tier == {"session": 1}


def _grants(key: str, kind: str, epoch: str, tier: dict, epochs: dict) -> list[int]:
    w = CandyWindow(key, key, kind, 100.0, epoch=epoch)
    return [g.count for g in CompanionService.evaluate_candy_grants([w], tier, epochs)]


def test_sub_second_reset_noise_does_not_regrant():
    tier: dict[str, int] = {}
    epochs: dict[str, str] = {}
    assert _grants("five_hour", "session", "2026-09-28T17:10:00.928794+00:00", tier, epochs) == [1]
    assert _grants("five_hour", "session", "2026-09-28T17:10:00.935515+00:00", tier, epochs) == []
    assert tier["five_hour"] == 1


def test_unix_second_jitter_does_not_regrant():
    tier: dict[str, int] = {}
    epochs: dict[str, str] = {}
    assert _grants("s", "session", "1790613843", tier, epochs) == [1]
    assert _grants("s", "session", "1790613844", tier, epochs) == []
    assert _grants("s", "session", "1790613843", tier, epochs) == []
    assert tier["s"] == 1


def test_rolling_drift_does_not_regrant():
    tier: dict[str, int] = {}
    epochs: dict[str, str] = {}
    assert _grants("s", "session", "2026-09-28T19:10:12Z", tier, epochs) == [1]
    assert _grants("s", "session", "2026-09-28T19:11:12Z", tier, epochs) == []
    assert _grants("s", "session", "2026-09-28T19:15:12Z", tier, epochs) == []
    # Drift is measured against the granted window, not the last poll.
    assert epochs["s"] == "2026-09-28T19:10:12Z"


def test_a_full_session_reset_at_100_regrants():
    tier: dict[str, int] = {}
    epochs: dict[str, str] = {}
    _grants("s", "session", "1790613843", tier, epochs)
    assert _grants("s", "session", "1790631843", tier, epochs) == [1]
    assert epochs["s"] == "1790631843"


def test_a_weekly_window_needs_a_day_of_advance_to_regrant():
    tier: dict[str, int] = {}
    epochs: dict[str, str] = {}
    _grants("w", "weekly", "2026-09-20T00:00:00Z", tier, epochs)
    assert _grants("w", "weekly", "2026-09-20T12:00:00Z", tier, epochs) == []
    weekly = [B.RARE_CANDY_WEEKLY_GRANT]
    assert _grants("w", "weekly", "2026-09-27T00:00:00Z", tier, epochs) == weekly
    assert epochs["w"] == "2026-09-27T00:00:00Z"


async def test_additional_accounts_pay_only_once_armed(tmp_path):
    svc = make(tmp_path, {1: three_stage_line()})
    svc.grant_candies([], limits_ready=True)  # seed
    full = CandyWindow("acct:session", "5-hour (work)", "session", 100.0, needs_arming=True)
    assert svc.grant_candies([full], limits_ready=True) == []
    low = CandyWindow("acct:session", "5-hour (work)", "session", 20.0, needs_arming=True)
    svc.grant_candies([low], limits_ready=True)
    assert len(svc.grant_candies([full], limits_ready=True)) == 1


# ---------------------------------------------------------------- hatch delay and odds


async def test_a_failed_hatch_is_flagged_then_cleared(tmp_path):
    svc = make(tmp_path, {}, index=[BaseSpecies(88, 190)])
    await feed(svc, 1_000)
    await feed(svc, 1_000 + B.EGG_HATCH_THRESHOLD)
    assert svc.state.active is None and svc.hatch_retry_delayed
    svc.poke.lines[88] = three_stage_line(base=88)
    await feed(svc, 1_000 + B.EGG_HATCH_THRESHOLD)
    assert svc.state.active is not None and not svc.hatch_retry_delayed


async def test_the_hatch_event_carries_the_real_shiny_odds(tmp_path):
    svc = make(tmp_path, {1: three_stage_line()})
    svc.state.inventory[ItemKind.SHINY_CHARM.value] = 1
    await feed(svc, 1_000)
    await feed(svc, 1_000 + B.EGG_HATCH_THRESHOLD)
    assert svc.event.odds == 48


# ---------------------------------------------------------------- profiles


def slowpoke() -> PokemonDetails:
    return PokemonDetails(
        species_id=79,
        name="slowpoke",
        height=12,
        weight=360,
        base_experience=63,
        gender_rate=8,
        types=["water", "psychic"],
        base_stats={
            "hp": 90,
            "attack": 65,
            "defense": 65,
            "special-attack": 40,
            "special-defense": 40,
            "speed": 15,
        },
        abilities=[
            Ability("oblivious", 1, False),
            Ability("own-tempo", 2, False),
            Ability("regenerator", 3, True),
        ],
        moves=[
            MoveInfo("curse", [LearnMethod("level-up", 1)]),
            MoveInfo("tackle", [LearnMethod("level-up", 1)]),
            MoveInfo("growl", [LearnMethod("level-up", 5)]),
            MoveInfo("water-gun", [LearnMethod("level-up", 9)]),
            MoveInfo("confusion", [LearnMethod("level-up", 14)]),
            MoveInfo("surf", [LearnMethod("machine", 0)]),
        ],
    )


def test_profile_generation_is_deterministic():
    a = PokemonProfile.generate(42, instance_id="x")
    b = PokemonProfile.generate(42, instance_id="x")
    assert a == b
    assert all(0 <= a.ivs.get(k) <= 31 for k in ("hp", "attack", "speed"))


def test_enrich_is_idempotent_and_skips_machine_moves():
    p = PokemonProfile.generate(7)
    p.level = 12
    p.enrich(slowpoke())
    first = p.model_copy(deep=True)
    p.enrich(slowpoke())
    assert p == first
    assert p.gender == "female"  # gender_rate 8 is always female
    names = [m.name for m in p.moves]
    assert "water-gun" in names and "surf" not in names and len(names) == 4


def test_growth_and_level_never_go_down():
    p = PokemonProfile.generate(1)
    assert p.level == 5
    p.advance_growth(B.graduation_total(Rarity.COMMON), Rarity.COMMON)
    assert p.level == 100
    p.advance_growth(0, Rarity.COMMON)
    assert p.level == 100


def test_ditto_rebase_keeps_identity_and_ivs():
    p = PokemonProfile.generate(3, instance_id="keep")
    p.advance_growth(COMMON_STAGE_0, Rarity.COMMON)
    ivs = p.ivs.model_copy()
    p.rebase_for_species(Rarity.COMMON, Rarity.RARE)
    assert p.instance_id == "keep" and p.ivs == ivs
    assert p.growth_tokens == 500_000_000 and p.level == 20


def test_hostile_imported_profiles_are_clamped():
    p = PokemonProfile.model_validate(
        {
            "instance_id": "",
            "level": 9999,
            "growth_tokens": 10**30,
            "ivs": {
                "hp": 999,
                "attack": -5,
                "defense": 64,
                "special_attack": -1,
                "special_defense": 500,
                "speed": 31,
            },
            "moves": [{"name": "x" * 500, "learned_at_level": 900}] * 400,
        }
    )
    p.sanitize()
    assert p.level == 100 and p.instance_id
    assert [p.ivs.get(k) for k in ("hp", "attack", "defense")] == [31, 0, 31]
    assert len(p.moves) == 4 and len(p.moves[0].name) == 80 and p.moves[0].learned_at_level == 100


def test_nature_modifies_one_stat_up_and_one_down():
    assert actual_stat("attack", 100, 31, 50, "adamant") == math.floor(
        ((200 + 31) * 50 // 100 + 5) * 1.1
    )
    assert actual_stat("special-attack", 100, 31, 50, "adamant") == math.floor(
        ((200 + 31) * 50 // 100 + 5) * 0.9
    )
    assert actual_stat("hp", 90, 0, 50, "adamant") == (180 * 50) // 100 + 60
    assert stat_bar_scale([180, 299]) == 300 and stat_bar_scale([651, 300]) == 700


def test_shedinja_always_has_one_hp():
    for level in (1, 50, 100):
        assert actual_stat("hp", 1, 31, level, "hardy", species_id=292) == 1
        assert (
            actual_stat("attack", 90, 20, level, "hardy", species_id=292)
            == ((2 * 90 + 20) * level) // 100 + 5
        )
    # Only Shedinja is special, not every base-1 HP species.
    assert actual_stat("hp", 1, 10, 50, None, species_id=999) == ((2 + 10) * 50) // 100 + 60


async def test_hatching_rolls_a_profile_that_graduates_at_level_100(tmp_path):
    svc = await hatched(tmp_path)
    profile = svc.state.active.profile
    assert profile is not None and profile.level == 5
    await feed(svc, 50 * B.graduation_total(Rarity.COMMON))
    entry = svc.state.dex[0]
    assert entry.profile.level == 100 and entry.id == profile.instance_id


async def test_details_enrich_the_active_profile(tmp_path):
    svc = await hatched(tmp_path)
    svc.poke.details[1] = slowpoke()
    await feed(svc, 1_000 + B.EGG_HATCH_THRESHOLD)
    assert svc.state.active.profile.ability_name == "oblivious"


def test_legacy_saves_are_migrated_with_a_backup(tmp_path):
    path = tmp_path / "state.json"
    path.write_text(
        '{"version": 1, "active": {"base_id": 1, "current_id": 1, "total_forms": 3, "path_ids": [1]},'
        ' "dex": [{"base_id": 4, "final_id": 6, "chain_order": [4, 5, 6], "rarity": "common"}]}'
    )
    store = StateStore(path)
    assert store.state.active.profile is not None
    assert store.state.dex[0].profile.level == 100
    assert (tmp_path / "state.pre-profiles-v1.json").exists()
    again = StateStore(path)
    assert again.state.dex[0].id == store.state.dex[0].id
    assert again.state.active.profile == store.state.active.profile
    assert not migrate_profiles(again.state)


def test_repeated_species_in_saved_chains_are_dropped_on_load(tmp_path):
    path = tmp_path / "state.json"
    path.write_text(
        '{"active": {"base_id": 4, "current_id": 5, "path_ids": [4, 4, 5],'
        ' "planned_path_ids": [4, 4, 5, 5, 6], "stage_index": 2, "total_forms": 3},'
        ' "dex": [{"base_id": 1, "final_id": 2, "chain_order": [1, 1, 2], "rarity": "common"}]}'
    )
    state = StateStore(path).state
    assert state.dex[0].chain_order == [1, 2]
    assert state.active.path_ids == [4, 5]
    assert state.active.planned_path_ids == [4, 5, 6]
    assert state.active.current_id == 5 and state.active.stage_index == 1


def test_snapshots_hide_a_disguised_dittos_shininess(tmp_path):
    store = StateStore(tmp_path / "state.json")
    store.state.active = MonState(
        base_id=1, current_id=1, path_ids=[1], total_forms=3, is_shiny=True, ditto_disguise=1
    )
    t0 = datetime(2026, 10, 1, 12, tzinfo=UTC)
    assert store.create_snapshot(t0).current_is_shiny is False
    store.state.active.ditto_revealed = True
    assert store.create_snapshot(t0 + timedelta(minutes=1)).current_is_shiny is True
    assert [s.current_is_shiny for s in store.list_snapshots()] == [True, False]


# ---------------------------------------------------------------- forms


UNOWN = forms.forms_of(forms.UNOWN_SPECIES_ID)


def test_uncollected_forms_weigh_two_until_collected():
    rolls = [forms.roll(r, UNOWN, set(), set()) for r in range(56)]
    assert rolls[:4] == ["a", "a", "b", "b"] and rolls[-2:] == ["question", "question"]
    assert forms.roll(56, UNOWN, set(), set()) == "a"
    assert [forms.roll(r, UNOWN, set(), set(UNOWN)) for r in range(28)] == UNOWN
    assert [forms.roll(r, ["land", "sky"], set(), {"land"}) for r in range(3)] == [
        "land", "sky", "sky"
    ]


def test_a_form_belongs_to_the_line_and_resolves_per_species():
    assert forms.line_forms(412) == ["plant", "sandy", "trash"]
    # Cherubi has no forms of its own, but its egg already knows its Cherrim.
    assert forms.line_forms(420) == ["overcast", "sunshine"]
    assert forms.resolve(420, "sunshine") is None and forms.resolve(421, "sunshine") == "sunshine"
    # Mothim keeps a single appearance whatever the Burmy was.
    assert forms.resolve(414, "sandy") is None and forms.resolve(413, "sandy") == "sandy"
    # Pidgey's line has a single look.
    assert forms.line_forms(16) == [] and forms.resolve_line(16, "sky") is None
    # Records from before a line had forms read as its default: old Unown saves keep A.
    assert forms.resolve_line(201, None) == "a"
    assert forms.resolve_line(479, "future-form") == "normal"


def test_a_form_is_collected_once_every_species_showing_it_is_owned():
    assert forms.collected_line_forms(412, {(412, "sandy")}) == set()
    assert forms.collected_line_forms(412, {(412, "sandy"), (413, "sandy")}) == {"sandy"}
    assert forms.collected_line_forms(201, {(201, "b")}) == {"b"}


def test_form_names_and_sprites():
    assert forms.display_name("Unown", 201, "b") == "Unown [B]"
    assert forms.display_name("Unown", 201, None) == "Unown [A]"
    assert forms.display_name("Shaymin", 492, "sky", "Sky Forme") == "Shaymin [Sky Forme]"
    assert forms.display_name("Shaymin", 492, "land", "Land Forme") == "Shaymin"
    assert forms.display_name("Shaymin", 492, "sky") == "Shaymin"
    assert forms.display_name("Pidgey", 16, "b") == "Pidgey"
    assert forms.sprite_name(201, "a") == "201"
    assert forms.sprite_name(201, "question") == "201-question"
    # Forms that are separate PokéAPI varieties keep their static PNG under that id.
    assert forms.sprite_name(492, "sky") == "492-sky"
    assert forms.static_sprite_name(492, "sky") == "10006"
    assert forms.static_sprite_name(412, "sandy") == "412-sandy"
    assert forms.static_sprite_name(414, "sandy") == "414"


def test_form_labels_prefer_the_cached_localized_name():
    names = {10064: {"en": "Sky Forme", "fr": "Forme Céleste", "ja": "スカイフォルム"}}
    assert forms.label(492, "sky", "fr", names.get) == "Forme Céleste"
    assert forms.label(492, "sky", "ja-Hrkt", names.get) == "スカイフォルム"
    assert forms.label(492, "sky", "ko", names.get) == "Sky Forme"
    assert forms.label(550, "blue-striped", "en", names.get) == "Blue Striped"
    assert forms.label(201, "question", "en", names.get) == "?"
    # Castform, Rotom, Kyurem and Genesect have no official name for their usual look.
    assert forms.label(479, "normal", "de", names.get) == "Normalform"
    assert forms.label(479, "normal", "it", names.get) == "Normal Form"
    assert forms.label(16, None, "en", names.get) is None


def test_saves_written_before_other_species_had_forms_still_load(tmp_path):
    path = tmp_path / "state.json"
    path.write_text(
        '{"active": {"base_id": 201, "current_id": 201, "path_ids": [201], "unown_form": "q"},'
        ' "dex": [{"base_id": 201, "final_id": 201, "chain_order": [201]},'
        '         {"base_id": 479, "final_id": 479, "chain_order": [479]}]}'
    )
    store = StateStore(path)
    assert store.state.active.form == "q"
    assert [e.form for e in store.state.dex] == ["a", "normal"]
    store.save()
    saved = json.loads(path.read_text())
    assert saved["active"]["form"] == "q" and "unown_form" not in saved["active"]


def test_snapshots_carry_the_current_form(tmp_path):
    store = StateStore(tmp_path / "state.json")
    store.state.active = MonState(base_id=492, current_id=492, path_ids=[492], form="sky")
    assert store.create_snapshot(datetime(2026, 10, 1, tzinfo=UTC)).current_form == "sky"
    assert store.list_snapshots()[0].current_form == "sky"


async def test_an_unown_hatch_keeps_its_letter_through_graduation(tmp_path):
    unown = EvoLine(201, EvoNode(201), Rarity.UNCOMMON, {201: {"en": "Unown"}})
    svc = make(tmp_path, {201: unown}, index=[BaseSpecies(201, 225)])
    await feed(svc, 1_000)
    await feed(svc, 1_000 + B.EGG_HATCH_THRESHOLD)
    form = svc.state.active.form
    assert form in UNOWN
    await feed(svc, 50 * B.graduation_total(Rarity.UNCOMMON))
    assert svc.state.dex[0].form == form
    assert svc.owned_forms() == {(201, form)}


async def test_a_form_drawn_on_a_formless_base_shows_after_evolving(tmp_path):
    names = {420: {"en": "Cherubi"}, 421: {"en": "Cherrim"}}
    cherubi = EvoLine(420, EvoNode(420, [EvoNode(421)]), Rarity.COMMON, names)
    svc = make(tmp_path, {420: cherubi}, index=[BaseSpecies(420, 190)])
    svc.poke.form_names_by_id[10038] = {"en": "Sunshine Form"}
    await feed(svc, 1_000)
    await feed(svc, 1_000 + B.EGG_HATCH_THRESHOLD)
    assert svc.state.active.form in ("overcast", "sunshine")
    svc.state.active.form = "sunshine"
    await feed(svc, 50 * B.graduation_total(Rarity.COMMON))
    assert svc.state.dex[0].form == "sunshine"
    assert svc.just_graduated == "Cherrim [Sunshine Form]"
    assert svc.owned_forms() == {(421, "sunshine")}


async def test_a_revealed_ditto_drops_the_disguises_form(tmp_path):
    burmy = EvoLine(412, EvoNode(412, [EvoNode(413)]), Rarity.COMMON, {412: {"en": "Burmy"}})
    svc = make(
        tmp_path,
        {412: burmy, B.DITTO_SPECIES_ID: ditto_line()},
        index=[BaseSpecies(412, 120)],
        rng=AlwaysDisguiseRNG(7),
    )
    await feed(svc, 1_000)
    await feed(svc, 1_000 + B.EGG_HATCH_THRESHOLD)
    assert svc.state.active.ditto_disguise == 412 and svc.state.active.form is not None
    await feed(svc, 1_000 + B.EGG_HATCH_THRESHOLD + B.phase_threshold(Rarity.COMMON, 2, 0))
    assert svc.state.active.ditto_revealed and svc.state.active.form is None


# ---------------------------------------------------------------- gigantamax


GIGANTAMAX_BASES = {
    1: 3, 4: 6, 7: 9, 10: 12, 172: 25, 52: 52, 66: 68, 92: 94, 98: 99, 131: 131, 133: 133,
    446: 143, 568: 569,
}


def charmander_line() -> EvoLine:
    names = {4: {"en": "Charmander"}, 5: {"en": "Charmeleon"}, 6: {"en": "Charizard"}}
    return EvoLine(4, EvoNode(4, [EvoNode(5, [EvoNode(6)])]), Rarity.RARE, names)


class RecordingRNG(NoDisguiseRNG):
    """Keeps the 64-bit draws: a hatch spends one on the profile, then one on the form."""

    def __init__(self, seed: int) -> None:
        self.draws: list[int] = []
        super().__init__(seed)

    def getrandbits(self, k: int) -> int:
        bits = super().getrandbits(k)
        if k == 64:
            self.draws.append(bits)
        return bits


def test_gigantamax_is_a_factor_of_thirteen_lines():
    assert len(forms.CATALOG) == 36, "23 species with regular forms + 13 Gigantamax species"
    assert not any(entries[0].is_factor for entries in forms.CATALOG.values())
    factor_species = sorted(
        s for s, entries in forms.CATALOG.items() if any(e.is_factor for e in entries)
    )
    assert factor_species == sorted(GIGANTAMAX_BASES.values())
    for species in factor_species:
        normal, gmax = forms.CATALOG[species]
        assert (normal.form, normal.form_id, normal.is_factor) == ("normal", species, False)
        assert (gmax.form, gmax.showdown, gmax.app_label) == ("gmax", True, "Gigantamax Form")
        assert 10195 <= (gmax.pokemon_id or 0) <= 10207 and 10364 <= gmax.form_id <= 10376
    # Hatch bases are the species without `evolves_from`; Meowth, Lapras and Eevee are their own.
    for base, species in GIGANTAMAX_BASES.items():
        assert forms.form_species(base) == [species]
        assert forms.line_forms(base) == ["normal", "gmax"]
        assert forms.factor_forms(base) == {"gmax"}
    assert forms.factor_forms(412) == set(), "Cloaks are regular forms"


def test_gigantamax_shows_only_on_the_species_that_has_it():
    assert forms.resolve(4, "gmax") is None and forms.resolve(5, "gmax") is None
    assert forms.resolve(6, "gmax") == "gmax" and forms.resolve(6, None) == "normal"
    assert forms.resolve_line(4, None) == "normal"
    assert forms.resolve_line(4, "sky") == "normal", "another line's form falls back"
    # Pichu -> Pikachu (Gigantamax) -> Raichu (single look).
    assert forms.resolve(172, "gmax") is None and forms.resolve(25, "gmax") == "gmax"
    assert forms.resolve(26, "gmax") is None
    assert forms.sprite_name(6, "normal") == "6", "the default keeps plain names"
    assert forms.sprite_name(4, "gmax") == "4"
    assert forms.static_sprite_name(6, "gmax") == "10196"


def test_gigantamax_odds_favor_it_while_it_is_uncollected():
    line = ["normal", "gmax"]
    for collected, n in ((set(), 8), ({"normal"}, 8), ({"gmax"}, 16), ({"normal", "gmax"}, 16)):
        hits = [r for r in range(1600) if forms.roll(r, line, {"gmax"}, collected) == "gmax"]
        assert len(hits) == 1600 // n and all(r % n == 0 for r in hits), collected
    # Without the factor flag the same two forms would get the 2:1 weighting.
    assert sum(forms.roll(r, line, set(), {"normal"}) == "gmax" for r in range(1600)) > 1000


def test_a_factor_miss_leaves_the_remaining_bits_to_the_regular_forms():
    abx = ["a", "b", "x"]
    # Uncollected x: a miss (r % 8 != 0) passes r // 8 to the 2-and-2 draw among a and b.
    assert forms.roll(1, abx, {"x"}, set()) == "a"
    assert forms.roll(8 * 2 + 1, abx, {"x"}, set()) == "b"
    assert forms.roll(8 * 3 + 5, abx, {"x"}, set()) == "b"
    assert forms.roll(8 * 2, abx, {"x"}, set()) == "x"
    # Collected x: 8 now misses and 16 hits; a miss passes r // 16.
    assert forms.roll(8, abx, {"x"}, {"x"}) == "a"
    assert forms.roll(16, abx, {"x"}, {"x"}) == "x"
    assert forms.roll(16 * 2 + 1, abx, {"x"}, {"x"}) == "b"
    # Hits pick among several factors; one missing factor keeps 1 in 8.
    assert forms.roll(0, ["a", "x", "y"], {"x", "y"}, {"x"}) == "x"
    assert forms.roll(8, ["a", "x", "y"], {"x", "y"}, {"x"}) == "y"
    # Lines without factors keep their former draw.
    assert forms.roll(5, ["plant", "sandy", "trash"], set(), set()) == "trash"
    assert forms.roll(2, ["plant", "sandy", "trash"], set(), set()) == "sandy"


async def test_a_hatch_draws_gigantamax_once_with_collection_odds(tmp_path):
    owned = DexEntry(base_id=4, final_id=6, chain_order=[4, 5, 6], form="gmax")
    for dex, n in (([], 8), ([owned], 16)):
        outcomes = set()
        for seed in range(1, 65):
            rng = RecordingRNG(seed)
            folder = tmp_path / f"{n}-{seed}"
            folder.mkdir()
            svc = make(folder, {4: charmander_line()}, index=[BaseSpecies(4, 45)], rng=rng)
            svc.state.dex = [e.model_copy() for e in dex]
            await feed(svc, 1_000)
            await feed(svc, 1_000 + B.EGG_HATCH_THRESHOLD)
            _, form_draw = rng.draws  # the profile, then exactly one draw for the form
            expected = "gmax" if form_draw % n == 0 else "normal"
            assert svc.state.active.form == expected, (n, seed)
            outcomes.add(expected)
        assert outcomes == {"normal", "gmax"}, f"1 in {n}: the seeds cover a hit and a miss"


async def test_a_formless_hatch_spends_no_form_draw(tmp_path):
    rng = RecordingRNG(5)
    pidgey = EvoLine(16, EvoNode(16, [EvoNode(17)]), Rarity.COMMON, {16: {"en": "Pidgey"}})
    svc = make(tmp_path, {16: pidgey}, index=[BaseSpecies(16, 255)], rng=rng)
    await feed(svc, 1_000)
    await feed(svc, 1_000 + B.EGG_HATCH_THRESHOLD)
    assert svc.state.active.form is None and len(rng.draws) == 1


def test_gigantamax_is_named_by_the_app():
    names: dict[int, dict[str, str]] = {}
    assert forms.label(6, "gmax", "en", names.get) == "Gigantamax Form"
    assert forms.label(6, "gmax", "fr", names.get) == "Gigantamax Form"
    # PokéAPI's default Charizard form has no name.
    assert forms.label(6, "normal", "en", names.get) == "Normal Form"
    assert forms.name_resource(6, "gmax") is None, "no PokéAPI fetch for an app label"
    assert forms.name_resource(6, "normal") is None and forms.name_resources(6) == []
    assert forms.display_name("Charizard", 6, "gmax", "Gigantamax Form") == (
        "Charizard [Gigantamax Form]"
    )
    assert forms.display_name("Charizard", 6, "normal", "Normal Form") == "Charizard"
    assert forms.display_name("Charmander", 4, "gmax", None) == "Charmander"


async def test_gigantamax_shows_in_the_names_only_where_it_shows(tmp_path):
    svc = make(tmp_path, {4: charmander_line()}, index=[BaseSpecies(4, 45)])
    await feed(svc, 1_000)
    await feed(svc, 1_000 + B.EGG_HATCH_THRESHOLD)
    svc.state.active.form = "gmax"
    total = 1_000 + B.EGG_HATCH_THRESHOLD
    for stage, name in ((0, "Charmeleon"), (1, "Charizard [Gigantamax Form]")):
        total += B.phase_threshold(Rarity.RARE, 3, stage)
        await feed(svc, total)
        assert svc.just_evolved_to == name
    total += B.phase_threshold(Rarity.RARE, 3, 2)
    await feed(svc, total)
    assert svc.just_graduated == "Charizard [Gigantamax Form]"
    assert svc.state.dex[0].form == "gmax"


def test_gigantamax_individuals_survive_saves_and_fill_their_dex_slot(tmp_path):
    path = tmp_path / "state.json"
    store = StateStore(path)
    store.state.dex = [
        DexEntry(base_id=4, final_id=6, chain_order=[4, 5, 6], is_shiny=True, form="gmax"),
        DexEntry(base_id=172, final_id=26, chain_order=[172, 25, 26], form="gmax"),
    ]
    store.state.active = MonState(
        base_id=446, current_id=143, path_ids=[446, 143], stage_index=1, total_forms=2, form="gmax"
    )
    store.save()
    restored = StateStore(path).state
    assert [e.form for e in restored.dex] == ["gmax", "gmax"]
    assert restored.active.form == "gmax"
    # Pikachu was Gigantamax on the way; Raichu has a single look.
    assert {
        pair for pair in CompanionService(StateStore(path), StubPoke({})).owned_forms()
        if pair[0] in (6, 25, 26, 143)
    } == {(6, "gmax"), (25, "gmax"), (143, "gmax")}


def test_saves_from_before_gigantamax_keep_the_usual_look(tmp_path):
    path = tmp_path / "state.json"
    path.write_text(
        '{"active": {"base_id": 4, "current_id": 6, "path_ids": [4, 5, 6], "stage_index": 2},'
        ' "dex": [{"base_id": 172, "final_id": 25, "chain_order": [172, 25]},'
        '         {"base_id": 16, "final_id": 18, "chain_order": [16, 17, 18]}]}'
    )
    state = StateStore(path).state
    assert state.active.form == "normal"
    assert [e.form for e in state.dex] == ["normal", None]


def test_a_jittering_reset_marker_does_not_regrant():
    tier: dict[str, int] = {}
    epochs: dict[str, str] = {}
    first = CandyWindow(
        "session", "5-hour", "session", 100.0, epoch="2026-09-17T15:00:00.123456+00:00"
    )
    jitter = CandyWindow(
        "session", "5-hour", "session", 100.0, epoch="2026-09-17T15:00:01.654321+00:00"
    )
    assert len(CompanionService.evaluate_candy_grants([first], tier, epochs)) == 1
    assert CompanionService.evaluate_candy_grants([jitter], tier, epochs) == []
