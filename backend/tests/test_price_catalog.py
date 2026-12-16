import json
import logging
from collections.abc import Sequence
from datetime import UTC, datetime
from pathlib import Path

import pytest

from app.price_catalog import (
    FAILURE_BACKOFF,
    MAX_BYTES,
    REFRESH_INTERVAL,
    CatalogError,
    PriceCatalog,
    parse_catalog,
)
from app.pricing import ModelRate, estimated_cost, install_catalog, rate_for
from app.readers import claude_code as cc
from app.runtime import AppRuntime
from app.usage import UsageService

from .test_runtime import settings
from .test_usage import TZ, _cost_state, _line, _write_session

MILLION = 1_000_000
# The anthropic section of https://models.dev/api.json on 2026-12-16, as the cache stores it.
TODAY = json.loads((Path(__file__).parent / "models-dev-anthropic.json").read_text())


@pytest.fixture(autouse=True)
def no_catalog():
    install_catalog({})
    yield
    install_catalog({})


def row(key: str, cost: object = None, inputs: Sequence[str] = ("text",)) -> dict[str, object]:
    return {
        "id": key,
        "modalities": {"input": list(inputs), "output": ["text"]},
        "cost": cost if cost is not None else {"input": 1, "output": 5, "cache_read": 0.1},
    }


def payload(**rows: object) -> dict[str, object]:
    return {
        "openai": {"id": "openai", "models": {"gpt-5": row("gpt-5")}},
        "anthropic": {"id": "anthropic", "models": rows},
    }


def body(**rows: object) -> bytes:
    return json.dumps(payload(**rows)).encode()


def tier(size: int, **prices: float) -> dict[str, object]:
    return {**prices, "tier": {"type": "context", "size": size}}


def one_turn(model: str) -> float | None:
    return estimated_cost(model, input=100, output=20, cache_write=0, cache_read=40)


def test_todays_catalog_agrees_with_the_table(caplog):
    models = parse_catalog(TODAY)
    with caplog.at_level(logging.WARNING, logger="app.pricing"):
        install_catalog(models)
    assert not caplog.records
    # The one id the table lacks, checked against the official pricing page.
    assert rate_for("claude-fable-5-2") == ModelRate.per_million(8, 40, 10, 0.2)
    assert rate_for("anthropic/claude-fable-5-2") == rate_for("claude-fable-5-2")


def test_the_table_wins_over_a_disagreeing_catalog_row(caplog):
    cheaper = {"input": 1, "output": 1, "cache_write": 1, "cache_read": 0.1}
    with caplog.at_level(logging.WARNING, logger="app.pricing"):
        install_catalog(
            parse_catalog(payload(**{"claude-opus-5-5": row("claude-opus-5-5", cheaper)}))
        )
    assert rate_for("claude-opus-5-5") == ModelRate.per_million(4, 20, 5, 0.2)
    assert "claude-opus-5-5" in caplog.text


def test_haiku_5_5_keeps_the_table_tier_when_the_catalog_drops_it():
    flat = {"input": 0.1, "output": 0.5, "cache_write": 0.125, "cache_read": 0.01}
    install_catalog(parse_catalog(payload(**{"claude-haiku-5-5": row("claude-haiku-5-5", flat)})))
    over = estimated_cost(
        "claude-haiku-5-5", input=100_001, output=1_000, cache_write=0, cache_read=0
    )
    assert over == pytest.approx((100_001 * 0.5 + 1_000 * 2.5) / MILLION)


def test_the_catalog_prices_a_model_the_table_lacks_until_removed():
    install_catalog(parse_catalog(payload(**{"claude-catalog-test": row("claude-catalog-test")})))
    got = estimated_cost(
        "claude-catalog-test", input=MILLION, output=MILLION, cache_write=0, cache_read=MILLION
    )
    assert got == pytest.approx(1 + 5 + 0.1)
    install_catalog({})
    assert one_turn("claude-catalog-test") is None


def test_no_family_fallback_with_a_catalog_installed():
    install_catalog(parse_catalog(TODAY))
    for model in (
        "claude-opus-4-99",
        "claude-fable-6",
        "claude-fable-5-2-preview",
        "custom/claude-fable-5-2",
    ):
        assert one_turn(model) is None, model


