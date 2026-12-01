"""An XML-RPC client for the Odoo External API.

    POST /xmlrpc/2/common   authenticate, version
    POST /xmlrpc/2/object   execute_kw on a model

Reference: https://www.odoo.com/documentation/19.0/developer/reference/external_rpc_api.html

Odoo deprecated XML-RPC in version 19. The reference gives the removal schedule.
"""

from __future__ import annotations

import logging
import re
import time
import xmlrpc.client
from dataclasses import dataclass
from typing import Any

from .config import OdooConfig, source_of

_logger = logging.getLogger(__name__)

#: Number of attempts for a call that Odoo rate-limits.
_MAX_ATTEMPTS = 6


class OdooError(RuntimeError):
    """An Odoo call failed. The message is the reason that the server gave, shortened."""


#: The last "SomeError: explanation" line of a Python traceback.
_EXCEPTION_LINE = re.compile(r"^(?:odoo\.exceptions\.)?(\w*(?:Error|Exception|Warning)): (.+)$")


def _clean_fault(exc: Exception) -> str:
    """Reduce an Odoo fault, which holds a Python traceback, to one line.

    Returns the last line that names an exception. If there is no such line,
    returns the last line that is not part of the traceback frame list.
    """
    text = str(exc).replace("\\n", "\n")
    lines = [line.strip() for line in text.splitlines() if line.strip()]
    for line in reversed(lines):
        match = _EXCEPTION_LINE.match(line)
        if match:
            kind, message = match.groups()
            return message[:400] if kind in {"UserError", "ValidationError"} \
                else f"{kind}: {message}"[:400]
    for line in reversed(lines):
        if len(line) > 15 and not line.startswith(("File ", "Traceback", "~", "^", "|")):
            return line[:400]
    return text[:400] or exc.__class__.__name__


@dataclass
class OdooVersion:
    raw: str
    series: str

    @property
    def is_online(self) -> bool:
        """True for Odoo Online, which reports a version such as ``saas~19.4+e``."""
        return self.raw.startswith("saas~")


def _transport(url: str, timeout: int) -> xmlrpc.client.Transport:
    """Return a transport with a timeout for the scheme of ``url``."""
    if url.lower().startswith("http://"):
        return _TimeoutTransport(timeout)
    return _TimeoutSafeTransport(timeout)


