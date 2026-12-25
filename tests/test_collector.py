"""The background collector: one Slurm poll -> one immutable Snapshot (+ activity events)."""

import os
import time
from pathlib import Path
from types import SimpleNamespace

import pytest

from app.collector import EMPTY, Collector, Storage
from app.slurm.commands import CommandResult, run
from app.store import HistoryStore

FAKE_BIN = Path(__file__).resolve().parent.parent / "dev" / "fake-slurm" / "bin"
# The fake sacct stamps times relative to the real clock, so the test clock starts there too.
NOW = float(int(time.time()))


class Clock:
    def __init__(self):
        self.t = NOW

    def __call__(self):
        return self.t


@pytest.fixture
def slurm(monkeypatch):
    """Runs the fake Slurm binaries; .use(scenario) switches the cluster, .calls records commands."""
    monkeypatch.setenv("PATH", f"{FAKE_BIN}{os.pathsep}{os.environ['PATH']}")
    calls = []

    def runner(args, timeout=10.0):
        calls.append(tuple(args))
        return run(args, timeout)

    def use(scenario):
        monkeypatch.setenv("FAKE_SLURM_SCENARIO", scenario)

    use("healthy")
    return SimpleNamespace(runner=runner, calls=calls, use=use)


def disk(used_pct):
    total = 1000
    return lambda path: SimpleNamespace(f_blocks=total, f_bfree=total - used_pct * 10, f_frsize=1024 ** 2)


def make(slurm, service="OPERATIONAL", statvfs=None, shared="/vol/spool/pulsar", **kw):
    state = {"service": service}
    clock = Clock()
    c = Collector(
        runner=slurm.runner,
        store=HistoryStore(None),
        shared_dir=lambda: shared,
        service_state=lambda: state["service"],
        clock=clock,
        local_host="testhost",
        statvfs=statvfs or disk(41),
        **kw,
    )
    return c, clock, state


def test_current_is_empty_before_first_poll(slurm):
    c, _, _ = make(slurm)
    assert c.current() is EMPTY and EMPTY.checked_at is None


def test_snapshot_from_healthy_fixtures(slurm):
    c, _, _ = make(slurm)
    snap = c.collect_once()
    assert c.current() is snap
    assert snap.slurm_available and snap.slurm_error is None and snap.checked_at == NOW == snap.data_at
    assert [w.name for w in snap.workers] == [f"bibigrid-worker-abc123-{i}" for i in range(5)]  # no master
    assert {j.state for j in snap.jobs} == {"RUNNING", "PENDING"}  # ended jobs are not "current"
    assert len(snap.jobs) == 8
    assert snap.caps.tracks_memory and snap.history_source == "sacct"
    assert snap.history and all(f.end is not None for f in snap.history)
    assert {f.state for f in snap.history} >= {"COMPLETED", "OUT_OF_MEMORY", "TIMEOUT", "FAILED", "CANCELLED"}
    assert snap.storage == Storage("/vol/spool/pulsar", 1000 * 1024 ** 2, 410 * 1024 ** 2)


def test_no_scontrol_means_not_available(slurm):
    calls = []

    def missing(args, timeout=10.0):
        calls.append(args)
        return CommandResult(ok=False, error="scontrol not found", missing=True)

    slurm.runner = missing
    c, _, _ = make(slurm)
    snap = c.collect_once()
    assert not snap.slurm_available and snap.checked_at == NOW and snap.workers == ()
    assert len(calls) == 1  # nothing else is tried


def test_failed_poll_keeps_last_good_data(slurm):
    c, clock, _ = make(slurm)
    good = c.collect_once()
    slurm.use("slurm-broken")
    clock.t += 15
    bad = c.collect_once()
    assert bad.workers == good.workers and bad.jobs == good.jobs and bad.data_at == NOW
    assert "Unable to contact slurm controller" in bad.slurm_error and bad.error_since == NOW + 15
    clock.t += 15
    assert c.collect_once().error_since == NOW + 15  # first failure time is kept
    slurm.use("healthy")
    clock.t += 15
    back = c.collect_once()
    assert back.slurm_error is None and back.error_since is None and back.data_at == NOW + 45


def test_no_accounting_uses_collector_history(slurm):
    slurm.use("no-accounting")
    c, _, _ = make(slurm)
    snap = c.collect_once()
    assert snap.history_source == "collector" and snap.history_since is not None
    assert {f.job_id for f in snap.history} == {"48190", "48195"}  # ended jobs seen in squeue
    assert not any(call[0] == "sacct" for call in slurm.calls)


