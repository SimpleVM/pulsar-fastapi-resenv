"""The rendered page and its live endpoint."""

import re
import time
from dataclasses import replace
from pathlib import Path

from fastapi.testclient import TestClient

import app.main as main
from app.collector import EMPTY
from app.slurm.models import Capabilities, Job, Node
from conftest import StubCollector

STATIC = Path(__file__).resolve().parent.parent / "static"
CAPS = Capabilities("24.11.5", "bibigrid", True, True, True, False, 300)


def with_cluster(monkeypatch, job_name="pulsar_41877"):
    node = Node("bibigrid-worker-abc123-0", "MIXED", frozenset({"CLOUD"}), 16, 4, 2.0, 64000, 8000, 50000, 0, 0, None)
    job = Job("1", "RUNNING", 60, 4, 8192, node.name, "None", "ubuntu", job_name)
    snap = replace(EMPTY, checked_at=1.0, data_at=1.0, caps=CAPS, workers=(node,), jobs=(job,))
    monkeypatch.setattr(main, "collector", StubCollector(snap))


def test_page_uses_only_relative_urls(byoc_files, monkeypatch):
    # The proxy serves the app under a stripped /<key_url>/ prefix: absolute paths would 404.
    byoc_files("pulsar_service: running\n")
    with_cluster(monkeypatch)
    html = TestClient(main.app).get("/").text
    assert not re.search(r'(src|href|action)="/', html)
    assert 'data-live-url="api/live"' in html
    assert "url(/" not in (STATIC / "css" / "style.css").read_text()
    assert not re.search(r"""fetch\(\s*['"`]/""", (STATIC / "js" / "main.js").read_text())


def test_slurm_text_is_escaped(byoc_files, monkeypatch):
    byoc_files("pulsar_service: running\n")
    with_cluster(monkeypatch, job_name="<script>x</script>")
    client = TestClient(main.app)
    page = client.get("/").text
    live = "".join(client.get("/api/live").json()["html"].values())
    for html in (page, live):
        assert "<script>x</script>" not in html and "&lt;script&gt;x&lt;/script&gt;" in html


def test_connect_card_folds_only_when_operational(byoc_files):
    byoc_files("pulsar_service: running\n")
    assert re.search(r'id="connect"[^>]*class="[^"]*\bcollapsed\b', TestClient(main.app).get("/").text)
    byoc_files("pulsar_service: waiting_for_mq\n")
    assert not re.search(r'id="connect"[^>]*class="[^"]*\bcollapsed\b', TestClient(main.app).get("/").text)


def test_waiting_page_shows_form_rows_in_galaxy_order_and_exact_text(byoc_files):
    byoc_files("pulsar_service: waiting_for_mq\nshared_directory: /vol/spool/pulsar\n")
    html = TestClient(main.app).get("/").text
    labels = ["RabbitMQ username", "RabbitMQ password", "Max CPU cores per job", "Max memory per job (GB)",
              "Min GPUs per job", "Max GPUs per job", "NFS share path"]
    values = html[html.index('class="vals"'):]  # step 3 also names "NFS share path"
    positions = [values.index(f">{label}<") for label in labels]
    assert positions == sorted(positions)
    assert ("The cluster is ready. Fill in the Galaxy form (https://&lt;Galaxy Server URL&gt;/user/information) "
            "using the information below; after a Galaxy admin activates your account (≈ 24 h), jobs start "
            "arriving. This page updates by itself.") in html


def test_live_endpoint_has_no_password(byoc_files, monkeypatch):
    byoc_files("pulsar_service: running\n")
    with_cluster(monkeypatch)
    response = TestClient(main.app).get("/api/live")
    assert response.status_code == 200 and "secretpw0123" not in response.text
    assert set(response.json()["html"]) == {"strip", "tiles", "workers", "jobsnow", "joblist", "events", "history"}


def test_hidden_jobs_show_no_zero_count(byoc_files, monkeypatch):
    byoc_files("pulsar_service: running\n")
    with_cluster(monkeypatch)
    snap = main.collector.current()
    monkeypatch.setattr(main, "collector", StubCollector(replace(snap, caps=replace(CAPS, private_jobs=True))))
    html = TestClient(main.app).get("/api/live").json()["html"]["jobsnow"]
    assert "jobs in Slurm" not in html and "hides other users' jobs" in html


def test_times_are_marked_for_local_display(byoc_files, monkeypatch):
    # The server cannot know the viewer's time zone: it writes UTC inside <time>, main.js rewrites it.
    byoc_files('pulsar_service: running\npulsar_service_checked: "2026-12-16T12:34:56Z"\n')
    with_cluster(monkeypatch)
    snap = replace(main.collector.current(), checked_at=time.time(), slurm_error="timed out",
                   error_since=1_797_942_000.0)  # 12:20 UTC
    monkeypatch.setattr(main, "collector", StubCollector(snap))
    strip = TestClient(main.app).get("/api/live").json()["html"]["strip"]
    assert '<time datetime="2026-12-22T12:20:00Z" data-fmt="hm">12:20 UTC</time>' in strip
    assert '<time datetime="2026-12-16T12:34:56Z" data-fmt="dt">2026-12-16 12:34 UTC</time>' in strip


def test_gpu_column_uses_compact_table_and_marks_workers_without_gpus(byoc_files, monkeypatch):
    # Four bar columns do not fit the Workers card at normal widths unless the table is compact.
    byoc_files("pulsar_service: running\n")
    gpu = Node("worker-gpu", "MIXED", frozenset(), 16, 4, 2.0, 64000, 8000, 50000, 2, 1, None)
    cpu = Node("worker-cpu", "MIXED", frozenset(), 16, 4, 2.0, 64000, 8000, 50000, 0, 0, None)
    caps = replace(CAPS, gpu_gres=True)
    snap = replace(EMPTY, checked_at=1.0, data_at=1.0, caps=caps, workers=(gpu, cpu))
    monkeypatch.setattr(main, "collector", StubCollector(snap))
    html = TestClient(main.app).get("/").text
    assert re.search(r'<table class="wtab gpu">', html)
    cpu_row = html[html.index(">worker-cpu<"):]
    cpu_row = cpu_row[:cpu_row.index("</tr>")]
    assert re.search(r'<td><span class="na"[^>]*>–</span></td>', cpu_row)

    monkeypatch.setattr(main, "collector", StubCollector(replace(snap, workers=(cpu,))))
    assert '<table class="wtab">' in TestClient(main.app).get("/").text
