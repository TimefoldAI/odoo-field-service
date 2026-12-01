# Troubleshooting

Start with `./timefold-fsm doctor`.
It checks the connection, the Field Service app, the data, and the custom fields.

## "command not found: timefold-fsm"

Use the script in the root of the checkout, with `./`:

```bash
./timefold-fsm doctor
```

The script uses [uv](https://docs.astral.sh/uv/) when it is installed, and Docker otherwise.
The command without `./` works only after `make install`.

To install uv:

```bash
curl -LsSf https://astral.sh/uv/install.sh | sh
```

## Connection

### "has no database with the name ..."

The database name is wrong.
On odoo.com it is usually the subdomain of the URL: for `https://acme.odoo.com` it is `acme`.

The error names the file that the value came from.
A value in `.env` has priority over a variable in your shell.
To see the variables in your shell, run `env | grep ODOO_`.

### "Odoo rejected the credentials"

Possible causes:

- **`ODOO_DB` is wrong.**
  The Odoo login page shows the database name when there is more than one database.
- **Two-factor authentication is on.**
  A password does not work then.
  Add an API key under **Preferences → Account Security → New API Key** and put it in `ODOO_PASSWORD`.
- **The user is a portal user.**
  The External API needs an internal user.

### The calls to Odoo Online fail with correct credentials

The Odoo documentation states that access to the External API is available on the Custom pricing plan only.
Make sure that your plan includes this access.

### "Could not reach ..."

Make sure that `ODOO_URL` has the scheme and no slash at the end.
For a self-hosted Odoo, make sure that a proxy does not block `/xmlrpc/2/common` and `/xmlrpc/2/object`.

### HTTP 429, or `seed` stops before the end

Odoo Online rate-limits the External API.
The tool waits and tries again, but a large database can still reach the limit.
Wait a minute and run the command again.
`provision` and `seed` continue where they stopped.

## Planning

### "No technician can be used"

Each employee was skipped, and the tool printed the reason for each.
The usual cause is missing coordinates.
Set **Home base latitude** and **Home base longitude** on the employee, or give the work address coordinates.

### "No appointment can be routed"

Possible causes:

- There are no `planning.slot` records that start on that day.
- No appointment has a customer with coordinates.

In Odoo, open a contact and use the geolocation action to set the coordinates.
You can also set `partner_latitude` and `partner_longitude` directly.

### The Gantt view shows appointments that overlap

First look at the `Overlap` field of the appointments in Odoo.
If it is 0 for each appointment, no technician is double-booked.
The cause is then how the Gantt view draws travel.

The Gantt view draws a travel bar before and after each appointment, from `travel_time_in` and `travel_time_out`.
Two conditions give wrong bars:

- **The technician has no work address of their own.**
  Odoo then calculates the first and the last travel of the day from the address of the company.
  Give each technician a work address.
  `seed` does this, and `doctor` reports the technicians who use the company address.
- **The proposal was copied into the schedule without its travel.**
  A change of `start_datetime` makes Odoo reset the travel fields and calculate them again.
  `accept` and the accept buttons write the planned travel.
  If you copy a proposal manually, also write the travel fields.

The Gantt view uses a grid of 15 minutes.
An appointment that ends at 09:02 and a travel bar that starts at 09:02 can fall in the same cell, and the Gantt view then draws one of them on a second row.
The tooltip shows the correct times, and `Overlap` stays 0.

### Timefold returns 401 or 403

- 401: `TIMEFOLD_API_KEY` is wrong or expired.
- 403: the key has no access to the Field Service Routing model.
  Add the model to the key under **Manage tenant → API Keys**.

### Some appointments are not planned

Look at the score.

- **Hard score 0, medium score less than 0.**
  The dataset is valid, but the day has too much work.
  The tool lists the appointments that are not planned and gives them the status `unplanned` in Odoo.
  Add a technician, make the working day longer, or move work to a different day.
- **Hard score less than 0.**
  A hard constraint is broken.
  Examples: an appointment that is longer than the working day of each technician, or a required skill level that no technician has.

### The travel distances are too short

The distances depend on the map configuration of the model on the Timefold Platform.
Without a map provider, Timefold calculates straight-line distances, which are shorter than road distances.
See the Timefold documentation for the map configuration.

## The receiver

### "TIMEFOLD_WEBHOOK_TOKEN is not set"

`serve` and `button --url` need a token.
Make one and put it in `.env`:

```bash
python3 -c 'import secrets; print(secrets.token_urlsafe(32))'
```

`connect` makes a token itself.

### "Could not listen on ..."

A different process uses the port.
It can be an earlier `connect`, or `docker compose --profile webhook up`.
Stop that process, or set a different `TIMEFOLD_WEBHOOK_PORT` in `.env`.

### "Send to Timefold" has no effect

The webhook action does not show an error in Odoo when the receiver can't be reached.
Do these checks:

```bash
./timefold-fsm button                    # the URL that Odoo uses
curl https://<host of that URL>/health   # is the receiver reachable?
```

Then look at the output of `connect` or `serve`.
Each request is in the log.

Possible causes:

- **The tunnel URL is old.**
  A quick tunnel gets a new URL at each start.
  Run `./timefold-fsm connect` again, or `./timefold-fsm button --url <new URL>`.
- **The token is different.**
  The receiver answers HTTP 401 and logs the request.
  Run `./timefold-fsm button --url <URL>` again with the token that the receiver uses.
- **The tunnel runs in Docker and can't reach the receiver.**
  Set `TIMEFOLD_WEBHOOK_HOST=0.0.0.0` in `.env`, or install `cloudflared`.

### The receiver answers "already running" or HTTP 429

- `already running`: the receiver plans that day now.
  Odoo sends one webhook for each selected record, and the receiver starts one dataset for the day.
- HTTP 429: the receiver plans four different days now.
  Send the day again when one of them is finished.

## Remove the integration from Odoo

```bash
./timefold-fsm uninstall          # shows what it removes
./timefold-fsm uninstall --yes
```

`uninstall` removes the menu, the view extensions, the server actions, and the custom fields with their data.
It does not change appointments, employees, or customers.
