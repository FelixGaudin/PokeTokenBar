"""FastAPI application: JSON API plus the built single-page frontend."""

from __future__ import annotations

import json
import logging
from contextlib import asynccontextmanager

from fastapi import FastAPI, HTTPException, Request, Response
from fastapi.responses import FileResponse, JSONResponse
from fastapi.staticfiles import StaticFiles

from . import dex_progress
from .balance import ItemKind
from .battle_routes import BattleService, battle_router
from .config import SETTINGS
from .runtime import ITEM_LABELS, AppRuntime
from .schemas import (
    ActionResult,
    ActivityViewRequest,
    AgentAccepted,
    AgentEventRequest,
    BurnIncenseRequest,
    BuyEggRequest,
    BuyItemRequest,
    DifficultyRequest,
    HatchRegionRequest,
    LanguageRequest,
    LimitDisplayRequest,
    PokemonDetailView,
    PrayerResult,
    RecapView,
    SnapshotView,
    StateView,
    ToggleRequest,
    TrendWindowRequest,
    UseCandyRequest,
)
from .sprites import SpriteUnavailable
from .state import (
    ACTIVITY_VIEWS,
    TREND_WINDOWS,
    SaveState,
    migrate_profiles,
    parse_save,
    sanitize,
)

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s %(levelname)-7s %(name)s: %(message)s",
)
log = logging.getLogger("poketokenbar")

runtime = AppRuntime(SETTINGS)
battle = BattleService(runtime)


@asynccontextmanager
async def lifespan(app: FastAPI):
    log.info("scanning log roots: %s", ", ".join(str(p) for p in SETTINGS.claude_roots))
    log.info("data dir: %s | timezone: %s", SETTINGS.data_dir, SETTINGS.timezone)
    await runtime.start()
    try:
        yield
    finally:
        await battle.close()
        await runtime.stop()


app = FastAPI(title="PokeTokenBar Web", version="1.0.0", lifespan=lifespan)


@app.middleware("http")
async def cache_policy(request: Request, call_next):
    """Hashed assets are immutable; the HTML shell must always be revalidated.

    Without an explicit directive on the shell, browsers apply heuristic caching and
    can keep serving an old index.html — which points at an old bundle it also has
    cached, so a rebuilt frontend silently keeps running the previous code.
    """
    response = await call_next(request)
    path = request.url.path
    if path.startswith("/assets/"):
        response.headers.setdefault(
            "Cache-Control", "public, max-age=31536000, immutable"
        )
    elif response.headers.get("content-type", "").startswith("text/html"):
        response.headers["Cache-Control"] = "no-cache"
    return response


@app.get("/api/health")
async def health() -> dict:
    roots = [
        {"path": str(p), "exists": p.is_dir()} for p in SETTINGS.claude_roots
    ]
    return {
        "ok": True,
        "log_roots": roots,
        "credentials_mounted": SETTINGS.credentials_file.is_file(),
        "limits_enabled": SETTINGS.limits_enabled,
        "last_refresh": runtime.last_refresh.isoformat() if runtime.last_refresh else None,
    }


@app.get("/api/state", response_model=StateView)
async def get_state(agent_after: int | None = None) -> StateView:
    return runtime.build_state(agent_after)


@app.post("/api/agent", status_code=202, response_model=AgentAccepted)
async def agent_event(request: Request) -> AgentAccepted:
    """A coding agent reports its state; the floating pet reacts on its next poll.

    Takes query parameters (curl -G --data-urlencode; the first occurrence of a key
    wins) or a JSON body with the same keys.
    """
    query = request.query_params
    if "state" in query:
        body = AgentEventRequest(
            state=query.getlist("state")[0],
            label=query.getlist("label")[0] if "label" in query else None,
            message=query.getlist("message")[0] if "message" in query else None,
        )
    else:
        try:
            body = AgentEventRequest.model_validate(json.loads(await request.body()))
        except (json.JSONDecodeError, ValueError):
            raise HTTPException(status_code=400, detail="missing state") from None
    try:
        event = runtime.agent.post(body.state, body.label, body.message)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from None
    return AgentAccepted(accepted=True, seq=event.seq)


