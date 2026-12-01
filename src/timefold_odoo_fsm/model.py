"""Domain objects between the Odoo data model and the Timefold data model.

The Odoo reader produces these objects and the Timefold payload builder
consumes them. A technician is an ``hr.employee`` and a job is a
``planning.slot``.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime


@dataclass
class Skill:
    name: str
    level: int = 1


@dataclass
class Technician:
    odoo_id: int
    name: str
    latitude: float
    longitude: float
    shift_start_hour: float
    shift_end_hour: float
    skills: list[Skill] = field(default_factory=list)
    max_visits: int = 0

    @property
    def ref(self) -> str:
        return f"tech-{self.odoo_id}"

    @property
    def location(self) -> list[float]:
        return [self.latitude, self.longitude]


@dataclass
class Job:
    odoo_id: int
    name: str
    customer: str
    latitude: float
    longitude: float
    duration_minutes: int
    window_start: datetime
    window_end: datetime
    role_id: int | None = None
    required_skills: list[Skill] = field(default_factory=list)
    pinned_technician_id: int | None = None
    #: True for a slot that is in progress or completed. The plan does not move it.
    locked: bool = False

    @property
    def ref(self) -> str:
        return f"slot-{self.odoo_id}"

    @property
    def location(self) -> list[float]:
        return [self.latitude, self.longitude]


@dataclass
class Stop:
    """One visit in a solved route."""
    job_odoo_id: int
    technician_odoo_id: int
    sequence: int
    arrival: datetime | None
    start: datetime | None
    end: datetime | None
    #: Travel from the previous stop to this stop.
    travel_minutes: float = 0.0
    travel_km: float = 0.0
    #: Travel from this stop to the home base. Set only on the last stop of a route.
    travel_home_minutes: float = 0.0
    travel_home_km: float = 0.0


@dataclass
class RoutePlan:
    date: str
    dataset_id: str | None = None
    score: str | None = None
    stops: list[Stop] = field(default_factory=list)
    unplanned_job_ids: list[int] = field(default_factory=list)
    kpis: dict = field(default_factory=dict)

    def by_technician(self) -> dict[int, list[Stop]]:
        routes: dict[int, list[Stop]] = {}
        for stop in sorted(self.stops, key=lambda s: (s.technician_odoo_id, s.sequence)):
            routes.setdefault(stop.technician_odoo_id, []).append(stop)
        return routes
