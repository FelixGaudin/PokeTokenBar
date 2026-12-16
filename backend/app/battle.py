"""A LAN battle between two PokeTokenBar instances.

Whoever challenges is the guest; the challenged instance is the host and runs the only
simulator, so the two sides can never disagree about the state. The guest's backend sends
choices to the host's backend over plain HTTP and long-polls it for snapshots and chat.
Browsers only ever talk to their own backend.
"""

from __future__ import annotations

import asyncio
import logging
import secrets
import time
from collections.abc import Awaitable, Callable, Coroutine
from pathlib import Path
from typing import Literal

import httpx
from pydantic import ValidationError

from .battle_engine import BattleEngine, ChoiceRejected, EngineUnavailable, SideSnapshots
from .battle_models import (
    MAX_CHAT,
    MAX_LOG_LINES,
    MAX_NAME,
    MAX_REASON,
    PROTOCOL_VERSION,
    BattleLine,
    BattlePlayer,
    BattleSnapshot,
    Notice,
    PeerEvent,
    PeerEvents,
    PeerHello,
    PeerHelloReply,
    Phase,
    SnapshotRequest,
    clean_chat,
    clean_name,
    is_choice,
)

log = logging.getLogger(__name__)

TOKEN_HEADER = "X-PTB-Battle-Token"
# A guest long-polls this long; one that has not polled for PEER_TIMEOUT is gone.
POLL_WAIT = 20.0
PEER_TIMEOUT = 45.0
# No page has looked at the battle for this long: the user closed it, so leave.
BROWSER_TIMEOUT = 150.0
MAX_QUEUED_EVENTS = 200
MAX_PEER_REPLY = 256 * 1024


class PeerRefused(Exception):
    def __init__(self, status: int, reason: str) -> None:
        super().__init__(reason)
        self.status = status
        self.reason = reason


class PeerGone(Exception):
    """Unknown or closed battle token: the other side hung up."""


class _Unreachable(Exception):
    pass


class _GuestLink:
    """Host side: the guest that challenged us, and what is waiting to be sent to it."""

    def __init__(self, player: BattlePlayer, now: float) -> None:
        self.token = secrets.token_urlsafe(24)
        self.player = player
        self.events: list[PeerEvent] = []
        self.seq = 0
        self.last_seen = now
        self.changed = asyncio.Event()
        self.closed = False

    def push(self, event: PeerEvent) -> None:
        self.seq += 1
        self.events.append(event.model_copy(update={"seq": self.seq}))
        del self.events[:-MAX_QUEUED_EVENTS]
        self.changed.set()

    def close(self) -> None:
        self.closed = True
        self.changed.set()


class _HostLink:
    """Guest side: the host we challenged."""

    def __init__(self, base_url: str) -> None:
        self.base_url = base_url
        self.token: str | None = None
        self.after = 0