@app.post("/api/companion/pray", response_model=PrayerResult)
async def pray() -> PrayerResult:
    try:
        return PrayerResult(count=runtime.companion.pray())
    except ValueError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from None


@app.post("/api/refresh", response_model=StateView)
async def force_refresh() -> StateView:
    await runtime.refresh()
    return runtime.build_state()


@app.post("/api/shop/item", response_model=ActionResult)
async def buy_item(body: BuyItemRequest) -> ActionResult:
    try:
        kind = ItemKind(body.kind)
    except ValueError:
        raise HTTPException(status_code=400, detail=f"unknown item: {body.kind}") from None
    try:
        runtime.companion.buy_item(kind, body.count)
    except ValueError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from None
    if body.count == 1:
        return ActionResult(ok=True, message=f"Bought a {ITEM_LABELS[kind]}")
    return ActionResult(ok=True, message=f"Bought {ITEM_LABELS[kind]} ×{body.count}")


@app.post("/api/shop/egg", response_model=ActionResult)
async def buy_egg(body: BuyEggRequest) -> ActionResult:
    try:
        runtime.companion.buy_fresh_egg(body.tier)
    except ValueError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from None
    return ActionResult(ok=True, message="A new egg is incubating")


@app.post("/api/bag/candy", response_model=ActionResult)
async def use_candy(body: UseCandyRequest | None = None) -> ActionResult:
    count = body.count if body else 1
    try:
        outcome = await runtime.companion.use_rare_candy(count)
    except ValueError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from None
    messages = {
        "graduated": "Rare Candy used — it graduated!",
        "evolved": "Rare Candy used — it evolved!",
        "progressed": "Rare Candy used",
    }
    return ActionResult(ok=True, message=messages[outcome])


@app.post("/api/bag/mint", response_model=ActionResult)
async def use_mint() -> ActionResult:
    try:
        nature = runtime.companion.use_mint()
    except ValueError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from None
    return ActionResult(ok=True, message=f"Nature is now {nature}")


@app.post("/api/bag/incense", response_model=ActionResult)
async def burn_incense(body: BurnIncenseRequest) -> ActionResult:
    try:
        kind = ItemKind(body.kind)
    except ValueError:
        raise HTTPException(status_code=400, detail=f"unknown item: {body.kind}") from None
    try:
        message = runtime.companion.burn_incense(kind)
    except ValueError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from None
    return ActionResult(ok=True, message=message)


@app.post("/api/settings/language", response_model=ActionResult)
async def set_language(body: LanguageRequest) -> ActionResult:
    allowed = {"en", "ko", "ja", "es", "fr", "de"}
    if body.language not in allowed:
        raise HTTPException(status_code=400, detail=f"unsupported language: {body.language}")
    # Stored as the short code; name lookup resolves PokéAPI's variant codes.
    runtime.store.state.language = body.language
    runtime.store.save()
    return ActionResult(ok=True, message=f"Language set to {body.language}")


@app.post("/api/settings/difficulty", response_model=ActionResult)
async def set_difficulty(body: DifficultyRequest) -> ActionResult:
    # Settings changes never evolve, graduate or hatch on the spot.
    runtime.companion.set_growth_difficulty(body.growth)
    runtime.companion.set_shop_difficulty(body.shop)
    return ActionResult(ok=True, message="Difficulty saved")


@app.post("/api/settings/limit-display", response_model=ActionResult)
async def set_limit_display(body: LimitDisplayRequest) -> ActionResult:
    if body.mode not in ("used", "remaining"):
        raise HTTPException(status_code=400, detail=f"unknown mode: {body.mode}")
    runtime.prefs.prefs.limit_display = body.mode
    runtime.prefs.save()
    return ActionResult(ok=True, message=None)


@app.post("/api/settings/trend-window", response_model=ActionResult)
async def set_trend_window(body: TrendWindowRequest) -> ActionResult:
    if body.window not in TREND_WINDOWS:
        raise HTTPException(status_code=400, detail=f"unknown window: {body.window}")
    runtime.prefs.prefs.daily_trend_window = body.window
    runtime.prefs.save()
    return ActionResult(ok=True, message=None)


