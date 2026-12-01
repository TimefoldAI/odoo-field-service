"""Create and remove the custom fields of this integration in Odoo.

``provision`` is idempotent. It creates only the fields and the selection
values that are missing. ``remove`` deletes all the fields and their data.
"""

from __future__ import annotations

import logging

from .odoo import Odoo, OdooError
from .schema import ALL_FIELDS, CustomField

_logger = logging.getLogger(__name__)

FIELD_PREFIX = "x_timefold_"


def _model_id(odoo: Odoo, model: str) -> int:
    rows = odoo.search_read("ir.model", [["model", "=", model]], ["id"])
    if not rows:
        raise OdooError(
            f"The model {model!r} does not exist in this Odoo. "
            "Make sure that the Field Service app is installed."
        )
    return rows[0]["id"]


def existing_fields(odoo: Odoo, model: str) -> dict[str, int]:
    """Return the fields of this integration that exist on ``model``, by name."""
    rows = odoo.search_read(
        "ir.model.fields",
        [["model", "=", model], ["name", "like", FIELD_PREFIX]],
        ["name"],
    )
    return {row["name"]: row["id"] for row in rows}


def missing_fields(odoo: Odoo) -> list[CustomField]:
    """Return the declared fields that are not in Odoo."""
    present: dict[str, dict[str, int]] = {}
    missing = []
    for spec in ALL_FIELDS:
        if spec.model not in present:
            present[spec.model] = existing_fields(odoo, spec.model)
        if spec.name not in present[spec.model]:
            missing.append(spec)
    return missing


def missing_selection_values(odoo: Odoo) -> list[tuple[CustomField, int, str, str, int]]:
    """Return the selection values that an existing field does not have.

    Each item is ``(field, field id, value, label, sequence)``.
    """
    missing = []
    for spec in ALL_FIELDS:
        if not spec.selection:
            continue
        field_id = existing_fields(odoo, spec.model).get(spec.name)
        if not field_id:
            continue
        rows = odoo.search_read(
            "ir.model.fields.selection", [["field_id", "=", field_id]], ["value"],
        )
        present = {row["value"] for row in rows}
        for index, (value, label) in enumerate(spec.selection):
            if value not in present:
                missing.append((spec, field_id, value, label, index * 10))
    return missing


def provision(odoo: Odoo) -> list[str]:
    """Create each missing field and selection value. Return the names created."""
    created = []
    for spec in missing_fields(odoo):
        values = dict(spec.values, model_id=_model_id(odoo, spec.model))
        try:
            odoo.create("ir.model.fields", values)
        except OdooError as exc:
            raise OdooError(
                f"Could not create {spec.model}.{spec.name}: {exc}\n"
                "An internal user with administration rights is necessary to create fields."
            ) from exc
        created.append(spec.name)
        _logger.info("created %s.%s", spec.model, spec.name)

    for spec, field_id, value, label, sequence in missing_selection_values(odoo):
        try:
            odoo.create("ir.model.fields.selection", {
                "field_id": field_id, "value": value, "name": label, "sequence": sequence,
            })
        except OdooError as exc:
            raise OdooError(
                f"Could not add the value {value!r} to {spec.model}.{spec.name}: {exc}"
            ) from exc
        created.append(f"{spec.name} = {value}")
        _logger.info("added %r to %s.%s", value, spec.model, spec.name)
    return created


def remove(odoo: Odoo) -> list[str]:
    """Delete each field that this integration created, and the data in it."""
    removed = []
    for model in sorted({spec.model for spec in ALL_FIELDS}):
        rows = odoo.search_read(
            "ir.model.fields",
            [["model", "=", model], ["name", "like", FIELD_PREFIX], ["state", "=", "manual"]],
            ["id", "name"],
        )
        if rows:
            odoo.call("ir.model.fields", "unlink", [row["id"] for row in rows])
            removed.extend(f"{model}.{row['name']}" for row in rows)
    return removed
