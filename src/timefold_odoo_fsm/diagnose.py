"""Inspect an Odoo database and report the next steps.

A database is on one of two paths: ``empty`` (the Field Service app without
data, where ``seed`` can add a demo operation) or ``existing`` (a database with
employees or appointments).
"""

from __future__ import annotations

from dataclasses import dataclass, field

from .odoo import Odoo, OdooError
from .provision import missing_fields, missing_selection_values
from .schema import ALL_FIELDS

#: The Field Service app. From Odoo 19 it is built on Planning, and an
#: appointment is a ``planning.slot``.
FIELD_SERVICE_MODULE = "planning_field_service"
SLOT_MODEL = "planning.slot"

OK, WARN, FAIL = "ok", "warn", "fail"


@dataclass
class Check:
    name: str
    status: str
    detail: str
    fix: str = ""


@dataclass
class Diagnosis:
    checks: list[Check] = field(default_factory=list)
    technicians: int = 0
    slots_total: int = 0
    partners_with_coordinates: int = 0
    partners_total: int = 0
    provisioned: bool = False

    def add(self, name, status, detail, fix="") -> None:
        self.checks.append(Check(name, status, detail, fix))

    @property
    def failed(self) -> bool:
        return any(c.status == FAIL for c in self.checks)

    @property
    def path(self) -> str:
        """Return ``blocked``, ``empty``, or ``existing``."""
        if self.failed:
            return "blocked"
        if self.technicians == 0 and self.slots_total == 0:
            return "empty"
        return "existing"


def diagnose(odoo: Odoo, *, has_timefold_key: bool) -> Diagnosis:
    result = Diagnosis()

    # --- Connection ---------------------------------------------------
    version = odoo.version()
    hosting = "Odoo Online" if version.is_online else "self-hosted or Odoo.sh"
    result.add("Odoo reachable", OK, f"{version.raw} ({hosting})")
    if version.is_online:
        result.add(
            "External API", OK,
            "Odoo Online gives access to the External API on the Custom plan only.",
        )

    try:
        result.add("Authentication", OK, f"logged in as {odoo.user_name()} (uid {odoo.uid})")
    except OdooError as exc:
        result.add("Authentication", FAIL, str(exc), "Correct the credentials in .env.")
        return result

    # --- The Field Service app ----------------------------------------
    state = odoo.module_state(FIELD_SERVICE_MODULE)
    if state == "installed":
        result.add("Field Service app", OK, f"{FIELD_SERVICE_MODULE} installed")
    elif state:
        result.add("Field Service app", FAIL, f"{FIELD_SERVICE_MODULE} is {state}",
                   "Install the Field Service app in Odoo, then run doctor again.")
        return result
    else:
        result.add("Field Service app", FAIL,
                   f"{FIELD_SERVICE_MODULE} not found in this Odoo",
                   "This tool needs Odoo 19 or later, where Field Service is built on Planning.")
        return result

    # --- The data ------------------------------------------------------
    result.technicians = odoo.search_count("hr.employee", [])
    result.slots_total = odoo.search_count(SLOT_MODEL, [])
    # Only the customers of appointments need coordinates.
    slot_partners = {
        row["partner_id"][0]
        for row in odoo.search_read(SLOT_MODEL, [["partner_id", "!=", False]], ["partner_id"])
        if row.get("partner_id")
    }
    result.partners_total = len(slot_partners)
    result.partners_with_coordinates = odoo.search_count(
        "res.partner", [["id", "in", list(slot_partners)], ["partner_latitude", "!=", 0]],
    ) if slot_partners else 0
    result.add("Employees", OK if result.technicians else WARN, f"{result.technicians} employee(s)")
    result.add("Appointments", OK if result.slots_total else WARN,
               f"{result.slots_total} planning slot(s)")

    if result.partners_total and not result.partners_with_coordinates:
        result.add(
            "Customer coordinates", FAIL,
            f"none of the {result.partners_total} customers with appointments has coordinates",
            "Routing needs coordinates. Open a contact in Odoo and use the geolocation action.",
        )
    elif result.partners_total:
        missing = result.partners_total - result.partners_with_coordinates
        result.add(
            "Customer coordinates", OK if not missing else WARN,
            f"{result.partners_with_coordinates} of {result.partners_total} customers "
            "have coordinates",
            "" if not missing else
            f"{missing} customer(s) have no coordinates, so their appointments are skipped. "
            "Use the geolocation action on those contacts in Odoo.",
        )

    _check_home_addresses(odoo, result)
    _check_requirements(odoo, result)

    # --- This integration ---------------------------------------------
    missing = missing_fields(odoo)
    missing_values = [] if missing else missing_selection_values(odoo)
    result.provisioned = not missing and not missing_values
    if missing:
        result.add("Timefold fields", WARN,
                   f"{len(missing)} of {len(ALL_FIELDS)} custom fields are missing",
                   "Run: timefold-fsm provision")
    elif missing_values:
        result.add("Timefold fields", WARN,
                   f"{len(missing_values)} selection value(s) are missing",
                   "Run: timefold-fsm provision")
    else:
        result.add("Timefold fields", OK, f"all {len(ALL_FIELDS)} custom fields are present")

    result.add("Timefold API key", OK if has_timefold_key else WARN,
               "configured" if has_timefold_key else "not set",
               "" if has_timefold_key else
               "Start a free trial at https://app.timefold.ai/free-trial and set "
               "TIMEFOLD_API_KEY in .env.")
    return result


