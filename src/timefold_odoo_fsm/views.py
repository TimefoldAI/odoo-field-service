"""Show the Timefold proposal on the Planning views of Odoo.

This module creates these records through the External API:

* three inherited views on ``planning.slot`` (list, form, search),
* three server actions: send a day, accept a proposal, accept all proposals,
* a "Timefold" menu in the Planning app.

Odoo Studio is not necessary. ``remove`` deletes these records by name.
"""

from __future__ import annotations

import logging

from .button import ACTION_NAME as SEND_ACTION_NAME
from .odoo import Odoo, OdooError

_logger = logging.getLogger(__name__)

SLOT_MODEL = "planning.slot"

VIEW_PREFIX = "Timefold: "
VIEW_TYPES = ("list", "form", "search")
ACCEPT_ACTION_NAME = "Accept Timefold proposal"
ACCEPT_ALL_ACTION_NAME = "Accept all Timefold proposals"
SEND_DAY_ACTION_NAME = "Send to Timefold"
MENU_NAME = "Timefold"
PLANNING_MENU_NAME = "Planning"

#: Menu items of earlier versions. ``install_menus`` deletes them.
OBSOLETE_MENU_ITEMS = ("Accept all proposals",)

#: Selects the open proposals among the records that the action was started on.
SELECT_RECORDS = (
    "proposals = model.search([('id', 'in', records.ids),"
    " ('x_timefold_status', '=', 'planned')])\n"
)

#: Selects the open proposals of one dataset: the dataset with the earliest
#: proposed start. One dataset holds the plan of one day.
SELECT_EARLIEST_DATASET = (
    "first = model.search([('x_timefold_status', '=', 'planned')],"
    " order='x_timefold_start, id', limit=1)\n"
    "proposals = model.search([('x_timefold_status', '=', 'planned'),"
    " ('x_timefold_dataset', '=', first.x_timefold_dataset)]) if first else first\n"
)


def _model_id(odoo: Odoo, model: str) -> int:
    rows = odoo.search_read("ir.model", [["model", "=", model]], ["id"])
    if not rows:
        raise OdooError(f"{model} does not exist in this Odoo.")
    return rows[0]["id"]


# ----------------------------------------------------------------------
# Server actions
# ----------------------------------------------------------------------
def accept_code(select: str, title: str) -> str:
    """Return the server action code that accepts the selected proposals.

    ``select`` is code that sets ``proposals``. The two accept actions use the
    same code after that selection.

    The code writes the schedule, then the travel, then the status:

    * The travel is a separate write. A change of ``start_datetime`` resets
      ``travel_time_in`` and ``travel_time_out``, and Odoo calculates them again
      from the work address of the technician.
    * ``travel_times_up_to_date`` is in the schedule write. On Odoo 20, a write
      that sets this flag also sets the four travel values to 0.
    * The status becomes ``accepted``, so that the proposal is not applied
      again. If the database does not have that value, the status is cleared.
    """
    return (
        "# Copy the Timefold proposal into the schedule of Odoo.\n"
        f"{select}"
        "# The travel fields come with the Field Service app.\n"
        "has_travel = 'travel_time_in' in model._fields\n"
        "statuses = dict(model.fields_get(['x_timefold_status'])"
        "['x_timefold_status']['selection'])\n"
        "accepted = 'accepted' if 'accepted' in statuses else False\n"
        "for slot in proposals:\n"
        "    schedule = {\n"
        "        'start_datetime': slot.x_timefold_start,\n"
        "        'end_datetime': slot.x_timefold_end,\n"
        "        'resource_ids': [(6, 0, slot.x_timefold_technician_id.resource_id.ids)],\n"
        "    }\n"
        "    if has_travel:\n"
        "        schedule['travel_times_up_to_date'] = True\n"
        "    slot.write(schedule)\n"
        "    if has_travel:\n"
        "        slot.write({\n"
        "            'travel_time_in': slot.x_timefold_travel_minutes / 60.0,\n"
        "            'travel_time_out': slot.x_timefold_travel_home_minutes / 60.0,\n"
        "            'travel_distance_in': slot.x_timefold_travel_km,\n"
        "            'travel_distance_out': slot.x_timefold_travel_home_km,\n"
        "        })\n"
        "    slot.write({'x_timefold_status': accepted})\n"
        "remaining = model.search_count([('x_timefold_status', '=', 'planned')])\n"
        "if proposals:\n"
        "    message = '%s appointment(s) now follow the Timefold plan.' % len(proposals)\n"
        "else:\n"
        "    message = 'There is no open Timefold proposal to accept.'\n"
        "if remaining:\n"
        "    message = message + ' %s other proposal(s) are still open.' % remaining\n"
        "action = {\n"
        "    'type': 'ir.actions.client',\n"
        "    'tag': 'display_notification',\n"
        "    'params': {\n"
        f"        'title': '{title}',\n"
        "        'message': message,\n"
        "        'type': 'success' if proposals else 'warning',\n"
        "        'sticky': False,\n"
        "    },\n"
        "}\n"
    )


