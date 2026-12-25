"""The small history store: recent activity and the collector's own job completions."""

import os

import pytest

from app.slurm.models import FinishedJob
from app.store import _SCHEMA, Event, HistoryStore

NOW = 1_800_000_000.0


def fin(job_id, end, state="COMPLETED"):
    return FinishedJob(job_id, state, "0:0", end, "ubuntu", f"pulsar_{job_id}")


def test_persists_across_instances(tmp_path):
    store = HistoryStore(str(tmp_path))
    store.record_completions([fin("1", NOW)])
    store.record_event(Event(NOW, "good", "ok", "worker-1 is back"))
    again = HistoryStore(str(tmp_path))
    assert again.persistent and [f.job_id for f in again.completions_since(0)] == ["1"]
    assert again.recent_events()[0].text == "worker-1 is back"


def test_creates_missing_directory(tmp_path):
    assert HistoryStore(str(tmp_path / "var")).persistent


@pytest.mark.skipif(os.geteuid() == 0, reason="root can write anywhere")
def test_unwritable_dir_falls_back_to_memory(tmp_path):
    locked = tmp_path / "locked"
    locked.mkdir()
    locked.chmod(0o500)
    try:
        store = HistoryStore(str(locked))
        assert not store.persistent
        store.record_completions([fin("1", NOW)])  # still works, in memory
        assert len(store.completions_since(0)) == 1
    finally:
        locked.chmod(0o700)


def test_none_directory_is_memory_only():
    assert not HistoryStore(None).persistent


def test_record_completions_returns_only_new():
    store = HistoryStore(None)
    assert [f.job_id for f in store.record_completions([fin("1", NOW), fin("2", NOW)])] == ["1", "2"]
    assert [f.job_id for f in store.record_completions([fin("2", NOW), fin("3", NOW)])] == ["3"]


def test_completions_since_ordered_by_end():
    store = HistoryStore(None)
    store.record_completions([fin("a", NOW - 10), fin("b", NOW - 30), fin("c", NOW - 20)])
    assert [f.job_id for f in store.completions_since(NOW - 25)] == ["c", "a"]


def test_prune_keeps_24h_and_50_events():
    store = HistoryStore(None)
    store.record_completions([fin("old", NOW - 86400 - 1), fin("new", NOW - 60)])
    for i in range(60):
        store.record_event(Event(NOW - 1000 + i, "info", "clock", f"e{i}"))
    store.prune(NOW)
    assert [f.job_id for f in store.completions_since(0)] == ["new"]
    events = store.recent_events(limit=100)
    assert len(events) == 50 and events[0].text == "e59" and events[-1].text == "e10"


def test_recent_events_newest_first():
    store = HistoryStore(None)
    store.record_event(Event(NOW - 5, "info", "clock", "older"))
    store.record_event(Event(NOW, "crit", "alert", "newer"))
    assert [e.text for e in store.recent_events()] == ["newer", "older"]


def test_since_is_set():
    assert HistoryStore(None).since > 0


@pytest.mark.skipif(os.geteuid() == 0, reason="root can write anywhere")
def test_readonly_database_falls_back_to_memory(tmp_path):
    import sqlite3

    db = tmp_path / "history.sqlite3"
    conn = sqlite3.connect(db)
    conn.executescript(_SCHEMA)  # full schema, but no "since" row: only the INSERT in __init__ writes
    conn.commit()
    conn.close()
    db.chmod(0o444)
    store = HistoryStore(str(tmp_path))  # must not raise: the page would not start
    assert not store.persistent
