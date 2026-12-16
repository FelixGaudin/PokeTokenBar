"""HTTP routes for LAN battles: the browser's own `/api/battle*` and the peer protocol."""

from __future__ import annotations

import asyncio
import logging
import os
from typing import TypeVar

from fastapi import APIRouter, Header, HTTPException, Request
from pydantic import BaseModel, ValidationError

from . import battle_engine
from .battle import TOKEN_HEADER, BattleSession, PeerGone, PeerRefused
from .battle_models import (
    DEFAULT_PLAYER,
    BattlePlayer,
    BattleStateView,
    ChallengeRequest,
    ChatRequest,
    ChoiceRequest,
    PeerChat,
    PeerChoice,
    PeerEvents,
    PeerHello,
    PeerHelloReply,
    RosterEntryView,
    RosterView,
    TeamRequest,
    clean_name,
    eligible,
    entry_name,
    peer_url,
    pick_team,
    reachable_addresses,
    team_member,
)
from .runtime import AppRuntime

log = logging.getLogger(__name__)

MAX_PEER_BODY = 64 * 1024

M = TypeVar("M", bound=BaseModel)


class BattleService:
    def __init__(self, runtime: AppRuntime) -> None:
        self.runtime = runtime
        self.engine_dir = runtime.settings.data_dir / battle_engine.ENGINE_DIRNAME
        self.session = BattleSession(self.engine_dir)
        self._warming: asyncio.Task[None] | None = None
        # Species whose details could not be fetched: not waited for again this run.
        self._warm_failed: set[int] = set()

    async def close(self) -> None:
        if self._warming is not None:
            self._warming.cancel()
        await self.session.close()

    def view(self, request: Request) -> BattleStateView:
        s = self.session
        s.touch()
        s.reap()
        return BattleStateView(
            phase=s.phase,
            role=s.role,
            opponent=s.opponent,
            player=s.player.name if s.player else None,
            notice=s.notice,
            rejection=s.rejection,
            snapshot=s.snapshot,
            log=s.log,
            addresses=reachable_addresses(
                os.environ.get("PTB_BATTLE_ADDRESS"), str(request.base_url)
            ),
            node_available=battle_engine.node_binary() is not None,
        )

    async def details(self, species_id: int) -> bool:
        """Species details enrich every stored profile of that species (ability, moves)."""
        try:
            await self.runtime.poke.pokemon_details(species_id)
        except Exception as exc:  # noqa: BLE001 - details are enrichment, never required
            log.info("battle: details for %d unavailable (%s)", species_id, exc)
            return False
        self.runtime.companion.enrich_dex(species_id)
        return True

    def roster(self) -> RosterView:
        """Types come with the species details, fetched in the background the first time."""
        poke = self.runtime.poke
        state = self.runtime.store.state
        entries = eligible(state)
        missing = sorted(
            {
                e.final_id
                for e in entries
                if poke.cached_details(e.final_id) is None and e.final_id not in self._warm_failed
            }
        )
        if missing and (self._warming is None or self._warming.done()):
            self._warming = asyncio.get_running_loop().create_task(self._warm(missing))
        views = []
        for e in entries:
            details = poke.cached_details(e.final_id)
            views.append(
                RosterEntryView(
                    id=e.id,
                    species_id=e.final_id,
                    name=entry_name(e, state.language),
                    level=e.profile.level if e.profile else 5,
                    is_shiny=e.is_shiny,
                    form=e.form,
                    types=details.types if details else [],
                )
            )
        return RosterView(entries=views, loading=len(missing))

    async def _warm(self, species_ids: list[int]) -> None:
        for sid in species_ids:
            if not await self.details(sid):
                self._warm_failed.add(sid)


async def _body(request: Request, model: type[M]) -> M:
    """A peer's message: capped in size, then validated (and clamped) by the model."""
    declared = request.headers.get("content-length") or "0"
    if not declared.isdigit() or int(declared) > MAX_PEER_BODY:
        raise HTTPException(status_code=413, detail="message too large")
    data = bytearray()
    async for chunk in request.stream():
        data += chunk
        if len(data) > MAX_PEER_BODY:
            raise HTTPException(status_code=413, detail="message too large")
    try:
        return model.model_validate_json(bytes(data))
    except ValidationError:
        raise HTTPException(status_code=400, detail="bad message") from None