def _install_code_action(odoo: Odoo, name: str, code: str, *, bind: bool) -> int:
    """Create or update a server action. ``bind`` puts it in the action menu of the views."""
    model_id = _model_id(odoo, SLOT_MODEL)
    values = {
        "name": name,
        "model_id": model_id,
        "state": "code",
        "code": code,
        "binding_model_id": model_id if bind else False,
        "binding_type": "action",
    }
    existing = odoo.search_read("ir.actions.server", [["name", "=", name]], ["id"])
    if existing:
        odoo.write("ir.actions.server", [existing[0]["id"]], values)
        return existing[0]["id"]
    return odoo.create("ir.actions.server", values)


def install_accept_action(odoo: Odoo) -> int:
    """Install the action that accepts the proposals of the selected appointments."""
    return _install_code_action(
        odoo, ACCEPT_ACTION_NAME, accept_code(SELECT_RECORDS, "Proposal accepted"), bind=True,
    )


def install_accept_all_action(odoo: Odoo) -> int:
    """Install the action that accepts the open proposals of one day.

    The action does not use a selection, so it is not in the action menu. The
    button above the Planning list starts it, after a confirmation.
    """
    return _install_code_action(
        odoo, ACCEPT_ALL_ACTION_NAME,
        accept_code(SELECT_EARLIEST_DATASET, "Proposals accepted"), bind=False,
    )


def send_day_code(webhook_action_id: int) -> str:
    """Return the server action code that sends a day to Timefold.

    A webhook action runs only for the records that it gets. This code finds
    the next day that has appointments, runs the webhook action for one slot of
    that day, and shows a notification. The receiver then plans the full day.

    The day starts at midnight in the time zone of the Odoo user. ``timezone``
    is ``pytz.timezone`` in Odoo 19.0 and ``zoneinfo.ZoneInfo`` in later
    versions. The code uses only what the two have in common.
    """
    return (
        "# Send the next day that has appointments to Timefold.\n"
        "zone = timezone(env.user.tz or 'UTC')\n"
        "utc = timezone('UTC')\n"
        "midnight = datetime.datetime.now(zone).replace("
        "hour=0, minute=0, second=0, microsecond=0)\n"
        "today = midnight.astimezone(utc).replace(tzinfo=None)\n"
        "slot = model.search([('start_datetime', '>=', today)],"
        " order='start_datetime', limit=1)\n"
        "if not slot:\n"
        "    slot = model.search([], order='start_datetime desc', limit=1)\n"
        "if not slot:\n"
        "    raise UserError('There are no appointments to plan.')\n"
        "day = slot.start_datetime.replace(tzinfo=utc).astimezone(zone).date()\n"
        f"env['ir.actions.server'].browse({webhook_action_id}).with_context(\n"
        "    active_model='planning.slot', active_id=slot.id, active_ids=slot.ids,\n"
        ").run()\n"
        "action = {\n"
        "    'type': 'ir.actions.client',\n"
        "    'tag': 'display_notification',\n"
        "    'params': {\n"
        "        'title': 'Sent to Timefold',\n"
        "        'message': 'Planning %s. The proposal shows on the appointments after"
        " one to two minutes. The schedule changes only when you accept.' % day,\n"
        "        'type': 'success',\n"
        "        'sticky': False,\n"
        "    },\n"
        "}\n"
    )


def install_send_day_action(odoo: Odoo, webhook_action_id: int) -> int:
    """Install the action that planners use to send a day to Timefold."""
    return _install_code_action(
        odoo, SEND_DAY_ACTION_NAME, send_day_code(webhook_action_id), bind=True,
    )


# ----------------------------------------------------------------------
# Views
# ----------------------------------------------------------------------
def _base_view(odoo: Odoo, view_type: str, name: str) -> int | None:
    """Return the primary view with ``name``, or the first primary view of that type."""
    rows = odoo.search_read("ir.ui.view", [["model", "=", SLOT_MODEL], ["type", "=", view_type],
                                           ["mode", "=", "primary"]], ["id", "name"])
    for row in rows:
        if row["name"] == name:
            return row["id"]
    return rows[0]["id"] if rows else None


