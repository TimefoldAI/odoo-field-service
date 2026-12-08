"""Command line entry point."""

from __future__ import annotations

import argparse
import dataclasses
import logging
import secrets
import signal
import sys
from datetime import date, datetime, timezone

from . import __version__, console
from .config import Config, ConfigError, load_config
from .odoo import Odoo, OdooError

SLOT_MODEL = "planning.slot"


def _date(value: str) -> date:
    """Parse a --date argument."""
    try:
        return datetime.strptime(value, "%Y-%m-%d").date()
    except ValueError:
        raise argparse.ArgumentTypeError(
            f"{value!r} is not a date. Use the format YYYY-MM-DD."
        ) from None


def _connect(args, *, require_timefold: bool = False) -> tuple[Config, Odoo]:
    config = load_config(
        require_timefold=require_timefold,
        dotenv=args.env_file or ".env",
        dotenv_required=args.env_file is not None,
    )
    return config, Odoo(config.odoo)


def _fields_missing(odoo: Odoo) -> bool:
    """Report an error when the custom fields are not in Odoo."""
    from .provision import missing_fields

    if missing_fields(odoo):
        console.error("The custom fields are missing. Run 'timefold-fsm provision' first.")
        return True
    return False


# ----------------------------------------------------------------------
# doctor
# ----------------------------------------------------------------------
def cmd_doctor(args) -> int:
    from .diagnose import diagnose, next_steps

    config, odoo = _connect(args)
    console.heading(f"Odoo at {config.odoo.url}")
    result = diagnose(odoo, has_timefold_key=config.has_timefold)
    for check in result.checks:
        console.check_line(check.status, check.name, check.detail)
        if check.fix and check.status != "ok":
            console.advice(check.fix)

    console.heading("State of this database")
    if result.path == "empty":
        print("  The Field Service app is installed and has no data.")
        print("  'seed' can add a demo operation.")
    elif result.path == "existing":
        print(f"  {result.technicians} employee(s) and {result.slots_total} appointment(s).")
        print("  The tool writes proposals to separate x_timefold_* fields.")
        print("  The schedule changes only when you accept a proposal.")
    else:
        print("  Correct the failed checks, then run doctor again.")

    steps = next_steps(result, has_timefold_key=config.has_timefold)
    if steps:
        console.heading("Next")
        for step in steps:
            print(f"  {step}")
    print()
    return 1 if result.failed else 0


# ----------------------------------------------------------------------
# provision
# ----------------------------------------------------------------------
def cmd_provision(args) -> int:
    from .provision import missing_fields, missing_selection_values, provision, remove
    from .schema import ALL_FIELDS

    _, odoo = _connect(args)
    if args.remove:
        removed = remove(odoo)
        console.heading("Removed")
        for name in removed:
            print(f"  {name}")
        if not removed:
            print("  No x_timefold_* fields exist.")
        return 0

    pending = missing_fields(odoo)
    pending_values = missing_selection_values(odoo)
    if not pending and not pending_values:
        console.heading("Already provisioned")
        print(f"  All {len(ALL_FIELDS)} custom fields are present.")
        return 0

    console.heading("Custom fields to add to Odoo")
    for spec in pending:
        print(f"  {spec.model}.{spec.name:<32} {spec.label}")
    for spec, _field_id, value, label, _sequence in pending_values:
        print(f"  {spec.model}.{spec.name:<32} new value: {value} ({label})")
    if args.dry_run:
        print("\n  Dry run: nothing was written.")
        return 0
    created = provision(odoo)
    print(f"\n  Added {len(created)} item(s). To remove the fields: timefold-fsm provision --remove")
    return 0


# ----------------------------------------------------------------------
# seed
# ----------------------------------------------------------------------
def cmd_seed(args) -> int:
    from .seed import SeedRefused, seed
    from .timeutil import tz

    config, odoo = _connect(args)
    if _fields_missing(odoo):
        return 2

    console.heading("Adding a demo field service operation")
    try:
        summary = seed(odoo, day=args.date, zone=tz(config.timezone), force=args.force)
    except SeedRefused as exc:
        console.error(str(exc))
        return 2

    for key in ("skills", "calendars", "technicians", "customers", "appointments"):
        print(f"  {key:<14} {summary.get(key, 0)}")
    print(f"\n  Service day: {summary['day']}")
    print(f"  Next: timefold-fsm plan --date {summary['day']}")
    return 0


