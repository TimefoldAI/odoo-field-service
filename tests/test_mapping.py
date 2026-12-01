"""Tests for the mapping between Odoo and Timefold.

The tests need no Odoo, no Timefold, and no credentials. They cover time
zones, durations, the request payload, and the solution.
"""

from datetime import date, datetime, timedelta, timezone

import pytest

from timefold_odoo_fsm.apply import _never_round_up, apply_plan
from timefold_odoo_fsm.config import Config, OdooConfig, TimefoldConfig
from timefold_odoo_fsm.extract import Extraction, _merge_skills, skill_level
from timefold_odoo_fsm.model import Job, RoutePlan, Skill, Stop, Technician
from timefold_odoo_fsm.payload import _visit, build_payload, read_solution
from timefold_odoo_fsm.timeutil import (
    day_bounds, duration_minutes, from_odoo, iso_duration, local_date, local_hour, to_odoo,
    to_timefold, tz,
)

ZONE = tz("Europe/Amsterdam")
DAY = date(2026, 9, 2)


@pytest.fixture
def config():
    return Config(
        odoo=OdooConfig(url="https://example.odoo.com", db="example", username="u", password="p"),
        timefold=TimefoldConfig(api_key="key", time_limit="PT30S"),
        timezone="Europe/Amsterdam",
    )


@pytest.fixture
def extraction():
    technician = Technician(
        odoo_id=7, name="Sanne Bakker", latitude=52.3702, longitude=4.8952,
        shift_start_hour=8.0, shift_end_hour=17.0,
        skills=[Skill("Calibration", 3)], max_visits=8,
    )
    job = Job(
        odoo_id=42, name="Preventive maintenance", customer="Amstel Medical Centre",
        latitude=52.36, longitude=4.93, duration_minutes=60,
        window_start=local_hour(DAY, 8.0, ZONE), window_end=local_hour(DAY, 17.0, ZONE),
    )
    return Extraction(technicians=[technician], jobs=[job])


# ----------------------------------------------------------------------
# Time
# ----------------------------------------------------------------------
def test_local_hour_applies_the_offset():
    # Amsterdam is UTC+2 in September.
    assert to_timefold(local_hour(DAY, 8.0, ZONE)) == "2026-09-02T06:00:00Z"


def test_odoo_datetime_round_trip():
    moment = local_hour(DAY, 8.5, ZONE)
    assert to_odoo(moment) == "2026-09-02 06:30:00"
    assert from_odoo(to_odoo(moment)) == moment


def test_odoo_datetime_is_utc():
    assert from_odoo("2026-09-02 06:00:00").tzinfo == timezone.utc


def test_local_date_uses_the_zone():
    late_evening_utc = datetime(2026, 9, 1, 22, 30, tzinfo=timezone.utc)
    assert local_date(late_evening_utc, ZONE) == date(2026, 9, 2)
    assert local_date(late_evening_utc, tz("UTC")) == date(2026, 9, 1)


def test_day_bounds_cover_24_hours_of_the_local_day():
    start, end = day_bounds(DAY, ZONE)
    assert to_timefold(start) == "2026-09-01T22:00:00Z"
    assert end - start == timedelta(hours=24)


@pytest.mark.parametrize("minutes", [5, 30, 45, 60, 90, 135, 480])
def test_duration_round_trip(minutes):
    assert duration_minutes(iso_duration(minutes)) == minutes


def test_iso_duration_has_hours_and_minutes():
    assert iso_duration(90) == "PT1H30M"
    assert iso_duration(120) == "PT2H"
    assert iso_duration(45) == "PT45M"


# ----------------------------------------------------------------------
# The request payload
# ----------------------------------------------------------------------
def test_payload_has_config_and_model_input(config, extraction):
    payload = build_payload(extraction, DAY, config, ZONE)
    assert payload["config"]["run"]["termination"]["spentLimit"] == "PT30S"
    assert payload["config"]["model"]["overrides"]["defaultAssignmentType"] == "MANDATORY"
    assert "modelInput" in payload


