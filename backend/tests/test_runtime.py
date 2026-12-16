from datetime import UTC, datetime, timezone
from pathlib import Path
from zoneinfo import ZoneInfo

import pytest

from app import balance as B
from app.balance import ItemKind, Rarity
from app.config import Settings
from app.runtime import AppRuntime, evolution_source, evolution_stages
from app.schemas import ChainSlot, DexChainSpecies, DexEntryView
from app.state import DexEntry

from .test_companion import StubPoke, three_stage_line
from .test_game_rules import slowpoke


def settings(tmp_path: Path, **kw) -> Settings:
    (tmp_path / "claude" / "projects").mkdir(parents=True, exist_ok=True)
    return Settings(
        data_dir=tmp_path / "data",
        claude_roots=[tmp_path / "claude" / "projects"],
        credentials_file=tmp_path / "claude" / ".credentials.json",
        poll_interval=60,
        limits_enabled=False,
        limits_interval=300,
        timezone=ZoneInfo("UTC"),
        **kw,
    )


@pytest.fixture
def rt(tmp_path) -> AppRuntime:
    runtime = AppRuntime(settings(tmp_path))
    stub = StubPoke({1: three_stage_line()})
    stub.details[3] = slowpoke()
    stub.details[2] = slowpoke()
    runtime.poke = stub
    runtime.companion.poke = stub
    return runtime


async def test_the_full_state_view_builds_with_an_active_pokemon_and_a_dex(rt):
    await rt.refresh()
    state = rt.store.state
    state.used_since_install = 20_000_000_000
    state.egg_usage = B.EGG_HATCH_THRESHOLD
    await rt.companion._hatch()
    state.dex.append(
        DexEntry(
            id="old",
            base_id=1,
            final_id=3,
            chain_order=[1, 2, 3],
            rarity=Rarity.COMMON,
            caught_at=datetime(2026, 9, 1, tzinfo=timezone.utc),
            is_shiny=True,
            names={"3": {"en": "Mon3", "fr": "Monfr"}},
        )
    )
    state.inventory[ItemKind.RARE_CANDY.value] = 3
    view = rt.build_state()

    assert view.collection.catch_log[0].is_active
    species = {s.species_id: s for s in view.collection.pokedex}
    assert set(species) == {1, 2, 3}
    assert species[1].is_raising and species[1].has_normal and species[1].is_shiny
    assert species[3].is_shiny and not species[3].has_normal
    assert "Monfr" in species[3].search_names
    candy = next(b for b in view.bag if b.kind == "rareCandy")
    assert candy.max_use == 3 and len(candy.previews) == 3
    assert all(e.buyable for e in view.shop.eggs)
    assert view.companion.active.level == 5


async def test_eggs_are_locked_during_the_egg_stage(rt):
    view = rt.build_state()
    assert all(not e.buyable and e.locked_reason for e in view.shop.eggs)


async def test_detail_lists_final_form_individuals_only(rt):
    rt.store.state.dex.append(
        DexEntry(id="g", base_id=1, final_id=3, chain_order=[1, 2, 3], rarity=Rarity.COMMON)
    )
    from app.state import migrate_profiles

    migrate_profiles(rt.store.state)
    detail = await rt.pokemon_detail(3)
    assert [i.id for i in detail.individuals] == ["g"]
    ind = detail.individuals[0]
    assert ind.level == 100 and ind.ability_name in {"oblivious", "own-tempo", "regenerator"}
    assert len(ind.stats) == 6 and ind.stat_scale >= 300
    assert (await rt.pokemon_detail(2)).individuals == []


