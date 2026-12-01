"""The webhook receiver.

Odoo posts a webhook to this service. The service answers at once and plans
the day on a background thread:

    Odoo server action -> POST /timefold/plan
                       -> read the slots of the day -> Timefold -> write the proposal

Each request to ``/timefold/plan`` must carry the token from
``TIMEFOLD_WEBHOOK_TOKEN``. The service does not start without a token.
"""

from __future__ import annotations

import hmac
import json
import logging
import re
import threading
from datetime import date, datetime, timezone
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, urlparse

from .button import PLAN_PATH
from .config import Config, ConfigError
from .odoo import Odoo, OdooError
from .timeutil import local_date, tz

_logger = logging.getLogger(__name__)

HEALTH_PATH = "/health"

#: Largest request body that the receiver reads.
MAX_BODY_BYTES = 64 * 1024
#: Largest number of days that are planned at the same time.
MAX_DAYS_IN_FLIGHT = 4
#: Socket timeout for one request, in seconds.
REQUEST_TIMEOUT_SECONDS = 15

CLAIMED, RUNNING, BUSY = "claimed", "running", "busy"

_TOKEN_IN_TEXT = re.compile(r"(token=)[^&\s\"]+")

#: The days that are planned now. Odoo sends one webhook for each selected
#: record, so several requests for the same day can arrive together.
_in_flight: set[str] = set()
_in_flight_lock = threading.Lock()


def _claim(day: date) -> str:
    """Reserve ``day`` for planning.

    Returns ``CLAIMED``, ``RUNNING`` if the day is planned now, or ``BUSY`` if
    the maximum number of days is planned now.
    """
    key = day.isoformat()
    with _in_flight_lock:
        if key in _in_flight:
            return RUNNING
        if len(_in_flight) >= MAX_DAYS_IN_FLIGHT:
            return BUSY
        _in_flight.add(key)
        return CLAIMED


def _release(day: date) -> None:
    with _in_flight_lock:
        _in_flight.discard(day.isoformat())


class BodyTooLarge(ValueError):
    pass


class _Handler(BaseHTTPRequestHandler):
    config: Config = None  # type: ignore[assignment]
    server_version = "timefold-odoo-fsm"
    timeout = REQUEST_TIMEOUT_SECONDS

    def log_message(self, fmt: str, *args) -> None:
        """Log through ``logging``, without the value of the token."""
        line = _TOKEN_IN_TEXT.sub(r"\1***", fmt % args)
        _logger.info("%s - %s", self.address_string(), line)

    def do_GET(self) -> None:  # noqa: N802 - name set by BaseHTTPRequestHandler
        if urlparse(self.path).path == HEALTH_PATH:
            self._reply(200, {"status": "ok"})
        else:
            self._reply(404, {"error": "not found"})

    def do_POST(self) -> None:  # noqa: N802
        parsed = urlparse(self.path)
        if parsed.path != PLAN_PATH:
            self._reply(404, {"error": "not found"})
            return

        if not self._authorized(parsed):
            self._reply(401, {"error": "bad or missing token"})
            return

        try:
            payload = self._body()
        except BodyTooLarge:
            self._reply(413, {"error": "body too large"})
            return
        if payload is None:
            self._reply(400, {"error": "body was not a JSON object"})
            return

        day = _day_from(payload, self.config)
        claim = _claim(day)
        if claim == RUNNING:
            _logger.info("%s is planned now. Ignored this request", day)
            self._reply(200, {"status": "already running", "date": day.isoformat()})
            return
        if claim == BUSY:
            _logger.warning("too many days are planned now. Refused %s", day)
            self._reply(429, {"error": "too many days are planned now"})
            return

        _logger.info("webhook accepted, planning %s", day)
        # The thread starts before the reply. If the client closed the
        # connection, the reply fails, and the thread still releases the day.
        threading.Thread(target=_run_plan, args=(self.config, day), daemon=True).start()
        self._reply(202, {"status": "accepted", "date": day.isoformat()})

    def _authorized(self, parsed) -> bool:
        """Return True if the header or the query carries the token."""
        expected = self.config.webhook_token
        if not expected:
            return False
        candidates = [self.headers.get("X-Timefold-Token") or ""]
        authorization = self.headers.get("Authorization") or ""
        if authorization.startswith("Bearer "):
            candidates.append(authorization[len("Bearer "):].strip())
        candidates.extend(parse_qs(parsed.query).get("token") or [])
        wanted = expected.encode("utf-8")
        return any(hmac.compare_digest(candidate.encode("utf-8"), wanted)
                   for candidate in candidates if candidate)

    def _body(self) -> dict | None:
        """Return the JSON object in the body, or None if the body is not one."""
        try:
            length = int(self.headers.get("Content-Length") or 0)
        except ValueError:
            return None
        if length > MAX_BODY_BYTES:
            raise BodyTooLarge
        raw = self.rfile.read(length) if length > 0 else b""
        if not raw:
            return {}
        try:
            data = json.loads(raw.decode("utf-8"))
        except (ValueError, UnicodeDecodeError):
            return None
        return data if isinstance(data, dict) else None

    def _reply(self, status: int, body: dict) -> None:
        encoded = json.dumps(body).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(encoded)))
        self.end_headers()
        self.wfile.write(encoded)


