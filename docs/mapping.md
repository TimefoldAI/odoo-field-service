# How the mapping works

This guide lists each Odoo field that the integration reads, and its counterpart in the Timefold [Field Service Routing](https://docs.timefold.ai/field-service-routing/latest/) model.

## The terms

From Odoo 19, Field Service is the `planning_field_service` module, which is built on Planning.
An appointment is a `planning.slot`.

| Timefold | Odoo |
|---|---|
| `vehicle` | an `hr.employee` who is a field technician |
| `vehicleShift` | the working day of that technician |
| `visit` | a `planning.slot`: the appointment at a customer |
| `itinerary` | the route of a technician in the solution |

## What the integration reads from Odoo

### Technicians

```
hr.employee.x_timefold_is_technician   →  the employee is in the dataset
hr.employee.x_timefold_home_latitude   →  vehicleShift.startLocation
hr.employee.x_timefold_home_longitude     and vehicleShift.endLocation
hr.employee.x_timefold_shift_start     →  vehicleShift.minStartTime
hr.employee.x_timefold_shift_end       →  vehicleShift.maxEndTime
hr.employee.x_timefold_max_visits      →  vehicleShift.maxVisits
hr.employee.skill                      →  vehicleShift.skills[] with levels
hr.employee.planning_role_ids          →  vehicleShift.skills[] with level 1
```

Each value has a fallback:

- **Which employees are technicians.**
  If no employee has the *Field technician* flag, the tool uses all employees and reports that.
- **Home base.**
  The tool uses the home base fields first.
  If they are empty, it uses the coordinates of the work address (`address_id`), and then the coordinates of the work contact (`work_contact_id`).
  A technician without coordinates is skipped, and the tool reports the name.
- **Working hours.**
  The tool uses the shift fields first.
  If they are empty, it uses the earliest start and the latest end of the working schedule (`resource.calendar`).
  If there is no working schedule, it uses 08:00 to 17:00.

Give each technician a work address of their own, also when the home base fields are set.
Odoo calculates the first and the last travel of the day in the Gantt view from the work address.
An employee without a work address gets the address of the company.

### Skills

Odoo stores the progress of a skill as a number from 0 to 100, in `hr.employee.skill`.
Timefold uses a level.
The tool converts the progress into three levels:

| Odoo progress | Timefold level |
|---|---|
| 75 or more | 3 |
| 40 to 74 | 2 |
| less than 40 | 1 |

A visit that requires level 2 can go only to a technician with level 2 or 3.

Odoo has no standard field for the skills that an appointment requires.
The tool reads the requirement from two sources:

```
planning.slot.role_id                        →  visit.requiredSkills[] (level 1)
planning.slot.x_timefold_required_skill_ids  →  visit.requiredSkills[]
planning.slot.x_timefold_min_skill_level     →  minLevel of those skills
```

A planning role is sent to Timefold as a skill of level 1, on the technician and on the visit.
A database that uses planning roles gets skill matching without more configuration.
Use `x_timefold_required_skill_ids` when the level of the skill is important.

An appointment without a role and without required skills can go to any technician.
`doctor` reports how many appointments require a role or a skill.

### Appointments

```
planning.slot.partner_id            →  the customer
res.partner.partner_latitude        →  visit.location [latitude, longitude]
res.partner.partner_longitude
planning.slot.allocated_hours       →  visit.serviceDuration
planning.slot.start_datetime        →  the day of the appointment
planning.slot.state                 →  locked or not locked
planning.slot.resource_ids          →  the technician of a locked appointment
planning.slot.name, res.partner.name →  visit.name
```

An appointment without a customer, or with a customer without coordinates, is skipped.
The tool reports each skipped appointment.
If `allocated_hours` is 0, the duration is 60 minutes.

**The start and the end of a slot are not a time window.**
They are the current schedule.
An appointment that is not locked gets the full day as its time window, so the model can plan it at any time in the working hours of the technician.
The integration does not map customer time windows.

**An appointment that is in progress or completed is locked.**
The states are `3_in_progress` and `4_completed`.
A locked appointment keeps its time: its time window is its current start and end.
It also keeps its technician: the visit has `requiredVehicles` with that technician.
The other visits are planned around it.

A locked visit is sent without required skills.
The technician on site is a fact.
If that technician does not have a required skill, the pin and the skill requirement conflict, and the model can't assign the visit.

`resource_ids` contains resource IDs, not employee IDs.
The two ID sequences are independent.
The tool converts a resource ID into an employee ID through `hr.employee.resource_id`.

## What the integration writes to Odoo

The proposal goes to custom fields on `planning.slot`:

```
technician                  →  x_timefold_technician_id
start and end               →  x_timefold_start, x_timefold_end
position in the route       →  x_timefold_sequence
travel from the             →  x_timefold_travel_minutes
previous stop                  x_timefold_travel_km
travel to the home base     →  x_timefold_travel_home_minutes
(last stop only)               x_timefold_travel_home_km
status                      →  x_timefold_status
Timefold dataset ID         →  x_timefold_dataset
```

The status is `planned`, `unplanned`, or `accepted`.
`start_datetime`, `end_datetime`, and `resource_ids` do not change when the proposal is written.

When a new proposal is written for a day, an open proposal on an appointment of that day that is not in the new plan is cleared.

### Travel is stored on one side

Timefold reports the travel to each visit as travel from the previous standstill.
It reports the travel from the last visit to the end location on the shift.
The tool stores the first as `x_timefold_travel_minutes` on each stop, and the second as `x_timefold_travel_home_minutes` on the last stop.

The Gantt view of Odoo draws `travel_time_in` before an appointment and `travel_time_out` after it.
If both sides held the travel between two appointments, each travel would show two times, and the two bars would overlap.
The Gantt view puts appointments that overlap on separate rows.

`x_timefold_travel_minutes` is rounded down to two decimal places.
A value that is rounded up makes the travel bar longer than the gap before the appointment, and the bar then overlaps the previous appointment.

## What accepting does

Accepting copies the proposal into the schedule fields of Odoo.
You can accept with `./timefold-fsm accept`, or with the buttons that `views` adds to Odoo.
Each of them does these writes for an appointment with the status `planned`:

1. `start_datetime`, `end_datetime`, `resource_ids`, and `travel_times_up_to_date = True`
2. `travel_time_in`, `travel_time_out`, `travel_distance_in`, `travel_distance_out`
3. `x_timefold_status = accepted`

The travel is a separate write.
A change of `start_datetime` makes Odoo reset the travel fields and calculate them again from the work address of the technician.
On Odoo 20, a write that sets `travel_times_up_to_date` also sets the four travel fields to 0, so the flag is not in the travel write.

The travel fields exist only with the Field Service app.
Without them, the second write is skipped.

Accepting replaces the earlier values.
The tool does not keep them.

## What is not mapped

The Field Service Routing model supports more than this integration uses:

- customer time windows
- lunch breaks
- priorities and optional visits
- planning windows of more than one day
- real-time planning, which changes an existing dataset
