"""Read one day of field service data from Odoo.

Each value that Timefold needs has a fallback, so that the tool also works on
an Odoo database that was not prepared for it. A record that still cannot be
used is skipped, and the reason is reported.
"""

from __future__ import annotations

import logging
from dataclasses import dataclass, field
from datetime import date, timedelta

from .model import Job, Skill, Technician
from .odoo import Odoo
from .timeutil import ZoneInfo, day_bounds, from_odoo, to_odoo

_logger = logging.getLogger(__name__)

SLOT_MODEL = "planning.slot"

#: States of a slot that is in progress or completed. Such a slot keeps its
#: time and its technician. The other visits are planned around it.
LOCKED_STATES = {"3_in_progress", "4_completed"}

DEFAULT_SHIFT = (8.0, 17.0)
DEFAULT_SERVICE_MINUTES = 60


@dataclass
class Extraction:
    technicians: list[Technician] = field(default_factory=list)
    jobs: list[Job] = field(default_factory=list)
    skipped: list[str] = field(default_factory=list)

    def note(self, message: str) -> None:
        self.skipped.append(message)
        _logger.info("skipped: %s", message)


def _employee_fields(odoo: Odoo) -> list[str]:
    wanted = ["name", "address_id", "work_contact_id", "resource_id", "resource_calendar_id",
              "planning_role_ids"]
    optional = ["x_timefold_is_technician", "x_timefold_home_latitude", "x_timefold_home_longitude",
                "x_timefold_shift_start", "x_timefold_shift_end", "x_timefold_max_visits"]
    available = odoo.fields_of("hr.employee")
    return [f for f in wanted + optional if f in available]


def _calendar_hours(odoo: Odoo, calendar_id: int | None) -> tuple[float, float] | None:
    """Return the earliest start and the latest end of a working schedule."""
    if not calendar_id:
        return None
    rows = odoo.search_read(
        "resource.calendar.attendance", [["calendar_id", "=", calendar_id]],
        ["hour_from", "hour_to"],
    )
    spans = [(r.get("hour_from") or 0.0, r.get("hour_to") or 0.0) for r in rows]
    spans = [(a, b) for a, b in spans if b > a]
    if not spans:
        return None
    return min(a for a, _ in spans), max(b for _, b in spans)


def skill_level(progress: float) -> int:
    """Convert the Odoo skill progress (0 to 100) into a Timefold level (1 to 3)."""
    return 3 if progress >= 75 else 2 if progress >= 40 else 1


def _employee_skills(odoo: Odoo, employee_ids: list[int]) -> dict[int, list[Skill]]:
    """Return the skills of each employee, from ``hr.employee.skill``."""
    if not employee_ids:
        return {}
    rows = odoo.search_read(
        "hr.employee.skill", [["employee_id", "in", employee_ids]],
        ["employee_id", "skill_id", "skill_level_id", "level_progress"],
    )
    result: dict[int, list[Skill]] = {}
    for row in rows:
        employee = row["employee_id"][0]
        name = (row.get("skill_id") or [None, ""])[1]
        if not name:
            continue
        level = skill_level(row.get("level_progress") or 0)
        result.setdefault(employee, []).append(Skill(name=name, level=level))
    return result