class Odoo:
    """An authenticated connection to one Odoo database."""

    def __init__(self, config: OdooConfig, timeout: int = 120):
        self.config = config
        self._uid: int | None = None
        self._common = xmlrpc.client.ServerProxy(
            f"{config.url}/xmlrpc/2/common", allow_none=True,
            transport=_transport(config.url, timeout),
        )
        self._object = xmlrpc.client.ServerProxy(
            f"{config.url}/xmlrpc/2/object", allow_none=True,
            transport=_transport(config.url, timeout),
        )

    # ------------------------------------------------------------------
    # Connection
    # ------------------------------------------------------------------
    def version(self) -> OdooVersion:
        try:
            info = self._common.version()
        except Exception as exc:  # noqa: BLE001 - reported to the user with advice
            raise OdooError(
                f"Could not reach {self.config.url}: {_clean_fault(exc)}"
            ) from exc
        raw = info.get("server_version", "?")
        return OdooVersion(raw=raw, series=info.get("server_serie", raw))

    @property
    def uid(self) -> int:
        if self._uid is None:
            self._uid = self._authenticate()
        return self._uid

    def _authenticate(self) -> int:
        try:
            uid = self._common.authenticate(
                self.config.db, self.config.username, self.config.password, {},
            )
        except xmlrpc.client.ProtocolError as exc:
            raise OdooError(
                f"The authentication call failed: HTTP {exc.errcode} {exc.errmsg}"
            ) from exc
        except Exception as exc:  # noqa: BLE001
            detail = _clean_fault(exc)
            # Odoo reports an unknown database as a fault with a KeyError that
            # contains the database name.
            if isinstance(exc, xmlrpc.client.Fault) and self.config.db \
                    and self.config.db in detail:
                raise OdooError(self._wrong_database_message()) from exc
            raise OdooError(f"The authentication call failed: {detail}") from exc
        if not uid:
            raise OdooError(
                f"Odoo rejected the credentials for {self.config.username!r} on database "
                f"{self.config.db!r} (from {source_of('ODOO_DB')}).\n"
                "  - Check ODOO_DB. On odoo.com it is usually the subdomain of your URL.\n"
                "  - With two-factor authentication, ODOO_PASSWORD must be an API key\n"
                "    from Preferences -> Account Security -> New API Key."
            )
        return int(uid)

    def _wrong_database_message(self) -> str:
        return (
            f"{self.config.url} has no database with the name {self.config.db!r}.\n"
            f"  ODOO_DB came from {source_of('ODOO_DB')}.\n"
            "  On odoo.com the database name is usually the subdomain of the URL.\n"
            f"  For {self.config.url} that is ODOO_DB={self.config.host.split('.')[0]}.\n"
            "  Put the correct value in .env."
        )

    # ------------------------------------------------------------------
    # Model access
    # ------------------------------------------------------------------
    def call(self, model: str, method: str, *args: Any, **kwargs: Any) -> Any:
        """Call a model method. Wait and try again when Odoo answers HTTP 429.

        Odoo Online rate-limits the External API.
        """
        uid = self.uid  # An authentication error is raised here, with its full message.
        delay = 2.0
        for attempt in range(1, _MAX_ATTEMPTS + 1):
            try:
                return self._object.execute_kw(
                    self.config.db, uid, self.config.password,
                    model, method, list(args), kwargs,
                )
            except xmlrpc.client.ProtocolError as exc:
                if exc.errcode != 429 or attempt == _MAX_ATTEMPTS:
                    raise OdooError(
                        f"{model}.{method} failed: HTTP {exc.errcode} {exc.errmsg}"
                        + ("\nOdoo rate-limits this database. Wait a minute and try again."
                           if exc.errcode == 429 else "")
                    ) from exc
                _logger.warning("Odoo returned HTTP 429. Waiting %.0f s before the next attempt",
                                delay)
                time.sleep(delay)
                delay = min(delay * 2, 30.0)
            except xmlrpc.client.Fault as exc:
                raise OdooError(f"{model}.{method} failed: {_clean_fault(exc)}") from exc
            except Exception as exc:  # noqa: BLE001
                raise OdooError(
                    f"{model}.{method} could not be called: {_clean_fault(exc)}"
                ) from exc
        raise OdooError(f"{model}.{method} failed: Odoo rate-limited each attempt.")

    def create_many(self, model: str, records: list[dict]) -> list[int]:
        """Create several records in one call."""
        if not records:
            return []
        result = self.call(model, "create", records)
        return result if isinstance(result, list) else [result]

    def search_read(self, model: str, domain: list, fields: list[str], **kwargs: Any) -> list[dict]:
        return self.call(model, "search_read", domain, fields=fields, **kwargs)

    def search_count(self, model: str, domain: list | None = None) -> int:
        return self.call(model, "search_count", domain or [])

    def create(self, model: str, values: dict) -> int:
        return self.call(model, "create", values)

    def write(self, model: str, ids: list[int], values: dict) -> bool:
        return self.call(model, "write", ids, values)

    def fields_of(self, model: str) -> dict:
        return self.call(model, "fields_get", [], attributes=["string", "type", "relation", "store"])

    def selection_values(self, model: str, field: str) -> list[str]:
        """Return the values that a selection field accepts."""
        info = self.call(model, "fields_get", [field], attributes=["selection"])
        return [value for value, _label in (info.get(field) or {}).get("selection") or []]

    def module_state(self, name: str) -> str | None:
        rows = self.search_read("ir.module.module", [["name", "=", name]], ["state"])
        return rows[0]["state"] if rows else None

    def user_name(self) -> str:
        rows = self.call("res.users", "read", [self.uid], fields=["name"])
        return rows[0]["name"] if rows else "?"


class _TimeoutTransport(xmlrpc.client.Transport):
    """HTTP transport with a connect and read timeout."""

    def __init__(self, timeout: int):
        super().__init__()
        self._timeout = timeout

    def make_connection(self, host):
        connection = super().make_connection(host)
        connection.timeout = self._timeout
        return connection


class _TimeoutSafeTransport(xmlrpc.client.SafeTransport):
    """HTTPS transport with a connect and read timeout."""

    def __init__(self, timeout: int):
        super().__init__()
        self._timeout = timeout

    def make_connection(self, host):
        connection = super().make_connection(host)
        connection.timeout = self._timeout
        return connection
