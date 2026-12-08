# Timefold for Odoo Field Service

This repository is a reference integration between the [Odoo Field Service](https://www.odoo.com/app/field-service) app and the [Timefold Platform](https://timefold.ai).
The Timefold Field Service Routing model assigns each appointment of a day to a technician, puts the visits in sequence, and sets the times.
The integration runs outside Odoo and uses the Odoo External API, so it also works with Odoo Online, where you can't install custom modules.

```bash
git clone https://github.com/TimefoldAI/odoo-field-service.git
cd odoo-field-service
cp .env.example .env        # fill in your Odoo and Timefold credentials
./timefold-fsm doctor       # checks the connection and shows the next steps
```

`doctor` reads your Odoo database and prints the commands that apply to it.

## Requirements

- Odoo 19 or later with the Field Service app.
  From Odoo 19, Field Service is built on Planning, and an appointment is a `planning.slot`.
  The integration was tested with Odoo Online 19.4 and 20.0.
- Access to the Odoo External API.
  The Odoo documentation states that this access is available on the Custom pricing plan only.
- A Timefold API key with access to the Field Service Routing model.
  You can start a [free trial](https://app.timefold.ai/free-trial).
- [uv](https://docs.astral.sh/uv/) or Docker to run the tool.

`./timefold-fsm` uses uv when it is installed, and Docker otherwise.
The `connect` command does not work in the Docker container, so use uv for it.

## How it works

```
Odoo planning.slot  ──►  Timefold Field Service Routing  ──►  x_timefold_* fields
   technicians              vehicles and shifts                  technician and time,
   appointments             visits                               position in the route,
   skills and roles         skills with levels                   travel
```

The tool reads one day from Odoo, sends it to Timefold as a dataset, and writes the solution back as a proposal.
The proposal is stored in custom `x_timefold_*` fields on each appointment.
The schedule fields of Odoo (`start_datetime`, `end_datetime`, `resource_ids`) change only when you accept a proposal.

| Command | Function |
|---|---|
| `doctor` | Check the connection and show the next steps. |
| `provision` | Add the custom fields to Odoo. |
| `seed` | Add a demo operation to an empty Odoo database. |
| `plan` | Plan the routes of one day. Add `--apply` to write the proposal to Odoo. |
| `accept` | Copy the proposals of one day into the schedule of Odoo. |
| `connect` | Open a tunnel, set up Odoo, and run the receiver. |
| `serve` | Run the webhook receiver. |
| `button` | Add the webhook action to Odoo. |
| `views` | Add the proposal, the buttons, and the menu to the Planning views. |
| `uninstall` | Remove the views, the actions, and the fields from Odoo. |

## Start with your own data

```bash
./timefold-fsm provision                       # add the x_timefold_* fields
./timefold-fsm plan --date 2026-09-02          # show a route plan, write nothing
./timefold-fsm plan --date 2026-09-02 --apply  # write the proposal to Odoo
./timefold-fsm accept --date 2026-09-02        # show what accepting would replace
./timefold-fsm accept --date 2026-09-02 --yes  # accept
```

## Start with demo data

`seed` adds a demo operation to an empty database: a skill type with six skills, working schedules, eight technicians with home bases, 30 customers with coordinates, and one day of unassigned appointments.
It stops when the database has employees or appointments that it did not add.

```bash
./timefold-fsm provision
./timefold-fsm seed
./timefold-fsm plan --date <the day that seed prints>
```

## Plan from inside Odoo

```bash
./timefold-fsm provision    # one time, if the x_timefold_* fields are not in Odoo
./timefold-fsm connect
```

`connect` needs the custom fields, and it stops when they are missing.
`connect` does these steps:

1. It opens a Cloudflare quick tunnel to get a public URL.
2. It adds a webhook action to Odoo that posts to that URL.
3. It adds the proposal columns, the buttons, and a menu to the Planning views.
4. It runs the receiver until you press Ctrl-C.

Planners then use these controls in Odoo:

- **Planning → Timefold → Send to Timefold**, or the **Send to Timefold** button above the Planning list.
  This sends the next day that has appointments.
- **Accept all proposals** above the Planning list.
  This accepts the open proposals of the earliest day that has open proposals.
- **Accept proposal** on the form of one appointment.

Odoo Studio is not necessary.
See [Plan from inside Odoo](docs/inside-odoo.md) for the details, and for a setup with a stable URL.

### Security of the receiver

- Each request to the receiver must carry a token.
  `connect` makes a new random token at each start, unless `TIMEFOLD_WEBHOOK_TOKEN` is set.
  `serve` does not start without `TIMEFOLD_WEBHOOK_TOKEN`.
- The webhook action of Odoo can't send a header, so the token is part of the URL that is stored in Odoo.
  Odoo users who can read server actions can read the token.
- The receiver listens on `127.0.0.1` by default.
- Cloudflare provides quick tunnels for tests.
  For production, run the receiver on a host with a stable URL.

## What the integration adds to Odoo

- 18 custom fields: 12 on `planning.slot` and six on `hr.employee`.
  All the names start with `x_timefold_`.
- Four server actions: the webhook action, "Send to Timefold", "Accept Timefold proposal", and "Accept all Timefold proposals".
- Three inherited views on `planning.slot`: list, form, and search.
- A "Timefold" menu in the Planning app.

To remove all of these:

```bash
./timefold-fsm uninstall          # shows what it removes
./timefold-fsm uninstall --yes    # removes it
```

`uninstall` deletes the custom fields with the data in them.
It does not change appointments, employees, or customers.
Records that `seed` added are normal Odoo records, and `uninstall` does not delete them.

## What the integration sends to Timefold

For the day that you plan, the dataset contains:

- for each appointment: the Odoo ID, the name of the appointment, the name of the customer, the coordinates of the customer, the duration, and the required skills
- for each technician: the Odoo ID, the coordinates of the home base, the working hours, the skills with levels, and the maximum number of visits

The dataset does not contain addresses, phone numbers, or email addresses.
See [How the mapping works](docs/mapping.md) for each field.

## Limits

- The tool plans one day in each dataset, and it sends the full day each time.
- An appointment has no customer time window.
  Each appointment that is not locked can be planned at any time in the working hours of the technician.
- Lunch breaks, priorities, and optional visits are not mapped.
- Accepting a proposal replaces the schedule of the appointment.
  The tool does not keep the earlier values.
- The tool uses the XML-RPC API of Odoo.
  Odoo deprecated XML-RPC in version 19 and plans to remove it in Odoo Online 21.1 and in Odoo 22.
  See the [Odoo documentation](https://www.odoo.com/documentation/19.0/developer/reference/external_rpc_api.html).

## Documentation

| Guide | Content |
|---|---|
| [Getting started](docs/getting-started.md) | The first steps, with your own data or with demo data. |
| [How the mapping works](docs/mapping.md) | Each Odoo field and its counterpart in the Timefold model. |
| [Architecture](docs/architecture.md) | Why the integration runs outside Odoo, and the modules. |
| [Plan from inside Odoo](docs/inside-odoo.md) | The webhook, the views, and the receiver. |
| [Troubleshooting](docs/troubleshooting.md) | Causes and corrections for common problems. |

## Tests

```bash
uv run pytest -q
```

The tests need no Odoo, no Timefold, and no credentials.

## Contributing

This repository does not accept external contributions.
See [CONTRIBUTING.md](CONTRIBUTING.md) for how to report a bug or ask for a change, and [SECURITY.md](SECURITY.md) for how to report a security problem.

## License

Apache 2.0. See [LICENSE](LICENSE).

Timefold is a trademark of Timefold BV.
Odoo is a trademark of Odoo S.A.
Cloudflare is a trademark of Cloudflare, Inc.