async def test_pokedex_cells_list_every_form_with_per_form_ownership(rt):
    from app.state import migrate_profiles

    state = rt.store.state
    rt.poke.details[413] = slowpoke()
    rt.poke.form_names_by_id[10034] = {"en": "Sandy Cloak", "fr": "Cape Sable"}
    state.language = "fr"
    state.dex += [
        DexEntry(id="s", base_id=412, final_id=414, chain_order=[412, 414], form="sandy"),
        DexEntry(id="t", base_id=412, final_id=413, chain_order=[412, 413], form="trash",
                 is_shiny=True),
        DexEntry(id="u", base_id=201, final_id=201, chain_order=[201]),
    ]
    migrate_profiles(state)
    species = {s.species_id: s for s in rt.build_state().collection.pokedex}

    burmy = {f.form: f for f in species[412].forms}
    assert list(burmy) == ["plant", "sandy", "trash"]
    assert burmy["sandy"].has_normal and burmy["sandy"].label == "Cape Sable"
    assert burmy["trash"].is_shiny and not burmy["trash"].has_normal
    assert not (burmy["plant"].has_normal or burmy["plant"].is_shiny)
    # Mothim has a single appearance; an entry without a letter is an Unown A.
    assert species[414].forms == []
    unown = {f.form: f for f in species[201].forms if f.has_normal}
    assert list(unown) == ["a"] and unown["a"].label == "A"

    trash = await rt.pokemon_detail(413, "trash")
    assert [i.id for i in trash.individuals] == ["t"] and trash.individuals[0].form == "trash"
    assert (await rt.pokemon_detail(413, "sandy")).individuals == []


async def test_a_gigantamax_individual_fills_its_own_dex_slot(rt):
    from app.state import migrate_profiles

    state = rt.store.state
    rt.poke.details[6] = slowpoke()
    state.dex.append(
        DexEntry(id="g", base_id=4, final_id=6, chain_order=[4, 5, 6], is_shiny=True, form="gmax")
    )
    migrate_profiles(state)
    species = {s.species_id: s for s in rt.build_state().collection.pokedex}
    charizard = {f.form: f for f in species[6].forms}
    assert [(f.form, f.label) for f in species[6].forms] == [
        ("normal", "Normal Form"), ("gmax", "Gigantamax Form")
    ]
    assert charizard["gmax"].is_shiny and not charizard["normal"].is_shiny
    assert species[4].forms == [] and species[5].forms == []
    detail = await rt.pokemon_detail(6, "gmax")
    assert [i.form for i in detail.individuals] == ["gmax"]
    assert (await rt.pokemon_detail(6, "normal")).individuals == []


def test_form_names_and_sprite_urls_follow_pokeapi_naming(tmp_path):
    from app.pokeapi import parse_form_names
    from app.sprites import SpriteStore

    raw = {"form_names": [
        {"language": {"name": "ja-hrkt"}, "name": "スカイフォルム"},
        {"language": {"name": "en"}, "name": "Sky Forme"},
        {"language": {"name": "it"}, "name": "Forma Cielo"},
    ]}
    assert parse_form_names(raw) == {"ja-Hrkt": "スカイフォルム", "en": "Sky Forme"}

    store = SpriteStore(tmp_path)
    url = store._sprite_url
    assert url(492, animated=True, shiny=False, form="sky").endswith("/animated/492-sky.gif")
    assert url(492, animated=False, shiny=True, form="sky").endswith("/pokemon/shiny/10006.png")
    assert url(412, animated=False, shiny=False, form="sandy").endswith("/pokemon/412-sandy.png")
    assert url(414, animated=True, shiny=False, form="sandy").endswith("/animated/414.gif")
    assert store.cache_key(492, animated=True, shiny=False, form="land") == "492-a"


async def test_refresh_records_the_ledger_and_takes_a_snapshot(rt, tmp_path):
    rt.store.state.used_since_install = 1
    await rt.refresh()
    assert rt.store.state.token_ledger_since is not None
    assert len(rt.store.list_snapshots()) == 1
    recap = rt.recap("week", 0)
    assert len(recap.buckets) == 7


def test_account_folders_are_discovered_and_scanned(tmp_path):
    work = tmp_path / "accounts" / ".claude-work"
    work.mkdir(parents=True)
    (work / ".claude.json").write_text('{"oauthAccount": {"emailAddress": "me@work.example"}}')
    (tmp_path / "accounts" / ".claude-old").mkdir()
    (tmp_path / "accounts" / ".claude-old" / ".claude.json").write_text('{"oauthAccount": null}')
    rt = AppRuntime(settings(tmp_path, accounts_root=tmp_path / "accounts"))
    rt._sync_account_folders()
    assert [a.fallback_title for a in rt.extra_accounts] == [".claude-work"]
    assert rt.extra_accounts[0].title == "me@work.example"
    assert work / "projects" in rt.usage.roots