# ----------------------------------------------------------------------
# plan
# ----------------------------------------------------------------------
def cmd_plan(args) -> int:
    from .apply import apply_plan
    from .extract import extract
    from .payload import build_payload, read_solution
    from .timefold import SOLVED, Timefold, TimefoldError
    from .timeutil import local_date, tz

    config, odoo = _connect(args, require_timefold=True)
    zone = tz(config.timezone)
    day = args.date or local_date(datetime.now(timezone.utc), zone)

    console.heading(f"Reading {day.isoformat()} from Odoo")
    data = extract(odoo, day, zone)
    print(f"  {len(data.technicians)} technician(s), {len(data.jobs)} appointment(s)")
    for note in data.skipped:
        console.advice(note)
    if not data.technicians:
        console.error("No technician can be used. See the notes above.")
        return 1
    if not data.jobs:
        console.error(f"No appointment on {day.isoformat()} can be routed.")
        return 1

    payload = build_payload(data, day, config, zone)
    if args.dump_payload:
        import json
        print(json.dumps(payload, indent=2))
        return 0

    timefold = Timefold(config.timefold)
    console.heading("Solving with Timefold")
    metadata = timefold.submit(payload)
    dataset_id = metadata.get("id")
    print(f"  dataset {dataset_id}")

    def show(status, score):
        print(f"  {status}{'  ' + score if score else ''}")

    try:
        final = timefold.wait_for(dataset_id, on_status=show, timeout_seconds=args.timeout)
    except TimefoldError as exc:
        console.error(str(exc))
        return 1

    if final.get("solverStatus") not in SOLVED:
        console.error(f"Solving ended as {final.get('solverStatus')}: "
                      f"{final.get('failureMessage') or 'see the Timefold Platform'}")
        return 1

    plan = read_solution(
        timefold.solution(dataset_id), day.isoformat(),
        job_ids={job.odoo_id for job in data.jobs},
        technician_ids={technician.odoo_id for technician in data.technicians},
    )
    plan.dataset_id = dataset_id
    _print_plan(plan, data, zone)

    if not args.apply:
        console.heading("Nothing written")
        print("  This was a preview. Add --apply to write the proposal to the")
        print("  x_timefold_* fields of the appointments.")
        return 0

    summary = apply_plan(odoo, plan, zone)
    console.heading("Written to Odoo")
    print(f"  {summary['planned']} appointment(s) planned, {summary['unplanned']} not planned.")
    print("  The proposal is in the x_timefold_* fields. The schedule did not change.")
    return 0


def _print_plan(plan, data, zone) -> None:
    names = {t.odoo_id: t.name for t in data.technicians}
    jobs = {j.odoo_id: j for j in data.jobs}
    console.heading(f"Proposed routes  ({plan.score or 'no score'})")
    for technician_id, stops in plan.by_technician().items():
        km = sum(s.travel_km for s in stops)
        print(f"\n  {names.get(technician_id, technician_id)}  "
              f"{len(stops)} appointment(s), {km:.0f} km")
        for stop in stops:
            job = jobs.get(stop.job_odoo_id)
            # Times are shown in the configured time zone, not in the zone of the machine.
            when = stop.start.astimezone(zone).strftime("%H:%M") if stop.start else "  ?  "
            print(f"    {stop.sequence:>2}. {when}  {job.customer if job else stop.job_odoo_id:<32} "
                  f"({stop.travel_km:.0f} km)")
    if plan.unplanned_job_ids:
        print(f"\n  Not planned ({len(plan.unplanned_job_ids)}):")
        for job_id in plan.unplanned_job_ids:
            job = jobs.get(job_id)
            print(f"    {job.name if job else job_id} at {job.customer if job else '?'}")
    kpis = plan.kpis or {}
    if kpis:
        console.heading("Totals")
        print(f"  travel {(kpis.get('totalTravelDistanceMeters') or 0)/1000:.0f} km   "
              f"technicians used {kpis.get('totalActivatedVehicles', '?')}   "
              f"unassigned {kpis.get('totalUnassignedVisits', 0)}")


