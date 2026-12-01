"""Add a demo field service operation to an empty Odoo database.

The demo has a skill type with skills and levels, working schedules, eight
technicians with home bases, 30 customers with coordinates, and one day of
unassigned appointments.

``seed`` stops when the database has employees or appointments that it did not
create. The ``--force`` option overrides this check.
"""

from __future__ import annotations

import logging
import random
from datetime import date, timedelta

from .odoo import Odoo, OdooError
from .timeutil import ZoneInfo, local_hour, next_weekday, to_odoo

_logger = logging.getLogger(__name__)

RANDOM_SEED = 20260901

#: The demo company services medical equipment around Amsterdam.
SKILL_TYPE = "Field Service"
SKILLS = ["Calibration", "Electrical Safety", "Infusion Pumps",
          "Ventilators", "Dialysis Machines", "Imaging Systems"]

#: (name, street, zip, city, latitude, longitude, day start, day end, skills)
#:
#: Timefold routes from the coordinates. The Gantt view of Odoo calculates the
#: first and the last travel of the day from the work address of the employee.
#: An employee without a work address of their own gets the company address, so
#: each technician gets an address.
TECHNICIANS = [
    ("Sanne Bakker", "Prinsengracht 263", "1016 GV", "Amsterdam", 52.3702, 4.8952, 8.0, 17.0, ["Calibration", "Electrical Safety", "Infusion Pumps"]),
    ("Marco Vermeer", "Gedempte Gracht 12", "1506 CJ", "Zaandam", 52.4400, 4.8300, 7.5, 16.5, ["Calibration", "Dialysis Machines"]),
    ("Ines Duarte", "Grote Houtstraat 44", "2011 SR", "Haarlem", 52.3874, 4.6462, 8.0, 17.0, ["Imaging Systems", "Calibration"]),
    ("Joris Hendriks", "Stadhuisplein 3", "1315 HR", "Almere", 52.3700, 5.2200, 8.5, 17.5, ["Ventilators", "Infusion Pumps"]),
    ("Yara El Amrani", "Rembrandtweg 25", "1181 GE", "Amstelveen", 52.3080, 4.8600, 8.0, 17.0, ["Dialysis Machines", "Calibration"]),
    ("Bram Kuipers", "Koemarkt 40", "1441 DC", "Purmerend", 52.5050, 4.9600, 7.5, 16.5, ["Infusion Pumps", "Ventilators"]),
    ("Femke Nowak", "Marktlaan 8", "2132 DL", "Hoofddorp", 52.3060, 4.6900, 8.0, 17.0, ["Electrical Safety", "Calibration"]),
    ("Tarik Yilmaz", "Kerkbrink 6", "1211 BX", "Hilversum", 52.2290, 5.1670, 8.5, 17.5, ["Ventilators", "Imaging Systems"]),
]

def home_partner_name(technician: str) -> str:
    """Return the contact name of the home address. A second seed finds it by this name."""
    return f"{technician} (home)"