def test_snapshots_keep_the_newest_ten(tmp_path):
    from datetime import timedelta

    from app.state import StateStore

    store = StateStore(tmp_path / "state.json")
    base = datetime(2026, 9, 1, tzinfo=timezone.utc).astimezone()
    for n in range(15):
        store.state.used_since_install = n
        store.create_snapshot(base + timedelta(hours=n))
    snaps = store.list_snapshots()
    assert len(snaps) == 10
    assert snaps[0].lifetime_tokens == 14 and snaps[-1].lifetime_tokens == 5


def test_auto_snapshots_wait_twelve_hours_and_need_progress(tmp_path):
    from datetime import timedelta

    from app.state import StateStore

    store = StateStore(tmp_path / "state.json")
    now = datetime(2026, 9, 1, tzinfo=timezone.utc).astimezone()
    assert not store.auto_snapshot(now), "nothing to keep yet"
    store.state.used_since_install = 1
    assert store.auto_snapshot(now)
    assert not store.auto_snapshot(now + timedelta(hours=1))
    assert store.auto_snapshot(now + timedelta(hours=13))


def test_a_corrupt_save_is_moved_aside_and_recovered_from_a_snapshot(tmp_path):
    from app.state import StateStore

    store = StateStore(tmp_path / "state.json")
    store.state.used_since_install = 77_777
    store.save()
    store.create_snapshot()
    (tmp_path / "state.json").write_text("{not json")
    recovered = StateStore(tmp_path / "state.json")
    assert recovered.state.used_since_install == 77_777
    assert (tmp_path / "state.json.corrupt").read_text() == "{not json"


def test_a_save_that_fails_validation_is_kept_not_overwritten(tmp_path):
    from app.state import StateStore

    (tmp_path / "state.json").write_text('{"dex": "not a list"}')
    StateStore(tmp_path / "state.json").save()
    assert (tmp_path / "state.json.corrupt").read_text() == '{"dex": "not a list"}'


def _session(root: Path, name: str, msg: str, out: int) -> None:
    import json

    root.mkdir(parents=True, exist_ok=True)
    ts = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    line = {
        "type": "assistant",
        "timestamp": ts,
        "requestId": msg,
        "message": {"id": msg, "model": "claude-opus-5", "usage": {"output_tokens": out}},
    }
    (root / name).write_text(json.dumps(line) + "\n")


async def test_an_account_folder_that_drops_out_and_returns_is_not_credited_twice(tmp_path):
    work = tmp_path / "accounts" / ".claude-work"
    work.mkdir(parents=True)
    (work / ".claude.json").write_text('{"oauthAccount": {"emailAddress": "me@work.example"}}')
    rt = AppRuntime(settings(tmp_path, accounts_root=tmp_path / "accounts"))
    _session(tmp_path / "claude" / "projects" / "p", "a.jsonl", "m1", 1000)
    _session(work / "projects" / "p", "b.jsonl", "m2", 600)
    await rt.refresh()  # seeds the baseline
    _session(tmp_path / "claude" / "projects" / "p", "c.jsonl", "m3", 100)
    await rt.refresh()
    assert rt.store.state.used_since_install == 100

    # The folder's login file is unreadable for one refresh, then comes back.
    (work / ".claude.json").write_text("{half-written")
    await rt.refresh()
    (work / ".claude.json").write_text('{"oauthAccount": {"emailAddress": "me@work.example"}}')
    await rt.refresh()
    assert rt.store.state.used_since_install == 100


def test_duplicate_labels_get_distinct_ids(tmp_path):
    from app.accounts import discover

    a, b = tmp_path / "a", tmp_path / "b"
    a.mkdir()
    b.mkdir()
    found = discover([("work", a), ("work", b)], None, [])
    assert len({f.id for f in found}) == 2