# ----------------------------------------------------------------------
# accept
# ----------------------------------------------------------------------
def cmd_accept(args) -> int:
    """Copy the open proposals of one day into the schedule fields of Odoo."""
    from .apply import promote
    from .schema import STATUS_PLANNED
    from .timeutil import day_bounds, from_odoo, local_date, to_odoo, tz

    config, odoo = _connect(args)
    zone = tz(config.timezone)
    open_proposals = [["x_timefold_status", "=", STATUS_PLANNED]]

    if args.date:
        day = args.date
        day_start, day_end = day_bounds(day, zone)
        domain = open_proposals + [
            ["x_timefold_start", ">=", to_odoo(day_start)],
            ["x_timefold_start", "<", to_odoo(day_end)],
        ]
        scope = day.isoformat()
    else:
        # Without a date: the dataset with the earliest proposed start. One
        # dataset holds the plan of one day.
        first = odoo.search_read(
            SLOT_MODEL, open_proposals, ["x_timefold_dataset", "x_timefold_start"],
            order="x_timefold_start, id", limit=1,
        )
        if not first:
            console.heading("Nothing to accept")
            print("  No appointment has an open Timefold proposal.")
            return 0
        dataset = first[0].get("x_timefold_dataset") or False
        domain = open_proposals + [["x_timefold_dataset", "=", dataset]]
        start = from_odoo(first[0].get("x_timefold_start"))
        scope = local_date(start, zone).isoformat() if start else "the earliest dataset"

    rows = odoo.search_read(SLOT_MODEL, domain, ["id", "partner_id"])
    if not rows:
        console.heading("Nothing to accept")
        print(f"  No appointment has an open Timefold proposal for {scope}.")
        return 0

    console.heading(f"{len(rows)} open proposal(s) for {scope}")
    if not args.yes:
        print("  Accepting replaces the start time, the end time, and the technician of:")
        for row in rows[:10]:
            print(f"    {(row['partner_id'] or [0, '?'])[1]}")
        if len(rows) > 10:
            print(f"    ... and {len(rows) - 10} more")
        print("\n  Run the command again with --yes to accept.")
        return 0

    promoted = promote(odoo, [row["id"] for row in rows])
    print(f"  {promoted} appointment(s) now follow the Timefold plan.")
    remaining = odoo.search_count(SLOT_MODEL, open_proposals)
    if remaining:
        print(f"  {remaining} proposal(s) for other days are still open.")
    return 0


# ----------------------------------------------------------------------
# serve
# ----------------------------------------------------------------------
def cmd_serve(args) -> int:
    from .serve import serve

    logging.getLogger("timefold_odoo_fsm").setLevel(
        logging.DEBUG if args.verbose else logging.INFO
    )
    config, _ = _connect(args, require_timefold=True)
    console.heading("Timefold webhook receiver")
    serve(config)
    return 0


# ----------------------------------------------------------------------
# button
# ----------------------------------------------------------------------
def cmd_button(args) -> int:
    from .button import ACTION_NAME, find, install, mask_token, remove
    from .serve import require_token

    config, odoo = _connect(args)
    if args.remove:
        count = remove(odoo)
        console.heading("Removed" if count else "Nothing to remove")
        print(f"  {count} action(s) deleted." if count else f"  No {ACTION_NAME!r} action exists.")
        return 0

    if not args.url:
        actions = find(odoo)
        console.heading("Send to Timefold")
        if actions:
            print(f"  installed, URL: {mask_token(actions[0]['webhook_url'])}")
        else:
            print("  not installed")
            print("\n  To install it, give the public URL of your receiver:")
            print("    timefold-fsm button --url https://receiver.example.com")
        return 0

    require_token(config)
    result = install(odoo, args.url, config.webhook_token)
    console.heading("Installed" if result["created"] else "Updated")
    print(f"  {ACTION_NAME} -> {mask_token(result['url'])}")
    print("\n  Run 'timefold-fsm views' to add the menu and the buttons that use this action.")
    return 0


