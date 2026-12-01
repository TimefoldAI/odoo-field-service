# Architecture

## Why the integration runs outside Odoo

Odoo Online does not let you install custom modules.
A server action in Odoo also can't call the Timefold API and use the response:

- The code of a server action runs in a sandbox that does not permit `import`, so it has no HTTP client.
  The error is `forbidden opcode(s): IMPORT_NAME`.
- A server action of the type *Send Webhook Notification* can post to a URL.
  It sends `_model`, `_id`, and the fields that you select, and it does not read the response.
  It can't build a Timefold dataset of vehicles, shifts, and visits.
- Solving is asynchronous and takes minutes.

Odoo Online does permit custom fields.
A record in `ir.model.fields` with `state='manual'` and a name that starts with `x_` can be added through the External API.
These fields hold the proposal from Timefold.

For those reasons, the integration is an external tool that uses the External API, with custom fields for its data.

```
      ┌────────────────────────┐         ┌──────────────────┐
      │  Odoo                  │         │ Timefold         │
      │                        │         │ Platform         │
      │  planning.slot         │         │                  │
      │  hr.employee           │         │ Field Service    │
      │  res.partner           │         │ Routing model    │
      └───────┬────────────────┘         └────────┬─────────┘
              │  XML-RPC External API             │  REST
              │  read slots, write x_timefold_*   │
              │                                   │
        ┌─────┴───────────────────────────────────┴─────┐
        │           timefold-fsm                        │
        │  extract → payload → solve → read → apply     │
        └───────────────────────────────────────────────┘
```

## Requirements on the Odoo side

- The Odoo documentation states that access to the External API is available on the Custom pricing plan only.
- The tool uses the XML-RPC endpoints `/xmlrpc/2/common` and `/xmlrpc/2/object`.
  Odoo deprecated XML-RPC in version 19.
  The [Odoo documentation](https://www.odoo.com/documentation/19.0/developer/reference/external_rpc_api.html) schedules the removal for Odoo Online 21.1 and Odoo 22.
  The replacement is the JSON-2 API.
  The tool does not use the JSON-2 API.

## The modules

| Module | Function |
|---|---|
| `config.py` | Reads the configuration from the environment and from `.env`. |
| `odoo.py` | XML-RPC client. Tries again when Odoo rate-limits a call. |
| `timefold.py` | Client for the Field Service Routing model API. |
| `schema.py` | Declares the custom fields. |
| `provision.py` | Adds and removes the custom fields. |
| `diagnose.py` | Inspects an Odoo database for `doctor`. |
| `extract.py` | Reads technicians and appointments from Odoo. |
| `model.py` | Domain objects between the Odoo reader and the Timefold payload. |
| `payload.py` | Builds the Timefold dataset and reads the solution. |
| `apply.py` | Writes the proposal, and accepts a proposal. |
| `seed.py` | Adds a demo operation to an empty database. |
| `serve.py` | The webhook receiver. |
| `tunnel.py` | Opens a Cloudflare quick tunnel. |
| `button.py` | The webhook action in Odoo. |
| `views.py` | The view extensions, the server actions, and the menu in Odoo. |
| `cli.py` | The commands. |
| `timeutil.py` | Time conversions between Odoo, local time, and Timefold. |
| `console.py` | Terminal output. |

## Two triggers, one pipeline

The `plan` command and the webhook receiver use the same code to extract, solve, and apply.
The receiver adds two things:

- It answers the request at once and solves on a background thread, because Odoo does not wait for the response of a webhook.
- It reserves the day before it starts, because Odoo sends one webhook for each selected record.
  A second request for a day that is in progress starts no second dataset.

## Where the results go

`plan --apply` and the receiver write the proposal to the `x_timefold_*` fields only.
The schedule fields of Odoo change only when a planner accepts the proposal, with `accept` or with a button in Odoo.