def test_recap_survives_mixed_naive_dates_and_huge_offsets(rt):
    from app.state import sanitize

    rt.store.state.dex = [
        DexEntry(id="n", base_id=1, final_id=3, caught_at=datetime(2026, 9, 28, 10)),
        DexEntry(
            id="a", base_id=1, final_id=3, caught_at=datetime(2026, 9, 28, 11, tzinfo=timezone.utc)
        ),
    ]
    sanitize(rt.store.state)
    assert all(e.caught_at.tzinfo is not None for e in rt.store.state.dex)
    rt.recap("week", 0)
    rt.recap("year", -100_000)


def test_only_session_and_all_model_weekly_windows_pay_out(rt):
    from app.limits import LimitStatus, LimitWindow

    rt.default_account.status = LimitStatus(
        windows=[
            LimitWindow("session", "5-hour", "session", 100.0),
            LimitWindow("weekly_all", "Weekly", "weekly", 100.0),
            LimitWindow("weekly_opus", "Weekly (Opus)", "weekly_scoped", 100.0),
            LimitWindow("monthly:all", "Monthly", "monthly", 100.0),
        ]
    )
    keys = [w.key for w in rt._candy_windows([rt.default_account])]
    assert keys == ["session", "weekly_all"]


async def test_every_selectable_candy_count_has_a_preview(rt):
    from app import runtime as R

    await test_the_full_state_view_builds_with_an_active_pokemon_and_a_dex(rt)
    rt.store.state.inventory[ItemKind.RARE_CANDY.value] = 500
    rt.store.state.active.rarity = Rarity.LEGENDARY
    rt.companion.set_growth_difficulty(2.0)
    candy = next(b for b in rt.build_state().bag if b.kind == "rareCandy")
    assert candy.max_use == R.MAX_CANDY_PREVIEWS
    assert len(candy.previews) == candy.max_use


def test_shop_items_report_how_many_can_be_bought_at_once(rt):
    rt.store.state.used_since_install = 1_200_000_000
    items = {i.kind: i.max_count for i in rt.build_state().shop.items}
    incenses = {f"{r}Incense": 1 for r in ("kanto", "johto", "hoenn", "sinnoh", "unova")}
    assert items == {"rareCandy": 2, "mint": 12, "shinyCharm": 0, **incenses}


# ------------------------------------------------------------- 2.5.7 views


async def test_the_state_carries_the_trend_series_grid_and_streak(rt):
    await rt.refresh()
    usage = rt.build_state().usage
    assert len(usage.rolling_daily) == 21
    assert usage.rolling_daily[-1].date == usage.today_date
    assert len(usage.activity.weeks) == 16 and all(len(w) == 7 for w in usage.activity.weeks)
    assert usage.streak.days == 0


async def test_the_grid_and_streak_read_the_ledger_before_the_first_scan(rt):
    today = datetime.now(rt.settings.timezone).date()
    rt.store.state.token_ledger = {today.isoformat(): 500}
    usage = rt.build_state().usage
    assert usage.streak.days == 1 and usage.streak.includes_today
    assert usage.activity.peak == 500


def test_agent_events_reach_the_state_only_when_asked_for(rt):
    rt.agent.post("waiting", "api", "Allow edit?")
    plain = rt.build_state().agent
    assert plain.latest_seq == 1 and plain.events == []
    asked = rt.build_state(agent_after=0).agent
    assert [(e.state, e.label, e.message) for e in asked.events] == [
        ("waiting", "api", "Allow edit?")
    ]
    assert rt.build_state(agent_after=1).agent.events == []