def _parse_day(value: str, zone) -> date | None:
    """Parse a date or a datetime. A datetime without an offset is UTC."""
    text = value.strip()
    if len(text) == 10:
        try:
            return datetime.strptime(text, "%Y-%m-%d").date()
        except ValueError:
            return None
    try:
        moment = datetime.fromisoformat(text.replace("Z", "+00:00"))
    except ValueError:
        return None
    return local_date(moment, zone)


def _day_from(payload: dict, config: Config) -> date:
    """Return the day to plan, in the configured time zone.

    The webhook action of Odoo sends ``_model``, ``_id``, and the start of the
    slot. A request can also name the day with ``date``. Without either, the day
    is today.
    """
    zone = tz(config.timezone)
    for key in ("date", "day", "start_datetime"):
        value = payload.get(key)
        if isinstance(value, str) and value:
            day = _parse_day(value, zone)
            if day:
                return day
    if payload.get("_model") == "planning.slot" and payload.get("_id"):
        try:
            odoo = Odoo(config.odoo)
            rows = odoo.call("planning.slot", "read", [int(payload["_id"])],
                             fields=["start_datetime"])
            if rows and rows[0].get("start_datetime"):
                day = _parse_day(rows[0]["start_datetime"], zone)
                if day:
                    return day
        except (OdooError, ValueError, TypeError) as exc:
            _logger.warning("could not read the slot that started the request: %s", exc)
    return local_date(datetime.now(timezone.utc), zone)


def _run_plan(config: Config, day: date) -> None:
    """Plan ``day`` and write the proposal. Runs on a background thread."""
    from .apply import apply_plan
    from .extract import extract
    from .payload import build_payload, read_solution
    from .timefold import SOLVED, Timefold, TimefoldError

    try:
        odoo = Odoo(config.odoo)
        zone = tz(config.timezone)
        data = extract(odoo, day, zone)
        if not data.technicians or not data.jobs:
            _logger.warning("nothing to plan on %s: %s technician(s), %s appointment(s)",
                            day, len(data.technicians), len(data.jobs))
            return
        timefold = Timefold(config.timefold)
        metadata = timefold.submit(build_payload(data, day, config, zone))
        dataset_id = metadata.get("id")
        _logger.info("submitted %s as dataset %s", day, dataset_id)
        final = timefold.wait_for(dataset_id)
        if final.get("solverStatus") not in SOLVED:
            _logger.error("solving of dataset %s ended as %s", dataset_id,
                          final.get("solverStatus"))
            return
        plan = read_solution(
            timefold.solution(dataset_id), day.isoformat(),
            job_ids={job.odoo_id for job in data.jobs},
            technician_ids={technician.odoo_id for technician in data.technicians},
        )
        plan.dataset_id = dataset_id
        summary = apply_plan(odoo, plan, zone)
        _logger.info("wrote %s planned and %s unplanned appointment(s) for %s",
                     summary["planned"], summary["unplanned"], day)
    except (OdooError, TimefoldError) as exc:
        _logger.error("planning %s failed: %s", day, exc)
    except Exception:  # noqa: BLE001 - log each failure of the background thread
        _logger.exception("planning %s failed with an unexpected error", day)
    finally:
        _release(day)


class PortInUse(RuntimeError):
    """The port of the receiver is in use."""


def require_token(config: Config) -> None:
    """Raise ``ConfigError`` if the configuration has no webhook token."""
    if not config.webhook_token:
        raise ConfigError(
            "TIMEFOLD_WEBHOOK_TOKEN is not set. The receiver does not start without a token.\n"
            "  Make a token and put it in .env, for example:\n"
            "    python3 -c 'import secrets; print(secrets.token_urlsafe(32))'\n"
            "  'timefold-fsm connect' makes a token itself."
        )


def bind(config: Config) -> ThreadingHTTPServer:
    """Open the listening socket of the receiver. ``run`` then serves requests."""
    require_token(config)
    _Handler.config = config
    try:
        return ThreadingHTTPServer((config.webhook_host, config.webhook_port), _Handler)
    except (OSError, OverflowError) as exc:
        raise PortInUse(
            f"Could not listen on {config.webhook_host}:{config.webhook_port}: {exc}\n"
            "  If the port is in use, stop the other process. It can be an earlier\n"
            "  'timefold-fsm connect' or 'docker compose --profile webhook up'.\n"
            "  You can also set a different TIMEFOLD_WEBHOOK_PORT in .env."
        ) from exc


def run(server: ThreadingHTTPServer) -> None:
    """Serve requests until the process is interrupted, then close the socket."""
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        server.server_close()


def serve(config: Config) -> None:
    """Run the receiver until it is interrupted."""
    server = bind(config)
    print(f"Listening on {config.webhook_host}:{config.webhook_port}")
    print(f"  health   GET  {HEALTH_PATH}")
    print(f"  trigger  POST {PLAN_PATH}")
    print("  The trigger needs the token, in the X-Timefold-Token header or as ?token=")
    run(server)