# ----------------------------------------------------------------------
# connect
# ----------------------------------------------------------------------
def cmd_connect(args) -> int:
    """Open a tunnel, set up Odoo, and run the receiver until interrupted."""
    from .button import install as install_button
    from .button import mask_token
    from .serve import bind, run
    from .tunnel import TunnelError, start
    from .views import install as install_views

    logging.getLogger("timefold_odoo_fsm").setLevel(
        logging.DEBUG if args.verbose else logging.INFO
    )
    config, odoo = _connect(args, require_timefold=True)
    # Without a configured token, each start gets a new random token.
    config = dataclasses.replace(
        config, webhook_token=config.webhook_token or secrets.token_urlsafe(32),
    )

    # SIGTERM and SIGHUP stop the command in the same way as Ctrl-C, so that
    # the tunnel is always closed.
    def _stop(signum, _frame):
        raise KeyboardInterrupt

    for sig in (signal.SIGTERM, getattr(signal, "SIGHUP", None)):
        if sig is None:
            continue
        try:
            signal.signal(sig, _stop)
        except (ValueError, OSError):
            pass  # not possible outside the main thread

    # Check the Odoo credentials and the custom fields before the tunnel opens.
    # The views and the proposal use the custom fields.
    console.heading("Checking Odoo")
    print(f"  logged in as {odoo.user_name()} at {config.odoo.url}")
    if _fields_missing(odoo):
        return 2

    # Open the port first. If it is in use, the command stops before it
    # changes the URL in Odoo.
    server = bind(config)
    try:
        console.heading("Opening a public tunnel")
        try:
            tunnel = start(config.webhook_port)
        except TunnelError as exc:
            console.error(str(exc))
            return 1
        print(f"  {tunnel.url}")

        try:
            console.heading("Setting up Odoo")
            result = install_button(odoo, tunnel.url, config.webhook_token)
            print(f"  Send to Timefold -> {mask_token(result['url'])}")

            if not args.no_views:
                views = install_views(odoo)
                if views["views"]:
                    print(f"  Planning views    {', '.join(views['views'])} updated")

            console.heading("Ready")
            print("  In Odoo: Planning -> Timefold -> Send to Timefold,")
            print("  or the 'Send to Timefold' button above the Planning list.")
            print("  Keep this command running. Press Ctrl-C to stop.")
            print()
            run(server)
        finally:
            tunnel.stop()
            console.heading("Tunnel closed")
            print("  The URL does not work now, so 'Send to Timefold' in Odoo has no effect.")
            print("  Run 'timefold-fsm connect' again for a new URL, or")
            print("  'timefold-fsm uninstall' to remove the integration from Odoo.")
    finally:
        server.server_close()
    return 0


# ----------------------------------------------------------------------
# views
# ----------------------------------------------------------------------
def cmd_views(args) -> int:
    from .views import install, remove

    _, odoo = _connect(args)
    if args.remove:
        result = remove(odoo)
        console.heading("Removed")
        print(f"  {result['views']} view extension(s), {result['actions']} action(s), "
              f"{result['menus']} menu item(s).")
        return 0

    # The views show the custom fields.
    if _fields_missing(odoo):
        return 2

    result = install(odoo)
    console.heading("Installed in Odoo")
    print("  Planning list     proposal columns, 'Send to Timefold', 'Accept all proposals'")
    print("  Planning form     the proposal of the appointment, 'Accept proposal'")
    print("  Search panel      filters for proposed, accepted, and not planned")
    if result["menus"]:
        print(f"  Planning menu     Timefold -> {', '.join(result['menus'])}")
    print(f"  views updated     {', '.join(result['views'])}")
    if not result["send_action"]:
        console.advice("The webhook action does not exist, so 'Send to Timefold' was not added.\n"
                       "Run: timefold-fsm button --url <URL of your receiver>\n"
                       "Then run: timefold-fsm views")
    print("\n  To remove these records: timefold-fsm views --remove")
    return 0


# ----------------------------------------------------------------------
# uninstall
# ----------------------------------------------------------------------
def cmd_uninstall(args) -> int:
    """Remove all that this integration added to Odoo."""
    from .button import remove as remove_button
    from .provision import remove as remove_fields
    from .views import remove as remove_views

    _, odoo = _connect(args)
    if not args.yes:
        console.heading("This removes the integration from Odoo")
        print("  - the Timefold menu, the view extensions, and the server actions")
        print("  - the webhook action")
        print("  - all x_timefold_* fields and the data in them")
        print("  Appointments, employees, and customers stay as they are.")
        print("\n  Run the command again with --yes to continue.")
        return 0

    # The views use the fields, and the menu uses the actions, so this sequence is necessary.
    views = remove_views(odoo)
    webhook_actions = remove_button(odoo)
    fields = remove_fields(odoo)
    console.heading("Removed")
    print(f"  {views['menus']} menu item(s), {views['views']} view extension(s), "
          f"{views['actions'] + webhook_actions} action(s), {len(fields)} field(s).")
    return 0