@app.post("/api/settings/activity-view", response_model=ActionResult)
async def set_activity_view(body: ActivityViewRequest) -> ActionResult:
    if body.view not in ACTIVITY_VIEWS:
        raise HTTPException(status_code=400, detail=f"unknown view: {body.view}")
    runtime.prefs.prefs.activity_view = body.view
    runtime.prefs.save()
    return ActionResult(ok=True, message=None)


@app.post("/api/settings/growth-in-title", response_model=ActionResult)
async def set_growth_in_title(body: ToggleRequest) -> ActionResult:
    runtime.prefs.prefs.growth_in_title = body.enabled
    runtime.prefs.save()
    return ActionResult(ok=True, message=None)


@app.post("/api/settings/back-view", response_model=ActionResult)
async def set_back_view(body: ToggleRequest) -> ActionResult:
    runtime.prefs.prefs.always_faces_back = body.enabled
    runtime.prefs.save()
    return ActionResult(ok=True, message=None)


@app.post("/api/settings/hatch-region", response_model=ActionResult)
async def set_hatch_region(body: HatchRegionRequest) -> ActionResult:
    if dex_progress.region_by_key(body.region) is None:
        raise HTTPException(status_code=400, detail=f"unknown region: {body.region}")
    try:
        runtime.companion.set_hatch_region(body.region, body.enabled)
    except ValueError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from None
    return ActionResult(ok=True, message=None)


@app.post("/api/settings/celebration-sounds", response_model=ActionResult)
async def set_celebration_sounds(body: ToggleRequest) -> ActionResult:
    runtime.prefs.prefs.celebration_sounds = body.enabled
    runtime.prefs.save()
    return ActionResult(ok=True, message=None)


@app.get("/api/recap", response_model=RecapView)
async def recap(scope: str = "week", offset: int = 0) -> RecapView:
    if scope not in ("week", "month", "year"):
        raise HTTPException(status_code=400, detail=f"unknown scope: {scope}")
    return runtime.recap(scope, min(0, offset))


@app.get("/api/pokemon/{species_id}", response_model=PokemonDetailView)
async def pokemon_detail(species_id: int, form: str | None = None) -> PokemonDetailView:
    if not 1 <= species_id <= 1025:
        raise HTTPException(status_code=404, detail="no such species")
    try:
        return await runtime.pokemon_detail(species_id, form)
    except Exception as exc:  # noqa: BLE001 - network or parse failure
        log.info("details for %d failed: %s", species_id, exc)
        raise HTTPException(
            status_code=502, detail="Pokémon details could not be loaded."
        ) from None


@app.get("/api/snapshots", response_model=list[SnapshotView])
async def list_snapshots() -> list[SnapshotView]:
    return [_snapshot_view(s) for s in runtime.store.list_snapshots()]


@app.post("/api/snapshots", response_model=SnapshotView)
async def create_snapshot() -> SnapshotView:
    try:
        return _snapshot_view(runtime.store.create_snapshot())
    except OSError as exc:
        raise HTTPException(status_code=500, detail=f"could not write snapshot: {exc}") from None


@app.post("/api/snapshots/{snapshot_id}/restore", response_model=ActionResult)
async def restore_snapshot(snapshot_id: str) -> ActionResult:
    # Read first: the safety snapshot below may prune the very file being restored.
    try:
        state = runtime.store.read_snapshot(snapshot_id)
    except (OSError, ValueError) as exc:
        raise HTTPException(status_code=404, detail=f"snapshot unreadable: {exc}") from None
    try:
        runtime.store.create_snapshot()
    except OSError as exc:
        log.warning("safety snapshot before restore failed: %s", exc)
    await _apply_save(state)
    return ActionResult(
        ok=True,
        message=f"Restored — {len(state.dex)} in Pokédex · {state.used_since_install:,} lifetime",
    )


def _snapshot_view(s) -> SnapshotView:
    return SnapshotView(
        id=s.id,
        created_at=s.created_at.isoformat(),
        dex_count=s.dex_count,
        lifetime_tokens=s.lifetime_tokens,
        current_species_id=s.current_species_id,
        current_is_shiny=s.current_is_shiny,
        current_form=s.current_form,
    )


