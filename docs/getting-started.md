# Getting started

## Before you start

You need:

- [uv](https://docs.astral.sh/uv/) or Docker
- an Odoo 19 or later database with the Field Service app, and access to the External API
- a Timefold API key from the [free trial](https://app.timefold.ai/free-trial)

Each command in this guide uses `./timefold-fsm`, the script in the root of the checkout.
The script uses uv when it is installed, and Docker otherwise.
To get `timefold-fsm` on your PATH, run `make install`.

## 1. Configure

```bash
cp .env.example .env
```

Fill in these entries:

```
ODOO_URL=https://your-company.odoo.com
ODOO_DB=your-company
ODOO_USER=you@example.com
ODOO_PASSWORD=
TIMEFOLD_API_KEY=
```

- `ODOO_DB` is the name of the database.
  On odoo.com it is usually the subdomain of the URL.
- `ODOO_PASSWORD` is an API key or your password.
  To add an API key in Odoo, go to **Preferences → Account Security → New API Key**.
  With two-factor authentication, only an API key works.

A value in `.env` has priority over a variable with the same name in your shell.
Write a comment on its own line.
A `#` after a value is part of the value.

## 2. Check the connection

```bash
./timefold-fsm doctor
```

`doctor` shows the Odoo version, the state of the Field Service app, the number of employees and appointments, and the number of customers with coordinates.
It then prints the commands for your database.

## 3a. Plan your own data

```bash
./timefold-fsm provision                       # add the x_timefold_* fields
./timefold-fsm plan --date 2026-09-02          # show a route plan, write nothing
```

`plan` prints the proposed routes.
Without `--apply`, it writes nothing to Odoo.

```bash
./timefold-fsm plan --date 2026-09-02 --apply  # write the proposal to Odoo
```

Each appointment now has the proposal in its `x_timefold_*` fields: the technician, the start, the end, the position in the route, and the travel.
The schedule did not change.
To see the proposal in Odoo, run `./timefold-fsm views`, which adds the fields to the Planning views.

To accept the proposal:

```bash
./timefold-fsm accept --date 2026-09-02          # shows what it would replace
./timefold-fsm accept --date 2026-09-02 --yes    # replaces the schedule
```

Without `--date`, `accept` uses the earliest day that has open proposals.
After you accept, the status of each appointment is `accepted`, so the same proposal is not applied a second time.

## 3b. Plan demo data

```bash
./timefold-fsm provision
./timefold-fsm seed
```

`seed` adds:

- a skill type with six skills and three levels
- working schedules
- eight technicians with home bases around Amsterdam
- 30 customers with coordinates
- 30 unassigned appointments on the next weekday

`seed` stops when the database has employees or appointments that it did not add.
The `--force` option overrides this check.

Then plan the day that `seed` printed:

```bash
./timefold-fsm plan --date <the day that seed printed>
```

## 4. Read the result

Example output:

```
Sanne Bakker  4 appointment(s), 27 km
     1. 08:10  Oosterpark Day Clinic            (4 km)
     2. 09:26  Landsmeer Community Clinic       (12 km)
   ...

Totals
  travel 256 km   technicians used 8   unassigned 0
```

The heading of the output shows the score, for example `0hard/0medium/-22737soft`.

- A hard score of 0 means that no hard constraint is broken.
- A medium score of 0 means that each appointment is planned.
- The soft score is the result of the optimization of travel time and the other soft constraints.

If the medium score is not 0, some appointments did not fit in the day.
The output lists them, and `--apply` gives them the status `unplanned` in Odoo.

## 5. Plan from inside Odoo

```bash
./timefold-fsm connect
```

`connect` needs the custom fields that `provision` adds in step 3.
`connect` opens a public tunnel, adds the webhook action, the views, and the menu to Odoo, and runs the receiver until you press Ctrl-C.
See [Plan from inside Odoo](inside-odoo.md).

## Remove the integration from Odoo

```bash
./timefold-fsm uninstall          # shows what it removes
./timefold-fsm uninstall --yes    # removes the views, the actions, and the fields
```

`uninstall` deletes the custom fields with the data in them.
It does not delete the records that `seed` added.
They are normal Odoo records, and you can delete them in Odoo.
