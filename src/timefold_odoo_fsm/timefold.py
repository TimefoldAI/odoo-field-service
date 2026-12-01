"""Client for the Timefold Field Service Routing model API.

    POST   /api/models/field-service-routing/v1/route-plans   submit a dataset
    GET    .../{id}/metadata                                  read the status
    GET    .../{id}                                           read the solution

Reference: https://docs.timefold.ai/timefold-platform/latest/api/model-api-usage
"""

from __future__ import annotations

import json
import logging
import time
from typing import Any, Callable

import requests

from .config import TimefoldConfig

_logger = logging.getLogger(__name__)

MODEL_PATH = "field-service-routing"
RESOURCE = "route-plans"

#: Statuses after which the status of a dataset does not change.
TERMINAL = {"DATASET_INVALID", "SOLVING_COMPLETED", "SOLVING_INCOMPLETE", "SOLVING_FAILED"}
#: Statuses of a dataset that has a solution.
SOLVED = {"SOLVING_COMPLETED", "SOLVING_INCOMPLETE"}

#: Number of consecutive failed status requests that ``wait_for`` tolerates.
_MAX_POLL_FAILURES = 3


class TimefoldError(RuntimeError):
    """A call to the Timefold Platform failed."""


class Timefold:
    def __init__(self, config: TimefoldConfig, timeout: int = 120):
        self.config = config
        self.timeout = timeout

    @property
    def _headers(self) -> dict:
        return {
            "X-API-KEY": self.config.api_key,
            "Content-Type": "application/json",
            "Accept": "application/json",
        }

    def _url(self, *parts: Any) -> str:
        base = f"{self.config.base_url}/api/models/{MODEL_PATH}/v1/{RESOURCE}"
        tail = "/".join(str(p).strip("/") for p in parts if p is not None)
        return f"{base}/{tail}" if tail else base

    def _request(self, method: str, url: str, payload: dict | None = None) -> dict:
        _logger.info("Timefold %s %s", method, url)
        try:
            response = requests.request(
                method, url, headers=self._headers,
                data=json.dumps(payload) if payload is not None else None,
                timeout=self.timeout,
            )
        except requests.RequestException as exc:
            raise TimefoldError(f"Could not reach the Timefold Platform: {exc}") from exc
        if response.status_code == 401:
            raise TimefoldError(
                "Timefold rejected the API key (401). Check TIMEFOLD_API_KEY in .env."
            )
        if response.status_code == 403:
            raise TimefoldError(
                "The API key has no access to the Field Service Routing model (403). "
                "Add that model to the key under Manage tenant -> API Keys."
            )
        if response.status_code >= 400:
            raise TimefoldError(
                f"Timefold returned HTTP {response.status_code}:\n{_shorten(response.text)}"
            )
        return response.json() if response.content else {}

    def submit(self, payload: dict) -> dict:
        return self._request("POST", self._url(), payload)

    def metadata(self, dataset_id: str) -> dict:
        return self._request("GET", self._url(dataset_id, "metadata"))

    def solution(self, dataset_id: str) -> dict:
        return self._request("GET", self._url(dataset_id))

    def wait_for(
        self,
        dataset_id: str,
        *,
        poll_seconds: int = 5,
        timeout_seconds: int = 900,
        on_status: Callable[[str, str | None], None] | None = None,
    ) -> dict:
        """Poll until the dataset reaches a final status. Return its metadata."""
        deadline = time.monotonic() + timeout_seconds
        last = None
        failures = 0
        while True:
            try:
                meta = self.metadata(dataset_id)
                failures = 0
            except TimefoldError:
                failures += 1
                if failures >= _MAX_POLL_FAILURES:
                    raise
                time.sleep(poll_seconds)
                continue
            status = meta.get("solverStatus") or "?"
            if on_status and status != last:
                on_status(status, meta.get("score"))
                last = status
            if status in TERMINAL:
                return meta
            if time.monotonic() > deadline:
                raise TimefoldError(
                    f"The dataset {dataset_id} is still {status} after {timeout_seconds} s. "
                    "Solving continues on the Timefold Platform."
                )
            time.sleep(poll_seconds)


def _shorten(text: str, limit: int = 1500) -> str:
    text = (text or "").strip()
    return text if len(text) <= limit else text[:limit] + " ..."
