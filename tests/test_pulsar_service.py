"""The page reports a Pulsar service the BYOC play found not running (byoc-connection.yml: pulsar_service)."""

import pytest
from fastapi.testclient import TestClient

import app.main as main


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
    assert "Pulsar is not running" in html and "verdict-crit" in html
    assert "&lt;b&gt;boom&lt;/b&gt;" in html and "<b>boom</b>" not in html


def test_waiting_for_the_message_queue_is_waiting_with_the_message(byoc_files):
    byoc_files('pulsar_service: waiting_for_mq\npulsar_service_message: "RabbitMQ refused Pulsar\'s login"\n')
    config, state, message = main.load_config()
    assert state == "WAITING" and message == "RabbitMQ refused Pulsar's login"
    assert config["password"] == "secretpw0123"


def test_page_shows_waiting_as_information(byoc_files):
    byoc_files('pulsar_service: waiting_for_mq\npulsar_service_message: "RabbitMQ refused"\n')
    html = TestClient(main.app).get("/").text
    assert "Waiting for Galaxy" in html and "verdict-info" in html and "RabbitMQ refused" in html


def test_page_shows_when_the_status_was_last_checked(byoc_files):
    byoc_files('pulsar_service: running\npulsar_service_checked: "2026-12-16T12:34:56Z"\n')
    html = TestClient(main.app).get("/").text
    assert 'Last checked: <time datetime="2026-12-16T12:34:56Z" data-fmt="dt">2026-12-16 12:34 UTC</time>' in html


def test_page_updates_itself_without_meta_refresh(byoc_files):
    # main.js polls api/live and reloads when the service state changes
    byoc_files("pulsar_service: waiting_for_mq\n")
    html = TestClient(main.app).get("/").text
    assert 'data-live-url="api/live"' in html and 'http-equiv="refresh"' not in html


def test_page_without_byoc_files_says_not_available(byoc_files, tmp_path, monkeypatch):
    monkeypatch.setattr(main, "CONNECTION_FILE", str(tmp_path / "missing.yml"))
    html = TestClient(main.app).get("/").text
    assert "Registration details not available yet" in html and 'data-state="UNAVAILABLE"' in html


@pytest.mark.parametrize(
    ("summary", "icon"),
    [
        ("pulsar_service: running\n", "verdict-good"),
        ("pulsar_service: waiting_for_mq\n", "verdict-info"),
        ("pulsar_service: failed\n", "verdict-crit"),
    ],
)
def test_verdict_level_matches_the_state(byoc_files, summary, icon):
    byoc_files(summary)
    html = TestClient(main.app).get("/").text
    assert [i for i in ("verdict-good", "verdict-info", "verdict-crit", "verdict-warn") if i in html] == [icon]
