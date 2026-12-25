"""The one-sentence verdict at the top of the page: first matching rule wins."""

from dataclasses import replace
from datetime import datetime, timezone

from app.collector import EMPTY, Storage
from app.slurm.models import Capabilities, Job, Node
from app.verdict import WAITING_TEXT, verdict

NOW = datetime(2026, 12, 22, 14, 30, tzinfo=timezone.utc).timestamp()
CAPS = Capabilities("24.11.5", "bibigrid", True, True, True, False, 300)


def worker(name="w1", state="MIXED+CLOUD", alloc=8, reason=None):
    base, *flags = state.split("+")
    return Node(name, base, frozenset(flags), 16, alloc, 1.0, 64000, 0, 1000, 0, 0, reason)


def job(state="RUNNING"):
    return Job("1", state, 0, 1, 0, "", "Priority" if state == "PENDING" else "None", "ubuntu", "pulsar_1")


def snap(**kw):
    base = replace(EMPTY, checked_at=NOW, data_at=NOW, caps=CAPS, workers=(worker("w1"), worker("w2", "IDLE+CLOUD", 0)))
    return replace(base, **kw)


def test_rule_1_unavailable():
    v = verdict("UNAVAILABLE", snap(), NOW)
    assert (v.level, v.title) == ("crit", "Registration details not available yet")


def test_rule_2_failed():
    v = verdict("FAILED", snap(), NOW)
    assert (v.level, v.title) == ("crit", "Pulsar is not running")


def test_rule_3_waiting_text_verbatim():
    v = verdict("WAITING", snap(), NOW)
    assert (v.level, v.title, v.text) == ("info", "Waiting for Galaxy", WAITING_TEXT)
    assert WAITING_TEXT == (
        "The cluster is ready. Fill in the Galaxy form (https://<Galaxy Server URL>/user/information) "
        "using the information below; after a Galaxy admin activates your account (≈ 24 h), jobs start "
        "arriving. This page updates by itself."
    )


def test_rule_4_no_slurm_here():
    v = verdict("OPERATIONAL", snap(slurm_available=False), NOW)
    assert (v.level, v.title, v.text) == ("good", "Connected to Galaxy",
                                          "Cluster status is only available on the cluster's master node.")


def test_rule_5_collecting():
    v = verdict("OPERATIONAL", EMPTY, NOW)
    assert (v.level, v.title, v.text) == ("good", "Connected to Galaxy", "Collecting cluster status…")


def test_rule_6_slurm_error_text():
    v = verdict("OPERATIONAL", snap(slurm_error="timed out", error_since=NOW - 600, data_at=NOW - 615), NOW)
    assert (v.level, v.title) == ("warn", "Can't read cluster status")
    assert v.text == "Slurm has not answered since 14:20 UTC. The numbers below are from 14:19 UTC."


def test_rule_6_slurm_error_before_any_data():
    v = verdict("OPERATIONAL", snap(slurm_error="timed out", error_since=NOW, data_at=None, workers=()), NOW)
    assert v.text == "Slurm has not answered since 14:30 UTC."


def test_rule_7_one_worker_down():
    v = verdict("OPERATIONAL", snap(workers=(worker("w1"), worker("w2", "DOWN+CLOUD+NOT_RESPONDING", 0, "Not responding"))), NOW)
    assert (v.level, v.title) == ("crit", "Needs attention: w2 is down")
    assert v.text == "Slurm cannot reach it. Restart the VM in SimpleVM; the other workers keep running jobs."


def test_rule_7_drained_worker():
    v = verdict("OPERATIONAL", snap(workers=(worker("w1"), worker("w2", "IDLE+DRAIN", 0, "disk full"))), NOW)
    assert (v.title, v.text) == ("Needs attention: w2 is drained", "Slurm stopped sending jobs to it: disk full.")


def test_rule_7_several_down():
    down = tuple(worker(f"w{i}", "DOWN+CLOUD", 0) for i in range(3))
    assert verdict("OPERATIONAL", snap(workers=down), NOW).title == "Needs attention: 3 workers are down"


def test_rule_7_draining_does_not_count():
    v = verdict("OPERATIONAL", snap(workers=(worker("w1", "MIXED+DRAIN"),)), NOW)
    assert v.level == "good"


def test_sleeping_workers_are_not_down():
    v = verdict("OPERATIONAL", snap(workers=(worker("w1"), worker("w2", "IDLE+CLOUD+POWERED_DOWN", 0))), NOW)
    assert v.title == "All good"


def test_rule_8_storage_critical_and_warning():
    crit = verdict("OPERATIONAL", snap(storage=Storage("/vol/spool/pulsar", 100, 96)), NOW)
    assert (crit.level, crit.title) == ("crit", "Shared storage almost full")
    assert crit.text == "96% of /vol/spool/pulsar is used. Jobs fail when it runs out of space; free some space."
    warn = verdict("OPERATIONAL", snap(storage=Storage("/vol/spool/pulsar", 100, 85)), NOW)
    assert (warn.level, warn.title) == ("warn", "Shared storage filling up")


def test_rule_9_busy():
    full = (worker("w1", "ALLOCATED+CLOUD", 16), worker("w2", "ALLOCATED+CLOUD", 16))
    v = verdict("OPERATIONAL", snap(workers=full, jobs=(job(), job("PENDING"), job("PENDING"))), NOW)
    assert (v.level, v.title) == ("warn", "Busy: all workers are full")
    assert v.text == "2 jobs are waiting and will start as running ones finish. Nothing is broken."


def test_busy_needs_all_awake_workers_full():
    mixed = (worker("w1", "ALLOCATED+CLOUD", 16), worker("w2", "MIXED+CLOUD", 8))
    assert verdict("OPERATIONAL", snap(workers=mixed, jobs=(job("PENDING"),)), NOW).title == "All good"
    asleep = (worker("w1", "ALLOCATED+CLOUD", 16), worker("w2", "IDLE+POWERED_DOWN", 0))
    assert verdict("OPERATIONAL", snap(workers=asleep, jobs=(job("PENDING"),)), NOW).title.startswith("Busy")


def test_rule_10_all_good():
    v = verdict("OPERATIONAL", snap(jobs=(job(),)), NOW)
    assert (v.level, v.title, v.text) == (
        "good", "All good", "Pulsar is connected to Galaxy, all workers are up and jobs start without delay.")


def test_stale_snapshot_is_not_shown_as_good():
    # The collector stopped publishing (crash, hung command): never keep showing "All good".
    v = verdict("OPERATIONAL", snap(checked_at=NOW - 600, data_at=NOW - 600), NOW, stale_after=90)
    assert (v.level, v.title) == ("warn", "Can't read cluster status")
    assert v.text == "The cluster status has not been updated since 14:20 UTC. The numbers below are from 14:20 UTC."