#: (name, street, zip, city, latitude, longitude)
SITES = [
    ("Amstel Medical Centre", "Nieuwe Herengracht 18", "1011 RK", "Amsterdam", 52.3702, 4.8952),
    ("Zuidas Diagnostics", "Gustav Mahlerlaan 300", "1082 ME", "Amsterdam", 52.3400, 4.8600),
    ("Oosterpark Day Clinic", "Mauritskade 55", "1092 AD", "Amsterdam", 52.3600, 4.9300),
    ("Westerpark Health Centre", "Haarlemmerweg 8", "1014 BE", "Amsterdam", 52.3750, 4.8500),
    ("Noord Dialysis Centre", "Buikslotermeerplein 2", "1025 XL", "Amsterdam", 52.3900, 4.9200),
    ("Bijlmer Regional Hospital", "Bijlmerdreef 1", "1102 BP", "Amsterdam", 52.3150, 4.9450),
    ("Amstelveen Care Campus", "Laan van de Helende Meesters 8", "1186 AM", "Amstelveen", 52.3080, 4.8600),
    ("Diemen Outpatient Clinic", "Muiderstraatweg 24", "1111 PT", "Diemen", 52.3400, 4.9600),
    ("Zaanstreek Medical Group", "Koningin Julianaplein 58", "1502 DV", "Zaandam", 52.4400, 4.8300),
    ("Spaarne Imaging Institute", "Boerhaavelaan 22", "2035 RC", "Haarlem", 52.3874, 4.6462),
    ("Hoofddorp Renal Unit", "Spaarnepoort 1", "2134 TM", "Hoofddorp", 52.3060, 4.6900),
    ("Waterland Clinic", "Waterlandlaan 250", "1441 RN", "Purmerend", 52.5050, 4.9600),
    ("Flevo Medical Centre", "Hospitaalweg 1", "1315 RA", "Almere", 52.3700, 5.2200),
    ("Gooi Cardiology Practice", "Van Riebeeckweg 212", "1213 XZ", "Hilversum", 52.2290, 5.1670),
    ("Weesp Family Practice", "Casparuslaan 4", "1381 CD", "Weesp", 52.3080, 5.0430),
    ("Uithoorn Rehabilitation", "Randhoornweg 100", "1422 WZ", "Uithoorn", 52.2400, 4.8250),
    ("Badhoevedorp Day Surgery", "Sloterweg 22", "1171 CD", "Badhoevedorp", 52.3390, 4.7800),
    ("IJmond Occupational Health", "Kennemerlaan 60", "1972 EW", "IJmuiden", 52.4600, 4.6100),
    ("Beverwijk Burn Care Unit", "Vondellaan 13", "1942 LE", "Beverwijk", 52.4830, 4.6570),
    ("Heemstede Elderly Care", "Herenweg 5", "2105 MB", "Heemstede", 52.3520, 4.6190),
    ("Aalsmeer Physio & Diagnostics", "Zijdstraat 40", "1431 EC", "Aalsmeer", 52.2620, 4.7590),
    ("Naarden Vesting Clinic", "Amersfoortsestraatweg 10", "1411 HC", "Naarden", 52.2950, 5.1620),
    ("Muiden Health Post", "Kazernestraat 3", "1398 AV", "Muiden", 52.3320, 5.0700),
    ("Landsmeer Community Clinic", "Dorpsstraat 12", "1121 BZ", "Landsmeer", 52.4290, 4.9130),
    ("Edam Regional Practice", "Grote Kerkstraat 8", "1135 BC", "Edam", 52.5130, 5.0460),
    ("Monnickendam Health Centre", "Bernhardlaan 6", "1141 GA", "Monnickendam", 52.4600, 5.0350),
    ("Amstelland Sleep Laboratory", "Holendrechterweg 21", "1191 KR", "Ouderkerk aan de Amstel", 52.2930, 4.9070),
    ("Nieuw-Vennep Medical Point", "Hoofdweg 1200", "2153 LM", "Nieuw-Vennep", 52.2660, 4.6320),
    ("Zandvoort Seaside Clinic", "Louis Davidsstraat 15", "2042 LS", "Zandvoort", 52.3710, 4.5320),
    ("Castricum Dialysis Satellite", "Dorpsstraat 70", "1901 EL", "Castricum", 52.5460, 4.6690),
]

#: (service, minutes, number of appointments, required skill, minimum level)
#:
#: Each appointment requires one skill. The imaging appointment requires the
#: highest level, which only one technician has.
JOB_MIX = [
    ("Preventive maintenance", 60, 12, "Calibration", 1),
    ("Electrical safety test", 30, 6, "Electrical Safety", 1),
    ("Infusion pump service", 45, 5, "Infusion Pumps", 1),
    ("Ventilator service", 90, 3, "Ventilators", 1),
    ("Dialysis machine repair", 120, 3, "Dialysis Machines", 1),
    ("Imaging system service", 150, 1, "Imaging Systems", 3),
]

FAULTS = [
    "Alarm code E-14 on start-up", "Display flickers under load",
    "Fails self-test after power cycle", "Pressure sensor out of tolerance",
    "Annual preventive maintenance due", "Battery pack below capacity threshold",
    "Firmware update and recalibration", "Scheduled electrical safety inspection",
]