def battle_router(service: BattleService) -> APIRouter:
    router = APIRouter()
    session = service.session
    runtime = service.runtime

    @router.get("/api/battle", response_model=BattleStateView)
    async def battle_state(request: Request) -> BattleStateView:
        return service.view(request)

    @router.get("/api/battle/roster", response_model=RosterView)
    async def battle_roster() -> RosterView:
        return service.roster()

    @router.post("/api/battle/team", response_model=BattleStateView)
    async def battle_team(body: TeamRequest, request: Request) -> BattleStateView:
        if session.phase not in ("idle", "lobby"):
            raise HTTPException(status_code=409, detail="Finish the current battle first.")
        try:
            picked = pick_team(runtime.store.state, body.entry_ids)
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from None
        if battle_engine.node_binary() is None:
            raise HTTPException(
                status_code=409,
                detail="Node.js is not installed here, so this instance cannot host battles.",
            )
        # Whoever gets challenged must be able to host at once, so the simulator comes first.
        try:
            await battle_engine.install(service.engine_dir, await runtime.http())
        except battle_engine.EngineUnavailable as exc:
            log.warning("battle engine download failed: %s", exc)
            raise HTTPException(
                status_code=502,
                detail="The battle engine could not be downloaded. "
                "Check your internet connection and try again.",
            ) from None
        # Profiles get their ability and moves once the species' details are known.
        for entry in picked:
            if entry.profile is not None and not entry.profile.moves:
                await service.details(entry.final_id)
        lang = runtime.store.state.language
        session.enter_lobby(
            BattlePlayer(
                name=clean_name(body.name) or DEFAULT_PLAYER,
                team=[team_member(e, entry_name(e, lang)) for e in picked],
            )
        )
        return service.view(request)

    @router.post("/api/battle/challenge", response_model=BattleStateView)
    async def battle_challenge(body: ChallengeRequest, request: Request) -> BattleStateView:
        url = peer_url(body.address)
        if url is None:
            raise HTTPException(status_code=400, detail="Type an address like 192.168.1.20:8420.")
        session.challenge(url, body.address.strip())
        return service.view(request)

    @router.post("/api/battle/cancel", response_model=BattleStateView)
    async def battle_cancel(request: Request) -> BattleStateView:
        session.cancel_challenge()
        return service.view(request)

    @router.post("/api/battle/accept", response_model=BattleStateView)
    async def battle_accept(request: Request) -> BattleStateView:
        await session.accept()
        return service.view(request)

    @router.post("/api/battle/decline", response_model=BattleStateView)
    async def battle_decline(request: Request) -> BattleStateView:
        session.decline()
        return service.view(request)

    @router.post("/api/battle/choose", response_model=BattleStateView)
    async def battle_choose(body: ChoiceRequest, request: Request) -> BattleStateView:
        await session.choose(body.choice)
        return service.view(request)

    @router.post("/api/battle/forfeit", response_model=BattleStateView)
    async def battle_forfeit(request: Request) -> BattleStateView:
        await session.forfeit()
        return service.view(request)

    @router.post("/api/battle/say", response_model=BattleStateView)
    async def battle_say(body: ChatRequest, request: Request) -> BattleStateView:
        await session.say(body.text)
        return service.view(request)

    @router.post("/api/battle/leave", response_model=BattleStateView)
    async def battle_leave(request: Request) -> BattleStateView:
        session.leave_battle()
        return service.view(request)

    @router.post("/api/battle/stop", response_model=BattleStateView)
    async def battle_stop(request: Request) -> BattleStateView:
        session.stop()
        return service.view(request)

    # -- peer protocol: another instance's backend, untrusted ----------------------------

    @router.post("/api/battle/peer/hello", response_model=PeerHelloReply)
    async def peer_hello(request: Request) -> PeerHelloReply:
        hello = await _body(request, PeerHello)
        try:
            return session.peer_hello(hello)
        except PeerRefused as exc:
            raise HTTPException(status_code=exc.status, detail=exc.reason) from None

    @router.get("/api/battle/peer/events", response_model=PeerEvents)
    async def peer_events(
        after: int = 0, token: str | None = Header(default=None, alias=TOKEN_HEADER)
    ) -> PeerEvents:
        try:
            return PeerEvents(events=await session.peer_events(token, after))
        except PeerGone:
            raise HTTPException(status_code=410, detail="gone") from None

    @router.post("/api/battle/peer/choice", status_code=202)
    async def peer_choice(
        request: Request, token: str | None = Header(default=None, alias=TOKEN_HEADER)
    ) -> dict[str, bool]:
        body = await _body(request, PeerChoice)
        try:
            await session.peer_choice(token, body.choice)
        except PeerGone:
            raise HTTPException(status_code=410, detail="gone") from None
        except PeerRefused as exc:
            raise HTTPException(status_code=exc.status, detail=exc.reason) from None
        return {"ok": True}

    @router.post("/api/battle/peer/forfeit", status_code=202)
    async def peer_forfeit(
        token: str | None = Header(default=None, alias=TOKEN_HEADER),
    ) -> dict[str, bool]:
        try:
            await session.peer_forfeit(token)
        except PeerGone:
            raise HTTPException(status_code=410, detail="gone") from None
        return {"ok": True}

    @router.post("/api/battle/peer/chat", status_code=202)
    async def peer_chat(
        request: Request, token: str | None = Header(default=None, alias=TOKEN_HEADER)
    ) -> dict[str, bool]:
        body = await _body(request, PeerChat)
        try:
            session.peer_chat(token, body.text)
        except PeerGone:
            raise HTTPException(status_code=410, detail="gone") from None
        return {"ok": True}

    @router.post("/api/battle/peer/leave", status_code=202)
    async def peer_leave(
        token: str | None = Header(default=None, alias=TOKEN_HEADER),
    ) -> dict[str, bool]:
        try:
            session.peer_leave(token)
        except PeerGone:
            raise HTTPException(status_code=410, detail="gone") from None
        return {"ok": True}

    return router
