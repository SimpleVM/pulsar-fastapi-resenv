"""The view model behind the page and api/status: Snapshot -> plain, JSON-safe data."""

import json
from dataclasses import replace

import pytest
from fastapi.testclient import TestClient

import app.main as main
from app.collector import EMPTY, Snapshot, Storage
from app.slurm.describe import DEFAULT_JOB_NAME_PATTERN
from app.slurm.models import Capabilities, FinishedJob, Job, Node
from app.store import Event
from app.view import ago, build_view, expand_hostlist

NOW = 1_800_000_000.0
CAPS = Capabilities("24.11.5", "bibigrid", True, True, True, False, 300)


def node(name, state="MIXED+CLOUD", alloc=8, total=16, mem=65536, amem=16384, free=40000, gpus=0, agpus=0, load=6.4):
    base, *flags = state.split("+")
    return Node(name, base, frozenset(flags), total, alloc, load, mem, amem, free, gpus, agpus, None)


def job(job_id, state, name, nodes="w1", user="ubuntu", reason="None", cpus=4, mem=8192, used=600):
    return Job(job_id, state, used, cpus, mem, nodes, reason, user, name)


def snap(**kw):
    base = replace(
        EMPTY, checked_at=NOW, data_at=NOW, caps=CAPS,
        workers=(node("w1"), node("w2", "IDLE+CLOUD", 0, amem=0, free=60000, load=0.1)),
        jobs=(job("10", "RUNNING", "pulsar_41877"), job("11", "RUNNING", "bash"),
              job("12", "PENDING", "pulsar_41878", nodes="", reason="Priority", used=0)),
        history=(FinishedJob("9", "OUT_OF_MEMORY", "0:125", NOW - 7200, "ubuntu", "pulsar_41800"),
                 FinishedJob("8", "COMPLETED", "0:0", NOW - 60, "ubuntu", "pulsar_41801")),
        history_source="sacct", storage=Storage("/vol/spool/pulsar", 1000 * 1024 ** 3, 410 * 1024 ** 3),
        events=(Event(NOW - 120, "crit", "alert", "w3 is down: Not responding"),),
    )
    return replace(base, **kw)


def view(s=None, state="OPERATIONAL", **kw):
    return build_view(state, kw.get("message"), kw.get("last_checked"), s or snap(), NOW, 15, DEFAULT_JOB_NAME_PATTERN)


def tile(v, key):
    return next(t for t in v["tiles"] if t["key"] == key)


def test_view_before_first_poll():
    v = view(EMPTY)
    assert v["meta"]["collecting"] is True and v["tiles"] == [] and v["workers"] == []
    assert v["verdict"]["text"] == "Collecting cluster status…"


def test_view_no_slurm():
    v = view(replace(EMPTY, checked_at=NOW, slurm_available=False))
    assert v["meta"]["slurm_available"] is False and v["tiles"] == []


def test_view_tiles_in_order_with_used_and_total():
    v = view()
    assert [t["key"] for t in v["tiles"]] == ["workers", "cpus", "memory", "jobs", "storage"]  # no GPU workers
    cpus = tile(v, "cpus")
    assert (cpus["value"], cpus["total"], cpus["pct"], cpus["foot"]) == (8, 32, 25, "24 free")
    assert tile(v, "workers")["value"] == 2 and tile(v, "workers")["foot"] == "all responding"
    storage = tile(v, "storage")
    assert (storage["value"], storage["total"], storage["pct"]) == (410, 1000, 41)


def test_view_memory_label_follows_capabilities():
    assert tile(view(), "memory")["label"] == "Memory reserved"
    assert tile(view(), "memory")["value"] == 16  # GiB reserved
    no_mem = view(snap(caps=replace(CAPS, tracks_memory=False)))
    memory = tile(no_mem, "memory")
    assert memory["label"] == "Memory in use (OS)" and memory["value"] == round((131072 - 100000) / 1024)


def test_view_hides_gpus_without_gpu_workers():
    assert "gpus" not in [t["key"] for t in view()["tiles"]]
    with_gpu = view(snap(workers=(node("w1", gpus=2, agpus=1), node("w2"))))
    assert (tile(with_gpu, "gpus")["value"], tile(with_gpu, "gpus")["total"]) == (1, 2)
    no_gres = view(snap(caps=replace(CAPS, gpu_gres=False), workers=(node("w1", gpus=2),)))
    assert "gpus" not in [t["key"] for t in no_gres["tiles"]]