class SeedRefused(RuntimeError):
    """The database has data that ``seed`` did not create."""


def existing_data(odoo: Odoo) -> dict[str, int]:
    """Count the records that ``seed`` did not create.

    Records from an earlier seed are not counted, so an interrupted seed can
    continue.
    """
    our_technicians = [name for name, *_ in TECHNICIANS]
    our_sites = [name for name, *_ in SITES]
    return {
        "employees": odoo.search_count("hr.employee", [["name", "not in", our_technicians]]),
        "appointments": odoo.search_count(
            "planning.slot", [["partner_id.name", "not in", our_sites]],
        ),
        "customers": odoo.search_count(
            "res.partner", [["is_company", "=", True], ["name", "not in", our_sites]],
        ),
    }


def seed(odoo: Odoo, *, day: date | None = None, zone: ZoneInfo, force: bool = False) -> dict:
    """Create the demo operation. Return the number of records for each type."""
    counts = existing_data(odoo)
    if not force and (counts["employees"] or counts["appointments"]):
        raise SeedRefused(
            f"This Odoo has {counts['employees']} employee(s) and "
            f"{counts['appointments']} appointment(s) that seed did not create.\n"
            f"Seed is for an empty database. It adds {len(TECHNICIANS)} technicians, "
            f"{len(SITES)} customers, and their appointments.\n"
            "To add the demo data to this database, run the command again with --force."
        )

    rng = random.Random(RANDOM_SEED)
    day = day or next_weekday(date.today())
    summary = {"day": day.isoformat()}

    skills = _seed_skills(odoo)
    summary["skills"] = len(skills)
    calendars = _seed_calendars(odoo)
    summary["calendars"] = len(calendars)
    employees = _seed_technicians(odoo, skills, calendars)
    summary["technicians"] = len(employees)
    partners = _seed_customers(odoo)
    summary["customers"] = len(partners)
    slots = _seed_jobs(odoo, rng, partners, day, zone, skills)
    summary["appointments"] = len(slots)
    return summary


# ----------------------------------------------------------------------
def _find_or_create(odoo: Odoo, model: str, domain: list, values: dict) -> int:
    rows = odoo.search_read(model, domain, ["id"], limit=1)
    if rows:
        return rows[0]["id"]
    return odoo.create(model, values)


def _seed_skills(odoo: Odoo) -> dict[str, int]:
    """Create the skill type, its levels, and its skills. Return the skill IDs by name."""
    type_id = _find_or_create(
        odoo, "hr.skill.type", [["name", "=", SKILL_TYPE]], {"name": SKILL_TYPE},
    )
    # A skill type must have levels before an employee can get a skill of that type.
    for name, progress in (("Trained", 40), ("Experienced", 70), ("Expert", 100)):
        _find_or_create(
            odoo, "hr.skill.level",
            [["skill_type_id", "=", type_id], ["name", "=", name]],
            {"skill_type_id": type_id, "name": name, "level_progress": progress},
        )
    skills = {}
    for name in SKILLS:
        skills[name] = _find_or_create(
            odoo, "hr.skill",
            [["skill_type_id", "=", type_id], ["name", "=", name]],
            {"skill_type_id": type_id, "name": name},
        )
    return skills


def _seed_calendars(odoo: Odoo) -> dict[str, int]:
    """Create one working schedule for each different working day."""
    calendars = {}
    for *_, start, end, _ in TECHNICIANS:
        key = f"{start:g}-{end:g}"
        if key in calendars:
            continue
        name = f"Field service {int(start):02d}:{int(round((start % 1) * 60)):02d}" \
               f"-{int(end):02d}:{int(round((end % 1) * 60)):02d}"
        calendar_id = _find_or_create(
            odoo, "resource.calendar", [["name", "=", name]],
            {"name": name, "hours_per_day": round(end - start, 2)},
        )
        _seed_attendances(odoo, calendar_id, start, end)
        calendars[key] = calendar_id
    return calendars


