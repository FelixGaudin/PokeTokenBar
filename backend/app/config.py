"""Runtime configuration, read from the environment."""

from __future__ import annotations

import os
from dataclasses import dataclass, field
from pathlib import Path
from zoneinfo import ZoneInfo


def _paths(raw: str | None, default: list[Path]) -> list[Path]:
    if not raw:
        return default
    out: list[Path] = []
    for part in raw.split(","):
        p = part.strip()
        if p:
            out.append(Path(os.path.expanduser(p)))
    return out or default


def _bool(raw: str | None, default: bool) -> bool:
    if raw is None:
        return default
    return raw.strip().lower() in {"1", "true", "yes", "on"}


@dataclass(frozen=True)
class Settings:
    """Everything the app needs to locate data and decide how often to look."""

    data_dir: Path
    claude_roots: list[Path]
    credentials_file: Path
    poll_interval: float
    limits_enabled: bool
    limits_interval: float
    timezone: ZoneInfo
    static_dir: Path | None = field(default=None)
    # The default login's saved identity lives in ~/.claude.json, outside ~/.claude.
    default_claude_json: Path | None = field(default=None)
    # Extra accounts: listed `label=path` entries, plus `.claude-*` folders found here.
    account_dirs: str | None = field(default=None)
    accounts_root: Path | None = field(default=None)
    # Daily models.dev download for Claude prices pricing.TABLE does not list yet.
    price_catalog_enabled: bool = field(default=True)

    @property
    def state_file(self) -> Path:
        return self.data_dir / "state.json"

    @property
    def cache_dir(self) -> Path:
        return self.data_dir / "cache"

    @property
    def sprite_dir(self) -> Path:
        return self.data_dir / "sprites"

    @property
    def preferences_file(self) -> Path:
        return self.data_dir / "preferences.json"

    @property
    def price_catalog_file(self) -> Path:
        return self.cache_dir / "model-prices.json"


def load_settings() -> Settings:
    home = Path(os.path.expanduser("~"))
    data_dir = Path(os.environ.get("PTB_DATA_DIR", "/data"))
    static_raw = os.environ.get("PTB_STATIC_DIR", "/app/static")
    static_dir = Path(static_raw) if static_raw else None
    tz_name = os.environ.get("PTB_TZ") or os.environ.get("TZ") or "UTC"
    try:
        tz = ZoneInfo(tz_name)
    except Exception:
        tz = ZoneInfo("UTC")

    return Settings(
        data_dir=data_dir,
        claude_roots=_paths(
            os.environ.get("PTB_CLAUDE_ROOTS"),
            [home / ".claude" / "projects", home / ".config" / "claude" / "projects"],
        ),
        credentials_file=Path(
            os.path.expanduser(
                os.environ.get("PTB_CREDENTIALS_FILE", str(home / ".claude" / ".credentials.json"))
            )
        ),
        poll_interval=float(os.environ.get("PTB_POLL_INTERVAL", "60")),
        limits_enabled=_bool(os.environ.get("PTB_LIMITS_ENABLED"), True),
        limits_interval=float(os.environ.get("PTB_LIMITS_INTERVAL", "300")),
        timezone=tz,
        static_dir=static_dir if static_dir and static_dir.exists() else None,
        default_claude_json=_optional_path(os.environ.get("PTB_DEFAULT_CLAUDE_JSON")),
        account_dirs=os.environ.get("PTB_CLAUDE_ACCOUNT_DIRS"),
        accounts_root=_optional_path(os.environ.get("PTB_CLAUDE_ACCOUNTS_ROOT")),
        price_catalog_enabled=_bool(os.environ.get("PTB_PRICE_CATALOG_ENABLED"), True),
    )


def _optional_path(raw: str | None) -> Path | None:
    return Path(os.path.expanduser(raw)) if raw and raw.strip() else None


SETTINGS = load_settings()
