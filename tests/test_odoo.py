"""Tests for the Odoo client and for the records that the tool installs."""

import datetime as real_datetime
import xmlrpc.client
from types import SimpleNamespace
from zoneinfo import ZoneInfo

import pytest

from timefold_odoo_fsm import cli, provision, views
from timefold_odoo_fsm.config import Config, OdooConfig, TimefoldConfig
from timefold_odoo_fsm.odoo import Odoo, OdooError, _clean_fault
from timefold_odoo_fsm.schema import ALL_FIELDS


def _odoo(url):
    return Odoo(OdooConfig(url=url, db="example", username="u", password="p"))


def _transport(proxy):
    return proxy("transport")


def test_https_url_uses_the_tls_transport():
    odoo = _odoo("https://example.odoo.com")
    assert isinstance(_transport(odoo._common), xmlrpc.client.SafeTransport)
    assert isinstance(_transport(odoo._object), xmlrpc.client.SafeTransport)


def test_http_url_uses_the_plain_transport():
    odoo = _odoo("http://localhost:8069")
    assert not isinstance(_transport(odoo._common), xmlrpc.client.SafeTransport)
    assert not isinstance(_transport(odoo._object), xmlrpc.client.SafeTransport)


def test_fault_is_reduced_to_the_exception_line():
    fault = Exception(
        "Traceback (most recent call last):\n"
        '  File "/odoo/http.py", line 1, in dispatch\n'
        "odoo.exceptions.ValidationError: The end must be after the start."
    )
    assert _clean_fault(fault) == "The end must be after the start."


class _Common:
    """Stands in for the ``common`` service of Odoo."""

    def __init__(self, result):
        self.result = result

    def authenticate(self, *args):
        if isinstance(self.result, Exception):
            raise self.result
        return self.result


def test_rejected_credentials_keep_the_full_message_in_a_model_call():
    odoo = _odoo("https://acme.odoo.com")
    odoo._common = _Common(False)
    with pytest.raises(OdooError) as caught:
        odoo.search_count("hr.employee")
    assert "Odoo rejected the credentials" in str(caught.value)
    assert "New API Key" in str(caught.value)


def test_http_error_during_login_is_not_reported_as_a_wrong_database():
    odoo = Odoo(OdooConfig(url="https://acme.odoo.com", db="acme", username="u", password="p"))
    odoo._common = _Common(
        xmlrpc.client.ProtocolError("acme.odoo.com/xmlrpc/2/common", 429, "Too Many Requests", {}))
    with pytest.raises(OdooError) as caught:
        odoo.uid
    assert "HTTP 429" in str(caught.value)
    assert "no database" not in str(caught.value)


def test_unknown_database_is_reported_with_advice():
    odoo = Odoo(OdooConfig(url="https://acme.odoo.com", db="wrong", username="u", password="p"))
    odoo._common = _Common(xmlrpc.client.Fault(1, "Traceback\nKeyError: 'wrong'"))
    with pytest.raises(OdooError) as caught:
        odoo.uid
    assert "has no database with the name 'wrong'" in str(caught.value)


# ----------------------------------------------------------------------
# The server action that sends a day
# ----------------------------------------------------------------------
class _FixedNow(real_datetime.datetime):
    """A datetime class whose ``now`` is 22:00 UTC on 1 December 2026."""

    @classmethod
    def now(cls, tz=None):
        moment = real_datetime.datetime(2026, 12, 1, 22, 0, tzinfo=real_datetime.timezone.utc)
        return moment.astimezone(tz)


class _SendModel:
    def __init__(self, slot):
        self.slot = slot
        self.domains = []

    def search(self, domain, order=None, limit=None):
        self.domains.append(domain)
        return self.slot


class _SendEnv:
    def __init__(self, tz):
        self.user = SimpleNamespace(tz=tz)
        self.ran = []

    def __getitem__(self, model):
        env = self

        class Action:
            def browse(self, action_id):
                return self

            def with_context(self, **context):
                env.ran.append(context)
                return self

            def run(self):
                return None

        return Action()


def _run_send(user_tz, slot_start):
    slot = SimpleNamespace(id=5, ids=[5], start_datetime=slot_start)
    model, env = _SendModel(slot), _SendEnv(user_tz)
    scope = {
        "model": model, "env": env, "timezone": ZoneInfo, "UserError": Exception,
        "datetime": SimpleNamespace(datetime=_FixedNow),
    }
    exec(views.send_day_code(77), scope)  # noqa: S102 - code from this package
    return model.domains[0][0][2], scope["action"]["params"]["message"], env.ran