def test_display_preferences_round_trip_and_unknown_values_reset(tmp_path):
    first = AppRuntime(settings(tmp_path))
    prefs = first.prefs.prefs
    prefs.daily_trend_window = "7d"
    prefs.activity_view = "recentHeatmap"
    prefs.growth_in_title = True
    prefs.always_faces_back = True
    first.prefs.save()
    meta = AppRuntime(settings(tmp_path)).build_state().meta
    assert (meta.daily_trend_window, meta.activity_view) == ("7d", "recentHeatmap")
    assert meta.growth_in_title and meta.always_faces_back

    path = first.settings.preferences_file
    path.write_text('{"daily_trend_window": "3d", "activity_view": "pie"}')
    meta = AppRuntime(settings(tmp_path)).build_state().meta
    assert (meta.daily_trend_window, meta.activity_view) == ("14d", "monthlyBars")


async def test_growth_prayers_and_back_view_reach_the_companion_view(rt):
    rt.store.state.egg_usage = 1_450_000
    rt.companion.pray()
    view = rt.build_state().companion
    assert (view.growth.kind, view.growth.percent) == ("hatch", 29)
    assert view.egg.prayers == 1
    assert not view.faces_back, "an egg has no back to show"

    await rt.refresh()
    rt.store.state.egg_usage = B.EGG_HATCH_THRESHOLD
    await rt.companion._hatch()
    rt.prefs.prefs.always_faces_back = True
    view = rt.build_state().companion
    assert view.faces_back and view.growth.kind == "growth"
    assert [e.kind for e in view.events] == ["hatch"]
    rt.poke.details[1] = slowpoke()
    detail = await rt.pokemon_detail(rt.store.state.active.current_id)
    assert detail.individuals[0].prayers == 1


def test_region_progress_agrees_with_the_pokedex_cells(rt):
    state = rt.store.state
    state.dex.append(DexEntry(id="a", base_id=1, final_id=3, chain_order=[1, 2, 3]))
    state.dex.append(DexEntry(id="b", base_id=152, final_id=153, chain_order=[152, 153],
                              is_shiny=True))
    collection = rt.build_state().collection
    for r in collection.dex_progress.regions:
        cells = [s for s in collection.pokedex if r.first <= s.species_id <= r.last]
        assert r.owned == len(cells)
        assert r.shiny_owned == sum(1 for s in cells if s.is_shiny)
    assert collection.dex_progress.badges == []


# ---------------------------------------------------------------- evolution line


def entry_view(
    entry_id: str,
    chain: list[int],
    caught_at: str | None = "2023-11-14T22:13:20+00:00",
    shiny: bool = False,
    form: str | None = None,
    active: bool = False,
) -> DexEntryView:
    return DexEntryView(
        id=entry_id,
        is_active=active,
        base_id=chain[0],
        final_id=chain[-1],
        final_name=f"Mon{chain[-1]}",
        rarity=Rarity.COMMON,
        is_shiny=shiny,
        nature=None,
        nature_label=None,
        caught_at=caught_at,
        form=form,
        chain=[DexChainSpecies(species_id=s, name=f"Mon{s}") for s in chain],
    )


def slot(species_id: int | None, current: bool = False, reached: bool = True) -> ChainSlot:
    return ChainSlot(
        species_id=species_id,
        name=f"Mon{species_id}" if species_id else None,
        reached=reached,
        is_current=current,
        mystery=not reached,
    )


def source(entries, selected=None, species_id=2, form=None, shiny=False) -> str | None:
    chosen = evolution_source(selected, entries, species_id, form, shiny)
    return chosen.id if chosen else None


def test_a_finished_individual_shows_its_chain_ending_on_this_page():
    assert evolution_stages(entry_view("v", [1, 2, 3]), 3, None) == [
        slot(1), slot(2), slot(3, current=True)
    ]


def test_the_individual_being_raised_shows_the_home_line():
    home = [slot(1), slot(2, current=True), slot(None, reached=False)]
    raised = entry_view("r", [1, 2], caught_at=None, active=True)
    assert evolution_stages(raised, 2, home) == home
    # Without the Home line it falls back to the path it went through.
    assert evolution_stages(raised, 2, []) == [slot(1), slot(2, current=True)]


def test_a_single_stage_line_is_hidden():
    assert evolution_stages(entry_view("l", [144]), 144, None) == []
    assert evolution_stages(entry_view("l", [144], active=True), 144, [slot(144, True)]) == []


