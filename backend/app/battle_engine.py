"""The Pokémon Showdown simulator, fetched at runtime and run under Node.

Nothing of the simulator ships with this project: like PokéAPI data and sprites, the published
npm packages (`@pkmn/sim`, MIT, and what it loads) are downloaded on first use and cached in the
data directory. Because this is code, every archive is pinned to the exact SHA-512 npm publishes
for it; a mismatch is refused. `battle-bridge.js` is the only JavaScript in the repository.
"""

from __future__ import annotations

import asyncio
import base64
import functools
import hashlib
import io
import json
import logging
import os
import re
import shutil
import subprocess
import tarfile
import uuid
from dataclasses import dataclass
from pathlib import Path, PurePosixPath

import httpx

log = logging.getLogger(__name__)

BRIDGE = Path(__file__).with_name("battle-bridge.js")
ENGINE_DIRNAME = "battle-engine-v1"
CALL_TIMEOUT = 15.0
LAUNCH_TIMEOUT = 30.0
MAX_REPLY = 4 * 1024 * 1024


@dataclass(frozen=True)
class Package:
    name: str
    version: str
    # npm `dist.integrity` without the `sha512-` prefix.
    sha512: str

    @property
    def url(self) -> str:
        file = self.name.rsplit("/", 1)[-1]
        return f"https://registry.npmjs.org/{self.name}/-/{file}-{self.version}.tgz"


PACKAGES = (
    Package("@pkmn/sim", "0.11.0",
            "UH0b+9pUlqynCsBLpd8JE6sDINeMoKV/kbxFP7csAp11SqL3he+BAUTMGZbIc5fcbFSMUEaNMCboXe0yNI/rjw=="),
    Package("@pkmn/sets", "6.0.0",
            "WhrKcJsH4hRpQIy52G1NYbSHTPHa3bLSWLL6vK9QSQeki8ugZ+M2yJScYl3GIFW8F1VxjzgJzWXvNXkoYCPTwA=="),
    Package("@pkmn/streams", "1.1.0",
            "Pp9k7gt4xd76DqTU+LQEUyzuaauM4bV1MlehVtX1NS7o9zMFtjw50MfaEQ62dIMZyzxNjsJGoLGBeY1iSYLsRA=="),
    Package("ts-chacha20", "1.2.0",
            "PTyPoWYHc2we8P2NTn5hpYG211popWbkjiw+k63xqjeMrx9pPtXSclz9F3fu0Tpr+vfR1xxcQFwsEkh1cXMLqw=="),
    Package("@pkmn/protocol", "0.7.3",
            "ohSQhckON0OWf/0rlO3gioiR0pFdI/0YNh4lUtsFyrJ2ntrpdsF/n3tasFo2Mxag0fuWNsIGo9lwCFNbxSdi1A=="),
    Package("@pkmn/view", "0.7.3",
            "dxCTOznJ75l7CZDkGVyk6lNF4yL6Z5O5YIPA0TmeOaVeWfM9jEYQgtsP7bxrYXPJztPVYckGJkS2Q+1reSCujA=="),
)

# The loader never reads ES-module twins, source maps or typings: @pkmn/sim shrinks by half.
_SKIPPED_SUFFIXES = (".map", ".mjs", ".d.ts", ".d.mts")
_SKIPPED_DIRS = ("build/esm",)


class EngineUnavailable(Exception):
    """Node is missing, a download failed or the simulator would not start."""


class ChoiceRejected(Exception):
    """The simulator refused a choice or a team; nothing changed."""


def permission_flag(version: str) -> str | None:
    """The permission-model switch of a `node --version`; None before Node 20, which has none.

    `--permission` replaced `--experimental-permission` in 22.13 and 23.5.
    """
    match = re.fullmatch(r"v?(\d+)\.(\d+)\.\d+", version.strip())
    if match is None:
        return None
    major, minor = int(match[1]), int(match[2])
    if major >= 24 or (major == 23 and minor >= 5) or (major == 22 and minor >= 13):
        return "--permission"
    return "--experimental-permission" if major >= 20 else None


@functools.cache
def _node_permission_flag(node: str) -> str | None:
    try:
        result = subprocess.run([node, "--version"], capture_output=True, text=True, timeout=10)
    except (OSError, subprocess.SubprocessError):
        return None
    return permission_flag(result.stdout)


def node_binary() -> str | None:
    """A Node that can lock the simulator down, or None."""
    node = os.environ.get("PTB_NODE") or shutil.which("node")
    return node if node is not None and _node_permission_flag(node) is not None else None


def modules_dir(engine_dir: Path) -> Path:
    return engine_dir / "node_modules"


def _marker(package: Package, engine_dir: Path) -> Path:
    return modules_dir(engine_dir) / package.name / f".installed-{package.version}"


def is_installed(engine_dir: Path) -> bool:
    return all(_marker(p, engine_dir).is_file() for p in PACKAGES)


def verifies(archive: bytes, sha512: str) -> bool:
    return base64.b64encode(hashlib.sha512(archive).digest()).decode() == sha512


def _member_path(name: str) -> PurePosixPath | None:
    """Where an archive member lands below the package root, or None to skip it."""
    path = PurePosixPath(name)
    parts = path.parts
    if len(parts) < 2 or parts[0] != "package" or path.is_absolute() or ".." in parts:
        return None
    inner = PurePosixPath(*parts[1:])
    if inner.name.endswith(_SKIPPED_SUFFIXES):
        return None
    if any(inner.as_posix() == d or inner.as_posix().startswith(d + "/") for d in _SKIPPED_DIRS):
        return None
    return inner