def load_technicians(odoo: Odoo) -> tuple[list[Technician], list[str]]:
    """Return the technicians, each with a home base and working hours."""
    problems: list[str] = []
    fields = _employee_fields(odoo)

    domain: list = []
    if "x_timefold_is_technician" in fields:
        flagged = odoo.search_count("hr.employee", [["x_timefold_is_technician", "=", True]])
        if flagged:
            domain = [["x_timefold_is_technician", "=", True]]
    rows = odoo.search_read("hr.employee", domain, fields)
    if not domain and rows:
        problems.append(
            f"No employee has the 'Field technician' flag, so all {len(rows)} employees were "
            "used. Set the flag on the employees who do field service."
        )

    skills = _employee_skills(odoo, [r["id"] for r in rows])
    roles = _role_names(odoo, {rid for r in rows for rid in (r.get("planning_role_ids") or [])})
    technicians: list[Technician] = []
    for row in rows:
        latitude = row.get("x_timefold_home_latitude") or 0.0
        longitude = row.get("x_timefold_home_longitude") or 0.0
        for partner_field in ("address_id", "work_contact_id"):
            if latitude or longitude:
                break
            latitude, longitude = _partner_location(odoo, row.get(partner_field))
        if not (latitude or longitude):
            problems.append(
                f"{row['name']}: no home base. Set 'Home base latitude' and 'Home base "
                "longitude' on the employee, or give the work address coordinates."
            )
            continue

        start = row.get("x_timefold_shift_start") or 0.0
        end = row.get("x_timefold_shift_end") or 0.0
        if not (start and end):
            calendar = (row.get("resource_calendar_id") or [None])[0]
            start, end = _calendar_hours(odoo, calendar) or DEFAULT_SHIFT
        if end <= start:
            start, end = DEFAULT_SHIFT

        technicians.append(Technician(
            odoo_id=row["id"],
            name=row["name"],
            latitude=latitude,
            longitude=longitude,
            shift_start_hour=start,
            shift_end_hour=end,
            skills=_merge_skills(skills.get(row["id"], []),
                                 [Skill(roles[rid], 1) for rid in row.get("planning_role_ids") or []
                                  if rid in roles]),
            max_visits=int(row.get("x_timefold_max_visits") or 0),
        ))
    return technicians, problems


def _role_names(odoo: Odoo, role_ids: set[int]) -> dict[int, str]:
    """Return the names of planning roles by ID.

    A planning role is sent to Timefold as a skill of level 1.
    """
    if not role_ids:
        return {}
    return {r["id"]: r["name"]
            for r in odoo.search_read("planning.role", [["id", "in", list(role_ids)]], ["name"])}


def _merge_skills(*groups: list[Skill]) -> list[Skill]:
    """Return one entry for each skill name, with the highest level."""
    best: dict[str, Skill] = {}
    for group in groups:
        for skill in group:
            current = best.get(skill.name)
            if current is None or skill.level > current.level:
                best[skill.name] = skill
    return list(best.values())


def _partner_location(odoo: Odoo, partner_ref) -> tuple[float, float]:
    if not partner_ref:
        return 0.0, 0.0
    partner_id = partner_ref[0] if isinstance(partner_ref, (list, tuple)) else partner_ref
    rows = odoo.call("res.partner", "read", [partner_id],
                     fields=["partner_latitude", "partner_longitude"])
    if not rows:
        return 0.0, 0.0
    return rows[0].get("partner_latitude") or 0.0, rows[0].get("partner_longitude") or 0.0


