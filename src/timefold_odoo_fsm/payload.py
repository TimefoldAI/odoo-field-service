"""Build a Timefold Field Service Routing dataset, and read the solution.

Model reference: https://docs.timefold.ai/field-service-routing/latest/

    Timefold vehicle       an Odoo employee who is a field technician
    Timefold vehicleShift  the working day of that technician
    Timefold visit         an Odoo planning.slot: the appointment at a customer
"""

from __future__ import annotations

import logging
from datetime import date

from .config import Config
from .extract import Extraction
from .model import Job, RoutePlan, Stop, Technician
from .timeutil import (
    ZoneInfo, day_bounds, duration_minutes, from_timefold, iso_duration, local_hour, to_timefold,
)

_logger = logging.getLogger(__name__)

TECHNICIAN_PREFIX = "tech-"
JOB_PREFIX = "slot-"


def build_payload(extraction: Extraction, day: date, config: Config, zone: ZoneInfo) -> dict:
    """Return the request body: ``{"config": {...}, "modelInput": {...}}``."""
    skills = sorted({skill.name for tech in extraction.technicians for skill in tech.skills}
                    | {skill.name for job in extraction.jobs for skill in job.required_skills})

    window_start, window_end = day_bounds(day, zone)
    model_input = {
        "planningWindow": {
            "startDate": to_timefold(window_start),
            "endDate": to_timefold(window_end),
        },
        "vehicles": [_vehicle(t, day, zone) for t in extraction.technicians],
        "visits": [_visit(j) for j in extraction.jobs],
    }
    if skills:
        model_input["skills"] = skills

    return {
        "config": {
            "run": {
                "name": f"Odoo field service {day.isoformat()}",
                "termination": {"spentLimit": config.timefold.time_limit},
                "tags": ["odoo", "field-service", f"date-{day.isoformat()}"],
            },
            "model": {
                "overrides": {
                    # Each visit is mandatory, also when its time window ends
                    # after the planning window.
                    "defaultAssignmentType": "MANDATORY",
                },
            },
        },
        "modelInput": model_input,
    }


def _vehicle(technician: Technician, day: date, zone: ZoneInfo) -> dict:
    start = local_hour(day, technician.shift_start_hour, zone)
    end = local_hour(day, technician.shift_end_hour, zone)
    shift = {
        "id": f"{technician.ref}-{day.isoformat()}",
        "startLocation": technician.location,
        "endLocation": technician.location,
        "minStartTime": to_timefold(start),
        "maxEndTime": to_timefold(end),
    }
    if technician.max_visits:
        shift["maxVisits"] = technician.max_visits
    if technician.skills:
        shift["skills"] = [
            {"name": skill.name, "level": max(1, skill.level)} for skill in technician.skills
        ]
    return {"id": technician.ref, "shifts": [shift]}


def _visit(job: Job) -> dict:
    visit = {
        "id": job.ref,
        "name": f"{job.name} - {job.customer}".strip(" -"),
        "location": job.location,
        "serviceDuration": iso_duration(job.duration_minutes),
        "timeWindows": [{
            "minStartTime": to_timefold(job.window_start),
            "maxEndTime": to_timefold(job.window_end),
        }],
    }
    if job.locked and job.pinned_technician_id:
        # A locked visit is pinned to its technician and has no required skills.
        # If the technician on site does not have a required skill, the pin and
        # the skill requirement conflict, and the visit stays unassigned.
        visit["requiredVehicles"] = [f"{TECHNICIAN_PREFIX}{job.pinned_technician_id}"]
    elif job.required_skills:
        visit["requiredSkills"] = [
            {"name": s.name, **({"minLevel": s.level} if s.level > 1 else {})}
            for s in job.required_skills
        ]
    return visit


def read_solution(response: dict, day: str, *, job_ids: set[int] | None = None,
                  technician_ids: set[int] | None = None) -> RoutePlan:
    """Convert a solved route plan into stops.

    When ``job_ids`` or ``technician_ids`` is given, a stop that refers to an ID
    outside the set is ignored. Pass the IDs that were sent in the dataset, so
    that only those Odoo records are written.
    """
    output = response.get("modelOutput") or {}
    plan = RoutePlan(date=day, kpis=response.get("kpis") or {})
    plan.score = (response.get("metadata") or {}).get("score")

    for vehicle in output.get("vehicles") or []:
        technician_id = _odoo_id(vehicle.get("id"), TECHNICIAN_PREFIX)
        if technician_id is None or not _known(technician_id, technician_ids):
            continue
        for shift in vehicle.get("shifts") or []:
            route: list[Stop] = []
            for item in shift.get("itinerary") or []:
                if item.get("kind") != "VISIT":
                    continue
                job_id = _odoo_id(item.get("id"), JOB_PREFIX)
                if job_id is None or not _known(job_id, job_ids):
                    continue
                route.append(Stop(
                    job_odoo_id=job_id,
                    technician_odoo_id=technician_id,
                    sequence=len(route) + 1,
                    arrival=from_timefold(item.get("arrivalTime")),
                    start=from_timefold(item.get("startServiceTime")),
                    end=from_timefold(item.get("departureTime")),
                    travel_minutes=duration_minutes(item.get("travelTimeFromPreviousStandstill")),
                    travel_km=(item.get("travelDistanceMetersFromPreviousStandstill") or 0) / 1000.0,
                ))
            _fill_home_travel(route, shift.get("metrics") or {})
            plan.stops.extend(route)

    for ref in output.get("unassignedVisits") or []:
        job_id = _odoo_id(ref, JOB_PREFIX)
        if job_id is not None and _known(job_id, job_ids):
            plan.unplanned_job_ids.append(job_id)
    return plan


def _known(odoo_id: int, allowed: set[int] | None) -> bool:
    if allowed is None or odoo_id in allowed:
        return True
    _logger.warning("ignored ID %s in the solution: it was not in the dataset", odoo_id)
    return False


def _fill_home_travel(route: list[Stop], metrics: dict) -> None:
    """Set the travel to the home base on the last stop of a route.

    Timefold reports the travel to each visit as travel from the previous
    standstill. It reports the travel from the last visit to the end location in
    the shift metrics.
    """
    if not route:
        return
    route[-1].travel_home_minutes = duration_minutes(
        metrics.get("travelTimeFromLastVisitToEndLocation"))
    route[-1].travel_home_km = (
        metrics.get("travelDistanceFromLastVisitToEndLocationMeters") or 0) / 1000.0


def _odoo_id(ref: str | None, prefix: str) -> int | None:
    if not ref or not ref.startswith(prefix):
        return None
    try:
        return int(ref[len(prefix):].split("-", 1)[0])
    except ValueError:
        return None