def test_send_action_starts_the_day_at_midnight_in_the_time_zone_of_the_user():
    # 22:00 UTC on 1 December is 09:00 on 2 December in Sydney (UTC+11).
    boundary, message, ran = _run_send(
        "Australia/Sydney", real_datetime.datetime(2026, 12, 1, 23, 30))

    assert boundary == real_datetime.datetime(2026, 12, 1, 13, 0)   # midnight in Sydney
    assert "Planning 2026-12-02." in message
    assert ran == [{"active_model": "planning.slot", "active_id": 5, "active_ids": [5]}]


def test_send_action_uses_utc_when_the_user_has_no_time_zone():
    boundary, message, _ = _run_send(False, real_datetime.datetime(2026, 12, 1, 9, 0))
    assert boundary == real_datetime.datetime(2026, 12, 1, 0, 0)
    assert "Planning 2026-12-01." in message


# ----------------------------------------------------------------------
# A fake Odoo that stores records in memory
# ----------------------------------------------------------------------
class MemoryOdoo:
    def __init__(self):
        self.records: dict[str, list[dict]] = {}
        self.next_id = 100
        self.add("ir.model", model="planning.slot")
        self.add("ir.model", model="hr.employee")
        self.planning_menu = self.add("ir.ui.menu", name="Planning", parent_id=False)
        for view_type in ("list", "form", "search"):
            self.add("ir.ui.view", model="planning.slot", type=view_type, mode="primary",
                     name=f"planning.slot.{view_type}")

    def add(self, table, /, **values):
        self.next_id += 1
        self.records.setdefault(table, []).append({"id": self.next_id, **values})
        return self.next_id

    def _matches(self, row, domain):
        for name, operator, value in domain:
            actual = row.get(name.split(".")[0])
            if operator == "=" and actual != value:
                return False
            if operator == "in" and actual not in value:
                return False
            if operator == "like" and value not in (actual or ""):
                return False
        return True

    def search_read(self, model, domain, fields, **_):
        return [row for row in self.records.get(model, []) if self._matches(row, domain)]

    def create(self, model, values):
        values = dict(values)
        selection = values.pop("selection_ids", [])
        if model == "ir.model.fields":
            owner = [row for row in self.records["ir.model"] if row["id"] == values["model_id"]]
            values["model"] = owner[0]["model"]
        record_id = self.add(model, **values)
        for _command, _id, item in selection:
            self.add("ir.model.fields.selection", field_id=record_id, **item)
        return record_id

    def write(self, model, ids, values):
        for row in self.records.get(model, []):
            if row["id"] in ids:
                row.update(values)
        return True

    def call(self, model, method, ids):
        assert method == "unlink"
        self.records[model] = [row for row in self.records.get(model, []) if row["id"] not in ids]
        return True

    def names(self, model):
        return sorted(row["name"] for row in self.records.get(model, []))


def _install_all(odoo):
    odoo.add("ir.actions.server", name=views.SEND_ACTION_NAME, state="webhook")
    return views.install(odoo)


def test_views_install_creates_the_views_the_actions_and_the_menu():
    odoo = MemoryOdoo()
    result = _install_all(odoo)

    assert result["views"] == ["list", "form", "search"]
    assert result["menus"] == ["Send to Timefold"]
    assert set(odoo.names("ir.actions.server")) == {
        views.SEND_ACTION_NAME, views.SEND_DAY_ACTION_NAME,
        views.ACCEPT_ACTION_NAME, views.ACCEPT_ALL_ACTION_NAME,
    }
    assert odoo.names("ir.ui.menu") == ["Planning", "Send to Timefold", "Timefold"]


def test_accept_all_action_is_not_in_the_action_menu():
    odoo = MemoryOdoo()
    _install_all(odoo)
    actions = {row["name"]: row for row in odoo.records["ir.actions.server"]}

    assert actions[views.ACCEPT_ALL_ACTION_NAME]["binding_model_id"] is False
    assert actions[views.ACCEPT_ACTION_NAME]["binding_model_id"]
    assert "x_timefold_dataset" in actions[views.ACCEPT_ALL_ACTION_NAME]["code"]


def test_views_install_twice_creates_no_duplicates():
    odoo = MemoryOdoo()
    _install_all(odoo)
    before = {model: len(rows) for model, rows in odoo.records.items()}
    views.install(odoo)
    assert {model: len(rows) for model, rows in odoo.records.items()} == before