def _list_arch(send_action_id: int | None, accept_all_action_id: int | None) -> str:
    """Return the list view extension: two buttons and the proposal columns.

    The buttons do not use the selection. ``display="always"`` shows them when
    no record is selected.
    """
    buttons = []
    if send_action_id:
        buttons.append(
            f'<button name="{send_action_id}" type="action" class="btn-primary"'
            ' display="always" string="Send to Timefold"'
            ' confirm="Timefold plans the next day that has appointments. It plans all the'
            ' appointments of that day, not only the selected ones. The proposals show in'
            ' the Timefold columns after one to two minutes. The schedule changes only'
            ' when you accept."/>'
        )
    if accept_all_action_id:
        buttons.append(
            f'<button name="{accept_all_action_id}" type="action" class="btn-secondary"'
            ' display="always" string="Accept all proposals"'
            ' confirm="This replaces the scheduled time and the technician on each'
            ' appointment of the earliest day that has open Timefold proposals.'
            ' Continue?"/>'
        )
    header = f"<header>{''.join(buttons)}</header>" if buttons else ""
    return f"""
      <data>
        <xpath expr="//list" position="inside">
          {header}
          <field name="x_timefold_technician_id" optional="show"/>
          <field name="x_timefold_start" optional="show"/>
          <field name="x_timefold_sequence" optional="show"/>
          <field name="x_timefold_travel_km" optional="hide"/>
          <field name="x_timefold_status" optional="show" widget="badge"
                 decoration-success="x_timefold_status == 'planned'"
                 decoration-warning="x_timefold_status == 'unplanned'"
                 decoration-info="x_timefold_status == 'accepted'"/>
        </xpath>
      </data>
    """.strip()


def _form_arch(accept_action_id: int | None) -> str:
    """Return the form view extension: the proposal and its accept button.

    The form has no send button, because a request always plans a full day.
    """
    button = ""
    if accept_action_id:
        button = (
            f'<button name="{accept_action_id}" type="action" class="btn-primary"'
            ' string="Accept proposal"'
            ' invisible="x_timefold_status != \'planned\'"'
            ' confirm="This replaces the scheduled time and the technician on this'
            ' appointment with the Timefold proposal. Continue?"/>'
        )
    return f"""
      <data>
        <xpath expr="//sheet" position="before">
          <header>{button}</header>
        </xpath>
        <xpath expr="//sheet" position="inside">
          <group string="Timefold proposal"
                 invisible="not x_timefold_status">
            <group>
              <field name="x_timefold_technician_id" readonly="1"/>
              <field name="x_timefold_start" readonly="1"/>
              <field name="x_timefold_end" readonly="1"/>
              <field name="x_timefold_status" readonly="1"/>
            </group>
            <group>
              <field name="x_timefold_sequence" readonly="1"/>
              <field name="x_timefold_travel_minutes" readonly="1"/>
              <field name="x_timefold_travel_km" readonly="1"/>
              <field name="x_timefold_dataset" readonly="1"/>
            </group>
          </group>
        </xpath>
      </data>
    """.strip()


def _search_arch() -> str:
    return """
      <data>
        <xpath expr="//search" position="inside">
          <filter name="timefold_unplanned" string="Timefold could not place"
                  domain="[('x_timefold_status', '=', 'unplanned')]"/>
          <filter name="timefold_planned" string="Timefold proposed"
                  domain="[('x_timefold_status', '=', 'planned')]"/>
          <filter name="timefold_accepted" string="Timefold accepted"
                  domain="[('x_timefold_status', '=', 'accepted')]"/>
          <separator/>
          <filter name="timefold_group_technician" string="Timefold technician"
                  context="{'group_by': 'x_timefold_technician_id'}"/>
        </xpath>
      </data>
    """.strip()


def install_views(odoo: Odoo, send_action_id: int | None, accept_action_id: int | None,
                  accept_all_action_id: int | None) -> list[str]:
    """Create or replace the inherited views. Return the view types installed."""
    wanted = [
        ("list", "planning.slot.list", _list_arch(send_action_id, accept_all_action_id)),
        ("form", "planning.slot.form", _form_arch(accept_action_id)),
        ("search", "", _search_arch()),
    ]
    installed = []
    for view_type, base_name, arch in wanted:
        base_id = _base_view(odoo, view_type, base_name)
        if not base_id:
            _logger.warning("no %s view on %s to extend", view_type, SLOT_MODEL)
            continue
        name = f"{VIEW_PREFIX}{view_type}"
        existing = odoo.search_read("ir.ui.view", [["name", "=", name]], ["id"])
        values = {
            "name": name,
            "model": SLOT_MODEL,
            "type": view_type,
            "inherit_id": base_id,
            "mode": "extension",
            "priority": 99,
            "arch_db": arch,
            "active": True,
        }
        try:
            if existing:
                odoo.write("ir.ui.view", [existing[0]["id"]], values)
            else:
                odoo.create("ir.ui.view", values)
        except OdooError as exc:
            _logger.warning("could not install the %s view: %s", view_type, exc)
            continue
        installed.append(view_type)
    return installed