def test_an_earlier_stage_page_shows_the_line_of_an_individual_that_passed_through():
    venusaur = entry_view("venusaur", [1, 2, 3])
    assert source([venusaur]) == "venusaur"
    assert evolution_stages(venusaur, 2, None) == [slot(1), slot(2, current=True), slot(3)]


def test_a_selected_individual_that_evolved_wins_over_a_longer_line():
    ivysaur = entry_view("ivysaur", [1, 2])
    venusaur = entry_view("venusaur", [1, 2, 3], caught_at="2027-01-15T08:00:00+00:00")
    assert source([ivysaur, venusaur], selected=ivysaur) == "ivysaur"


def test_an_individual_released_before_evolving_shows_a_longer_recorded_line():
    # Nidoran's page: the only individual ending there was released at its first stage.
    released = entry_view("released", [32], caught_at="2027-01-15T08:00:00+00:00")
    nidoking = entry_view("nidoking", [32, 33, 34], caught_at="2020-09-13T12:26:40+00:00")
    assert source([released, nidoking], selected=released, species_id=32) == "nidoking"
    assert evolution_stages(nidoking, 32, None) == [slot(32, current=True), slot(33), slot(34)]
    # Nothing longer recorded: the single stage stays hidden.
    legendary = entry_view("legendary", [144])
    assert source([legendary], selected=legendary, species_id=144) == "legendary"
    assert evolution_stages(legendary, 144, None) == []


def test_the_longest_line_wins_over_a_more_recent_shorter_one():
    ivysaur = entry_view("ivysaur", [1, 2], caught_at="2027-01-15T08:00:00+00:00")
    venusaur = entry_view("venusaur", [1, 2, 3], caught_at="2020-09-13T12:26:40+00:00")
    assert source([ivysaur, venusaur], species_id=1) == "venusaur"
    assert source([venusaur, ivysaur], species_id=1) == "venusaur"


def test_the_choice_among_several_entries_is_deterministic():
    old = entry_view("old", [1, 2, 3], caught_at="2020-09-13T12:26:40+00:00")
    new = entry_view("new", [1, 2, 3], caught_at="2023-11-14T22:13:20+00:00")
    raising = entry_view("raising", [1, 2], caught_at=None, active=True)
    # The individual being raised first, else the most recent record, whatever the order.
    assert source([old, new, raising]) == "raising"
    assert source([old, new, raising.model_copy(update={"is_active": False})]) == "new"
    assert source([new, old]) == "new"
    # Equal times fall back to the id.
    assert source([entry_view("a", [1, 2, 3]), entry_view("b", [1, 2, 3])]) == "b"
    assert source([entry_view("b", [1, 2, 3]), entry_view("a", [1, 2, 3])]) == "b"


def test_only_entries_in_the_shown_appearance_and_form_count():
    normal = entry_view("normal", [1, 2, 3], caught_at="2020-09-13T12:26:40+00:00")
    shiny = entry_view("shiny", [1, 2, 3], shiny=True)
    assert source([normal, shiny], shiny=False) == "normal"
    assert source([normal, shiny], shiny=True) == "shiny"
    plant = entry_view("plant", [412, 413], caught_at="2027-01-15T08:00:00+00:00", form="plant")
    sandy = entry_view("sandy", [412, 413], form="sandy")
    assert source([plant, sandy], species_id=413, form="sandy") == "sandy"
    # Mothim has one look, whatever the cloak: the latest catch wins.
    mothims = [
        entry_view("p", [412, 414], caught_at="2027-01-15T08:00:00+00:00", form="plant"),
        entry_view("s", [412, 414], form="sandy"),
    ]
    assert source(mothims, species_id=414) == "p"


def test_no_entry_through_this_species_hides_the_line():
    assert source([entry_view("charizard", [4, 5, 6])]) is None
    assert source([]) is None