class BattleSession:
    def __init__(self, engine_dir: Path, clock: Callable[[], float] = time.monotonic) -> None:
        self.engine_dir = engine_dir
        self._clock = clock
        self.phase: Phase = "idle"
        self.opponent: str | None = None
        self.notice: Notice | None = None
        self.rejection: str | None = None
        self.snapshot: BattleSnapshot | None = None
        self.log: list[BattleLine] = []
        self.player: BattlePlayer | None = None
        self._engine: BattleEngine | None = None
        self._engine_lock = asyncio.Lock()
        self._guest: _GuestLink | None = None
        self._host: _HostLink | None = None
        self._request_before_choice: SnapshotRequest | None = None
        self._browser_seen = clock()
        self._client: httpx.AsyncClient | None = None
        self._tasks: set[asyncio.Task[None]] = set()

    @property
    def role(self) -> Literal["host", "guest"] | None:
        if self._guest is not None or self._engine is not None:
            return "host"
        return "guest" if self._host is not None else None

    async def close(self) -> None:
        self.stop()
        # Let the engine stop and the opponent hear about it, but do not wait on a long poll.
        if self._tasks:
            await asyncio.wait(list(self._tasks), timeout=3.0)
        for task in list(self._tasks):
            task.cancel()
        await asyncio.gather(*self._tasks, return_exceptions=True)
        if self._client is not None:
            await self._client.aclose()

    # -- browser side --------------------------------------------------------------------

    def touch(self) -> None:
        """A page is looking at the battle."""
        self._browser_seen = self._clock()

    def enter_lobby(self, player: BattlePlayer) -> None:
        self.touch()
        self.player = player
        self.notice = None
        if self.phase == "idle":
            self.phase = "lobby"

    def stop(self) -> None:
        """Leaves everything: the lobby, a challenge or a battle."""
        self._drop_link(notify=True)
        self._clear_battle()
        self.phase = "idle"
        self.opponent = None

    def challenge(self, base_url: str, label: str) -> None:
        if self.phase != "lobby" or self._guest is not None or self._host is not None:
            return
        self.notice = None
        link = _HostLink(base_url)
        self._host = link
        self.phase = "challenging"
        self.opponent = label
        self._spawn(self._run_guest(link))

    def cancel_challenge(self) -> None:
        if self.phase != "challenging":
            return
        self._drop_link(notify=True)
        self.phase = "lobby"
        self.opponent = None

    async def accept(self) -> None:
        async with self._engine_lock:
            link = self._guest
            if self.phase != "incoming" or link is None or self.player is None:
                return
            engine: BattleEngine | None = None
            try:
                engine = await BattleEngine.launch(self.engine_dir)
                if self._guest is not link:
                    await engine.close()
                    return
                snapshots = await engine.start(
                    self.player.model_dump(), link.player.model_dump()
                )
                mine, theirs = _parse(snapshots)
            except (EngineUnavailable, ChoiceRejected, ValidationError) as exc:
                log.warning("battle start failed: %s", exc)
                if engine is not None:
                    await engine.close()
                if self._guest is link:
                    self._drop_link(notify=True)
                    self.phase = "lobby"
                    self.opponent = None
                    self.notice = "engine_failed"
                return
            if self._guest is not link:
                await engine.close()
                return
            self._engine = engine
            self.phase = "battle"
            self._apply(mine)
            link.push(PeerEvent(seq=0, kind="snapshot", snapshot=theirs))

    def decline(self) -> None:
        if self.phase != "incoming":
            return
        self._drop_link(notify=True)
        self.phase = "lobby"
        self.opponent = None

    async def choose(self, choice: str) -> None:
        """`choice` is "move N" or "switch N" with the 1-based slots from the request."""
        snapshot = self.snapshot
        if (
            self.phase != "battle"
            or snapshot is None
            or snapshot.request.kind == "wait"
            or not is_choice(choice)
        ):
            return
        self.rejection = None
        if self._engine is not None:
            await self._host_step(self._engine, "p1", lambda e: e.choose("p1", choice))
            return
        link = self._host
        if link is None:
            return
        # Lock the buttons until the host answers; `rejected` puts the request back.
        self._request_before_choice = snapshot.request
        self.snapshot = snapshot.model_copy(update={"request": SnapshotRequest(kind="wait")})
        if not await self._send(link, "choice", {"choice": choice}) and self._host is link:
            self._restore_request("Could not reach the opponent. Try again.")

    async def forfeit(self) -> None:
        if self.phase != "battle" or self.snapshot is None or self.snapshot.ended:
            return
        if self._engine is not None:
            await self._host_step(self._engine, "p1", lambda e: e.forfeit("p1"), quiet=True)
        elif self._host is not None:
            await self._send(self._host, "forfeit", {})

    async def say(self, text: str) -> None:
        """Chat shares the battle log, so it reads in order with the moves it comments on."""
        text = clean_chat(text)
        if self.phase != "battle" or not text or self.player is None:
            return
        if self._guest is not None:
            self._append([BattleLine(text=text, author=self.player.name)])
            self._guest.push(PeerEvent(seq=0, kind="chat", text=text))
        elif self._host is not None:
            self._append([BattleLine(text=text, author=self.player.name)])
            await self._send(self._host, "chat", {"text": text})

    def leave_battle(self) -> None:
        """Back to the lobby from a running or finished battle."""
        if self.phase != "battle":
            return
        self._drop_link(notify=True)
        self._clear_battle()
        self.phase = "lobby"
        self.opponent = None

    def reap(self) -> None:
        now = self._clock()
        if self.phase != "idle" and now - self._browser_seen > BROWSER_TIMEOUT:
            log.info("battle: no page open for %.0fs, leaving", BROWSER_TIMEOUT)
            self.stop()
            return
        if self._guest is not None and now - self._guest.last_seen > PEER_TIMEOUT:
            self._connection_lost()

    # -- host side: what the guest's backend calls --------------------------------------

    def peer_hello(self, hello: PeerHello) -> PeerHelloReply:
        self.reap()
        if hello.version != PROTOCOL_VERSION:
            raise PeerRefused(426, "incompatible battle protocol")
        # One battle at a time: a second challenger is turned away.
        if (
            self.phase != "lobby"
            or self.player is None
            or self._guest is not None
            or self._host is not None
        ):
            raise PeerRefused(409, "busy")
        if not hello.player.team:
            raise PeerRefused(400, "empty team")
        guest = hello.player
        if guest.name == self.player.name:
            # The simulator tells the winner apart by name.
            guest = guest.model_copy(update={"name": f"{guest.name[: MAX_NAME - 4]} (2)"})
        self._guest = _GuestLink(guest, self._clock())
        self.phase = "incoming"
        self.opponent = guest.name
        return PeerHelloReply(
            version=PROTOCOL_VERSION, token=self._guest.token, name=self.player.name
        )

    async def peer_events(self, token: str | None, after: int) -> list[PeerEvent]:
        self.reap()
        link = self._link(token)
        deadline = self._clock() + POLL_WAIT
        while True:
            link.events = [e for e in link.events if e.seq > after]
            if link.events:
                return list(link.events)
            if link.closed:
                raise PeerGone
            link.changed.clear()
            remaining = deadline - self._clock()
            if remaining <= 0:
                return []
            try:
                await asyncio.wait_for(link.changed.wait(), remaining)
            except TimeoutError:
                return []
            finally:
                link.last_seen = self._clock()

    async def peer_choice(self, token: str | None, choice: str) -> None:
        self.reap()
        self._link(token)
        if not is_choice(choice):
            raise PeerRefused(400, "bad choice")
        if self._engine is not None and self.phase == "battle":
            await self._host_step(self._engine, "p2", lambda e: e.choose("p2", choice))

    async def peer_forfeit(self, token: str | None) -> None:
        self.reap()
        self._link(token)
        if self._engine is not None and self.phase == "battle":
            await self._host_step(self._engine, "p2", lambda e: e.forfeit("p2"), quiet=True)

    def peer_chat(self, token: str | None, text: str) -> None:
        self.reap()
        self._link(token)
        text = clean_chat(text)
        if self.phase == "battle" and self.snapshot is not None and text:
            self._append([BattleLine(text=text, author=self.snapshot.foe.name)])

    def peer_leave(self, token: str | None) -> None:
        self._link(token)
        self._connection_lost()

    def _link(self, token: str | None) -> _GuestLink:
        link = self._guest
        if (
            link is None
            or link.closed
            or token is None
            or not secrets.compare_digest(link.token.encode(), token.encode())
        ):
            raise PeerGone
        link.last_seen = self._clock()
        return link

    async def _host_step(
        self,
        engine: BattleEngine,
        side: str,
        action: Callable[[BattleEngine], Awaitable[SideSnapshots]],
        quiet: bool = False,
    ) -> None:
        async with self._engine_lock:
            if self._engine is not engine:
                return
            try:
                mine, theirs = _parse(await action(engine))
            except ChoiceRejected as exc:
                if quiet:
                    return
                if side == "p1":
                    self.rejection = str(exc)[:MAX_REASON]
                elif self._guest is not None:
                    self._guest.push(PeerEvent(seq=0, kind="rejected", text=str(exc)[:MAX_REASON]))
                return
            except (EngineUnavailable, ValidationError) as exc:
                if self._engine is engine:
                    log.warning("battle engine failed: %s", exc)
                    self._drop_link(notify=True)
                    self._clear_battle()
                    self.phase = "lobby"
                    self.opponent = None
                    self.notice = "engine_failed"
                return
            if self._engine is not engine:
                return
            self._apply(mine)
            if self._guest is not None:
                self._guest.push(PeerEvent(seq=0, kind="snapshot", snapshot=theirs))

    # -- guest side: talking to the host's backend --------------------------------------

    def _http(self) -> httpx.AsyncClient:
        if self._client is None or self._client.is_closed:
            # Peers are addresses on the LAN: no proxies from the environment, no redirects.
            self._client = httpx.AsyncClient(follow_redirects=False, trust_env=False)
        return self._client

    async def _call(
        self,
        link: _HostLink,
        method: str,
        path: str,
        body: object = None,
        timeout: float = 10.0,
    ) -> tuple[int, bytes]:
        headers = {TOKEN_HEADER: link.token} if link.token else {}
        try:
            async with self._http().stream(
                method, f"{link.base_url}/api/battle/peer/{path}",
                json=body, headers=headers, timeout=timeout,
            ) as response:
                data = bytearray()
                async for chunk in response.aiter_bytes():
                    data += chunk
                    if len(data) > MAX_PEER_REPLY:
                        raise _Unreachable("reply too large")
                return response.status_code, bytes(data)
        except httpx.HTTPError as exc:
            raise _Unreachable(str(exc)) from None

    async def _send(self, link: _HostLink, path: str, body: object) -> bool:
        """One message to the host. False when it did not arrive."""
        try:
            status, _ = await self._call(link, "POST", path, body)
        except _Unreachable:
            return False
        if status == 410 and self._host is link:
            self._connection_lost()
        return 200 <= status < 300

    async def _run_guest(self, link: _HostLink) -> None:
        assert self.player is not None
        hello = PeerHello(version=PROTOCOL_VERSION, player=self.player)
        try:
            status, body = await self._call(link, "POST", "hello", hello.model_dump())
        except _Unreachable as exc:
            log.info("battle: %s unreachable: %s", link.base_url, exc)
            self._refused(link, "unreachable")
            return
        reply: PeerHelloReply | None = None
        if status == 200:
            try:
                reply = PeerHelloReply.model_validate_json(body)
            except ValidationError:
                reply = None
        if reply is None or reply.version != PROTOCOL_VERSION:
            # 409: busy, 400: the team was refused; anything else is not a battle lobby.
            self._refused(link, "declined" if status in (400, 409) else "incompatible")
            return
        link.token = reply.token
        if self._host is not link:
            # Cancelled while the challenge was on its way.
            await self._call_quietly(link, "leave")
            return
        self.opponent = clean_name(reply.name) or self.opponent
        await self._poll(link)

    async def _poll(self, link: _HostLink) -> None:
        failing_since: float | None = None
        while self._host is link:
            self.reap()
            if self._host is not link:
                return
            try:
                status, body = await self._call(
                    link, "GET", f"events?after={link.after}", timeout=POLL_WAIT + 10
                )
            except _Unreachable:
                status, body = 0, b""
            if self._host is not link:
                return
            if status == 410:
                self._connection_lost()
                return
            if status != 200:
                now = self._clock()
                failing_since = failing_since or now
                if now - failing_since > PEER_TIMEOUT:
                    self._connection_lost()
                    return
                await asyncio.sleep(1.0)
                continue
            failing_since = None
            try:
                events = PeerEvents.model_validate_json(body).events
            except ValidationError:
                self._connection_lost()
                return
            for event in events:
                if event.seq <= link.after:
                    continue
                link.after = event.seq
                self._handle(event)
                if self._host is not link:
                    return

    def _handle(self, event: PeerEvent) -> None:
        if event.kind == "snapshot" and event.snapshot is not None:
            if self.phase not in ("challenging", "battle"):
                return
            self.phase = "battle"
            self._request_before_choice = None
            self._apply(event.snapshot)
        elif event.kind == "rejected":
            self._restore_request(event.text or "")
        elif event.kind == "chat":
            text = clean_chat(event.text)
            if self.phase == "battle" and self.snapshot is not None and text:
                self._append([BattleLine(text=text, author=self.snapshot.foe.name)])

    def _restore_request(self, reason: str) -> None:
        request = self._request_before_choice
        if request is None or self.snapshot is None:
            return
        self._request_before_choice = None
        self.snapshot = self.snapshot.model_copy(update={"request": request})
        self.rejection = reason[:MAX_REASON]

    async def _call_quietly(self, link: _HostLink, path: str) -> None:
        try:
            await self._call(link, "POST", path, {}, timeout=5.0)
        except _Unreachable:
            pass

    def _refused(self, link: _HostLink, notice: Notice) -> None:
        if self._host is not link:
            return
        self._host = None
        self.phase = "lobby"
        self.opponent = None
        self.notice = notice

    # -- both sides -----------------------------------------------------------------------

    def _connection_lost(self) -> None:
        was_challenging = self.phase == "challenging"
        self._drop_link(notify=False)
        # A finished battle stays on screen so the result can still be read.
        if self.phase == "battle" and self.snapshot is not None and self.snapshot.ended:
            return
        if self.phase != "idle":
            self._clear_battle()
            self.phase = "lobby"
            self.opponent = None
            # A host hangs up on a challenge it does not take; that reads as a refusal.
            self.notice = "declined" if was_challenging else "disconnected"

    def _drop_link(self, notify: bool) -> None:
        if self._guest is not None:
            self._guest.close()
            self._guest = None
        if self._host is not None:
            link, self._host = self._host, None
            if notify and link.token:
                self._spawn(self._call_quietly(link, "leave"))
        if self._engine is not None:
            self._spawn(self._engine.close())
            self._engine = None
        self._request_before_choice = None

    def _clear_battle(self) -> None:
        self.snapshot = None
        self.log = []
        self.rejection = None

    def _apply(self, snapshot: BattleSnapshot) -> None:
        self.snapshot = snapshot
        self._append([BattleLine(text=line) for line in snapshot.log])

    def _append(self, lines: list[BattleLine]) -> None:
        self.log.extend(
            BattleLine(text=line.text[: 4 * MAX_CHAT], author=line.author) for line in lines
        )
        del self.log[:-MAX_LOG_LINES]

    def _spawn(self, coro: Coroutine[object, object, None]) -> None:
        task = asyncio.get_running_loop().create_task(coro)
        self._tasks.add(task)
        task.add_done_callback(self._tasks.discard)


def _parse(snapshots: SideSnapshots) -> tuple[BattleSnapshot, BattleSnapshot]:
    return (
        BattleSnapshot.model_validate(snapshots["p1"]),
        BattleSnapshot.model_validate(snapshots["p2"]),
    )