def test_technician_becomes_a_vehicle_with_one_shift(config, extraction):
    vehicles = build_payload(extraction, DAY, config, ZONE)["modelInput"]["vehicles"]
    assert len(vehicles) == 1
    shift = vehicles[0]["shifts"][0]
    assert vehicles[0]["id"] == "tech-7"
    assert shift["startLocation"] == shift["endLocation"] == [52.3702, 4.8952]
    assert shift["minStartTime"] < shift["maxEndTime"]
    assert shift["maxVisits"] == 8
    assert shift["skills"] == [{"name": "Calibration", "level": 3}]


def test_job_becomes_a_visit(config, extraction):
    visits = build_payload(extraction, DAY, config, ZONE)["modelInput"]["visits"]
    assert visits[0]["id"] == "slot-42"
    assert visits[0]["location"] == [52.36, 4.93]
    assert visits[0]["serviceDuration"] == "PT1H"
    window = visits[0]["timeWindows"][0]
    assert window["minStartTime"] < window["maxEndTime"]


def test_time_window_is_longer_than_the_service(config, extraction):
    visit = build_payload(extraction, DAY, config, ZONE)["modelInput"]["visits"][0]
    window = visit["timeWindows"][0]
    span = (datetime.fromisoformat(window["maxEndTime"].replace("Z", "+00:00"))
            - datetime.fromisoformat(window["minStartTime"].replace("Z", "+00:00")))
    assert span.total_seconds() / 60 >= duration_minutes(visit["serviceDuration"])


def test_locked_job_is_pinned_to_its_technician(config, extraction):
    extraction.jobs[0].locked = True
    extraction.jobs[0].pinned_technician_id = 7
    visit = build_payload(extraction, DAY, config, ZONE)["modelInput"]["visits"][0]
    assert visit["requiredVehicles"] == ["tech-7"]


def test_used_skills_are_declared(config, extraction):
    model_input = build_payload(extraction, DAY, config, ZONE)["modelInput"]
    assert model_input["skills"] == ["Calibration"]


# ----------------------------------------------------------------------
# The solution
# ----------------------------------------------------------------------
def _solution_with_break():
    return {
        "metadata": {"score": "0hard/0medium/-100soft"},
        "modelOutput": {
            "vehicles": [{
                "id": "tech-7",
                "shifts": [{
                    "id": "tech-7-2026-09-02",
                    "itinerary": [
                        {"id": "slot-42", "kind": "VISIT",
                         "arrivalTime": "2026-09-02T06:10:00Z",
                         "startServiceTime": "2026-09-02T06:12:00Z",
                         "departureTime": "2026-09-02T07:12:00Z",
                         "travelTimeFromPreviousStandstill": "PT10M",
                         "travelDistanceMetersFromPreviousStandstill": 4200},
                        {"id": "lunch", "kind": "BREAK"},
                        {"id": "slot-43", "kind": "VISIT",
                         "startServiceTime": "2026-09-02T08:00:00Z"},
                    ],
                }],
            }],
            "unassignedVisits": ["slot-99"],
        },
        "kpis": {"totalTravelDistanceMeters": 4200},
    }


def test_solution_becomes_stops_in_sequence():
    plan = read_solution(_solution_with_break(), "2026-09-02")

    assert plan.score == "0hard/0medium/-100soft"
    assert [s.job_odoo_id for s in plan.stops] == [42, 43]
    assert [s.sequence for s in plan.stops] == [1, 2]      # a break has no sequence number
    assert plan.stops[0].travel_km == 4.2
    assert plan.stops[0].travel_minutes == 10
    assert plan.unplanned_job_ids == [99]