async def test_the_detail_page_carries_the_evolution_lines(rt):
    from app.state import MonState, migrate_profiles

    state = rt.store.state
    rt.poke.details[1] = slowpoke()
    state.dex += [
        DexEntry(id="v", base_id=1, final_id=3, chain_order=[1, 2, 3],
                 names={str(s): {"en": f"Mon{s}"} for s in (1, 2, 3)}),
        DexEntry(id="s", base_id=1, final_id=1, chain_order=[1], is_shiny=True,
                 released_at=datetime(2026, 9, 1, tzinfo=UTC), names={"1": {"en": "Mon1"}}),
    ]
    migrate_profiles(state)

    venusaur = await rt.pokemon_detail(3)
    line = venusaur.individuals[0].evolution
    assert line.entry_id == "v"
    assert [(s.species_id, s.name, s.is_current) for s in line.stages] == [
        (1, "Mon1", False), (2, "Mon2", False), (3, "Mon3", True)
    ]
    # No individual ends on Ivysaur: the page line comes from the Venusaur that passed through.
    ivysaur = await rt.pokemon_detail(2)
    assert ivysaur.individuals == []
    assert [(e.entry_id, e.shown_form, e.is_shiny) for e in ivysaur.evolutions] == [
        ("v", None, False)
    ]
    assert [s.is_current for s in ivysaur.evolutions[0].stages] == [False, True, False]
    # The shiny Bulbasaur was released at its first stage: no line of its own colours.
    bulbasaur = await rt.pokemon_detail(1)
    assert [i.id for i in bulbasaur.individuals] == ["s"]
    assert bulbasaur.individuals[0].evolution is None
    assert [e.entry_id for e in bulbasaur.evolutions] == ["v"]

    # An Ivysaur being raised shows the Home card's line, its next stage still hidden.
    state.active = MonState(
        base_id=1, current_id=2, path_ids=[1, 2], planned_path_ids=[1, 2, 3], stage_index=1,
        total_forms=3,
    )
    migrate_profiles(state)
    rt.companion.current_line = three_stage_line()
    raising = await rt.pokemon_detail(2)
    line = raising.individuals[0].evolution
    assert raising.individuals[0].is_active
    assert line.stages == rt.build_state().companion.active.chain
    assert [(s.species_id, s.is_current, s.mystery) for s in line.stages] == [
        (1, False, False), (2, True, False), (None, False, True)
    ]
    # The Bulbasaur page now follows the one being raised over the longer recorded line.
    assert [e.entry_id for e in (await rt.pokemon_detail(1)).evolutions] == [
        raising.individuals[0].id
    ]

# --------------------------------------------- hatch generations and Regional Incense


def test_incense_reaches_the_shop_bag_and_companion_views(rt):
    rt.store.state.inventory = {"kantoIncense": 1, "johtoIncense": 1}
    view = rt.build_state()
    shop = {i.kind: i for i in view.shop.items}
    assert (shop["kantoIncense"].label, shop["kantoIncense"].region) == ("Kanto Incense", "kanto")
    assert shop["kantoIncense"].description.endswith("a Pokémon from Kanto.")
    bag = {b.kind: b for b in view.bag}
    assert bag["kantoIncense"].usable and bag["kantoIncense"].hint == "Kanto chance ↑ · next hatch"

    rt.companion.burn_incense(ItemKind.KANTO_INCENSE)
    view = rt.build_state()
    assert view.companion.burning_incense == "Kanto Incense burning"
    johto = next(b for b in view.bag if b.kind == "johtoIncense")
    assert not johto.usable and johto.blocked_reason.startswith("Kanto Incense is already burning")


def test_hatch_generations_reach_the_meta_and_the_dex_progress(rt):
    meta = rt.build_state().meta
    assert [(r.key, r.generation, r.selected) for r in meta.hatch_regions][4:6] == [
        ("unova", 5, True),
        ("kalos", 6, False),
    ]
    progress = rt.build_state().collection.dex_progress
    assert (len(progress.regions), progress.national_total) == (5, 649)
    rt.companion.set_hatch_region("paldea", True)
    progress = rt.build_state().collection.dex_progress
    assert (len(progress.regions), progress.national_total) == (9, 1025)
