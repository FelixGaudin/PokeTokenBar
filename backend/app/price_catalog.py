"""Claude prices from the public models.dev catalog, refreshed daily and cached on disk.

Only the `anthropic` section is read. pricing.TABLE stays authoritative for the ids it
lists, so the catalog prices models released after the table was last checked. The
request carries no usage, model names or credentials, and a failed refresh keeps the
prices already installed.
"""

from __future__ import annotations

import asyncio
import json
import logging
import math
import re
from pathlib import Path

import httpx

from .pricing import ModelPrices, ModelRate, Prices

log = logging.getLogger(__name__)

CATALOG_URL = "https://models.dev/api.json"
REFRESH_INTERVAL = 24 * 60 * 60.0
FAILURE_BACKOFF = 60 * 60.0
MAX_BYTES = 16 * 1024 * 1024
DOWNLOAD_TIMEOUT = 60.0
USER_AGENT = "poketokenbar-web/1.0"

_PROVIDER = "anthropic"
_ID = re.compile(r"claude-[a-z0-9.-]*[a-z0-9]")
_PRICE_FIELDS = frozenset(
    {"input", "output", "cache_write", "cache_read", "input_audio", "reasoning"}
)
_ROW_FIELDS = ("id", "modalities", "cost")


class CatalogError(ValueError):
    pass


def _number(value: object) -> float | None:
    if isinstance(value, bool) or not isinstance(value, int | float):
        return None
    try:
        amount = float(value)
    except OverflowError:
        return None
    return amount if math.isfinite(amount) and amount >= 0 else None


def _prices(raw: object, extra: frozenset[str] = frozenset()) -> Prices | None:
    if not isinstance(raw, dict) or not raw.keys() <= _PRICE_FIELDS | extra:
        return None
    inp, out = _number(raw.get("input")), _number(raw.get("output"))
    write, read = _number(raw.get("cache_write")), _number(raw.get("cache_read"))
    if inp is None or out is None:
        return None
    if ("cache_write" in raw and write is None) or ("cache_read" in raw and read is None):
        return None
    # Audio input is outside a text estimate; thinking tokens are counted as output.
    if "input_audio" in raw and _number(raw["input_audio"]) is None:
        return None
    if "reasoning" in raw and _number(raw["reasoning"]) != out:
        return None
    return Prices(
        ModelRate.per_million(inp, out, write or 0.0, read or 0.0),
        has_cache_write="cache_write" in raw,
        has_cache_read="cache_read" in raw,
    )


def _tier(raw: object) -> tuple[int, Prices] | None:
    condition = raw.get("tier") if isinstance(raw, dict) else None
    if not isinstance(condition, dict) or condition.keys() != {"type", "size"}:
        return None
    size = _number(condition["size"])
    if condition["type"] != "context" or size is None or size <= 0 or not size.is_integer():
        return None
    prices = _prices(raw, frozenset({"tier"}))
    return (int(size), prices) if prices else None


def _model(key: str, row: object) -> ModelPrices | None:
    """One row's prices; a row with anything malformed is dropped, never half-read."""
    if not isinstance(row, dict) or row.get("id") != key:
        return None
    modalities, cost = row.get("modalities"), row.get("cost")
    if not isinstance(modalities, dict) or not isinstance(cost, dict):
        return None
    inputs = modalities.get("input")
    if not isinstance(inputs, list) or "text" not in inputs or modalities.get("output") != ["text"]:
        return None
    base = _prices(cost, frozenset({"tiers", "context_over_200k"}))
    if base is None:
        return None
    tiers: list[tuple[int, Prices]] = []
    if "tiers" in cost:
        if not isinstance(cost["tiers"], list):
            return None
        for raw in cost["tiers"]:
            tier = _tier(raw)
            if tier is None or any(tier[0] == t for t, _ in tiers):
                return None
            tiers.append(tier)
        tiers.sort(key=lambda t: t[0])
    # models.dev v1 repeats the first tier here; Claude has no documented 200K tier.
    if "context_over_200k" in cost:
        if not tiers or _prices(cost["context_over_200k"]) != tiers[0][1]:
            return None
    return ModelPrices(base, tuple(tiers))


def _rows(payload: object) -> dict[object, object]:
    provider = payload.get(_PROVIDER) if isinstance(payload, dict) else None
    rows = provider.get("models") if isinstance(provider, dict) else None
    if not isinstance(provider, dict) or provider.get("id") != _PROVIDER:
        raise CatalogError("no anthropic section")
    if not isinstance(rows, dict):
        raise CatalogError("no anthropic models")
    return rows