def test_references_with_an_unknown_format_are_ignored():
    plan = read_solution({
        "modelOutput": {
            "vehicles": [{"id": "something-else", "shifts": [
                {"itinerary": [{"id": "slot-1", "kind": "VISIT"}]}]}],
            "unassignedVisits": ["not-a-slot"],
        },
    }, "2026-09-02")
    assert plan.stops == []
    assert plan.unplanned_job_ids == []


def test_ids_that_were_not_sent_are_ignored():
    plan = read_solution(_solution_with_break(), "2026-09-02",
                         job_ids={42}, technician_ids={7})
    assert [s.job_odoo_id for s in plan.stops] == [42]
    assert plan.unplanned_job_ids == []

    plan = read_solution(_solution_with_break(), "2026-09-02",
                         job_ids={42, 43, 99}, technician_ids={8})
    assert plan.stops == []
    assert plan.unplanned_job_ids == [99]


# ----------------------------------------------------------------------
# Travel
#
# Timefold reports the travel to each visit as travel from the previous
# standstill. Only the last stop of a route has travel to the home base, which
# Timefold reports in the shift metrics.
# ----------------------------------------------------------------------
def _solution_with_route():
    return {
        "modelOutput": {
            "vehicles": [{
                "id": "tech-7",
                "shifts": [{
                    "id": "tech-7-2026-09-02",
                    "itinerary": [
                        {"kind": "VISIT", "id": "slot-64",
                         "arrivalTime": "2026-09-02T06:09:54Z",
                         "startServiceTime": "2026-09-02T06:09:54Z",
                         "departureTime": "2026-09-02T07:09:54Z",
                         "travelTimeFromPreviousStandstill": "PT9M54S",
                         "travelDistanceMetersFromPreviousStandstill": 7400},
                        {"kind": "VISIT", "id": "slot-83",
                         "arrivalTime": "2026-09-02T07:41:11Z",
                         "startServiceTime": "2026-09-02T07:41:11Z",
                         "departureTime": "2026-09-02T08:26:11Z",
                         "travelTimeFromPreviousStandstill": "PT31M17S",
                         "travelDistanceMetersFromPreviousStandstill": 28300},
                    ],
                    "metrics": {
                        "travelTimeFromLastVisitToEndLocation": "PT13M29S",
                        "travelDistanceFromLastVisitToEndLocationMeters": 9238,
                    },
                }],
            }],
            "unassignedVisits": [],
        },
    }


def test_only_the_last_stop_has_travel_to_the_home_base():
    plan = read_solution(_solution_with_route(), "2026-09-02")
    first, last = plan.stops
    assert first.travel_home_minutes == 0.0
    assert first.travel_home_km == 0.0
    assert last.travel_home_minutes == pytest.approx(13 + 29 / 60)
    assert last.travel_home_km == pytest.approx(9.238)


def test_travel_to_a_stop_starts_after_the_previous_stop_ends():
    plan = read_solution(_solution_with_route(), "2026-09-02")
    first, second = plan.stops
    travel_starts = second.start - timedelta(minutes=second.travel_minutes)
    assert travel_starts >= first.end


def test_route_without_metrics_has_no_travel_to_the_home_base():
    solution = _solution_with_route()
    del solution["modelOutput"]["vehicles"][0]["shifts"][0]["metrics"]
    plan = read_solution(solution, "2026-09-02")
    assert plan.stops[-1].travel_home_minutes == 0.0
    assert plan.stops[-1].travel_home_km == 0.0


def test_travel_minutes_are_rounded_down():
    assert _never_round_up(9.8666) == pytest.approx(9.86)
    assert _never_round_up(12.0) == pytest.approx(12.0)
    assert _never_round_up(0.0) == 0.0
    assert _never_round_up(-1.0) == 0.0


# ----------------------------------------------------------------------
# Writing the proposal
# ----------------------------------------------------------------------
class RecordingOdoo:
    def __init__(self, stale_ids=()):
        self.stale_ids = list(stale_ids)
        self.writes = []
        self.searches = []

    def search_read(self, model, domain, fields, **_):
        self.searches.append(domain)
        return [{"id": slot_id} for slot_id in self.stale_ids]

    def write(self, model, ids, values):
        self.writes.append((ids, dict(values)))
        return True