def test_the_largest_crossed_tier_prices_the_whole_request():
    cost = {
        "input": 0.1,
        "output": 0.5,
        "cache_write": 0.125,
        "cache_read": 0.01,
        "tiers": [
            tier(200_000, input=1, output=5, cache_write=1.25, cache_read=0.1),
            tier(100_000, input=0.5, output=2.5, cache_write=0.625, cache_read=0.05),
        ],
    }
    install_catalog(parse_catalog(payload(**{"claude-tiered": row("claude-tiered", cost)})))

    def price(**buckets: int) -> float | None:
        return estimated_cost("claude-tiered", **{"output": 1_000, "cache_write": 0, **buckets})

    # Output does not count toward the prompt; cache reads and writes do.
    assert price(input=50_000, cache_read=50_000) == pytest.approx((5_000 + 500 + 500) / MILLION)
    assert price(input=50_000, cache_read=150_000) == pytest.approx(
        (25_000 + 2_500 + 7_500) / MILLION
    )
    assert price(input=50_000, cache_read=150_001) == pytest.approx(
        (50_000 + 5_000 + 15_000.1) / MILLION
    )


def test_a_missing_cache_rate_is_unpriced_but_an_explicit_zero_is_free():
    install_catalog(
        parse_catalog(
            payload(
                **{
                    "claude-no-cache": row("claude-no-cache", {"input": 1, "output": 2}),
                    "claude-free-cache": row(
                        "claude-free-cache",
                        {"input": 1, "output": 2, "cache_write": 0, "cache_read": 0},
                    ),
                }
            )
        )
    )
    assert estimated_cost("claude-no-cache", input=1, output=0, cache_write=1, cache_read=0) is None
    assert estimated_cost("claude-no-cache", input=1, output=0, cache_write=0, cache_read=1) is None
    assert (
        estimated_cost("claude-no-cache", input=MILLION, output=0, cache_write=0, cache_read=0) == 1
    )
    assert estimated_cost("claude-free-cache", input=0, output=0, cache_write=9, cache_read=9) == 0
    assert (
        estimated_cost("claude-free-cache", input=-1, output=0, cache_write=0, cache_read=0) is None
    )


def test_malformed_rows_are_dropped_without_falling_back_to_their_base_price():
    base = {"input": 1, "output": 2}
    bad = {
        "claude-negative": {"input": -1, "output": 2},
        "claude-bool": {"input": True, "output": 2},
        "claude-string": {"input": "1", "output": 2},
        "claude-null-cache": {**base, "cache_read": None},
        "claude-no-output": {"input": 1},
        "claude-thinking-priced-apart": {**base, "reasoning": 5},
        "claude-unknown-field": {**base, "input_image": 4},
        "claude-unknown-tier": {
            **base,
            "tiers": [{"input": 3, "output": 4, "tier": {"type": "new", "size": 1}}],
        },
        "claude-duplicate-tier": {**base, "tiers": [tier(1_000, **base), tier(1_000, **base)]},
        "claude-incomplete-tier": {**base, "tiers": [tier(1_000, input=2)]},
        "claude-fractional-tier": {
            **base,
            "tiers": [tier(1_000, **base) | {"tier": {"type": "context", "size": 1.5}}],
        },
        "claude-legacy-only-band": {**base, "context_over_200k": {"input": 3, "output": 4}},
        "claude-legacy-band-differs": {
            **base,
            "tiers": [tier(100_000, input=3, output=4)],
            "context_over_200k": {"input": 5, "output": 6},
        },
    }
    rows = {key: row(key, cost) for key, cost in bad.items()}
    rows["claude-audio-in-only"] = row("claude-audio-in-only", inputs=["audio"])
    rows["claude-wrong-id"] = row("claude-other")
    rows["gpt-in-the-wrong-section"] = row("gpt-in-the-wrong-section")
    rows["Claude-Upper"] = row("Claude-Upper")
    rows["claude-good"] = row("claude-good")
    rows["claude-legacy-band-matches"] = row(
        "claude-legacy-band-matches",
        {
            **base,
            "tiers": [tier(100_000, input=3, output=4)],
            "context_over_200k": {"input": 3, "output": 4},
        },
    )

    assert sorted(parse_catalog(payload(**rows))) == ["claude-good", "claude-legacy-band-matches"]


@pytest.mark.parametrize(
    "broken",
    [
        {},
        [],
        None,
        {"anthropic": {"id": "openrouter", "models": {"claude-good": row("claude-good")}}},
        {"anthropic": {"id": "anthropic", "models": []}},
        {"anthropic": {"id": "anthropic", "models": {"claude-bad": 1}}},
        {"openai": {"id": "openai", "models": {"claude-good": row("claude-good")}}},
    ],
)
def test_a_catalog_without_usable_claude_prices_is_rejected(broken):
    with pytest.raises(CatalogError):
        parse_catalog(broken)


