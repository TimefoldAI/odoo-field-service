"""Tests for accepting a proposal, from the CLI and from the Odoo server actions."""

from types import SimpleNamespace

import pytest

from timefold_odoo_fsm.apply import promote, travel_values
from timefold_odoo_fsm.views import SELECT_EARLIEST_DATASET, SELECT_RECORDS, accept_code

FLAG = "travel_times_up_to_date"
TRAVEL = {"travel_time_in", "travel_time_out", "travel_distance_in", "travel_distance_out"}
STATUSES = ["planned", "unplanned", "accepted"]

ROW = {
    "id": 20,
    "x_timefold_start": "2026-11-06 08:27:18",
    "x_timefold_end": "2026-11-06 09:12:18",
    "x_timefold_technician_id": [7, "Sanne Bakker"],
    "x_timefold_travel_minutes": 11.45,
    "x_timefold_travel_km": 7.71,
    "x_timefold_travel_home_minutes": 0.0,
    "x_timefold_travel_home_km": 0.0,
}


def _shares_a_write(values: dict) -> bool:
    return FLAG in values and bool(TRAVEL & set(values))


# ----------------------------------------------------------------------
# The CLI: apply.promote
# ----------------------------------------------------------------------
class FakeOdoo:
    """Records each write and answers the reads that ``promote`` makes."""

    def __init__(self, rows, *, travel_fields=True, statuses=STATUSES):
        self.rows = rows
        self.travel_fields = travel_fields
        self.statuses = statuses
        self.writes = []

    def search_read(self, model, domain, fields, **_):
        if model == "hr.employee":
            return [{"id": employee_id, "resource_id": [employee_id * 10, "resource"]}
                    for employee_id in domain[0][2]]
        return self.rows

    def fields_of(self, model):
        return {"travel_time_in": {}} if self.travel_fields else {}

    def selection_values(self, model, field):
        return self.statuses

    def write(self, model, ids, values):
        self.writes.append(dict(values))
        return True


def test_travel_values_do_not_contain_the_flag():
    assert set(travel_values(ROW)) == TRAVEL


def test_promote_writes_schedule_then_travel_then_status():
    odoo = FakeOdoo([ROW])
    assert promote(odoo, [20]) == 1

    schedule, travel, status = odoo.writes
    assert schedule[FLAG] is True
    assert schedule["start_datetime"] == ROW["x_timefold_start"]
    assert schedule["resource_ids"] == [(6, 0, [70])]
    assert not TRAVEL & set(schedule)

    assert FLAG not in travel
    assert travel["travel_time_in"] == pytest.approx(11.45 / 60)
    assert travel["travel_distance_in"] == pytest.approx(7.71)

    assert status == {"x_timefold_status": "accepted"}


def test_promote_without_the_field_service_app_writes_no_travel():
    odoo = FakeOdoo([ROW], travel_fields=False)
    promote(odoo, [20])

    schedule, status = odoo.writes
    assert FLAG not in schedule
    assert not TRAVEL & set(schedule)
    assert status == {"x_timefold_status": "accepted"}


def test_promote_clears_the_status_when_accepted_is_not_a_valid_value():
    odoo = FakeOdoo([ROW], statuses=["planned", "unplanned"])
    promote(odoo, [20])
    assert odoo.writes[-1] == {"x_timefold_status": False}


def test_promote_without_open_proposals_writes_nothing():
    odoo = FakeOdoo([])
    assert promote(odoo, [20]) == 0
    assert odoo.writes == []


# ----------------------------------------------------------------------
# The Odoo server actions: views.accept_code
# ----------------------------------------------------------------------
class Records(list):
    """A minimal stand-in for an Odoo recordset."""

    @property
    def ids(self):
        return [slot.id for slot in self]

    def __getattr__(self, name):
        if len(self) == 1:
            return getattr(self[0], name)
        raise AttributeError(name)


class FakeSlot:
    def __init__(self, slot_id, dataset="dataset-a", start="2026-11-06 08:27:18",
                 status="planned"):
        self.id = slot_id
        self.x_timefold_status = status
        self.x_timefold_dataset = dataset
        self.x_timefold_start = start
        self.x_timefold_end = ROW["x_timefold_end"]
        self.x_timefold_technician_id = SimpleNamespace(resource_id=SimpleNamespace(ids=[70]))
        self.x_timefold_travel_minutes = 11.45
        self.x_timefold_travel_km = 7.71
        self.x_timefold_travel_home_minutes = 0.0
        self.x_timefold_travel_home_km = 0.0
        self.writes = []

    def write(self, values):
        self.writes.append(dict(values))
        if "x_timefold_status" in values:
            self.x_timefold_status = values["x_timefold_status"]