# ----------------------------------------------------------------------
# argument parsing
# ----------------------------------------------------------------------
def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="timefold-fsm",
        description="Optimize Odoo Field Service routes with the Timefold Platform.",
    )
    parser.add_argument("--version", action="version", version=f"%(prog)s {__version__}")
    parser.add_argument("--env-file", default=None, help="path to the .env file (default: .env)")
    parser.add_argument("-v", "--verbose", action="store_true", help="show more log output")
    sub = parser.add_subparsers(dest="command", required=True)

    doctor = sub.add_parser("doctor", help="check the connection and show the next steps")
    doctor.set_defaults(func=cmd_doctor)

    provision = sub.add_parser("provision", help="add the custom fields to Odoo")
    provision.add_argument("--dry-run", action="store_true", help="show what would be added")
    provision.add_argument("--remove", action="store_true",
                           help="delete the fields and their data")
    provision.set_defaults(func=cmd_provision)

    seed = sub.add_parser("seed", help="add a demo operation to an empty Odoo")
    seed.add_argument("--date", type=_date,
                      help="service day, YYYY-MM-DD (default: next weekday)")
    seed.add_argument("--force", action="store_true",
                      help="add the demo data to a database that has data")
    seed.set_defaults(func=cmd_seed)

    plan = sub.add_parser("plan", help="plan the routes of one day with Timefold")
    plan.add_argument("--date", type=_date,
                      help="the day to plan, YYYY-MM-DD (default: today)")
    plan.add_argument("--apply", action="store_true",
                      help="write the proposal to the x_timefold_* fields")
    plan.add_argument("--timeout", type=int, default=900,
                      help="maximum time to wait for the solution, in seconds")
    plan.add_argument("--dump-payload", action="store_true",
                      help="print the Timefold request and stop")
    plan.set_defaults(func=cmd_plan)

    accept = sub.add_parser(
        "accept", help="copy the proposals of one day into the schedule of Odoo")
    accept.add_argument("--date", type=_date,
                        help="the day to accept, YYYY-MM-DD "
                             "(default: the earliest day with open proposals)")
    accept.add_argument("--yes", action="store_true", help="accept without a second command")
    accept.set_defaults(func=cmd_accept)

    serve = sub.add_parser("serve", help="run the webhook receiver")
    serve.set_defaults(func=cmd_serve)

    button = sub.add_parser("button", help="add the webhook action to Odoo")
    button.add_argument("--url", help="public URL of the receiver")
    button.add_argument("--remove", action="store_true", help="delete the action")
    button.set_defaults(func=cmd_button)

    connect = sub.add_parser(
        "connect", help="open a tunnel, set up Odoo, and run the receiver")
    connect.add_argument("--no-views", action="store_true",
                         help="do not change the Planning views of Odoo")
    connect.set_defaults(func=cmd_connect)

    views = sub.add_parser(
        "views", help="add the proposal, the buttons, and the menu to the Planning views")
    views.add_argument("--remove", action="store_true", help="delete these records")
    views.set_defaults(func=cmd_views)

    uninstall = sub.add_parser(
        "uninstall", help="remove the views, the actions, and the fields from Odoo")
    uninstall.add_argument("--yes", action="store_true", help="remove without a second command")
    uninstall.set_defaults(func=cmd_uninstall)

    return parser


def main(argv: list[str] | None = None) -> int:
    from .serve import PortInUse
    from .timefold import TimefoldError
    from .tunnel import TunnelError

    parser = build_parser()
    args = parser.parse_args(argv)
    logging.basicConfig(
        level=logging.INFO if args.verbose else logging.WARNING,
        format="%(levelname)s %(name)s: %(message)s",
    )
    try:
        return args.func(args)
    except ConfigError as exc:
        console.error(str(exc))
        return 2
    except (OdooError, PortInUse, TimefoldError, TunnelError) as exc:
        console.error(str(exc))
        return 1
    except KeyboardInterrupt:
        print()
        return 130


if __name__ == "__main__":
    sys.exit(main())
