import asyncio
import io
import os
import tarfile
from datetime import UTC, datetime
from pathlib import Path

import pytest

from app import battle_engine
from app.balance import Rarity
from app.battle import BattleSession, PeerGone, PeerRefused
from app.battle_engine import PACKAGES, BattleEngine, ChoiceRejected, verifies
from app.battle_models import (
    BattlePlayer,
    BattleSnapshot,
    BattleTeamMember,
    PeerEvent,
    PeerHello,
    SnapshotRequest,
    SnapshotSide,
    clean_chat,
    eligible,
    entry_name,
    is_choice,
    peer_url,
    pick_team,
    reachable_addresses,
    team_member,
)
from app.profile import IVs, KnownMove, PokemonProfile
from app.state import DexEntry, SaveState


def _entry(species_id: int, name: str, level: int = 50, **fields: object) -> DexEntry:
    profile = PokemonProfile.generate(species_id)
    profile.level = level
    return DexEntry(
        base_id=species_id,
        final_id=species_id,
        chain_order=[species_id],
        rarity=Rarity.COMMON,
        caught_at=datetime(2026, 1, species_id % 28 + 1, tzinfo=UTC),
        profile=profile,
        names={str(species_id): {"en": name, "fr": f"{name}-fr"}},
        **fields,
    )


def _member(dex: int, level: int, moves: list[str], name: str) -> BattleTeamMember:
    return BattleTeamMember(
        dex=dex, name=name, level=level, moves=moves, gender="M", nature="adamant"
    )


# -- team building ---------------------------------------------------------------------------


def test_a_team_member_carries_the_profile_at_its_real_level():
    entry = _entry(3, "Venusaur", level=63, is_shiny=True, nature="modest")
    assert entry.profile is not None
    entry.profile.gender = "female"
    entry.profile.ability_name = "chlorophyll"
    entry.profile.ivs = IVs(
        hp=31, attack=1, defense=2, special_attack=3, special_defense=4, speed=5
    )
    entry.profile.moves = [KnownMove(name="vine-whip", learned_at_level=1)]

    member = team_member(entry, entry_name(entry, "fr"))

    assert member.model_dump() == {
        "dex": 3,
        "name": "Venusaur-fr",
        "level": 63,
        "gender": "F",
        "shiny": True,
        "nature": "modest",
        "ability": "chlorophyll",
        "moves": ["vine-whip"],
        "ivs": {"hp": 31, "atk": 1, "def": 2, "spa": 3, "spd": 4, "spe": 5},
        # Venusaur has a Gigantamax form, so its usual look is named.
        "sprite": "normal",
    }


def test_unknown_gender_and_a_form_reach_the_simulator_as_given():
    entry = _entry(201, "Unown", form="b")
    assert entry.profile is not None
    entry.profile.gender = None
    member = team_member(entry, entry_name(entry, "en"))
    assert member.gender == ""
    assert member.sprite == "b"
    assert member.name == "Unown [B]"


def test_only_kept_pokedex_entries_with_a_profile_can_battle():
    kept = _entry(25, "Pikachu")
    released = _entry(4, "Charmander", released_at=datetime(2026, 2, 1, tzinfo=UTC))
    no_profile = _entry(7, "Squirtle")
    no_profile.profile = None
    state = SaveState(dex=[kept, released, no_profile])
    assert [e.id for e in eligible(state)] == [kept.id]


def test_species_past_gen_5_cannot_battle_under_gen_5_rules():
    unova = _entry(649, "Genesect")
    kalos = _entry(650, "Chespin")
    state = SaveState(dex=[unova, kalos])
    assert [e.id for e in eligible(state)] == [unova.id]


def test_a_team_is_one_to_three_distinct_eligible_pokemon_in_order():
    a, b, c, d = (_entry(n, f"#{n}") for n in (1, 4, 7, 25))
    state = SaveState(dex=[a, b, c, d])
    assert [e.id for e in pick_team(state, [c.id, a.id])] == [c.id, a.id]
    for ids in ([], [a.id, b.id, c.id, d.id], [a.id, a.id], ["nope"]):
        with pytest.raises(ValueError):
            pick_team(state, ids)


# -- untrusted guest input ------------------------------------------------------------------