class FakeModel:
    def __init__(self, slots, *, travel_fields=True, statuses=STATUSES):
        self.slots = slots
        self._fields = {"travel_time_in": object()} if travel_fields else {}
        self.statuses = statuses

    def fields_get(self, names):
        return {"x_timefold_status": {"selection": [(s, s.title()) for s in self.statuses]}}

    def search(self, domain, order=None, limit=None):
        found = [slot for slot in self.slots if self._matches(slot, domain)]
        if order:
            found.sort(key=lambda slot: (slot.x_timefold_start, slot.id))
        return Records(found[:limit] if limit else found)

    def search_count(self, domain):
        return len(self.search(domain))

    @staticmethod
    def _matches(slot, domain):
        for name, operator, value in domain:
            actual = getattr(slot, name)
            if operator == "=" and actual != value:
                return False
            if operator == "in" and actual not in value:
                return False
        return True


def _run(select, model, selected=()):
    """Run the server action code and return the notification that it sets."""
    scope = {"model": model, "records": Records(selected)}
    exec(accept_code(select, "Accepted"), scope)  # noqa: S102 - code from this package
    return scope["action"]["params"]


def test_accept_action_writes_schedule_then_travel_then_status():
    slot = FakeSlot(1)
    params = _run(SELECT_RECORDS, FakeModel([slot]), [slot])

    schedule, travel, status = slot.writes
    assert schedule[FLAG] is True
    assert schedule["resource_ids"] == [(6, 0, [70])]
    assert FLAG not in travel
    assert travel["travel_time_in"] == pytest.approx(11.45 / 60)
    assert not any(_shares_a_write(values) for values in slot.writes)
    assert status == {"x_timefold_status": "accepted"}
    assert "1 appointment(s)" in params["message"]
    assert params["type"] == "success"


def test_accept_action_without_the_field_service_app_writes_no_travel():
    slot = FakeSlot(1)
    _run(SELECT_RECORDS, FakeModel([slot], travel_fields=False), [slot])

    schedule, status = slot.writes
    assert FLAG not in schedule
    assert not TRAVEL & set(schedule)
    assert status == {"x_timefold_status": "accepted"}


def test_accept_action_ignores_selected_slots_without_an_open_proposal():
    open_slot, accepted_slot = FakeSlot(1), FakeSlot(2, status="accepted")
    _run(SELECT_RECORDS, FakeModel([open_slot, accepted_slot]), [open_slot, accepted_slot])

    assert open_slot.writes
    assert accepted_slot.writes == []


def test_accept_all_accepts_only_the_earliest_dataset():
    friday = [FakeSlot(1, "dataset-a", "2026-11-06 07:30:00"),
              FakeSlot(2, "dataset-a", "2026-11-06 09:00:00")]
    monday = [FakeSlot(3, "dataset-b", "2026-11-09 07:30:00")]
    params = _run(SELECT_EARLIEST_DATASET, FakeModel(friday + monday))

    assert all(slot.x_timefold_status == "accepted" for slot in friday)
    assert monday[0].writes == []
    assert "2 appointment(s)" in params["message"]
    assert "1 other proposal(s) are still open" in params["message"]


def test_accept_all_a_second_time_changes_nothing():
    slot = FakeSlot(1)
    model = FakeModel([slot])
    _run(SELECT_EARLIEST_DATASET, model)
    writes_after_first = list(slot.writes)

    params = _run(SELECT_EARLIEST_DATASET, model)
    assert slot.writes == writes_after_first
    assert params["type"] == "warning"
    assert "no open Timefold proposal" in params["message"]


def test_accept_action_clears_the_status_when_accepted_is_not_a_valid_value():
    slot = FakeSlot(1)
    _run(SELECT_RECORDS, FakeModel([slot], statuses=["planned", "unplanned"]), [slot])
    assert slot.writes[-1] == {"x_timefold_status": False}