async def _apply_save(state: SaveState) -> None:
    """Shared by import and restore."""
    sanitize(state)
    migrate_profiles(state)
    # The imported ledger belongs to another machine's log history, so drop the
    # baseline and let the next refresh re-seed it here. Without this, the first
    # refresh would read this machine's whole daily total as brand-new usage.
    state.claimed_today_by_provider = None
    state.install_baseline_set = False
    state.last_date = None
    runtime.store.replace(state)
    runtime.companion.reset_after_import()
    await runtime.refresh()


@app.get("/api/save")
async def export_save() -> Response:
    payload = runtime.store.state.model_dump_json(indent=2)
    return Response(
        content=payload,
        media_type="application/json",
        headers={"Content-Disposition": 'attachment; filename="poketokenbar-save.json"'},
    )


@app.post("/api/save", response_model=ActionResult)
async def import_save(request: Request) -> ActionResult:
    raw = await request.body()
    try:
        parsed = json.loads(raw)
    except (json.JSONDecodeError, ValueError) as exc:
        raise HTTPException(status_code=400, detail=f"not valid JSON: {exc}") from None
    try:
        state = parse_save(parsed)
    except Exception as exc:  # noqa: BLE001 - report the validation failure verbatim
        raise HTTPException(status_code=400, detail=f"not a valid save: {exc}") from None
    await _apply_save(state)
    return ActionResult(ok=True, message="Save imported")


def _sprite_error(exc: SpriteUnavailable) -> HTTPException:
    # 503 tells clients to retry later; 404 means there is nothing to wait for.
    if exc.transient:
        return HTTPException(status_code=503, detail="sprite temporarily unavailable")
    return HTTPException(status_code=404, detail="sprite unavailable")


@app.get("/api/sprite/{species_id}")
async def sprite(
    species_id: int,
    animated: bool = True,
    shiny: bool = False,
    form: str | None = None,
    back: bool = False,
) -> Response:
    if not 1 <= species_id <= 1025:
        raise HTTPException(status_code=404, detail="no such species")
    client = await runtime.http()
    try:
        data, media_type = await runtime.sprites.pokemon(
            client, species_id, animated=animated, shiny=shiny, form=form, back=back
        )
    except SpriteUnavailable as exc:
        raise _sprite_error(exc) from None
    return Response(
        content=data,
        media_type=media_type,
        headers={"Cache-Control": "public, max-age=604800"},
    )


@app.get("/api/sprite/item/{name}")
async def item_sprite(name: str) -> Response:
    client = await runtime.http()
    try:
        data, media_type = await runtime.sprites.item(client, name)
    except SpriteUnavailable as exc:
        raise _sprite_error(exc) from None
    return Response(
        content=data,
        media_type=media_type,
        headers={"Cache-Control": "public, max-age=604800"},
    )


app.include_router(battle_router(battle))


if SETTINGS.static_dir is not None:
    static_dir = SETTINGS.static_dir
    assets = static_dir / "assets"
    if assets.is_dir():
        app.mount("/assets", StaticFiles(directory=assets), name="assets")

    @app.api_route("/{path:path}", methods=["GET", "HEAD"], include_in_schema=False)
    async def spa(path: str) -> Response:
        """Serve the built SPA, falling back to index.html for client routes."""
        if path.startswith("api/"):
            return JSONResponse({"detail": "not found"}, status_code=404)
        candidate = (static_dir / path).resolve()
        try:
            candidate.relative_to(static_dir.resolve())
        except ValueError:
            return JSONResponse({"detail": "not found"}, status_code=404)
        if path and candidate.is_file():
            return FileResponse(candidate)
        index = static_dir / "index.html"
        if index.is_file():
            return FileResponse(index)
        return JSONResponse({"detail": "frontend not built"}, status_code=404)
else:

    @app.api_route("/", methods=["GET", "HEAD"], include_in_schema=False)
    async def no_frontend() -> JSONResponse:
        return JSONResponse(
            {
                "detail": "frontend not built — the API is at /api/state",
                "docs": "/docs",
            }
        )