def compact(payload: object) -> dict[str, object]:
    """Keep only the anthropic section and the row fields that carry prices."""
    models = {
        key: {field: row[field] for field in _ROW_FIELDS if field in row}
        for key, row in _rows(payload).items()
        if isinstance(row, dict)
    }
    return {_PROVIDER: {"id": _PROVIDER, "models": models}}


def parse_catalog(payload: object) -> dict[str, ModelPrices]:
    """Every valid Claude row of a models.dev payload; CatalogError if none is usable."""
    models: dict[str, ModelPrices] = {}
    for key, row in _rows(payload).items():
        if isinstance(key, str) and _ID.fullmatch(key):
            prices = _model(key, row)
            if prices is not None:
                models[key] = prices
    if not models:
        raise CatalogError("no usable Claude prices")
    return models


class PriceCatalog:
    """The last good download, kept on disk, and when the next one is due."""

    def __init__(self, path: Path) -> None:
        self.path = path
        self.models: dict[str, ModelPrices] | None = None
        self.fetched_at: float | None = None
        self.failed_at: float | None = None
        self._payload: object = None
        self._load()

    def due(self, now: float) -> bool:
        # A negative age means the clock moved back, so the stamp proves nothing.
        if self.failed_at is not None and 0 <= now - self.failed_at < FAILURE_BACKOFF:
            return False
        if self.models is None or self.fetched_at is None:
            return True
        return not 0 <= now - self.fetched_at < REFRESH_INTERVAL

    async def refresh(self, now: float) -> dict[str, ModelPrices] | None:
        """Download when due; the new prices, or None when nothing changed."""
        if not self.due(now):
            return None
        try:
            async with asyncio.timeout(DOWNLOAD_TIMEOUT):
                body = await _download()
        except (httpx.HTTPError, CatalogError, TimeoutError) as exc:
            self.fail(now, str(exc) or type(exc).__name__)
            return None
        return await asyncio.to_thread(self.accept, body, now)

    def accept(self, body: bytes, now: float) -> dict[str, ModelPrices] | None:
        """Take a downloaded body; the prices when they changed, else None."""
        try:
            if len(body) > MAX_BYTES:
                raise CatalogError("response too large")
            payload = compact(json.loads(body))
            models = parse_catalog(payload)
        except (ValueError, RecursionError) as exc:
            self.fail(now, str(exc) or type(exc).__name__)
            return None
        changed = models != self.models
        self.models, self._payload = models, payload
        self.fetched_at, self.failed_at = now, None
        self._save()
        log.info("price catalog: %d Claude models%s", len(models), "" if changed else ", unchanged")
        return models if changed else None

    def fail(self, now: float, reason: str) -> None:
        log.info("price catalog refresh failed (%s); keeping the current prices", reason)
        self.failed_at = now
        self._save()

    def _load(self) -> None:
        try:
            if self.path.stat().st_size > MAX_BYTES:
                return
            stored = json.loads(self.path.read_bytes())
        except (OSError, ValueError):
            return
        if not isinstance(stored, dict):
            return
        if stored.get("catalog") is not None:
            try:
                self.models = parse_catalog(stored["catalog"])
            except CatalogError:
                return
            self._payload = stored["catalog"]
            self.fetched_at = _number(stored.get("fetched_at"))
        self.failed_at = _number(stored.get("failed_at"))

    def _save(self) -> None:
        data = {
            "fetched_at": self.fetched_at,
            "failed_at": self.failed_at,
            "catalog": self._payload,
        }
        tmp = self.path.with_suffix(self.path.suffix + ".tmp")
        try:
            self.path.parent.mkdir(parents=True, exist_ok=True)
            tmp.write_text(json.dumps(data))
            tmp.replace(self.path)
        except OSError as exc:
            # The prices in memory stay in use; the next start just fetches again.
            log.warning("could not write %s: %s", self.path, exc)
            tmp.unlink(missing_ok=True)


async def _download() -> bytes:
    async with httpx.AsyncClient(timeout=httpx.Timeout(15.0), follow_redirects=False) as client:
        async with client.stream("GET", CATALOG_URL, headers={"User-Agent": USER_AGENT}) as resp:
            if resp.status_code != 200:
                raise CatalogError(f"HTTP {resp.status_code}")
            body = bytearray()
            async for chunk in resp.aiter_bytes():
                body += chunk
                if len(body) > MAX_BYTES:
                    raise CatalogError("response too large")
            return bytes(body)