def test_views_install_deletes_the_accept_menu_item_of_earlier_versions():
    odoo = MemoryOdoo()
    root = odoo.add("ir.ui.menu", name="Timefold", parent_id=odoo.planning_menu)
    odoo.add("ir.ui.menu", name="Accept all proposals", parent_id=root)
    _install_all(odoo)
    assert "Accept all proposals" not in odoo.names("ir.ui.menu")


def test_views_remove_deletes_only_the_records_of_this_tool():
    odoo = MemoryOdoo()
    odoo.add("ir.ui.menu", name="Timefold", parent_id=False)   # a menu of a different app
    _install_all(odoo)
    result = views.remove(odoo)

    assert result == {"views": 3, "actions": 3, "menus": 2}
    assert odoo.names("ir.ui.menu") == ["Planning", "Timefold"]
    assert odoo.names("ir.actions.server") == [views.SEND_ACTION_NAME]
    assert len(odoo.records["ir.ui.view"]) == 3


def test_list_view_buttons_ask_for_confirmation():
    arch = views._list_arch(send_action_id=1, accept_all_action_id=2)
    assert arch.count("confirm=") == 2
    assert "next day that has appointments" in arch
    assert "earliest day that has open Timefold proposals" in arch


# ----------------------------------------------------------------------
# Provisioning
# ----------------------------------------------------------------------
def test_provision_creates_each_field_one_time():
    odoo = MemoryOdoo()
    created = provision.provision(odoo)

    assert len(created) == len(ALL_FIELDS)
    assert provision.missing_fields(odoo) == []
    assert provision.provision(odoo) == []
    assert len(odoo.records["ir.model.fields"]) == len(ALL_FIELDS)


def test_provision_adds_a_missing_selection_value_to_an_existing_field():
    odoo = MemoryOdoo()
    for spec in ALL_FIELDS:
        field_id = odoo.add("ir.model.fields", model=spec.model, name=spec.name, state="manual")
        if spec.name == "x_timefold_status":
            for value in ("planned", "unplanned"):
                odoo.add("ir.model.fields.selection", field_id=field_id, value=value)

    missing = provision.missing_selection_values(odoo)
    assert [(spec.name, value) for spec, _id, value, _label, _seq in missing] == \
        [("x_timefold_status", "accepted")]

    assert provision.provision(odoo) == ["x_timefold_status = accepted"]
    assert provision.missing_selection_values(odoo) == []


# ----------------------------------------------------------------------
# Commands that need the custom fields
# ----------------------------------------------------------------------
def _use(monkeypatch, odoo, config=None):
    """Make the commands use the fake Odoo."""
    monkeypatch.setattr(cli, "_connect", lambda args, **_: (config, odoo))


def test_views_command_stops_when_the_custom_fields_are_missing(monkeypatch, capsys):
    odoo = MemoryOdoo()
    _use(monkeypatch, odoo)

    assert cli.cmd_views(SimpleNamespace(remove=False)) == 2
    assert "timefold-fsm provision" in capsys.readouterr().err
    assert odoo.names("ir.actions.server") == []
    assert odoo.names("ir.ui.menu") == ["Planning"]


def test_views_command_installs_when_the_custom_fields_exist(monkeypatch):
    odoo = MemoryOdoo()
    provision.provision(odoo)
    _use(monkeypatch, odoo)

    assert cli.cmd_views(SimpleNamespace(remove=False)) == 0
    assert views.ACCEPT_ACTION_NAME in odoo.names("ir.actions.server")


def test_connect_command_stops_before_the_tunnel_when_the_custom_fields_are_missing(
        monkeypatch, capsys):
    odoo = MemoryOdoo()
    odoo.user_name = lambda: "Test user"
    config = Config(
        odoo=OdooConfig(url="https://example.odoo.com", db="example", username="u", password="p"),
        timefold=TimefoldConfig(api_key="key"),
        webhook_token="token",
    )
    _use(monkeypatch, odoo, config)
    opened = []
    monkeypatch.setattr(cli.signal, "signal", lambda *_: None)
    monkeypatch.setattr("timefold_odoo_fsm.serve.bind", lambda config: opened.append("port"))
    monkeypatch.setattr("timefold_odoo_fsm.tunnel.start", lambda port: opened.append("tunnel"))

    assert cli.cmd_connect(SimpleNamespace(verbose=False, no_views=False)) == 2
    assert "timefold-fsm provision" in capsys.readouterr().err
    assert opened == []
    assert odoo.names("ir.actions.server") == []