def _seed_attendances(odoo: Odoo, calendar_id: int, start: float, end: float) -> None:
    existing = odoo.search_count("resource.calendar.attendance", [["calendar_id", "=", calendar_id]])
    if existing:
        return
    fields = odoo.fields_of("resource.calendar.attendance")
    for dayofweek in range(5):  # Monday to Friday
        values = {
            "calendar_id": calendar_id,
            "dayofweek": str(dayofweek),
            "hour_from": start,
            "hour_to": end,
        }
        if "name" in fields:
            values["name"] = "Working day"
        if "day_period" in fields:
            values["day_period"] = "full_day"
        try:
            odoo.create("resource.calendar.attendance", values)
        except OdooError as exc:
            _logger.warning("could not create attendance: %s", exc)
            return


def _seed_technicians(odoo: Odoo, skills: dict[str, int], calendars: dict[str, int]) -> list[int]:
    created = []
    country_id = _country_id(odoo)
    for (name, street, zipcode, city, latitude, longitude,
         start, end, skill_names) in TECHNICIANS:
        values = {
            "name": name,
            "job_title": "Field Service Technician",
            "x_timefold_is_technician": True,
            "x_timefold_home_latitude": latitude,
            "x_timefold_home_longitude": longitude,
            "x_timefold_shift_start": start,
            "x_timefold_shift_end": end,
            "x_timefold_max_visits": 8,
        }
        calendar_id = calendars.get(f"{start:g}-{end:g}")
        if calendar_id:
            values["resource_calendar_id"] = calendar_id
        employee_id = _find_or_create(odoo, "hr.employee", [["name", "=", name]], values)
        created.append(employee_id)
        _seed_home_address(odoo, employee_id, name, street, zipcode, city,
                           latitude, longitude, country_id)
        _seed_employee_skills(odoo, employee_id, skills, skill_names)
    return created


def _country_id(odoo: Odoo) -> int | bool:
    rows = odoo.search_read("res.country", [["code", "=", "NL"]], ["id"], limit=1)
    return rows[0]["id"] if rows else False


def _seed_home_address(odoo: Odoo, employee_id: int, technician: str, street: str,
                       zipcode: str, city: str, latitude: float, longitude: float,
                       country_id: int | bool) -> None:
    """Give the employee a work address of their own.

    Odoo calculates the first and the last travel of the day from this address.
    """
    partner_name = home_partner_name(technician)
    partner_id = _find_or_create(
        odoo, "res.partner", [["name", "=", partner_name]],
        {
            "name": partner_name, "street": street, "zip": zipcode, "city": city,
            "country_id": country_id,
            "partner_latitude": latitude, "partner_longitude": longitude,
        },
    )
    current = odoo.search_read("hr.employee", [["id", "=", employee_id]], ["address_id"])
    if current and (current[0].get("address_id") or [None])[0] == partner_id:
        return
    odoo.write("hr.employee", [employee_id], {"address_id": partner_id})


def _seed_employee_skills(odoo: Odoo, employee_id: int, skills: dict[str, int],
                          skill_names: list[str]) -> None:
    for index, skill_name in enumerate(skill_names):
        skill_id = skills.get(skill_name)
        if not skill_id:
            continue
        if odoo.search_count("hr.employee.skill",
                             [["employee_id", "=", employee_id], ["skill_id", "=", skill_id]]):
            continue
        skill = odoo.search_read("hr.skill", [["id", "=", skill_id]], ["skill_type_id"])
        type_id = (skill[0].get("skill_type_id") or [None])[0] if skill else None
        levels = odoo.search_read(
            "hr.skill.level", [["skill_type_id", "=", type_id]], ["id", "level_progress"],
            order="level_progress desc",
        )
        if not levels:
            continue
        # The first skill in the list gets the highest level, the others the second level.
        level = levels[0] if index == 0 else levels[min(1, len(levels) - 1)]
        try:
            odoo.create("hr.employee.skill", {
                "employee_id": employee_id,
                "skill_id": skill_id,
                "skill_type_id": type_id,
                "skill_level_id": level["id"],
            })
        except OdooError as exc:
            _logger.warning("could not add skill %s: %s", skill_name, exc)