def unpack(archive: bytes, package: Package, engine_dir: Path) -> None:
    """Regular files only, below the package's own folder; then the marker."""
    destination = modules_dir(engine_dir) / package.name
    staging = destination.with_name(f".{destination.name}-{uuid.uuid4().hex}")
    staging.mkdir(parents=True)
    try:
        with tarfile.open(fileobj=io.BytesIO(archive), mode="r:gz") as tar:
            for member in tar:
                inner = _member_path(member.name) if member.isfile() else None
                if inner is None:
                    continue
                target = staging / inner
                target.parent.mkdir(parents=True, exist_ok=True)
                source = tar.extractfile(member)
                if source is not None:
                    target.write_bytes(source.read())
        # A half-unpacked earlier attempt is replaced as a whole.
        shutil.rmtree(destination, ignore_errors=True)
        staging.rename(destination)
    finally:
        shutil.rmtree(staging, ignore_errors=True)
    _marker(package, engine_dir).write_bytes(b"")


_install_lock = asyncio.Lock()


async def install(engine_dir: Path, client: httpx.AsyncClient) -> None:
    """Downloads and unpacks whatever is missing. Safe to call before every battle."""
    async with _install_lock:
        for package in PACKAGES:
            if _marker(package, engine_dir).is_file():
                continue
            try:
                response = await client.get(package.url, timeout=120.0)
            except httpx.HTTPError as exc:
                raise EngineUnavailable(f"{package.name}: {exc}") from None
            if response.status_code != 200:
                raise EngineUnavailable(f"{package.name}: http {response.status_code}")
            if not verifies(response.content, package.sha512):
                raise EngineUnavailable(f"{package.name}: hash mismatch")
            await asyncio.to_thread(unpack, response.content, package, engine_dir)
            log.info("battle engine: installed %s %s", package.name, package.version)


SideSnapshots = dict[str, dict[str, object]]


class BattleEngine:
    """One battle's simulator: a Node process driven one JSON line at a time.

    Node runs with its permission model on, allowed only to read the package cache and the
    bridge: no file writes, no child processes, no native add-ons.
    """

    def __init__(self, process: asyncio.subprocess.Process) -> None:
        self._process = process
        self._lock = asyncio.Lock()
        self._stderr = asyncio.create_task(self._drain_stderr())

    @classmethod
    async def launch(cls, engine_dir: Path) -> BattleEngine:
        node = node_binary()
        if node is None:
            raise EngineUnavailable("node not found")
        if not is_installed(engine_dir):
            raise EngineUnavailable("simulator not installed")
        root = engine_dir.resolve()
        try:
            process = await asyncio.create_subprocess_exec(
                node,
                _node_permission_flag(node) or "--permission",
                f"--allow-fs-read={root}",
                f"--allow-fs-read={BRIDGE.resolve()}",
                str(BRIDGE.resolve()),
                str(root),
                stdin=asyncio.subprocess.PIPE,
                stdout=asyncio.subprocess.PIPE,
                stderr=asyncio.subprocess.PIPE,
                limit=MAX_REPLY,
            )
        except OSError as exc:
            raise EngineUnavailable(f"node: {exc}") from None
        engine = cls(process)
        try:
            ready = await engine._read(LAUNCH_TIMEOUT)
        except EngineUnavailable:
            await engine.close()
            raise
        if ready.get("ready") is not True:
            await engine.close()
            raise EngineUnavailable("simulator did not start")
        return engine

    async def start(self, host: object, guest: object) -> SideSnapshots:
        return await self._call("start", [{"p1": host, "p2": guest}])

    async def choose(self, side: str, choice: str) -> SideSnapshots:
        """`choice` is "move N" or "switch N". An illegal one raises ChoiceRejected."""
        return await self._call("choose", [side, choice])

    async def forfeit(self, side: str) -> SideSnapshots:
        return await self._call("forfeit", [side])

    async def close(self) -> None:
        if self._process.returncode is None:
            self._process.kill()
            await self._process.wait()
        self._stderr.cancel()

    async def _call(self, method: str, args: list[object]) -> SideSnapshots:
        async with self._lock:
            stdin = self._process.stdin
            if stdin is None or self._process.returncode is not None:
                raise EngineUnavailable("simulator stopped")
            try:
                stdin.write(json.dumps({"method": method, "args": args}).encode() + b"\n")
                await stdin.drain()
            except (ConnectionError, RuntimeError) as exc:
                raise EngineUnavailable(f"simulator stopped: {exc}") from None
            reply = await self._read(CALL_TIMEOUT)
        error = reply.get("error")
        if error is not None:
            raise ChoiceRejected(str(error)[:200])
        p1, p2 = reply.get("p1"), reply.get("p2")
        if not isinstance(p1, dict) or not isinstance(p2, dict):
            raise EngineUnavailable("bad reply")
        return {"p1": p1, "p2": p2}

    async def _read(self, timeout: float) -> dict[str, object]:
        stdout = self._process.stdout
        if stdout is None:
            raise EngineUnavailable("simulator stopped")
        try:
            line = await asyncio.wait_for(stdout.readline(), timeout)
        except (TimeoutError, ValueError) as exc:
            raise EngineUnavailable(f"simulator not answering: {exc!r}") from None
        if not line:
            raise EngineUnavailable("simulator stopped")
        try:
            reply = json.loads(line)
        except json.JSONDecodeError:
            raise EngineUnavailable("bad reply") from None
        if not isinstance(reply, dict):
            raise EngineUnavailable("bad reply")
        return reply

    async def _drain_stderr(self) -> None:
        stderr = self._process.stderr
        if stderr is None:
            return
        while line := await stderr.readline():
            log.info("battle engine: %s", line.decode(errors="replace").rstrip()[:500])