def _plan():
    start = datetime(2026, 9, 2, 6, 12, tzinfo=timezone.utc)
    return RoutePlan(
        date="2026-09-02", dataset_id="dataset-a",
        stops=[Stop(job_odoo_id=42, technician_odoo_id=7, sequence=1, arrival=start,
                    start=start, end=start + timedelta(hours=1), travel_minutes=9.8666)],
        unplanned_job_ids=[99],
    )


def test_apply_plan_writes_only_proposal_fields():
    odoo = RecordingOdoo()
    summary = apply_plan(odoo, _plan())

    assert summary == {"planned": 1, "unplanned": 1}
    (planned_ids, planned), (unplanned_ids, unplanned) = odoo.writes
    assert planned_ids == [42] and unplanned_ids == [99]
    assert planned["x_timefold_status"] == "planned"
    assert planned["x_timefold_start"] == "2026-09-02 06:12:00"
    assert planned["x_timefold_dataset"] == "dataset-a"
    assert unplanned["x_timefold_status"] == "unplanned"
    for _, values in odoo.writes:
        assert all(name.startswith("x_timefold_") for name in values)


def test_apply_plan_clears_open_proposals_that_are_not_in_the_plan():
    odoo = RecordingOdoo(stale_ids=[55])
    apply_plan(odoo, _plan(), ZONE)

    stale_ids, cleared = odoo.writes[0]
    assert stale_ids == [55]
    assert cleared["x_timefold_status"] is False
    assert "x_timefold_required_skill_ids" not in cleared
    assert ["id", "not in", [42, 99]] in odoo.searches[0]


# ----------------------------------------------------------------------
# Skills
# ----------------------------------------------------------------------
def _job(**kwargs):
    defaults = dict(
        odoo_id=1, name="Ventilator service", customer="Flevo Medical Centre",
        latitude=52.37, longitude=5.22, duration_minutes=90,
        window_start=datetime(2026, 9, 2, 6, 0, tzinfo=timezone.utc),
        window_end=datetime(2026, 9, 2, 15, 0, tzinfo=timezone.utc),
    )
    defaults.update(kwargs)
    return Job(**defaults)


@pytest.mark.parametrize("progress, level", [(0, 1), (39, 1), (40, 2), (74, 2), (75, 3), (100, 3)])
def test_skill_progress_maps_to_three_levels(progress, level):
    assert skill_level(progress) == level


def test_required_skill_is_on_the_visit():
    visit = _visit(_job(required_skills=[Skill("Ventilators", 1)]))
    assert visit["requiredSkills"] == [{"name": "Ventilators"}]


def test_required_skill_above_level_1_has_a_minimum_level():
    visit = _visit(_job(required_skills=[Skill("Imaging Systems", 3)]))
    assert visit["requiredSkills"] == [{"name": "Imaging Systems", "minLevel": 3}]


def test_locked_job_has_no_required_skills():
    """A pin and a skill that the pinned technician does not have cannot both hold."""
    visit = _visit(_job(locked=True, pinned_technician_id=6,
                        required_skills=[Skill("Imaging Systems", 3)]))
    assert visit["requiredVehicles"] == ["tech-6"]
    assert "requiredSkills" not in visit


def test_job_that_is_not_locked_is_not_pinned():
    visit = _visit(_job(pinned_technician_id=6, required_skills=[Skill("Ventilators", 1)]))
    assert "requiredVehicles" not in visit
    assert visit["requiredSkills"] == [{"name": "Ventilators"}]


def test_merged_skills_keep_the_highest_level():
    merged = {s.name: s.level for s in _merge_skills(
        [Skill("Calibration", 2), Skill("Ventilators", 1)],
        [Skill("Calibration", 3)],
    )}
    assert merged == {"Calibration": 3, "Ventilators": 1}
