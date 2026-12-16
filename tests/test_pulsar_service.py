"""The page reports a Pulsar service the BYOC play found not running (byoc-connection.yml: pulsar_service)."""

import pytest
from fastapi.testclient import TestClient

import app.main as main

CONNECTION = """\
username: alice-pulsar
max_accepted_cores: 8
max_accepted_mem: 28
max_accepted_gpus: 0
"""
SECRETS = "username: alice-pulsar\npassword: secretpw0123\n"


@pytest.fixture
def byoc_files(tmp_path, monkeypatch):
    """Returns write(extra_connection_lines); points the app at the files and disables Slurm."""
    connection = tmp_path / "byoc-connection.yml"
    secrets = tmp_path / "byoc-secrets.yml"
    secrets.write_text(SECRETS)
    monkeypatch.setattr(main, "CONNECTION_FILE", str(connection))
    monkeypatch.setattr(main, "SECRETS_FILE", str(secrets))
    monkeypatch.setattr(main, "get_slurm_summary", lambda: None)

    def write(extra=""):
        connection.write_text(CONNECTION + extra)

    return write


def test_running_service_is_operational(byoc_files):
    byoc_files("pulsar_service: running\n")
    config, state, message = main.load_config()
    assert state == "OPERATIONAL" and message is None and config["username"] == "alice-pulsar"


def test_summary_without_the_field_is_operational(byoc_files):
    # Clusters set up before the play wrote pulsar_service
    byoc_files()
    _, state, message = main.load_config()
    assert state == "OPERATIONAL" and message is None


def test_failed_service_is_failed_with_the_message_and_keeps_the_credentials(byoc_files):
    byoc_files('pulsar_service: failed\npulsar_service_message: "pulsar.service stopped\\nConnection refused"\n')
    config, state, message = main.load_config()
    assert state == "FAILED"
    assert message == "pulsar.service stopped\nConnection refused"
    assert config["password"] == "secretpw0123"


def test_failed_service_without_a_message_gets_a_default_one(byoc_files):
    byoc_files("pulsar_service: failed\n")
    _, state, message = main.load_config()
    assert state == "FAILED" and message == "The Pulsar service is not running."


def test_page_shows_the_failure_escaped(byoc_files):
    byoc_files('pulsar_service: failed\npulsar_service_message: "<b>boom</b>"\n')
    html = TestClient(main.app).get("/").text
    assert "Service Status: FAILED" in html
    assert "&lt;b&gt;boom&lt;/b&gt;" in html and "<b>boom</b>" not in html


def test_waiting_for_the_message_queue_is_waiting_with_the_message(byoc_files):
    byoc_files('pulsar_service: waiting_for_mq\npulsar_service_message: "RabbitMQ refused Pulsar\'s login"\n')
    config, state, message = main.load_config()
    assert state == "WAITING" and message == "RabbitMQ refused Pulsar's login"
    assert config["password"] == "secretpw0123"


def test_page_shows_waiting_as_a_warning(byoc_files):
    byoc_files('pulsar_service: waiting_for_mq\npulsar_service_message: "RabbitMQ refused"\n')
    html = TestClient(main.app).get("/").text
    assert "Service Status: WAITING" in html and "alert-warning" in html and "RabbitMQ refused" in html


REFRESH = '<meta http-equiv="refresh" content="30">'


def test_page_shows_when_the_status_was_last_checked(byoc_files):
    byoc_files('pulsar_service: running\npulsar_service_checked: "2026-12-16T12:34:56Z"\n')
    html = TestClient(main.app).get("/").text
    assert "Last checked: 2026-12-16 12:34 UTC" in html


def test_page_reloads_itself_only_while_not_operational(byoc_files):
    byoc_files("pulsar_service: waiting_for_mq\n")
    assert REFRESH in TestClient(main.app).get("/").text
    byoc_files("pulsar_service: running\n")
    assert REFRESH not in TestClient(main.app).get("/").text


def test_page_reloads_itself_until_the_cluster_is_provisioned(byoc_files, tmp_path, monkeypatch):
    monkeypatch.setattr(main, "CONNECTION_FILE", str(tmp_path / "missing.yml"))
    html = TestClient(main.app).get("/").text
    assert "UNAVAILABLE" in html and REFRESH in html


@pytest.mark.parametrize(
    ("summary", "icon"),
    [
        ("pulsar_service: running\n", "status-icon-ok"),
        ("pulsar_service: waiting_for_mq\n", "status-icon-waiting"),
        ("pulsar_service: failed\n", "status-icon-warning"),
    ],
)
def test_status_icon_matches_the_state(byoc_files, summary, icon):
    byoc_files(summary)
    html = TestClient(main.app).get("/").text
    assert icon in html
    assert [i for i in ("status-icon-ok", "status-icon-waiting", "status-icon-warning") if i in html] == [icon]
