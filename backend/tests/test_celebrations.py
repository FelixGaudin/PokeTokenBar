"""What clients need to play a celebration without spoiling it, and the sprite warm-up
(upstream #496 and #485)."""

import httpx

from app import balance as B
from app.balance import Rarity
from app.pokeapi import BaseSpecies
from app.runtime import AppRuntime
from app.sprites import SpriteStore, upcoming_species, warm_up_requests

from .test_companion import (
    AlwaysDisguiseRNG,
    NoDisguiseRNG,
    ditto_line,
    feed,
    make_service,
    single_stage_line,
    three_stage_line,
)
from .test_runtime import rt, settings  # noqa: F401 - rt is a fixture

HATCH = 1_000 + B.EGG_HATCH_THRESHOLD


def kinds(svc) -> list[str]:
    return [e.kind for e in svc.recent_events()]


async def test_a_hatch_carries_the_line_rarity(tmp_path):
    svc = make_service(tmp_path, {50: single_stage_line()}, index=[BaseSpecies(50, 40)])
    await feed(svc, 1_000)
    await feed(svc, HATCH)
    hatch = svc.recent_events()[-1]
    assert (hatch.kind, hatch.rarity, hatch.species_id) == ("hatch", Rarity.RARE, 50)


async def test_an_evolution_carries_the_old_stage_it_starts_from(tmp_path):
    svc = make_service(tmp_path, {1: three_stage_line()})
    await feed(svc, 1_000)
    await feed(svc, HATCH)
    await feed(svc, HATCH + B.phase_threshold(Rarity.COMMON, 3, 0))
    evolve = svc.recent_events()[-1]
    assert evolve.kind == "evolve"
    assert (evolve.from_species_id, evolve.from_name, evolve.species_id) == (1, "Mon1", 2)
    assert evolve.rarity is Rarity.COMMON
    assert evolve.from_shiny == evolve.shiny


async def test_chained_stages_and_the_graduation_arrive_in_order(tmp_path):
    svc = make_service(tmp_path, {1: three_stage_line()})
    await feed(svc, 1_000)
    await feed(svc, HATCH)
    await feed(svc, HATCH + B.graduation_total(Rarity.COMMON))
    assert kinds(svc) == ["hatch", "evolve", "evolve", "graduate"]
    graduate = svc.recent_events()[-1]
    assert (graduate.species_id, graduate.rarity) == (3, Rarity.COMMON)
    assert svc.state.active is None, "the result is already in the state; the event keeps it"


async def test_a_disguise_shows_its_own_tier_and_the_reveal_carries_the_disguise(tmp_path):
    svc = make_service(
        tmp_path,
        {1: three_stage_line(), B.DITTO_SPECIES_ID: ditto_line()},
        rng=AlwaysDisguiseRNG(7),
    )
    await feed(svc, 1_000)
    await feed(svc, HATCH)
    hatch = svc.recent_events()[-1]
    assert (hatch.rarity, hatch.shiny) == (Rarity.COMMON, False), "no tell before the reveal"

    await feed(svc, HATCH + B.phase_threshold(Rarity.COMMON, 3, 0))
    reveal = svc.recent_events()[-1]
    assert reveal.kind == "ditto_reveal" and reveal.species_id == B.DITTO_SPECIES_ID
    assert (reveal.from_species_id, reveal.from_name) == (1, "Mon1")
    assert reveal.rarity is Rarity.COMMON, "the disguise's badge until the reveal"
    assert not reveal.from_shiny and reveal.shiny


async def test_buying_an_egg_announces_a_farewell_with_the_shown_look(tmp_path):
    svc = make_service(
        tmp_path,
        {1: three_stage_line(), B.DITTO_SPECIES_ID: ditto_line()},
        rng=AlwaysDisguiseRNG(7),
    )
    await feed(svc, 1_000)
    await feed(svc, HATCH)
    svc.state.used_since_install = 5_000_000_000
    svc.buy_fresh_egg(None)

    release = svc.recent_events()[-1]
    assert release.kind == "release"
    assert (release.species_id, release.name, release.rarity) == (1, "Mon1", Rarity.COMMON)
    assert not release.shiny, "a disguised shiny must not show through the farewell"
    assert svc.event is not None and svc.event.kind == "hatch", "a farewell is not a flourish"


async def test_the_event_view_and_the_sound_setting_reach_clients(rt, tmp_path):  # noqa: F811
    rt.companion._rng = NoDisguiseRNG(1)
    await rt.refresh()
    rt.store.state.egg_usage = B.EGG_HATCH_THRESHOLD
    await rt.companion._hatch()
    rt.store.state.active.used_at_stage = B.phase_threshold(Rarity.COMMON, 3, 0)
    await rt.companion._apply_usage(0)
    view = rt.build_state()
    hatch, evolve = view.companion.events
    assert hatch.rarity is Rarity.COMMON
    assert (evolve.from_species_id, evolve.from_name, evolve.species_id) == (1, "Mon1", 2)
    assert view.meta.celebration_sounds, "on by default"

    rt.prefs.prefs.celebration_sounds = False
    rt.prefs.save()
    assert not AppRuntime(settings(tmp_path)).build_state().meta.celebration_sounds


async def test_only_the_rest_of_the_planned_path_is_warmed(tmp_path):
    svc = make_service(tmp_path, {1: three_stage_line()})
    await feed(svc, 1_000)
    await feed(svc, HATCH)
    mon = svc.state.active
    assert upcoming_species(mon) == [2, 3]
    mon.stage_index = 2
    assert upcoming_species(mon) == []
    mon.stage_index = 0
    mon.ditto_disguise = 1
    assert upcoming_species(mon) == [B.DITTO_SPECIES_ID], "a disguise only ever becomes Ditto"


def test_warm_up_covers_back_and_static_and_the_plain_fallback_of_a_shiny():
    plain = warm_up_requests(shiny=False)
    assert len(plain) == len(set(plain)) == 4
    assert {(r.animated, r.back) for r in plain} == {
        (a, b) for a in (True, False) for b in (True, False)
    }
    assert not any(r.shiny for r in plain)
    shiny = warm_up_requests(shiny=True)
    assert len(shiny) == len(set(shiny)) == 8
    assert {r.shiny for r in shiny} == {True, False}


async def test_a_prefetch_skips_cached_and_known_missing_pictures(tmp_path):
    store = SpriteStore(tmp_path)
    (tmp_path / "2-a.gif").write_bytes(b"cached")
    store._missing.add(store._sprite_url(2, animated=False, shiny=False, back=True))
    async with httpx.AsyncClient() as client:
        await store.prefetch(client, 2, animated=True, shiny=False)
        await store.prefetch(client, 2, animated=False, shiny=False, back=True)
        # No animated art past #649: nothing to fetch.
        await store.prefetch(client, 700, animated=True, shiny=False)
    assert (tmp_path / "2-a.gif").read_bytes() == b"cached"
    assert sorted(p.name for p in tmp_path.iterdir()) == ["2-a.gif"]