def test_a_guest_team_member_is_clamped_not_trusted():
    member = BattleTeamMember.model_validate(
        {
            "dex": "9",
            "name": "x" * 100,
            "level": 1e9,
            "gender": "X",
            "shiny": "yes",
            "nature": "n" * 50,
            "ability": "a" * 99,
            "moves": ["m" * 90, 7, "", "tackle", "growl", "bite"],
            "ivs": {"hp": 99, "atk": -4, "def": "31", "spa": float("nan"), "evil": 1},
            "sprite": "s" * 500,
        }
    )
    assert member.dex == 0
    assert len(member.name) == 24
    assert member.level == 100
    assert (member.gender, member.shiny) == ("", False)
    assert (len(member.nature), len(member.ability), len(member.sprite)) == (20, 40, 40)
    assert member.moves == ["m" * 40, "tackle"]
    assert member.ivs == {"hp": 31, "atk": 0, "def": 0, "spa": 0, "spd": 0, "spe": 0}


def test_a_guest_player_keeps_three_pokemon_and_a_short_name():
    player = BattlePlayer.model_validate(
        {"name": "  Gary \n  Oak " + "!" * 40, "team": [{"dex": n} for n in range(1, 50)]}
    )
    assert player.name == ("Gary Oak " + "!" * 40)[:24]
    assert [m.dex for m in player.team] == [1, 2, 3]
    assert BattlePlayer.model_validate({"name": "   ", "team": []}).name == "Trainer"


def test_choices_and_chat_are_bounded():
    assert is_choice("move 1") and is_choice("switch 6")
    for bad in ("move 7", "move 1 ", "team 123", "switch", "move 1\nmove 2"):
        assert not is_choice(bad)
    assert clean_chat("  gl hf  ") == "gl hf"
    assert len(clean_chat("x" * 5000)) == 200
    assert clean_chat(None) == ""


def test_addresses_typed_by_a_player():
    assert peer_url("192.168.1.20") == "http://192.168.1.20:8420"
    assert peer_url(" 192.168.1.20:9000 ") == "http://192.168.1.20:9000"
    assert peer_url("ptb.lan") == "http://ptb.lan:8420"
    assert peer_url("https://ptb.example/") == "https://ptb.example"
    assert peer_url("[fe80::1]:8420") == "http://[fe80::1]:8420"
    for bad in ("", " ", "127.0.0.1:", "127.0.0.1:port", "a b", "ftp://x", "u:p@host",
                "host/path", "host?q=1", "127.0.0.1:99999"):
        assert peer_url(bad) is None, bad


def test_this_instance_shows_an_address_only_when_it_knows_one():
    assert reachable_addresses("10.0.0.5:8420, 10.8.0.2:8420", "http://localhost:8420/") == [
        "10.0.0.5:8420",
        "10.8.0.2:8420",
    ]
    assert reachable_addresses(None, "http://192.168.1.20:8420/") == ["192.168.1.20:8420"]
    assert reachable_addresses("", "https://ptb.example/") == ["https://ptb.example"]
    for loopback in ("http://localhost:8420/", "http://127.0.0.1:8420/", "http://[::1]:8420/"):
        assert reachable_addresses(None, loopback) == []


# -- simulator packages ---------------------------------------------------------------------


def test_the_permission_switch_follows_the_node_version():
    assert battle_engine.permission_flag("v24.24.0\n") == "--permission"
    assert battle_engine.permission_flag("v22.13.1") == "--permission"
    assert battle_engine.permission_flag("v22.12.0") == "--experimental-permission"
    assert battle_engine.permission_flag("v20.19.2") == "--experimental-permission"
    assert battle_engine.permission_flag("v18.20.8") is None
    assert battle_engine.permission_flag("") is None


def test_package_pins_reject_tampered_archives():
    archive = b"not the real tarball"
    assert not verifies(archive, PACKAGES[0].sha512)
    assert verifies(
        archive,
        "MRqvs50psUtGELoeBcJwDUi7lT6RUXBzTHsU3U701V/DIouBQSZo+tx5xSXDJLEcItepyZPjIncx8Xy4qPFlKw==",
    )
    assert PACKAGES[0].url == "https://registry.npmjs.org/@pkmn/sim/-/sim-0.11.0.tgz"


def _tarball(files: dict[str, bytes], links: tuple[str, ...] = ()) -> bytes:
    buffer = io.BytesIO()
    with tarfile.open(fileobj=buffer, mode="w:gz") as tar:
        for name, data in files.items():
            info = tarfile.TarInfo(name)
            info.size = len(data)
            tar.addfile(info, io.BytesIO(data))
        for name in links:
            info = tarfile.TarInfo(name)
            info.type = tarfile.SYMTYPE
            info.linkname = "/etc/passwd"
            tar.addfile(info)
    return buffer.getvalue()


