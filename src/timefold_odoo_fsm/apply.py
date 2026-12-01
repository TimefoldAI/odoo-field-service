"""Write a solved route plan to Odoo.

``apply_plan`` writes the proposal to the ``x_timefold_*`` fields only.
``promote`` accepts a proposal: it copies the proposal into the schedule
fields of Odoo (``start_datetime``, ``end_datetime``, ``resource_ids``).
"""

from __future__ import annotations

import logging
import math
from datetime import date

from .model import RoutePlan
from .odoo import Odoo
from .schema import SLOT_FIELDS, STATUS_ACCEPTED, STATUS_PLANNED, STATUS_UNPLANNED
from .timeutil import ZoneInfo, day_bounds, to_odoo

_logger = logging.getLogger(__name__)

SLOT_MODEL = "planning.slot"

#: The proposal fields. The fields that describe what a job requires are not part of it.
PROPOSAL_FIELDS = [
    spec.name for spec in SLOT_FIELDS
    if spec.name not in {"x_timefold_required_skill_ids", "x_timefold_min_skill_level"}
]


def apply_plan(odoo: Odoo, plan: RoutePlan, zone: ZoneInfo | None = None) -> dict:
    """Write the proposal. Return the number of planned and unplanned appointments.

    When ``zone`` is given, an open proposal on a slot of the same day that is
    not part of this plan is cleared first.
    """
    if zone is not None:
        clear_stale(odoo, plan, zone)

    for stop in plan.stops:
        odoo.write(SLOT_MODEL, [stop.job_odoo_id], {
            "x_timefold_technician_id": stop.technician_odoo_id,
            "x_timefold_start": to_odoo(stop.start),
            "x_timefold_end": to_odoo(stop.end),
            "x_timefold_sequence": stop.sequence,
            "x_timefold_travel_minutes": _never_round_up(stop.travel_minutes),
            "x_timefold_travel_km": round(stop.travel_km, 2),
            "x_timefold_travel_home_minutes": round(stop.travel_home_minutes, 1),
            "x_timefold_travel_home_km": round(stop.travel_home_km, 2),
            "x_timefold_status": STATUS_PLANNED,
            "x_timefold_dataset": plan.dataset_id or "",
        })

    for job_id in plan.unplanned_job_ids:
        odoo.write(SLOT_MODEL, [job_id], {
            "x_timefold_technician_id": False,
            "x_timefold_start": False,
            "x_timefold_end": False,
            "x_timefold_sequence": 0,
            "x_timefold_travel_minutes": 0,
            "x_timefold_travel_km": 0,
            "x_timefold_travel_home_minutes": 0,
            "x_timefold_travel_home_km": 0,
            "x_timefold_status": STATUS_UNPLANNED,
            "x_timefold_dataset": plan.dataset_id or "",
        })

    return {"planned": len(plan.stops), "unplanned": len(plan.unplanned_job_ids)}


def clear_stale(odoo: Odoo, plan: RoutePlan, zone: ZoneInfo) -> int:
    """Clear open proposals on slots of the plan day that the plan does not contain."""
    day_start, day_end = day_bounds(date.fromisoformat(plan.date), zone)
    in_plan = [stop.job_odoo_id for stop in plan.stops] + list(plan.unplanned_job_ids)
    rows = odoo.search_read(SLOT_MODEL, [
        ["start_datetime", ">=", to_odoo(day_start)],
        ["start_datetime", "<", to_odoo(day_end)],
        ["x_timefold_status", "in", [STATUS_PLANNED, STATUS_UNPLANNED]],
        ["id", "not in", in_plan],
    ], ["id"])
    stale = [row["id"] for row in rows]
    if stale:
        odoo.write(SLOT_MODEL, stale, {name: False for name in PROPOSAL_FIELDS})
        _logger.info("cleared %s proposal(s) that are not in the new plan", len(stale))
    return len(stale)


