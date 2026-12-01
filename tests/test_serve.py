"""Tests for the webhook receiver and the webhook action URL."""

import http.client
import json
import threading
import time
from datetime import date
from http.server import ThreadingHTTPServer

import pytest

from timefold_odoo_fsm import serve as serve_module
from timefold_odoo_fsm.button import mask_token, webhook_url
from timefold_odoo_fsm.config import Config, ConfigError, OdooConfig, TimefoldConfig
from timefold_odoo_fsm.serve import (
    MAX_BODY_BYTES, MAX_DAYS_IN_FLIGHT, _Handler, _day_from, require_token, serve,
)

TOKEN = "s3cret-token"


def _config(token=TOKEN, timezone="Europe/Amsterdam"):
    return Config(
        odoo=OdooConfig(url="https://example.odoo.com", db="example", username="u", password="p"),
        timefold=TimefoldConfig(api_key="key"),
        timezone=timezone,
        webhook_token=token,
    )


@pytest.fixture
def receiver(monkeypatch):
    """Run the handler on a free local port. Planning is replaced by a recorder."""
    planned = []
    monkeypatch.setattr(serve_module, "_run_plan", lambda config, day: planned.append(day))
    serve_module._in_flight.clear()
    _Handler.config = _config()
    server = ThreadingHTTPServer(("127.0.0.1", 0), _Handler)
    thread = threading.Thread(target=server.serve_forever, kwargs={"poll_interval": 0.02},
                              daemon=True)
    thread.start()
    yield server.server_address[1], planned
    server.shutdown()
    server.server_close()
    serve_module._in_flight.clear()


def _wait_for(planned, count, seconds=2.0):
    """Wait until the background threads recorded ``count`` days."""
    deadline = time.monotonic() + seconds
    while len(planned) < count and time.monotonic() < deadline:
        time.sleep(0.01)
    return planned


def _request(port, method, path, body=None, headers=None):
    connection = http.client.HTTPConnection("127.0.0.1", port, timeout=5)
    payload = json.dumps(body).encode() if isinstance(body, dict) else body
    connection.request(method, path, body=payload, headers=headers or {})
    response = connection.getresponse()
    data = json.loads(response.read() or b"{}")
    connection.close()
    return response.status, data


# ----------------------------------------------------------------------
# The token
# ----------------------------------------------------------------------
def test_receiver_does_not_start_without_a_token():
    with pytest.raises(ConfigError) as caught:
        serve(_config(token=""))
    assert "TIMEFOLD_WEBHOOK_TOKEN" in str(caught.value)
    with pytest.raises(ConfigError):
        require_token(_config(token=""))


def test_request_without_a_token_is_refused(receiver):
    port, planned = receiver
    status, _ = _request(port, "POST", "/timefold/plan", {"date": "2026-09-02"})
    assert status == 401
    assert planned == []


def test_request_with_a_wrong_token_is_refused(receiver):
    port, planned = receiver
    status, _ = _request(port, "POST", "/timefold/plan?token=wrong", {"date": "2026-09-02"})
    assert status == 401
    assert planned == []


@pytest.mark.parametrize("path, headers", [
    (f"/timefold/plan?token={TOKEN}", {}),
    ("/timefold/plan", {"X-Timefold-Token": TOKEN}),
    ("/timefold/plan", {"Authorization": f"Bearer {TOKEN}"}),
])
def test_request_with_the_token_is_accepted(receiver, path, headers):
    port, planned = receiver
    status, data = _request(port, "POST", path, {"date": "2026-09-02"}, headers)
    assert status == 202
    assert data == {"status": "accepted", "date": "2026-09-02"}
    assert _wait_for(planned, 1) == [date(2026, 9, 2)]


def test_query_token_is_accepted_with_a_different_authorization_header(receiver):
    port, planned = receiver
    status, _ = _request(port, "POST", f"/timefold/plan?token={TOKEN}", {"date": "2026-09-02"},
                         {"Authorization": "Basic dXNlcjpwYXNz"})
    assert status == 202
    assert _wait_for(planned, 1) == [date(2026, 9, 2)]


def test_health_check_needs_no_token(receiver):
    port, _ = receiver
    assert _request(port, "GET", "/health") == (200, {"status": "ok"})


# ----------------------------------------------------------------------
# Limits
# ----------------------------------------------------------------------
def test_large_body_is_refused(receiver):
    port, planned = receiver
    body = b"x" * (MAX_BODY_BYTES + 1)
    status, _ = _request(port, "POST", f"/timefold/plan?token={TOKEN}", body)
    assert status == 413
    assert planned == []


def test_body_that_is_not_a_json_object_is_refused(receiver):
    port, _ = receiver
    status, _ = _request(port, "POST", f"/timefold/plan?token={TOKEN}", b"[1, 2]")
    assert status == 400


def test_second_request_for_a_day_in_progress_starts_no_second_plan(receiver):
    port, planned = receiver
    path = f"/timefold/plan?token={TOKEN}"
    assert _request(port, "POST", path, {"date": "2026-09-02"})[0] == 202
    status, data = _request(port, "POST", path, {"date": "2026-09-02"})
    assert (status, data["status"]) == (200, "already running")
    assert _wait_for(planned, 1) == [date(2026, 9, 2)]


def test_number_of_days_in_progress_is_limited(receiver):
    port, _ = receiver
    path = f"/timefold/plan?token={TOKEN}"
    for index in range(MAX_DAYS_IN_FLIGHT):
        assert _request(port, "POST", path, {"date": f"2026-09-{index + 1:02d}"})[0] == 202
    assert _request(port, "POST", path, {"date": "2026-09-20"})[0] == 429


def test_other_paths_are_not_found(receiver):
    port, _ = receiver
    assert _request(port, "POST", f"/other?token={TOKEN}", {})[0] == 404


# ----------------------------------------------------------------------
# The day to plan
# ----------------------------------------------------------------------
def test_day_is_taken_from_a_date():
    assert _day_from({"date": "2026-09-02"}, _config()) == date(2026, 9, 2)


def test_start_of_a_slot_is_converted_to_the_configured_time_zone():
    # 22:30 UTC on 1 September is 00:30 on 2 September in Amsterdam.
    payload = {"_model": "planning.slot", "_id": 5, "start_datetime": "2026-09-01 22:30:00"}
    assert _day_from(payload, _config()) == date(2026, 9, 2)
    assert _day_from(payload, _config(timezone="UTC")) == date(2026, 9, 1)


# ----------------------------------------------------------------------
# The webhook URL
# ----------------------------------------------------------------------
def test_webhook_url_has_the_path_and_the_encoded_token():
    url = webhook_url("https://receiver.example.com/", "a b&c")
    assert url == "https://receiver.example.com/timefold/plan?token=a+b%26c"


def test_webhook_url_keeps_an_existing_path():
    url = webhook_url("https://receiver.example.com/timefold/plan", "t")
    assert url == "https://receiver.example.com/timefold/plan?token=t"


def test_mask_token_hides_the_value():
    assert mask_token("https://x.example/timefold/plan?token=abc123") == \
        "https://x.example/timefold/plan?token=***"