def test_unpacking_keeps_regular_files_inside_the_package(tmp_path):
    archive = _tarball(
        {
            "package/package.json": b"{}",
            "package/build/cjs/index.js": b"js",
            "package/build/cjs/index.js.map": b"map",
            "package/build/esm/index.mjs": b"esm",
            "package/index.d.ts": b"types",
            "package/../../escape.js": b"evil",
            "elsewhere/file.js": b"evil",
        },
        links=("package/link.js",),
    )
    package = PACKAGES[1]
    battle_engine.unpack(archive, package, tmp_path)

    root = tmp_path / "node_modules" / package.name
    found = sorted(p.relative_to(root).as_posix() for p in root.rglob("*") if p.is_file())
    assert found == [".installed-6.0.0", "build/cjs/index.js", "package.json"]
    assert not (tmp_path / "escape.js").exists()
    assert not battle_engine.is_installed(tmp_path)


async def test_the_engine_refuses_to_start_without_packages(tmp_path):
    with pytest.raises(battle_engine.EngineUnavailable):
        await BattleEngine.launch(tmp_path)


# -- the session state machine (no network: the host side is driven directly) -------------


def _snapshot(kind: str = "move") -> BattleSnapshot:
    side = SnapshotSide(name="Gary", team=[])
    return BattleSnapshot(
        turn=1, ended=False, winner="", log=["== Turn 1 =="], me=side, foe=side,
        request=SnapshotRequest(kind=kind),
    )


class Clock:
    def __init__(self) -> None:
        self.now = 1000.0

    def __call__(self) -> float:
        return self.now


def _host(tmp_path: Path, clock: Clock | None = None) -> BattleSession:
    session = BattleSession(tmp_path, clock=clock or Clock())
    session.enter_lobby(BattlePlayer(name="Ash", team=[_member(3, 50, ["vine-whip"], "Venusaur")]))
    return session


def _hello(name: str = "Gary", version: int = 1) -> PeerHello:
    return PeerHello(
        version=version, player=BattlePlayer(name=name, team=[_member(9, 50, ["water-gun"], "B")])
    )


async def test_a_challenge_waits_for_the_host_to_answer(tmp_path):
    host = _host(tmp_path)
    with pytest.raises(PeerRefused) as refused:
        host.peer_hello(_hello(version=2))
    assert refused.value.status == 426

    reply = host.peer_hello(_hello())
    assert (host.phase, host.opponent, reply.name) == ("incoming", "Gary", "Ash")
    # One battle at a time.
    with pytest.raises(PeerRefused) as busy:
        host.peer_hello(_hello("Eve"))
    assert busy.value.status == 409


async def test_a_guest_with_the_hosts_name_is_told_apart(tmp_path):
    host = _host(tmp_path)
    host.peer_hello(_hello("Ash"))
    assert host.opponent == "Ash (2)"


async def test_declining_hangs_up_on_the_guest(tmp_path):
    host = _host(tmp_path)
    token = host.peer_hello(_hello()).token
    waiting = asyncio.create_task(host.peer_events(token, after=0))
    await asyncio.sleep(0)
    host.decline()
    with pytest.raises(PeerGone):
        await waiting
    with pytest.raises(PeerGone):
        await host.peer_events(token, after=0)
    assert (host.phase, host.notice) == ("lobby", None)


async def test_events_wake_a_waiting_guest_and_only_with_its_token(tmp_path):
    host = _host(tmp_path)
    token = host.peer_hello(_hello()).token
    for wrong in (None, "", token + "x"):
        with pytest.raises(PeerGone):
            await host.peer_events(wrong, after=0)

    waiting = asyncio.create_task(host.peer_events(token, after=0))
    await asyncio.sleep(0)
    host._guest.push(PeerEvent(seq=0, kind="chat", text="hi"))  # type: ignore[union-attr]
    host._guest.push(PeerEvent(seq=0, kind="chat", text="there"))  # type: ignore[union-attr]
    events = await waiting
    assert [(e.seq, e.text) for e in events] == [(1, "hi"), (2, "there")]
    # Asking past them acknowledges them.
    host._guest.push(PeerEvent(seq=0, kind="chat", text="again"))  # type: ignore[union-attr]
    assert [e.seq for e in await host.peer_events(token, after=2)] == [3]


async def test_a_guest_that_stops_polling_is_dropped(tmp_path):
    clock = Clock()
    host = _host(tmp_path, clock)
    token = host.peer_hello(_hello()).token
    clock.now += 30
    host.touch()
    host.reap()
    assert host.phase == "incoming"
    clock.now += 30
    host.touch()
    host.reap()
    assert (host.phase, host.notice) == ("lobby", "disconnected")
    with pytest.raises(PeerGone):
        await host.peer_events(token, after=0)


async def test_closing_every_page_leaves_the_lobby(tmp_path):
    clock = Clock()
    host = _host(tmp_path, clock)
    clock.now += 200
    with pytest.raises(PeerRefused):
        host.peer_hello(_hello())
    assert host.phase == "idle"