def test_sacct_failure_falls_back_to_collector_history(slurm, monkeypatch):
    c, _, _ = make(slurm)
    monkeypatch.setenv("FAKE_SLURM_FIXTURES", str(Path(__file__).parent / "fixtures" / "slurm"))
    original = slurm.runner

    def no_sacct(args, timeout=10.0):
        if args[0] == "sacct":
            return CommandResult(ok=False, error="sacct: error: Problem talking to the database")
        return original(args, timeout)

    c._runner = no_sacct
    assert c.collect_once().history_source == "collector"


def test_completion_seen_in_squeue_is_recorded_once(slurm):
    c, clock, _ = make(slurm)
    c.collect_once()
    clock.t += 15
    c.collect_once()
    ended = c._store.completions_since(0)
    assert sorted(f.job_id for f in ended) == ["48190", "48195"] and all(f.end == NOW for f in ended)


def test_first_snapshot_emits_no_events(slurm):
    slurm.use("worker-down")
    c, _, _ = make(slurm)
    assert c.collect_once().events == ()


def test_worker_down_emits_event_once(slurm):
    c, clock, _ = make(slurm)
    c.collect_once()
    slurm.use("worker-down")
    clock.t += 15
    first = c.collect_once()
    clock.t += 15
    second = c.collect_once()
    down = [e for e in second.events if "worker-abc123-2" in e.text]
    assert len(down) == 1 and down[0].kind == "crit" and down[0].text == "bibigrid-worker-abc123-2 is down: Not responding"
    assert down[0] in first.events
    slurm.use("healthy")
    clock.t += 15
    back = c.collect_once().events[0]
    assert (back.kind, back.text) == ("good", "bibigrid-worker-abc123-2 is back")


def test_new_failure_in_squeue_emits_event(slurm):
    slurm.use("idle")
    c, clock, _ = make(slurm)
    c.collect_once()
    slurm.use("healthy")
    clock.t += 15
    texts = [e.text for e in c.collect_once().events]
    assert "Galaxy job 41877 failed: Out of memory" in texts


def test_service_state_change_emits_event(slurm):
    c, clock, state = make(slurm, service="WAITING")
    c.collect_once()
    state["service"] = "OPERATIONAL"
    clock.t += 15
    e = c.collect_once().events[0]
    assert (e.kind, e.icon, e.text) == ("good", "link", "Pulsar connected to Galaxy")


def test_storage_crossing_thresholds_emits_events(slurm):
    pct = {"v": 80}
    c, clock, _ = make(slurm, statvfs=lambda p: disk(pct["v"])(p))
    c.collect_once()
    pct["v"] = 90
    clock.t += 15
    assert [(e.kind, e.text) for e in c.collect_once().events][:1] == [("warn", "Shared storage 90% full")]
    pct["v"] = 96
    clock.t += 15
    assert c.collect_once().events[0].kind == "crit"


def test_storage_none_when_dir_missing(slurm, tmp_path):
    c, _, _ = make(slurm, statvfs=os.statvfs, shared=str(tmp_path / "missing"))
    assert c.collect_once().storage is None
    c2, _, _ = make(slurm, shared=None)
    assert c2.collect_once().storage is None


def test_caps_cached_for_caps_every(slurm):
    c, clock, _ = make(slurm, caps_every=600)
    for _ in range(3):
        c.collect_once()
        clock.t += 15
    clock.t += 600
    c.collect_once()
    assert sum(1 for call in slurm.calls if call[:3] == ("scontrol", "show", "config")) == 2


def test_start_and_stop_background_thread(slurm):
    c, _, _ = make(slurm, poll_seconds=0.05)
    c.start()
    try:
        for _ in range(100):
            if c.current().checked_at is not None:
                break
            time.sleep(0.02)
        assert c.current().checked_at is not None
    finally:
        c.stop()


def test_store_errors_do_not_break_the_snapshot(slurm):
    import sqlite3

    c, clock, _ = make(slurm)
    c.collect_once()

    def broken(*args, **kwargs):
        raise sqlite3.OperationalError("database or disk is full")

    for name in ("record_completions", "record_event", "recent_events", "prune", "completions_since"):
        setattr(c._store, name, broken)
    clock.t += 15
    snap = c.collect_once()
    assert snap.checked_at == clock.t and len(snap.workers) == 5 and snap.events == ()