# ----------------------------------------------------------------------
# Menu
# ----------------------------------------------------------------------
def _menu_root(odoo: Odoo) -> tuple[int | None, int | None]:
    """Return the IDs of the Planning app menu and of the Timefold menu in it."""
    parents = odoo.search_read(
        "ir.ui.menu", [["parent_id", "=", False], ["name", "=", PLANNING_MENU_NAME]], ["id"],
    )
    if not parents:
        return None, None
    parent_id = parents[0]["id"]
    root = odoo.search_read(
        "ir.ui.menu", [["name", "=", MENU_NAME], ["parent_id", "=", parent_id]], ["id"],
    )
    return parent_id, (root[0]["id"] if root else None)


def install_menus(odoo: Odoo, send_id: int) -> list[str]:
    """Add "Timefold > Send to Timefold" to the menu bar of the Planning app.

    Planning opens on the Gantt view. The toolbar of that view cannot be
    extended through a view record, so the send action is also in the menu.

    Accepting is not in the menu. A menu item cannot ask for a confirmation,
    and accepting overwrites the schedule.
    """
    parent_id, root_id = _menu_root(odoo)
    if not parent_id:
        _logger.warning("no Planning app menu, so the Timefold menu was not added")
        return []
    if not root_id:
        root_id = odoo.create("ir.ui.menu", {
            "name": MENU_NAME, "parent_id": parent_id, "sequence": 35,
        })

    obsolete = odoo.search_read(
        "ir.ui.menu",
        [["name", "in", list(OBSOLETE_MENU_ITEMS)], ["parent_id", "=", root_id]], ["id"],
    )
    if obsolete:
        odoo.call("ir.ui.menu", "unlink", [m["id"] for m in obsolete])

    name = "Send to Timefold"
    values = {
        "name": name,
        "parent_id": root_id,
        "sequence": 10,
        "action": f"ir.actions.server,{send_id}",
    }
    existing = odoo.search_read(
        "ir.ui.menu", [["name", "=", name], ["parent_id", "=", root_id]], ["id"],
    )
    if existing:
        odoo.write("ir.ui.menu", [existing[0]["id"]], values)
    else:
        odoo.create("ir.ui.menu", values)
    return [name]


def remove_menus(odoo: Odoo) -> int:
    _, root_id = _menu_root(odoo)
    if not root_id:
        return 0
    children = odoo.search_read("ir.ui.menu", [["parent_id", "=", root_id]], ["id"])
    odoo.call("ir.ui.menu", "unlink", [c["id"] for c in children] + [root_id])
    return len(children) + 1


# ----------------------------------------------------------------------
def install(odoo: Odoo) -> dict:
    """Install the actions, the views, and the menu. The call is idempotent."""
    webhook = odoo.search_read(
        "ir.actions.server", [["name", "=", SEND_ACTION_NAME]], ["id"],
    )
    send_id = install_send_day_action(odoo, webhook[0]["id"]) if webhook else None
    accept_id = install_accept_action(odoo)
    accept_all_id = install_accept_all_action(odoo)
    views = install_views(odoo, send_id, accept_id, accept_all_id)
    menus = install_menus(odoo, send_id) if send_id else []
    return {
        "views": views,
        "menus": menus,
        "accept_action": accept_id,
        "accept_all_action": accept_all_id,
        "send_action": send_id,
    }


def remove(odoo: Odoo) -> dict:
    """Delete the menu, the views, and the server actions that ``install`` created."""
    # The menu refers to an action, so the menu is deleted first.
    menus = remove_menus(odoo)
    names = [f"{VIEW_PREFIX}{view_type}" for view_type in VIEW_TYPES]
    views = odoo.search_read(
        "ir.ui.view", [["name", "in", names], ["model", "=", SLOT_MODEL]], ["id"],
    )
    if views:
        odoo.call("ir.ui.view", "unlink", [v["id"] for v in views])
    actions = odoo.search_read(
        "ir.actions.server",
        [["name", "in", [ACCEPT_ACTION_NAME, ACCEPT_ALL_ACTION_NAME, SEND_DAY_ACTION_NAME]]],
        ["id"],
    )
    if actions:
        odoo.call("ir.actions.server", "unlink", [a["id"] for a in actions])
    return {"views": len(views), "actions": len(actions), "menus": menus}