async def test_guest_snapshots_rejections_and_chat(tmp_path):
    guest = BattleSession(tmp_path, clock=Clock())
    guest.enter_lobby(_hello().player)
    guest.phase = "challenging"
    guest._handle(PeerEvent(seq=1, kind="snapshot", snapshot=_snapshot()))
    assert guest.phase == "battle"
    assert [line.text for line in guest.log] == ["== Turn 1 =="]

    # A refused choice gives the buttons back with the simulator's reason.
    guest._request_before_choice = guest.snapshot.request  # type: ignore[union-attr]
    guest.snapshot = guest.snapshot.model_copy(  # type: ignore[union-attr]
        update={"request": SnapshotRequest(kind="wait")}
    )
    guest._handle(PeerEvent(seq=2, kind="rejected", text="r" * 500))
    assert guest.snapshot is not None and guest.snapshot.request.kind == "move"
    assert guest.rejection == "r" * 200

    guest._handle(PeerEvent(seq=3, kind="chat", text="  " + "y" * 300))
    assert (guest.log[-1].author, len(guest.log[-1].text)) == ("Gary", 200)


# -- the real simulator, when Node and the packages are available ---------------------------


def _engine_dir() -> Path:
    raw = os.environ.get("PTB_TEST_ENGINE_DIR")
    directory = Path(raw) if raw else Path(__file__).parents[1] / "devdata" / "battle-engine-v1"
    if battle_engine.node_binary() is None or not battle_engine.is_installed(directory):
        pytest.skip("needs node and the simulator packages (set PTB_TEST_ENGINE_DIR)")
    return directory


ASH = BattlePlayer(
    name="Ash",
    team=[
        _member(3, 50, ["vine-whip", "tackle"], "Mon3"),
        _member(25, 30, ["thunder-shock"], "Mon25"),
    ],
)
GARY = BattlePlayer(
    name="Gary",
    team=[
        _member(9, 50, ["water-gun", "bite"], "Mon9"),
        _member(143, 45, ["body-slam"], "Mon143"),
    ],
)


async def test_the_simulator_uses_real_levels_and_describes_moves_and_types():
    engine = await BattleEngine.launch(_engine_dir())
    try:
        raw = await engine.start(ASH.model_dump(), GARY.model_dump())
        p1, p2 = (BattleSnapshot.model_validate(raw[s]) for s in ("p1", "p2"))
        assert [m.level for m in p1.me.team] == [50, 30]
        assert "Go! Mon3 (Venusaur)!" in p1.log
        # The opponent is seen as a percentage and only once revealed.
        assert [m.dex for m in p1.foe.team] == [9]
        assert (p1.foe.team[0].maxhp, p1.foe.left) == (100, 2)
        moves = p1.request.moves or []
        assert [m.name for m in moves] == ["Vine Whip", "Tackle"]
        assert (moves[0].category, moves[0].power, moves[0].accuracy, moves[0].effect) == (
            "Physical", 35, 100, 2
        )
        assert (p2.request.moves or [])[0].effect == 0.5
        venusaur = p1.me.team[0]
        assert venusaur.types == ["Grass", "Poison"]
        assert venusaur.defense is not None and venusaur.defense["Grass"] == 0.25
        assert p1.me.team[1].defense is None

        with pytest.raises(ChoiceRejected):
            await engine.choose("p1", "move 4")
        with pytest.raises(ChoiceRejected):
            await engine.choose("p1", "team 123")
        await engine.choose("p1", "move 1")
        raw = await engine.choose("p2", "move 1")
        assert "Mon3 used Vine Whip!" in raw["p1"]["log"]
    finally:
        await engine.close()


async def test_the_simulator_refuses_unknown_species_and_plays_to_the_end():
    engine = await BattleEngine.launch(_engine_dir())
    try:
        bogus = GARY.model_copy(update={"team": [_member(700, 50, ["tackle"], "Sylveon")]})
        with pytest.raises(ChoiceRejected):
            await engine.start(ASH.model_dump(), bogus.model_dump())

        raw = await engine.start(ASH.model_dump(), GARY.model_dump())
        for _ in range(400):
            snaps = {s: BattleSnapshot.model_validate(raw[s]) for s in ("p1", "p2")}
            if snaps["p1"].ended:
                break
            for side, snap in snaps.items():
                request = snap.request
                if request.kind == "move" and request.moves:
                    raw = await engine.choose(side, f"move {request.moves[0].slot}")
                elif request.kind == "switch" and request.switches:
                    raw = await engine.choose(side, f"switch {request.switches[0]}")
        assert snaps["p1"].ended
        assert {snaps["p1"].winner, snaps["p2"].winner} == {"me", "foe"}
    finally:
        await engine.close()