def promote(odoo: Odoo, slot_ids: list[int]) -> int:
    """Copy the proposal of each slot into the schedule fields of Odoo.

    Only a slot with the status ``planned`` is changed. After the copy, the
    status becomes ``accepted``, so that the same proposal is not applied again.
    """
    rows = odoo.search_read(
        SLOT_MODEL,
        [["id", "in", slot_ids], ["x_timefold_status", "=", STATUS_PLANNED]],
        ["x_timefold_start", "x_timefold_end", "x_timefold_technician_id",
         "x_timefold_travel_minutes", "x_timefold_travel_km",
         "x_timefold_travel_home_minutes", "x_timefold_travel_home_km"],
    )
    if not rows:
        return 0

    # The travel fields come with the Field Service app. Plain Planning does not have them.
    has_travel = "travel_time_in" in odoo.fields_of(SLOT_MODEL)
    # A database that was provisioned before the status "accepted" existed gets an empty status.
    accepted = (STATUS_ACCEPTED
                if STATUS_ACCEPTED in odoo.selection_values(SLOT_MODEL, "x_timefold_status")
                else False)
    resources = _resource_ids(odoo, [row["x_timefold_technician_id"][0] for row in rows
                                     if row.get("x_timefold_technician_id")])

    promoted = 0
    for row in rows:
        values = {
            "start_datetime": row.get("x_timefold_start"),
            "end_datetime": row.get("x_timefold_end"),
        }
        if has_travel:
            # Odoo 20 sets the four travel values to 0 in each write that sets
            # this flag. The flag is written here and the travel in a second write.
            values["travel_times_up_to_date"] = True
        employee = row.get("x_timefold_technician_id")
        if employee and resources.get(employee[0]):
            values["resource_ids"] = [(6, 0, [resources[employee[0]]])]
        odoo.write(SLOT_MODEL, [row["id"]], values)
        if has_travel:
            odoo.write(SLOT_MODEL, [row["id"]], travel_values(row))
        odoo.write(SLOT_MODEL, [row["id"]], {"x_timefold_status": accepted})
        promoted += 1
    return promoted


def _resource_ids(odoo: Odoo, employee_ids: list[int]) -> dict[int, int]:
    """Return the resource ID for each employee ID."""
    if not employee_ids:
        return {}
    rows = odoo.search_read("hr.employee", [["id", "in", employee_ids]], ["resource_id"])
    return {row["id"]: row["resource_id"][0] for row in rows if row.get("resource_id")}


def _never_round_up(minutes: float) -> float:
    """Round down to two decimal places.

    Odoo draws this value as a travel bar before the appointment. The bar fills
    the gap after the previous stop exactly. If the value is rounded up, the bar
    overlaps the previous appointment, and the Gantt view moves the appointment
    to a second row.
    """
    return math.floor(max(minutes, 0.0) * 100) / 100


def travel_values(row: dict) -> dict:
    """Return the travel fields of Odoo, filled from the Timefold proposal.

    The Field Service Gantt view draws ``travel_time_in`` and
    ``travel_time_out`` as bars before and after each appointment. Odoo
    calculates these fields from the work address of the technician. A change of
    ``start_datetime`` resets them. For that reason, write these values after
    the schedule, in a separate write.

    ``travel_times_up_to_date`` is not in the result. On Odoo 20, a write that
    sets that flag also sets the four travel values to 0. ``promote`` sets the
    flag with the schedule. If the flag stays False, Odoo calculates the travel
    again and replaces the planned values.
    """
    return {
        "travel_time_in": (row.get("x_timefold_travel_minutes") or 0.0) / 60.0,
        "travel_time_out": (row.get("x_timefold_travel_home_minutes") or 0.0) / 60.0,
        "travel_distance_in": row.get("x_timefold_travel_km") or 0.0,
        "travel_distance_out": row.get("x_timefold_travel_home_km") or 0.0,
    }
