"""The custom fields that this integration adds to Odoo.

Odoo Online does not accept custom modules, but it accepts custom fields: an
``ir.model.fields`` record with ``state='manual'`` and a name that starts with
``x_`` can be created through the External API.

A proposal from Timefold is written to these fields only. The schedule fields
of Odoo (``start_datetime``, ``end_datetime``, ``resource_ids``) change only
when a planner accepts the proposal.
"""

from __future__ import annotations

from dataclasses import dataclass, field

#: Values of ``planning.slot.x_timefold_status``.
STATUS_PLANNED = "planned"
STATUS_UNPLANNED = "unplanned"
STATUS_ACCEPTED = "accepted"


@dataclass(frozen=True)
class CustomField:
    model: str
    name: str
    label: str
    ttype: str
    help: str = ""
    relation: str | None = None
    selection: list[tuple[str, str]] = field(default_factory=list)

    @property
    def values(self) -> dict:
        """Return the ``ir.model.fields`` values that create this field."""
        values = {
            "name": self.name,
            "field_description": self.label,
            "ttype": self.ttype,
            "state": "manual",
            "help": self.help,
        }
        if self.relation:
            values["relation"] = self.relation
        if self.selection:
            values["selection_ids"] = [
                (0, 0, {"value": value, "name": label, "sequence": index * 10})
                for index, (value, label) in enumerate(self.selection)
            ]
        return values


#: The proposal for one field service appointment, and what the appointment requires.
SLOT_FIELDS = [
    CustomField("planning.slot", "x_timefold_technician_id", "Timefold technician",
                "many2one", relation="hr.employee",
                help="The technician that Timefold proposes for this appointment."),
    CustomField("planning.slot", "x_timefold_start", "Timefold start", "datetime",
                help="Proposed start of the service. Travel is not included."),
    CustomField("planning.slot", "x_timefold_end", "Timefold end", "datetime",
                help="Proposed end of the service."),
    CustomField("planning.slot", "x_timefold_sequence", "Timefold stop", "integer",
                help="Position of this appointment in the route of the technician."),
    CustomField("planning.slot", "x_timefold_travel_minutes", "Timefold travel (min)", "float",
                help="Travel time from the previous stop, as calculated by Timefold."),
    CustomField("planning.slot", "x_timefold_travel_km", "Timefold travel (km)", "float",
                help="Travel distance from the previous stop, as calculated by Timefold."),
    CustomField("planning.slot", "x_timefold_travel_home_minutes", "Timefold travel home (min)",
                "float",
                help="Travel time from this stop to the home base of the technician. "
                     "Set only on the last stop of a route."),
    CustomField("planning.slot", "x_timefold_travel_home_km", "Timefold travel home (km)", "float",
                help="Travel distance from this stop to the home base of the technician. "
                     "Set only on the last stop of a route."),
    CustomField("planning.slot", "x_timefold_required_skill_ids", "Required skills",
                "many2many", relation="hr.skill",
                help="The skills that a technician must have for this appointment. "
                     "If empty, any technician can take the appointment."),
    CustomField("planning.slot", "x_timefold_min_skill_level", "Minimum skill level", "integer",
                help="The minimum level for the required skills, from 1 to 3. "
                     "The values 0 and 1 both mean that the technician must have the skill."),
    CustomField("planning.slot", "x_timefold_status", "Timefold status", "selection",
                selection=[(STATUS_PLANNED, "Planned"),
                           (STATUS_UNPLANNED, "Could not be planned"),
                           (STATUS_ACCEPTED, "Accepted")],
                help="Planned: Timefold proposes a technician and a time. "
                     "Could not be planned: the appointment did not fit in the day. "
                     "Accepted: the proposal was copied into the schedule."),
    CustomField("planning.slot", "x_timefold_dataset", "Timefold dataset", "char",
                help="ID of the dataset on the Timefold Platform that produced this proposal."),
]

#: The home base and the working day of a technician.
#: A working schedule in Odoo gives the hours but not the start location.
EMPLOYEE_FIELDS = [
    CustomField("hr.employee", "x_timefold_is_technician", "Field technician", "boolean",
                help="Include this employee when Timefold plans field service routes."),
    CustomField("hr.employee", "x_timefold_home_latitude", "Home base latitude", "float",
                help="Latitude of the location where the technician starts and ends the day."),
    CustomField("hr.employee", "x_timefold_home_longitude", "Home base longitude", "float",
                help="Longitude of the location where the technician starts and ends the day."),
    CustomField("hr.employee", "x_timefold_shift_start", "Day starts at", "float",
                help="Local hour at which the technician can start the first visit. "
                     "For example, 8.0 is 08:00. If 0, the working schedule applies."),
    CustomField("hr.employee", "x_timefold_shift_end", "Day ends at", "float",
                help="Local hour at which the technician must be finished. "
                     "For example, 17.0 is 17:00."),
    CustomField("hr.employee", "x_timefold_max_visits", "Max visits per day", "integer",
                help="Maximum number of appointments in one route. If 0, there is no maximum."),
]

ALL_FIELDS = SLOT_FIELDS + EMPLOYEE_FIELDS
