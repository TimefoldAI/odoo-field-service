"""Tests for the configuration."""

import os

import pytest

from timefold_odoo_fsm.config import SOURCES, ConfigError, load_config, source_of

VARIABLES = (
    "ODOO_URL", "ODOO_DB", "ODOO_USER", "ODOO_PASSWORD",
    "TIMEFOLD_API_KEY", "TIMEFOLD_BASE_URL", "TIMEFOLD_TIMEZONE", "TIMEFOLD_SOLVER_TIME_LIMIT",
    "TIMEFOLD_WEBHOOK_HOST", "TIMEFOLD_WEBHOOK_PORT", "TIMEFOLD_WEBHOOK_TOKEN",
)


@pytest.fixture(autouse=True)
def clean_env(monkeypatch):
    SOURCES.clear()
    for name in VARIABLES:
        monkeypatch.delenv(name, raising=False)


def _minimal(monkeypatch, **extra):
    monkeypatch.setenv("ODOO_DB", "acme")
    monkeypatch.setenv("ODOO_USER", "someone@acme.com")
    monkeypatch.setenv("ODOO_PASSWORD", "secret")
    for key, value in extra.items():
        monkeypatch.setenv(key, value)


def test_url_is_derived_from_the_database_name(monkeypatch):
    _minimal(monkeypatch)
    assert load_config(dotenv="/nonexistent").odoo.url == "https://acme.odoo.com"


def test_explicit_url_has_priority(monkeypatch):
    _minimal(monkeypatch, ODOO_URL="https://odoo.internal.acme.com")
    assert load_config(dotenv="/nonexistent").odoo.url == "https://odoo.internal.acme.com"


def test_missing_credentials_name_the_variable(monkeypatch):
    monkeypatch.setenv("ODOO_DB", "acme")
    with pytest.raises(ConfigError) as caught:
        load_config(dotenv="/nonexistent")
    assert "ODOO_USER" in str(caught.value)


def test_timefold_key_is_required_only_on_request(monkeypatch):
    _minimal(monkeypatch)
    assert load_config(dotenv="/nonexistent").has_timefold is False
    with pytest.raises(ConfigError) as caught:
        load_config(require_timefold=True, dotenv="/nonexistent")
    assert "free-trial" in str(caught.value)


def test_env_file_has_priority_over_the_environment(monkeypatch, tmp_path):
    _minimal(monkeypatch, ODOO_DB="some-other-database")
    env_file = tmp_path / ".env"
    env_file.write_text("ODOO_DB=the-right-one\nTIMEFOLD_API_KEY='quoted-key'\n")
    config = load_config(dotenv=str(env_file))
    assert config.odoo.db == "the-right-one"
    assert config.timefold.api_key == "quoted-key"


def test_empty_entry_keeps_the_value_from_the_environment(monkeypatch, tmp_path):
    _minimal(monkeypatch, TIMEFOLD_API_KEY="from-the-environment")
    env_file = tmp_path / ".env"
    env_file.write_text("TIMEFOLD_API_KEY=\n")
    assert load_config(dotenv=str(env_file)).timefold.api_key == "from-the-environment"


def test_source_of_names_the_env_file(monkeypatch, tmp_path):
    _minimal(monkeypatch)
    env_file = tmp_path / ".env"
    env_file.write_text("ODOO_DB=from-the-file\n")
    load_config(dotenv=str(env_file))
    assert source_of("ODOO_DB") == str(env_file)


def test_env_file_cannot_set_other_variables(monkeypatch, tmp_path):
    _minimal(monkeypatch)
    monkeypatch.setenv("HTTPS_PROXY", "http://original:3128")
    env_file = tmp_path / ".env"
    env_file.write_text("HTTPS_PROXY=http://changed:3128\nODOO_DB=from-the-file\n")
    load_config(dotenv=str(env_file))
    assert os.environ["HTTPS_PROXY"] == "http://original:3128"


def test_missing_env_file_is_an_error_when_it_was_named(monkeypatch):
    _minimal(monkeypatch)
    with pytest.raises(ConfigError) as caught:
        load_config(dotenv="/nonexistent", dotenv_required=True)
    assert "/nonexistent" in str(caught.value)


def test_unknown_time_zone_is_an_error(monkeypatch):
    _minimal(monkeypatch, TIMEFOLD_TIMEZONE="Europe/Nowhere")
    with pytest.raises(ConfigError) as caught:
        load_config(dotenv="/nonexistent")
    assert "TIMEFOLD_TIMEZONE" in str(caught.value)


def test_receiver_listens_on_loopback_by_default(monkeypatch):
    _minimal(monkeypatch)
    config = load_config(dotenv="/nonexistent")
    assert config.webhook_host == "127.0.0.1"
    assert config.webhook_port == 8080
    assert config.webhook_token == ""


def test_port_must_be_a_number(monkeypatch):
    _minimal(monkeypatch, TIMEFOLD_WEBHOOK_PORT="eighty")
    with pytest.raises(ConfigError) as caught:
        load_config(dotenv="/nonexistent")
    assert "TIMEFOLD_WEBHOOK_PORT" in str(caught.value)


def test_port_must_be_in_range(monkeypatch):
    _minimal(monkeypatch, TIMEFOLD_WEBHOOK_PORT="99999")
    with pytest.raises(ConfigError) as caught:
        load_config(dotenv="/nonexistent")
    assert "TIMEFOLD_WEBHOOK_PORT" in str(caught.value)