def _backfill_requirements(odoo: Odoo, partners: list[int], day: date, zone: ZoneInfo,
                           skills: dict[str, int]) -> None:
    """Set the required skill on seeded appointments that do not have one."""
    rows = odoo.search_read("planning.slot", [
        ["partner_id", "in", partners],
        ["start_datetime", ">=", to_odoo(local_hour(day, 0.0, zone))],
        ["start_datetime", "<", to_odoo(local_hour(day + timedelta(days=1), 0.0, zone))],
        ["x_timefold_required_skill_ids", "=", False],
    ], ["id", "name"])
    if not rows:
        return
    filled = 0
    for service, _, _, skill_name, min_level in JOB_MIX:
        skill_id = skills.get(skill_name)
        matching = [r["id"] for r in rows if (r.get("name") or "").startswith(service)]
        if not (skill_id and matching):
            continue
        odoo.write("planning.slot", matching, {
            "x_timefold_required_skill_ids": [(6, 0, [skill_id])],
            "x_timefold_min_skill_level": min_level,
        })
        filled += len(matching)
    if filled:
        _logger.info("added required skills to %s existing appointment(s)", filled)


def _seed_customers(odoo: Odoo) -> list[int]:
    """Create the customers in one call. Return their IDs."""
    country_id = _country_id(odoo)

    names = [site[0] for site in SITES]
    existing = {
        row["name"]: row["id"]
        for row in odoo.search_read("res.partner", [["name", "in", names]], ["id", "name"])
    }
    to_create = [
        {
            "name": name, "is_company": True, "street": street, "zip": zipcode,
            "city": city, "country_id": country_id,
            "partner_latitude": latitude, "partner_longitude": longitude,
        }
        for name, street, zipcode, city, latitude, longitude in SITES
        if name not in existing
    ]
    created = odoo.create_many("res.partner", to_create)
    for values, partner_id in zip(to_create, created):
        existing[values["name"]] = partner_id

    partner_ids = [existing[name] for name in names if name in existing]
    if partner_ids:
        # Odoo 19 ignores is_company in create and applies it in write, so the
        # flag is set in a second call.
        odoo.write("res.partner", partner_ids, {"is_company": True})
    return partner_ids


def _seed_jobs(odoo: Odoo, rng: random.Random, partners: list[int], day: date,
               zone: ZoneInfo, skills: dict[str, int]) -> list[int]:
    """Create the unassigned appointments for the service day. Return their IDs."""
    sites = list(partners)
    rng.shuffle(sites)
    start = local_hour(day, 8.0, zone)

    # Appointments of these customers on this day come from an earlier seed.
    # In that case no appointments are added.
    already = odoo.search_count("planning.slot", [
        ["partner_id", "in", partners],
        ["start_datetime", ">=", to_odoo(local_hour(day, 0.0, zone))],
        ["start_datetime", "<", to_odoo(local_hour(day + timedelta(days=1), 0.0, zone))],
    ])
    if already:
        _logger.info("%s seeded appointments exist for %s. No appointments added", already, day)
        _backfill_requirements(odoo, partners, day, zone, skills)
        return []

    records, index = [], 0
    for service, minutes, count, skill_name, min_level in JOB_MIX:
        skill_id = skills.get(skill_name)
        for _ in range(count):
            partner_id = sites[index % len(sites)]
            index += 1
            # Each appointment has no technician and starts at 08:00.
            # Timefold assigns the technician and the time.
            values = {
                "name": f"{service} - {rng.choice(FAULTS)}",
                "partner_id": partner_id,
                "start_datetime": to_odoo(start),
                "end_datetime": to_odoo(start + timedelta(minutes=minutes)),
                "allocated_hours": round(minutes / 60.0, 2),
            }
            if skill_id:
                values["x_timefold_required_skill_ids"] = [(6, 0, [skill_id])]
                values["x_timefold_min_skill_level"] = min_level
            records.append(values)
    return odoo.create_many("planning.slot", records)
