"""The webhook action in Odoo that starts planning.

A server action of type ``webhook`` posts a small JSON payload to a URL. It is
the trigger for the receiver in ``serve.py``. The action is not bound to a
model. ``views.py`` wraps it in the action that planners use.

The webhook action of Odoo cannot send a header, so the access token of the
receiver is part of the URL. Odoo users who can read server actions can read
the token.
"""

from __future__ import annotations

import re
from urllib.parse import urlencode

from .odoo import Odoo, OdooError

ACTION_NAME = "Send to Timefold (webhook)"
SLOT_MODEL = "planning.slot"
PLAN_PATH = "/timefold/plan"

_TOKEN = re.compile(r"(token=)[^&#]+")


def mask_token(url: str) -> str:
    """Return the URL with the value of the token replaced, for output and logs."""
    return _TOKEN.sub(r"\1***", url or "")


def webhook_url(base_url: str, token: str) -> str:
    """Return the URL of the receiver endpoint, with the token as a query parameter."""
    url = base_url.rstrip("/")
    if not url.endswith(PLAN_PATH):
        url = f"{url}{PLAN_PATH}"
    return f"{url}?{urlencode({'token': token})}"


def _slot_model_id(odoo: Odoo) -> int:
    rows = odoo.search_read("ir.model", [["model", "=", SLOT_MODEL]], ["id"])
    if not rows:
        raise OdooError(
            f"{SLOT_MODEL} does not exist. Make sure that the Field Service app is installed."
        )
    return rows[0]["id"]


def find(odoo: Odoo) -> list[dict]:
    return odoo.search_read(
        "ir.actions.server",
        [["name", "=", ACTION_NAME], ["model_id.model", "=", SLOT_MODEL]],
        ["id", "webhook_url"],
    )


def install(odoo: Odoo, base_url: str, token: str) -> dict:
    """Create or update the webhook action. Return its ID and its URL."""
    if not token:
        raise OdooError("A webhook token is necessary. Set TIMEFOLD_WEBHOOK_TOKEN in .env.")
    url = webhook_url(base_url, token)

    model_id = _slot_model_id(odoo)
    # The payload includes the start of the slot, so that the receiver knows the day.
    date_field = odoo.search_read(
        "ir.model.fields",
        [["model", "=", SLOT_MODEL], ["name", "=", "start_datetime"]], ["id"],
    )
    values = {
        "name": ACTION_NAME,
        "model_id": model_id,
        "state": "webhook",
        "webhook_url": url,
        "webhook_field_ids": [(6, 0, [date_field[0]["id"]])] if date_field else [],
    }

    existing = find(odoo)
    if existing:
        odoo.write("ir.actions.server", [existing[0]["id"]], values)
        return {"action_id": existing[0]["id"], "url": url, "created": False}
    action_id = odoo.create("ir.actions.server", values)
    return {"action_id": action_id, "url": url, "created": True}


def remove(odoo: Odoo) -> int:
    actions = find(odoo)
    if not actions:
        return 0
    odoo.call("ir.actions.server", "unlink", [a["id"] for a in actions])
    return len(actions)