def _check_requirements(odoo: Odoo, result: Diagnosis) -> None:
    """Warn when no appointment requires a role or a skill.

    Without requirements, each technician can take each appointment, and the
    skills of the technicians have no effect on the plan.
    """
    total = odoo.search_count(SLOT_MODEL, [])
    if not total:
        return
    demanding = 0
    for domain in ([["role_id", "!=", False]],
                   [["x_timefold_required_skill_ids", "!=", False]]):
        try:
            demanding += odoo.search_count(SLOT_MODEL, domain)
        except OdooError:
            continue  # the custom field does not exist before provision
    result.add(
        "Job requirements", OK if demanding else WARN,
        f"{demanding} of {total} appointment(s) require a role or a skill",
        "" if demanding else
        "No appointment requires a role or a skill, so skills have no effect on the plan. "
        "Set a planning role on the shifts, or fill in 'Required skills'.",
    )


def _check_home_addresses(odoo: Odoo, result: Diagnosis) -> None:
    """Warn about technicians who use the company address as their work address.

    Timefold does not read the work address when the home base coordinates are
    set. Odoo uses the work address to calculate the first and the last travel
    of the day in the Gantt view. An employee without a work address of their
    own gets the company address.
    """
    company = odoo.search_read("res.company", [], ["partner_id"], limit=1)
    company_partner = (company[0].get("partner_id") or [None])[0] if company else None
    if not company_partner:
        return
    try:
        rows = odoo.search_read(
            "hr.employee", [["x_timefold_is_technician", "=", True]], ["name", "address_id"],
        )
    except OdooError:
        rows = []  # the custom field does not exist before provision
    rows = rows or odoo.search_read("hr.employee", [], ["name", "address_id"])
    inherited = [r["name"] for r in rows
                 if (r.get("address_id") or [None])[0] in (None, company_partner)]
    if not rows:
        return
    result.add(
        "Technician addresses", OK if not inherited else WARN,
        f"{len(rows) - len(inherited)} of {len(rows)} have a work address of their own",
        "" if not inherited else
        "These technicians use the company address: "
        f"{', '.join(inherited[:4])}{' and others' if len(inherited) > 4 else ''}. "
        "The plan is not affected. The Gantt view of Odoo shows travel from the company "
        "address before their first and after their last appointment. "
        "Set a work address on each employee.",
    )


def next_steps(diagnosis: Diagnosis, *, has_timefold_key: bool) -> list[str]:
    """Return the commands to run next, in sequence."""
    if diagnosis.failed:
        return [c.fix for c in diagnosis.checks if c.status == FAIL and c.fix]

    steps = []
    if not diagnosis.provisioned:
        steps.append("timefold-fsm provision    # add the x_timefold_* fields to Odoo")
    if diagnosis.path == "empty":
        steps.append("timefold-fsm seed         # add a demo field service operation")
    if not has_timefold_key:
        steps.append("set TIMEFOLD_API_KEY in .env   # https://app.timefold.ai/free-trial")
    steps.append("timefold-fsm plan --date <YYYY-MM-DD>          # show a route plan")
    steps.append("timefold-fsm plan --date <YYYY-MM-DD> --apply  # write the proposal to Odoo")
    return steps
