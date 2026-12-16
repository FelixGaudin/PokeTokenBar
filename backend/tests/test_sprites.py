import httpx
import pytest

from app.sprites import SpriteStore, SpriteUnavailable


def test_back_sprites_use_their_own_cache_key_and_url(tmp_path):
    store = SpriteStore(tmp_path)
    assert store.cache_key(25, animated=True, shiny=True, back=True) == "25-back-sha"
    assert store.cache_key(25, animated=False, shiny=False) == "25-s"
    url = store._sprite_url(25, animated=True, shiny=True, back=True)
    assert url.endswith("/animated/back/shiny/25.gif")
    assert store._sprite_url(25, animated=False, shiny=False, back=True).endswith("/back/25.png")


async def test_a_cached_back_sprite_is_served(tmp_path):
    store = SpriteStore(tmp_path)
    (tmp_path / "25-back-a.gif").write_bytes(b"back")
    async with httpx.AsyncClient() as client:
        assert await store.pokemon(client, 25, animated=True, shiny=False, back=True) == (
            b"back",
            "image/gif",
        )


async def test_a_missing_back_view_falls_back_to_the_front(tmp_path):
    store = SpriteStore(tmp_path)
    (tmp_path / "25-a.gif").write_bytes(b"front")
    # Both back variants were already answered 404 in this process.
    for shiny in (True, False):
        store._missing.add(store._sprite_url(25, animated=True, shiny=shiny, back=True))
    store._missing.add(store._sprite_url(25, animated=True, shiny=True))
    async with httpx.AsyncClient() as client:
        data, _ = await store.pokemon(client, 25, animated=True, shiny=True, back=True)
    assert data == b"front"


async def test_a_missing_front_sprite_is_not_retried(tmp_path):
    store = SpriteStore(tmp_path)
    store._missing.add(store._sprite_url(25, animated=True, shiny=False))
    async with httpx.AsyncClient() as client:
        with pytest.raises(SpriteUnavailable) as exc:
            await store.pokemon(client, 25, animated=True, shiny=False)
    assert not exc.value.transient


def test_gigantamax_uses_the_variety_png_and_the_showdown_gif(tmp_path):
    store = SpriteStore(tmp_path)

    def url(species_id, *, animated, shiny=False, form="gmax", back=False):
        path = store._sprite_url(species_id, animated=animated, shiny=shiny, form=form, back=back)
        return path.removeprefix("https://raw.githubusercontent.com/PokeAPI/sprites/master/")

    assert url(6, animated=False) == "sprites/pokemon/10196.png"
    assert url(6, animated=False, shiny=True) == "sprites/pokemon/shiny/10196.png"
    assert url(6, animated=True) == "sprites/pokemon/other/showdown/10196.gif"
    assert url(6, animated=True, shiny=True) == "sprites/pokemon/other/showdown/shiny/10196.gif"
    assert url(6, animated=True, back=True) == "sprites/pokemon/other/showdown/back/10196.gif"
    assert url(6, animated=True, shiny=True, back=True) == (
        "sprites/pokemon/other/showdown/back/shiny/10196.gif"
    )
    assert url(25, animated=True) == "sprites/pokemon/other/showdown/10199.gif"
    # The default and the line's other species stay on Black/White.
    bw = "sprites/pokemon/versions/generation-v/black-white/animated/"
    assert url(6, animated=True, form="normal") == f"{bw}6.gif"
    assert url(4, animated=True) == f"{bw}4.gif"
    assert url(6, animated=False, form="normal") == "sprites/pokemon/6.png"

    assert store.cache_key(6, animated=True, shiny=True, form="gmax") == "6-gmax-sha"
    assert store.cache_key(6, animated=False, shiny=False, form="gmax") == "6-gmax-s"
    assert store.cache_key(6, animated=True, shiny=False, form="gmax", back=True) == (
        "6-gmax-back-a"
    )
    # Caches from before Gigantamax stay valid.
    assert store.cache_key(6, animated=True, shiny=False, form="normal") == "6-a"


async def test_a_gigantamax_without_a_back_gif_shows_its_front(tmp_path):
    # Showdown has no back GIF for Venusaur (10195) or Blastoise (10197).
    store = SpriteStore(tmp_path)
    (tmp_path / "3-gmax-a.gif").write_bytes(b"front")
    store._missing.add(store._sprite_url(3, animated=True, shiny=False, form="gmax", back=True))
    async with httpx.AsyncClient() as client:
        data, media = await store.pokemon(
            client, 3, animated=True, shiny=False, form="gmax", back=True
        )
    assert (data, media) == (b"front", "image/gif")