def load_jobs(odoo: Odoo, day: date, zone: ZoneInfo) -> tuple[list[Job], list[str]]:
    """Return the appointments that start on ``day``."""
    problems: list[str] = []
    day_start, day_end = day_bounds(day, zone)

    available = odoo.fields_of(SLOT_MODEL)
    wanted = ["name", "partner_id", "start_datetime", "end_datetime", "allocated_hours",
              "role_id", "resource_ids", "state",
              "x_timefold_required_skill_ids", "x_timefold_min_skill_level"]
    fields = [f for f in wanted if f in available]

    rows = odoo.search_read(
        SLOT_MODEL,
        [["start_datetime", ">=", to_odoo(day_start)], ["start_datetime", "<", to_odoo(day_end)]],
        fields, order="start_datetime",
    )

    requirements = _job_requirements(odoo, rows)
    employee_of = _employee_by_resource(odoo)

    partner_ids = [r["partner_id"][0] for r in rows if r.get("partner_id")]
    locations = {}
    if partner_ids:
        for row in odoo.call("res.partner", "read", list(set(partner_ids)),
                             fields=["name", "partner_latitude", "partner_longitude"]):
            locations[row["id"]] = row

    jobs: list[Job] = []
    for row in rows:
        label = (row.get("name") or "").strip() or f"slot {row['id']}"
        if not row.get("partner_id"):
            problems.append(f"{label}: no customer, so the appointment has no location.")
            continue
        partner = locations.get(row["partner_id"][0], {})
        latitude = partner.get("partner_latitude") or 0.0
        longitude = partner.get("partner_longitude") or 0.0
        if not (latitude or longitude):
            problems.append(
                f"{label}: {partner.get('name', 'the customer')} has no coordinates. "
                "Use the geolocation action on that contact in Odoo."
            )
            continue

        minutes = int(round((row.get("allocated_hours") or 0) * 60)) or DEFAULT_SERVICE_MINUTES
        start = from_odoo(row.get("start_datetime")) or day_start
        end = from_odoo(row.get("end_datetime")) or (start + timedelta(minutes=minutes))
        # The start and the end of a slot are its current schedule, not a time
        # window. A slot that is not locked can move in the full day.
        locked = row.get("state") in LOCKED_STATES
        window_start, window_end = (start, end) if locked else (day_start, day_end)

        assigned = row.get("resource_ids") or []
        jobs.append(Job(
            odoo_id=row["id"],
            name=label,
            customer=partner.get("name", ""),
            latitude=latitude,
            longitude=longitude,
            duration_minutes=minutes,
            window_start=window_start,
            window_end=window_end,
            role_id=(row.get("role_id") or [None])[0],
            required_skills=requirements.get(row["id"], []),
            locked=locked,
            pinned_technician_id=employee_of.get(assigned[0]) if locked and assigned else None,
        ))
    return jobs, problems


def _employee_by_resource(odoo: Odoo) -> dict[int, int]:
    """Return the employee ID for each resource ID.

    ``planning.slot.resource_ids`` holds resource IDs. Timefold gets employee
    IDs. The two ID sequences are independent.
    """
    return {(row["resource_id"] or [None])[0]: row["id"]
            for row in odoo.search_read("hr.employee", [], ["resource_id"])
            if row.get("resource_id")}


def _job_requirements(odoo: Odoo, rows: list[dict]) -> dict[int, list[Skill]]:
    """Return the skills that each appointment requires.

    There are two sources:

    * the planning role of the slot, as a skill of level 1,
    * ``x_timefold_required_skill_ids`` with ``x_timefold_min_skill_level``.

    An appointment with neither can go to any technician.
    """
    skill_ids = {sid for r in rows for sid in (r.get("x_timefold_required_skill_ids") or [])}
    names = {r["id"]: r["name"] for r in odoo.search_read(
        "hr.skill", [["id", "in", list(skill_ids)]], ["name"])} if skill_ids else {}
    roles = _role_names(odoo, {r["role_id"][0] for r in rows if r.get("role_id")})

    requirements: dict[int, list[Skill]] = {}
    for row in rows:
        # The values 0 and 1 both mean that the technician must have the skill.
        level = max(1, int(row.get("x_timefold_min_skill_level") or 0))
        wanted = [Skill(names[sid], level)
                  for sid in row.get("x_timefold_required_skill_ids") or [] if sid in names]
        role = (row.get("role_id") or [None])[0]
        if role in roles:
            wanted.append(Skill(roles[role], 1))
        if wanted:
            requirements[row["id"]] = _merge_skills(wanted)
    return requirements


def extract(odoo: Odoo, day: date, zone: ZoneInfo) -> Extraction:
    technicians, tech_problems = load_technicians(odoo)
    jobs, job_problems = load_jobs(odoo, day, zone)
    result = Extraction(technicians=technicians, jobs=jobs)
    for message in tech_problems + job_problems:
        result.note(message)
    return result