def test_a_download_is_cached_and_renewed_after_a_day(tmp_path):
    path, t0 = tmp_path / "model-prices.json", 1_800_000_000.0
    first = PriceCatalog(path)
    assert first.due(t0)
    assert first.accept(body(**{"claude-catalog-test": row("claude-catalog-test")}), t0)
    assert not first.due(t0 + 1)

    restarted = PriceCatalog(path)
    assert restarted.models == first.models
    assert not restarted.due(t0 + REFRESH_INTERVAL - 1)
    assert restarted.due(t0 + REFRESH_INTERVAL)
    # The same prices renew the cache without asking for a usage pass.
    assert (
        restarted.accept(
            body(**{"claude-catalog-test": row("claude-catalog-test")}), t0 + REFRESH_INTERVAL
        )
        is None
    )
    assert not restarted.due(t0 + REFRESH_INTERVAL + 1)
    # Different prices do.
    changed = row("claude-catalog-test", {"input": 2, "output": 5, "cache_read": 0.1})
    assert restarted.accept(body(**{"claude-catalog-test": changed}), t0 + 2 * REFRESH_INTERVAL)


def test_a_failed_download_keeps_the_last_prices_and_backs_off_across_a_restart(tmp_path):
    path, t0 = tmp_path / "model-prices.json", 1_800_000_000.0
    catalog = PriceCatalog(path)
    good = catalog.accept(body(**{"claude-catalog-test": row("claude-catalog-test")}), t0)
    t1 = t0 + REFRESH_INTERVAL
    for bad in (b"<html>gateway</html>", body(), b"[[[" * 100_000, b" " * (MAX_BYTES + 1)):
        assert catalog.accept(bad, t1) is None
        assert catalog.models == good
    assert not catalog.due(t1 + FAILURE_BACKOFF - 1)

    restarted = PriceCatalog(path)
    assert restarted.models == good
    assert not restarted.due(t1 + FAILURE_BACKOFF - 1)
    assert restarted.due(t1 + FAILURE_BACKOFF)


def test_a_failure_with_nothing_cached_still_backs_off(tmp_path):
    path = tmp_path / "model-prices.json"
    PriceCatalog(path).fail(1_800_000_000.0, "offline")
    restarted = PriceCatalog(path)
    assert restarted.models is None
    assert not restarted.due(1_800_000_000.0 + 60)


def test_a_corrupt_or_invalid_cache_file_is_ignored(tmp_path):
    path = tmp_path / "model-prices.json"
    for content in ("corrupt", "[]", json.dumps({"fetched_at": 1.0, "catalog": {"anthropic": {}}})):
        path.write_text(content)
        catalog = PriceCatalog(path)
        assert catalog.models is None
        assert catalog.due(1_800_000_000.0)


def test_the_cache_keeps_only_the_claude_price_fields(tmp_path):
    path = tmp_path / "model-prices.json"
    full = payload(**{"claude-catalog-test": {**row("claude-catalog-test"), "name": "discard-me"}})
    full["unrelated"] = {"metadata": "discard-me" * 1000}
    raw = json.dumps(full).encode()
    PriceCatalog(path).accept(raw, 1_800_000_000.0)
    stored = path.read_text()
    assert "discard-me" not in stored and "gpt-5" not in stored
    assert len(stored) < len(raw)
    assert PriceCatalog(path).models == parse_catalog(full)


def test_a_catalog_change_reprices_the_same_tokens_and_the_ledger_still_wins(tmp_path):
    root = tmp_path / "projects" / "proj"
    root.mkdir(parents=True)
    now = datetime.now(UTC)
    ts = now.strftime("%Y-%m-%dT%H:%M:%SZ")
    model = "claude-catalog-test"
    turn = dict(inp=100_000, out=10_000, cr=100_000, model=model)
    _write_session(root, "estimated.jsonl", [_line("a", "r-a", ts, **turn)])
    _write_session(
        root, "reported.jsonl", [_line("b", "r-b", ts, **turn), _cost_state({model: 0.07})]
    )
    svc = UsageService([tmp_path / "projects"], TZ)

    before = svc.snapshot(now=now).today
    assert before.total_tokens == 420_000
    assert before.cost == pytest.approx(0.07)
    assert before.coverage == cc.CostCoverage(reported=True, unknown=True)

    install_catalog(
        parse_catalog(payload(**{model: row(model, {"input": 2, "output": 10, "cache_read": 0.1})}))
    )
    after = svc.snapshot(now=now).today
    assert after.total_tokens == 420_000
    assert after.cost == pytest.approx(0.07 + 0.2 + 0.1 + 0.01)
    assert after.coverage == cc.CostCoverage(reported=True, estimated=True)


def test_switching_the_catalog_off_ignores_a_cached_download(tmp_path):
    cached = settings(tmp_path).price_catalog_file
    PriceCatalog(cached).accept(
        body(**{"claude-catalog-test": row("claude-catalog-test")}), 1_800_000_000.0
    )

    AppRuntime(settings(tmp_path, price_catalog_enabled=False))
    assert one_turn("claude-catalog-test") is None
    assert cached.exists()

    AppRuntime(settings(tmp_path))
    assert one_turn("claude-catalog-test") is not None
