"""Configuration from environment variables and an optional .env file."""

from __future__ import annotations

import logging
import os
from dataclasses import dataclass
from pathlib import Path
from zoneinfo import ZoneInfo

_logger = logging.getLogger(__name__)

DEFAULT_TIMEFOLD_URL = "https://app.timefold.ai"
DEFAULT_TIMEZONE = "Europe/Amsterdam"
DEFAULT_TIME_LIMIT = "PT2M"
DEFAULT_WEBHOOK_HOST = "127.0.0.1"
DEFAULT_WEBHOOK_PORT = 8080

#: Only keys with these prefixes are read from the .env file.
KNOWN_PREFIXES = ("ODOO_", "TIMEFOLD_")


class ConfigError(RuntimeError):
    """The configuration is incomplete or invalid. The message says how to fix it."""


#: The origin of each setting, for error messages.
SOURCES: dict[str, str] = {}


def load_dotenv(path: str | os.PathLike[str] = ".env", *, required: bool = False) -> None:
    """Load ``ODOO_*`` and ``TIMEFOLD_*`` entries from a .env file.

    A value in the file takes precedence over a variable that is already in
    the environment. An entry with an empty value is skipped, so the value
    from the environment stays in effect. Keys with other prefixes are ignored.

    Supported syntax: ``KEY=value``, ``export KEY=value``, quoted values, and
    comment lines that start with ``#``. A ``#`` after a value is part of the
    value.
    """
    file = Path(path)
    if not file.is_file():
        if required:
            raise ConfigError(f"The file {file} does not exist. Check the --env-file argument.")
        return
    for raw in file.read_text().splitlines():
        line = raw.strip()
        if not line or line.startswith("#"):
            continue
        if line.startswith("export "):
            line = line[len("export "):].lstrip()
        if "=" not in line:
            continue
        key, value = line.split("=", 1)
        key = key.strip()
        value = value.strip()
        if not key.startswith(KNOWN_PREFIXES):
            _logger.debug("ignored %s from %s", key, file)
            continue
        if len(value) >= 2 and value[0] == value[-1] and value[0] in "\"'":
            value = value[1:-1]
        if not value:
            continue
        if os.environ.get(key) not in (None, "", value):
            _logger.info("%s from %s replaces the value in the environment", key, file)
        os.environ[key] = value
        SOURCES[key] = str(file)


def source_of(name: str) -> str:
    """Return where the value of a setting came from."""
    return SOURCES.get(name, "the environment")


@dataclass(frozen=True)
class OdooConfig:
    url: str
    db: str
    username: str
    password: str

    @property
    def host(self) -> str:
        return self.url.split("://", 1)[-1].rstrip("/")


@dataclass(frozen=True)
class TimefoldConfig:
    api_key: str
    base_url: str = DEFAULT_TIMEFOLD_URL
    time_limit: str = DEFAULT_TIME_LIMIT


@dataclass(frozen=True)
class Config:
    odoo: OdooConfig
    timefold: TimefoldConfig | None
    timezone: str = DEFAULT_TIMEZONE
    webhook_host: str = DEFAULT_WEBHOOK_HOST
    webhook_port: int = DEFAULT_WEBHOOK_PORT
    webhook_token: str = ""

    @property
    def has_timefold(self) -> bool:
        return self.timefold is not None


def _require(name: str, hint: str) -> str:
    value = (os.environ.get(name) or "").strip()
    if not value:
        raise ConfigError(f"{name} is not set. {hint}")
    return value


def _guess_odoo_url() -> str | None:
    """Derive the URL of an odoo.com database from its name."""
    db = (os.environ.get("ODOO_DB") or "").strip()
    return f"https://{db}.odoo.com" if db else None


def _timezone() -> str:
    name = (os.environ.get("TIMEFOLD_TIMEZONE") or DEFAULT_TIMEZONE).strip()
    try:
        ZoneInfo(name)
    except (KeyError, ValueError, OSError) as exc:
        raise ConfigError(
            f"TIMEFOLD_TIMEZONE={name!r} is not a known time zone. "
            "Use an IANA name, for example Europe/Amsterdam."
        ) from exc
    return name


def _webhook_port() -> int:
    raw = (os.environ.get("TIMEFOLD_WEBHOOK_PORT") or "").strip()
    if not raw:
        return DEFAULT_WEBHOOK_PORT
    try:
        port = int(raw)
    except ValueError as exc:
        raise ConfigError(f"TIMEFOLD_WEBHOOK_PORT={raw!r} is not a number.") from exc
    if not 1 <= port <= 65535:
        raise ConfigError(f"TIMEFOLD_WEBHOOK_PORT={raw!r} is not a port from 1 to 65535.")
    return port


def load_config(*, require_timefold: bool = False, dotenv: str = ".env",
                dotenv_required: bool = False) -> Config:
    """Build the configuration. Raise ``ConfigError`` for each missing setting."""
    load_dotenv(dotenv, required=dotenv_required)

    url = (os.environ.get("ODOO_URL") or "").strip().rstrip("/") or _guess_odoo_url()
    if not url:
        raise ConfigError(
            "ODOO_URL is not set. Set ODOO_URL=https://your-company.odoo.com in .env."
        )
    if "://" not in url:
        url = "https://" + url

    odoo = OdooConfig(
        url=url,
        db=_require("ODOO_DB", "On odoo.com this is usually the subdomain of your URL."),
        username=_require("ODOO_USER", "Use the login of your Odoo user."),
        password=_require(
            "ODOO_PASSWORD",
            "Use an API key from Preferences -> Account Security, or your password. "
            "With two-factor authentication, only an API key works.",
        ),
    )

    api_key = (os.environ.get("TIMEFOLD_API_KEY") or "").strip()
    if not api_key and require_timefold:
        raise ConfigError(
            "TIMEFOLD_API_KEY is not set. Start a free trial at "
            "https://app.timefold.ai/free-trial, then add an API key under "
            "Manage tenant -> API Keys with access to the Field Service Routing model."
        )
    timefold = TimefoldConfig(
        api_key=api_key,
        base_url=(os.environ.get("TIMEFOLD_BASE_URL") or DEFAULT_TIMEFOLD_URL).rstrip("/"),
        time_limit=os.environ.get("TIMEFOLD_SOLVER_TIME_LIMIT") or DEFAULT_TIME_LIMIT,
    ) if api_key else None

    return Config(
        odoo=odoo,
        timefold=timefold,
        timezone=_timezone(),
        webhook_host=(os.environ.get("TIMEFOLD_WEBHOOK_HOST") or DEFAULT_WEBHOOK_HOST).strip(),
        webhook_port=_webhook_port(),
        webhook_token=(os.environ.get("TIMEFOLD_WEBHOOK_TOKEN") or "").strip(),
    )
