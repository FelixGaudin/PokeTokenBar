"""Celebrations on the pet: upstream #496's queue rules, reduced timelines."""

from __future__ import annotations

from pet.celebration import (
    EGG,
    QUEUE_CAP,
    CelebrationQueue,
    Concealment,
    Look,
    duration,
    event_key,
    frame,
    fresh_events,
    item_of,
    reveal_at,
)


def event(seq: int, kind: str, **fields: object) -> dict[str, object]:
    return {"seq": seq, "at": "t", "kind": kind, "text": f"{kind} {seq}", "shiny": False, **fields}


def hatch(seq: int, species: int = 4, rarity: str = "rare") -> dict[str, object]:
    return event(seq, "hatch", species_id=species, rarity=rarity)


def evolve(seq: int, old: int = 4, new: int = 5) -> dict[str, object]:
    return event(seq, "evolve", species_id=new, from_species_id=old, from_name=f"#{old}")


def queue_of(*events: dict[str, object]) -> CelebrationQueue:
    queue = CelebrationQueue()
    for e in events:
        item = item_of(e)
        assert item is not None
        queue.feed(item)
    return queue


def test_items_carry_the_look_before_and_after_the_reveal():
    item = item_of(hatch(1, rarity="legendary"))
    assert item is not None
    assert (item.before, item.after, item.rarity) == (EGG, Look(4), "legendary")
    shiny = item_of(evolve(2) | {"shiny": True, "from_shiny": True})
    assert shiny is not None and shiny.before == Look(4, True) and shiny.after == Look(5, True)
    ditto = item_of(
        event(3, "ditto_reveal", species_id=132, shiny=True, from_species_id=25)
        | {"disguise_name": "Pika"}
    )
    assert ditto is not None
    assert ditto.before == Look(25), "a disguise never shows its shininess"
    assert ditto.after == Look(132, True) and ditto.before_name == "Pika"
    assert item_of(event(4, "dex_completion")) is None, "not a celebration"
    assert item_of(event(5, "evolve", species_id=5)) is None, "no look to start from"


def test_fresh_events_skip_the_first_poll_and_what_was_seen():
    feed = [hatch(2), "junk", {"seq": "x"}, evolve(1)]
    keys, fresh = fresh_events(feed, None)
    assert fresh == [], "whatever is there on the first poll is not news"
    keys, fresh = fresh_events([*feed, event(3, "graduate", species_id=5)], keys)
    assert [e["seq"] for e in fresh] == [3]
    _, fresh = fresh_events([event(3, "graduate", species_id=5), hatch(1)], {"1@t"})
    assert [e["seq"] for e in fresh] == [3], "oldest first, seen ones skipped"
    assert fresh_events(None, set()) == (set(), [])


def test_the_first_concealing_item_decides_what_the_callout_says():
    assert queue_of(hatch(1), evolve(2)).concealment() == Concealment(None)
    graduate = event(1, "graduate", species_id=5, rarity="rare")
    assert queue_of(graduate, evolve(2)).concealment() == Concealment("#4", "common")
    assert queue_of(graduate).concealment() is None, "a graduation names nothing new"


def test_the_pet_holds_the_look_before_the_front_item():
    current = Look(6)
    assert CelebrationQueue().idle_look(current) == current
    assert queue_of(hatch(1), evolve(2)).idle_look(current) == EGG
    assert queue_of(evolve(1), evolve(2, 5, 6)).idle_look(current) == Look(4)


def test_the_queue_drops_the_oldest_past_its_cap():
    queue = queue_of(*(evolve(seq) for seq in range(QUEUE_CAP + 2)))
    assert [c.key for c in queue.items] == [f"{seq}@t" for seq in range(2, QUEUE_CAP + 2)]


def test_a_farewell_drops_the_unseen_items_and_shows_the_last_seen_look():
    release = event(9, "release", species_id=6, rarity="rare")
    graduate = event(1, "graduate", species_id=9)
    queue = queue_of(graduate, evolve(2), evolve(3, 5, 6), release)
    kinds = [(c.kind, c.before) for c in queue.items]
    assert kinds == [("graduate", Look(9)), ("release", Look(4))], "never spoils the evolutions"
    assert queue_of(hatch(1), evolve(2), release).items == [], "only ever seen as an egg"
    assert [c.before for c in queue_of(release).items] == [Look(6)]


def test_items_leave_at_their_reveal_or_at_their_end():
    for e in (hatch(1), evolve(2), event(3, "ditto_reveal", species_id=132, from_species_id=25)):
        item = item_of(e)
        assert item is not None
        for reduce in (False, True):
            assert 0 < reveal_at(item, reduce) < duration(item, reduce)
    for e in (event(4, "graduate", species_id=5), event(5, "release", species_id=5)):
        item = item_of(e)
        assert item is not None and reveal_at(item, False) == duration(item, False)
    common, legendary = item_of(hatch(1, rarity="common")), item_of(hatch(1, rarity="legendary"))
    assert common is not None and legendary is not None
    assert reveal_at(common, False) < reveal_at(legendary, False), "rarer eggs take longer"


def test_nothing_is_shown_before_its_reveal():
    for e in (hatch(1), evolve(2), event(3, "ditto_reveal", species_id=132, from_species_id=25)):
        item = item_of(e)
        assert item is not None
        for reduce in (False, True):
            reveal = reveal_at(item, reduce)
            steps = [reveal * k / 20 for k in range(20)]
            looks = {frame(item, t, reduce).look for t in steps}
            if item.kind == "evolve" and not reduce:
                assert item.after in looks, "the silhouettes alternate"
                assert frame(item, reveal - 0.01, reduce).white == 1, "but only as silhouettes"
            else:
                assert item.after not in looks
            assert frame(item, reveal + 0.01, reduce).look == item.after


def test_a_graduation_and_a_farewell_end_on_the_egg():
    for kind in ("graduate", "release"):
        item = item_of(event(1, kind, species_id=5))
        assert item is not None
        for reduce in (False, True):
            start, end = frame(item, 0, reduce), frame(item, duration(item, reduce), reduce)
            assert start.look == Look(5) and start.egg == 0
            assert end.egg == 1 and (end.look is None or end.alpha == 0)


def test_event_keys_keep_a_restarted_backend_apart():
    assert event_key({"seq": 1, "at": "a"}) != event_key({"seq": 1, "at": "b"})