def test_view_down_worker_tile_and_rows():
    v = view(snap(workers=(node("w1"), node("w2", "DOWN+CLOUD+NOT_RESPONDING", 0))))
    workers = tile(v, "workers")
    assert (workers["value"], workers["total"], workers["foot"], workers["meter"]) == (1, 2, "w2 is down", "bad")
    row = v["workers"][1]
    assert (row["state"], row["label"]) == ("down", "Down")


def test_view_worker_rows():
    row = view()["workers"][0]
    assert row == {
        "name": "w1", "state": "mixed", "label": "Partly used", "cpus_alloc": 8, "cpus_total": 16,
        "mem_gib": 16, "mem_total_gib": 64, "gpus_alloc": 0, "gpus_total": 0,
        "load_pct": 40, "load_hot": False, "jobs": 2, "reason": None,
    }


def test_view_counts_galaxy_and_other_jobs():
    jobs = view()["jobs"]
    assert {k: jobs[k] for k in ("total", "running", "waiting", "finishing", "galaxy", "other")} == {
        "total": 3, "running": 2, "waiting": 1, "finishing": 0, "galaxy": 2, "other": 1}
    first = jobs["rows"][0]
    assert (first["job_id"], first["kind"], first["galaxy_id"]) == ("10", "galaxy", "41877")
    assert jobs["rows"][1]["kind"] == "other"
    assert jobs["rows"][-1]["reason_text"] == "queued behind earlier jobs"
    assert jobs["reasons"] == [{"count": 1, "text": "queued behind earlier jobs"}]


def test_view_failures_newest_first_with_plain_text():
    failures = view()["jobs"]["failures"]
    assert failures == [{"job_id": "9", "galaxy_id": "41800", "user": "ubuntu", "text": "Out of memory",
                         "ago": "2 h ago"}]


def test_history_has_24_hourly_buckets():
    h = view()["history"]
    assert len(h["buckets"]) == 24 and h["source"] == "sacct"
    assert sum(b["ok"] for b in h["buckets"]) == 1 and sum(b["failed"] for b in h["buckets"]) == 1
    assert h["buckets"][-1]["start"] <= NOW < h["buckets"][-1]["start"] + 3600  # newest bucket is the current hour


def test_view_events_have_relative_times():
    assert view()["events"] == [{"kind": "crit", "icon": "alert", "text": "w3 is down: Not responding", "ago": "2 min ago"}]


def test_view_verdict_and_chips():
    v = view()
    assert v["verdict"]["title"] == "All good"
    assert [c["label"] for c in v["chips"]] == ["Galaxy", "Workers", "Jobs"]
    assert v["chips"][1]["value"] == "2/2" and v["chips"][2]["value"] == "2 running · 1 waiting"


def test_view_waiting_has_message_and_galaxy_chip():
    v = view(state="WAITING", message="RabbitMQ refused")
    assert v["verdict"]["message"] == "RabbitMQ refused" and v["chips"][0]["value"] == "waiting"
    assert v["meta"]["connected"] is False


@pytest.mark.parametrize(("seconds", "text"), [(5, "just now"), (125, "2 min ago"), (7300, "2 h ago"), (3 * 86400, "3 d ago")])
def test_ago(seconds, text):
    assert ago(NOW - seconds, NOW) == text


@pytest.mark.parametrize(("hosts", "names"), [("w1", ["w1"]), ("w[1-3]", ["w1", "w2", "w3"]),
                                              ("w[01-02,5],x", ["w01", "w02", "w5", "x"]), ("", [])])
def test_expand_hostlist(hosts, names):
    assert expand_hostlist(hosts) == names


def test_view_never_contains_password():
    assert "secretpw0123" not in json.dumps(view())


# ---- api/status ----

def test_api_status_returns_view(byoc_files):
    byoc_files("pulsar_service: running\n")
    data = TestClient(main.app).get("/api/status").json()
    assert data["meta"]["service_state"] == "OPERATIONAL" and data["verdict"]["title"] == "Connected to Galaxy"
    assert "secretpw0123" not in json.dumps(data)
