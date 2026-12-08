# Plan from inside Odoo

With this setup, planners send a day to Timefold and accept the proposal in the Planning app of Odoo.

```bash
./timefold-fsm provision    # one time, if the x_timefold_* fields are not in Odoo
./timefold-fsm connect
```

`connect` and `views` need the custom fields.
They stop with the message `The custom fields are missing` when the fields are not in Odoo.

`connect` opens a public tunnel, points Odoo at its URL, adds the proposal to the Planning views, and runs the receiver until you stop it.
Odoo Studio is not necessary: the tool adds inherited views through the External API.

## What Odoo can do

A server action of the type *Send Webhook Notification* posts a small JSON payload to a URL.
Odoo can't call the Timefold API itself:

- The code of a server action runs in a sandbox that does not permit `import`, so it has no HTTP client.
  The error is `forbidden opcode(s): IMPORT_NAME`.
- The webhook action sends `_model`, `_id`, and the fields that you select.
  It does not read the response, so it can't build a Timefold dataset.
- Solving is asynchronous and takes minutes.

For that reason, Odoo sends the trigger and the receiver does the work.

## What `connect` does

`connect` does three things, and then it runs the receiver.
The second and the third are also separate commands.

### 1. A public URL

Odoo must reach the receiver.
A Cloudflare quick tunnel gives the receiver a public HTTPS URL without a Cloudflare account.
`connect` starts the tunnel and reads the URL from its output.
It uses `cloudflared` when it is installed, and the `cloudflare/cloudflared` image through Docker otherwise.

The URL changes at each start, so `connect` updates the URL in Odoo at each start.

Cloudflare provides quick tunnels for tests.
For production, see [A stable URL](#a-stable-url).

### 2. The trigger in Odoo

```bash
./timefold-fsm button --url https://receiver.example.com   # connect does this
./timefold-fsm button                                      # show the current URL
./timefold-fsm button --remove
```

`button` adds a webhook action to Odoo.
The action posts to `<URL>/timefold/plan?token=<token>`.
`button --url` needs `TIMEFOLD_WEBHOOK_TOKEN` in `.env`.

Planners do not use the webhook action directly.
A webhook action runs only for the records that it gets, so it does nothing when no record is selected.
`views` adds a second action, **Send to Timefold**, which finds the next day that has appointments and runs the webhook action for that day.

### 3. The proposal in the Planning views

```bash
./timefold-fsm views             # connect does this
./timefold-fsm views --remove
```

`views` adds these items through the External API:

- **Planning → Timefold → Send to Timefold** in the menu bar.
  Planning opens on the Gantt view, and a view record can't add a button to the toolbar of that view.
  The menu is available in each view.
- **Above the Planning list**, two buttons: **Send to Timefold** and **Accept all proposals**.
  The buttons show when no record is selected.
  Each button asks for confirmation.
- **In the Planning list**, optional columns: the proposed technician, the start, the stop number, the travel, and the status.
- **On the Planning form**, a *Timefold proposal* section and an **Accept proposal** button.
  The button shows only when the appointment has an open proposal.
- **In the search panel**, the filters *Timefold proposed*, *Timefold accepted*, and *Timefold could not place*, and a grouping by proposed technician.
- **In the action menu** of the Planning views, *Send to Timefold* and *Accept Timefold proposal*.

## How planners use it

1. Select **Planning → Timefold → Send to Timefold**, or the **Send to Timefold** button above the list.
   Timefold plans the next day that has appointments.
   It plans all the appointments of that day, not only the selected ones.
2. After one to two minutes, the proposal shows in the Timefold columns.
   The schedule did not change.
3. To accept, use **Accept all proposals** above the list, or **Accept proposal** on one appointment.

## How accepting works

There are three ways to accept in Odoo:

| Control | What it accepts | Confirmation |
|---|---|---|
| **Accept all proposals** above the list | The open proposals of one Timefold dataset: the dataset with the earliest proposed start. One dataset holds the plan of one day. | Yes |
| **Accept proposal** on the form | The proposal of that appointment. | Yes |
| **Accept Timefold proposal** in the action menu | The open proposals of the selected appointments. | No |

Each of them runs a server action with Python code.
You can read the code in Odoo under **Settings → Technical → Server Actions**.
The code replaces `start_datetime`, `end_datetime`, and `resource_ids` with the proposal, writes the planned travel, and sets the status to `accepted`.
See [What accepting does](mapping.md#what-accepting-does).

An accepted proposal is not applied a second time.
Accepting replaces the earlier schedule of the appointment, and the tool does not keep the earlier values.

The menu has no item for accepting.
A menu item can't ask for confirmation, and accepting replaces the schedule.

## Requests for the same day

Odoo sends one webhook for each selected record.
The receiver reserves the day at the first request.
It answers `already running` to more requests for that day, and it starts no second dataset.
The receiver plans a maximum of four different days at the same time.
It answers HTTP 429 to a request for a fifth day.

## Security

- **Token.**
  Each request to `/timefold/plan` must carry the token, as the `token` query parameter, in the `X-Timefold-Token` header, or as a bearer token.
  `connect` makes a new random token at each start, unless `TIMEFOLD_WEBHOOK_TOKEN` is set.
  `serve` and `button --url` stop with an error when no token is set.
- **Where the token is stored.**
  The webhook action of Odoo can't send a header, so the token is part of the URL that is stored in the action.
  Odoo users who can read server actions can read the token.
  The tool does not print the token and does not write it to its log.
- **Listen address.**
  The receiver listens on `127.0.0.1` by default.
  Set `TIMEFOLD_WEBHOOK_HOST` to change that.
  The Docker image sets it to `0.0.0.0`, so that the tunnel container in the same Docker network can reach the receiver.
- **What a request can do.**
  A request with a valid token starts the planning of one day and writes a proposal.
  It can't accept a proposal.

## A stable URL

For production, run the receiver on a host with a URL that does not change:

1. Set `TIMEFOLD_WEBHOOK_TOKEN` in `.env`.
2. Run `./timefold-fsm serve`, or the `receiver` service of `docker-compose.yml`, behind an HTTPS endpoint of your choice.
   For example, use a reverse proxy, a Cloudflare named tunnel, or Tailscale Funnel.
3. Run `./timefold-fsm button --url https://<your host>` and `./timefold-fsm views` one time.

## Change the views with Studio

The commands do not need Odoo Studio.
`views` adds normal inherited views, and changes that you make with Studio are stored as separate view records.
With Studio you can, for example, move the *Timefold proposal* section on the form, or add the proposal fields to other views.

## Check the receiver

```bash
curl https://<your URL>/health
# {"status": "ok"}

curl -X POST https://<your URL>/timefold/plan \
  -H 'Content-Type: application/json' \
  -H 'X-Timefold-Token: <your token>' \
  -d '{"date": "2026-09-02"}'
# {"status": "accepted", "date": "2026-09-02"}
```

The second command starts the planning of that day and writes a proposal to Odoo.
