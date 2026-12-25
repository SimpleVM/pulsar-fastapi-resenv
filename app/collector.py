"""Poll Slurm in the background and keep the latest cluster Snapshot.

Exactly one collector runs per app process, so Slurm is asked once per poll
interval no matter how many browser tabs are open. Requests only ever read
``Collector.current()``.
"""

import logging
import os
import socket
import threading
import time
from collections.abc import Callable
from dataclasses import dataclass, replace

from app.slurm.commands import CommandResult, run
from app.slurm.describe import (
    DEFAULT_EXCLUDE_NODES,
    DEFAULT_JOB_NAME_PATTERN,
    failure_text,
    galaxy_job_id,
    is_worker,
    job_group,
    worker_state,
)
from app.slurm.models import Capabilities, FinishedJob, Job, Node
from app.slurm.parse import SACCT_FIELDS, SQUEUE_FORMAT, parse_config, parse_jobs, parse_nodes, parse_sacct
from app.store import Event, HistoryStore

logger = logging.getLogger(__name__)

DAY = 86400
STORAGE_WARN, STORAGE_CRIT = 85, 95
_ACTIVE = {"running", "waiting", "finishing"}
_ENDED = {"ok", "failed"}
_UNHEALTHY = {"down", "drained", "draining"}


@dataclass(frozen=True)
class Storage:
    path: str
    total_bytes: int
    used_bytes: int

    @property
    def pct(self) -> int:
        return round(100 * self.used_bytes / self.total_bytes) if self.total_bytes else 0


@dataclass(frozen=True)
class Snapshot:
    checked_at: float | None  # last poll attempt
    data_at: float | None  # when workers/jobs were last read successfully
    slurm_available: bool
    slurm_error: str | None
    error_since: float | None
    caps: Capabilities | None
    workers: tuple[Node, ...]
    jobs: tuple[Job, ...]  # still in the queue: running / waiting / finishing
    history: tuple[FinishedJob, ...]  # ended in the last 24 h
    history_source: str  # "sacct" | "collector"
    history_since: float | None  # start of the collector's own record (None for sacct)
    history_persistent: bool
    storage: Storage | None
    events: tuple[Event, ...]


EMPTY = Snapshot(None, None, True, None, None, None, (), (), (), "collector", None, False, None, ())


class Collector:
    def __init__(
        self,
        runner: Callable[..., CommandResult] = run,
        store: HistoryStore | None = None,
        shared_dir: Callable[[], str | None] = lambda: None,
        service_state: Callable[[], str] = lambda: "OPERATIONAL",
        poll_seconds: float = 15,
        caps_every: float = 600,
        clock: Callable[[], float] = time.time,
        local_host: str | None = None,
        exclude_nodes: str = DEFAULT_EXCLUDE_NODES,
        job_name_pattern: str = DEFAULT_JOB_NAME_PATTERN,
        statvfs: Callable = os.statvfs,
    ):
        self._runner = runner
        self._store = store or HistoryStore(None)
        self._shared_dir = shared_dir
        self._service_state = service_state
        self.poll_seconds = poll_seconds
        self._caps_every = caps_every
        self._clock = clock
        self._local_host = local_host if local_host is not None else socket.gethostname()
        self._exclude = exclude_nodes
        self._job_pattern = job_name_pattern
        self._statvfs = statvfs
        self._snap = EMPTY
        self._caps: Capabilities | None = None
        self._caps_at = 0.0
        self._service: str | None = None
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None

    # ------------------------------------------------------------ public

    def current(self) -> Snapshot:
        return self._snap

    def start(self) -> None:
        if self._thread and self._thread.is_alive():
            return
        self._stop.clear()
        self._thread = threading.Thread(target=self._loop, name="slurm-collector", daemon=True)
        self._thread.start()

    def stop(self) -> None:
        self._stop.set()
        if self._thread:
            self._thread.join(timeout=5)

    def collect_once(self) -> Snapshot:
        now = self._clock()
        prev = self._snap
        service = self._service_state()
        storage = self._read_storage()

        caps_error = None
        if self._caps is None or now - self._caps_at >= self._caps_every:
            r = self._runner(["scontrol", "show", "config"])
            if r.missing:
                return self._publish(replace(EMPTY, checked_at=now, slurm_available=False, storage=storage,
                                             events=tuple(self._store_call("recent_events", default=[]))))
            if r.ok:
                self._caps, self._caps_at = parse_config(r.stdout), now
            else:
                caps_error = r.error

        nodes_r = self._runner(["scontrol", "show", "node", "--oneliner"])
        jobs_r = self._runner(["squeue", "-h", "-t", "all", "-o", SQUEUE_FORMAT])
        if nodes_r.missing or jobs_r.missing:
            return self._publish(replace(EMPTY, checked_at=now, slurm_available=False, storage=storage,
                                         events=tuple(self._store_call("recent_events", default=[]))))

        error = caps_error or (None if nodes_r.ok else nodes_r.error) or (None if jobs_r.ok else jobs_r.error)
        if self._caps is not None and nodes_r.ok and jobs_r.ok:
            workers = tuple(n for n in parse_nodes(nodes_r.stdout) if is_worker(n, self._local_host, self._exclude))
            all_jobs = parse_jobs(jobs_r.stdout)
            jobs = tuple(j for j in all_jobs if job_group(j.state) in _ACTIVE)
            ended = [FinishedJob(j.job_id, j.state, "", now, j.user, j.name)
                     for j in all_jobs if job_group(j.state) in _ENDED]
            new_ended = self._store_call("record_completions", ended, default=[])
            data_at, error, error_since = now, None, None
        else:
            workers, jobs, data_at, new_ended = prev.workers, prev.jobs, prev.data_at, []
            error = error or "Slurm configuration not read yet"
            error_since = prev.error_since or now
            logger.warning("Slurm poll failed: %s", error)

        history, source, since = self._history(now)
        snap = Snapshot(now, data_at, True, error, error_since, self._caps, workers, jobs, history, source,
                        since, self._store.persistent, storage, ())
        if prev.checked_at is not None:
            for event in self._events(prev, snap, service, new_ended):
                self._store_call("record_event", event)
        self._service = service
        self._store_call("prune", now)
        return self._publish(replace(snap, events=tuple(self._store_call("recent_events", default=[]))))

    # ------------------------------------------------------------ internals

    def _store_call(self, name: str, *args, default=None):
        """Store problems (full disk, locked file) degrade activity/history, never the snapshot."""
        try:
            return getattr(self._store, name)(*args)
        except Exception:
            logger.exception("history store %s failed", name)
            return default

    def _publish(self, snap: Snapshot) -> Snapshot:
        self._snap = snap
        return snap

    def _loop(self) -> None:
        while not self._stop.is_set():
            try:
                self.collect_once()
            except Exception:  # keep polling whatever happens; the page shows the age
                logger.exception("collector poll crashed")
            self._stop.wait(self.poll_seconds)

    def _read_storage(self) -> Storage | None:
        path = self._shared_dir()
        if not path:
            return None
        try:
            st = self._statvfs(path)
        except OSError:
            return None
        return Storage(path, st.f_blocks * st.f_frsize, (st.f_blocks - st.f_bfree) * st.f_frsize)

    def _history(self, now: float) -> tuple[tuple[FinishedJob, ...], str, float | None]:
        if self._caps is not None and self._caps.accounting:
            r = self._runner(["sacct", "-a", "-X", "-n", "-P", "-S", "now-24hours", "-o", SACCT_FIELDS])
            if r.ok:
                rows = [f for f in parse_sacct(r.stdout)
                        if f.end is not None and f.end >= now - DAY and job_group(f.state) in _ENDED]
                return tuple(sorted(rows, key=lambda f: f.end)), "sacct", None
            logger.info("sacct failed (%s); using the collector's own history", r.error)
        return tuple(self._store_call("completions_since", now - DAY, default=[])), "collector", self._store.since

    def _events(self, prev: Snapshot, snap: Snapshot, service: str, new_ended: list[FinishedJob]) -> list[Event]:
        now = snap.checked_at
        events = []
        before = {n.name: worker_state(n) for n in prev.workers}
        for n in snap.workers:
            old, new = before.get(n.name), worker_state(n)
            if old is None or old == new:
                continue
            reason = f": {n.reason}" if n.reason else ""
            if new == "down" and old != "down":
                events.append(Event(now, "crit", "alert", f"{n.name} is down{reason}"))
            elif new in ("drained", "draining") and old not in _UNHEALTHY:
                events.append(Event(now, "crit", "alert", f"{n.name} was drained{reason}"))
            elif old in _UNHEALTHY and new not in _UNHEALTHY:
                events.append(Event(now, "good", "ok", f"{n.name} is back"))
        if self._service is not None and service != self._service:
            change = {
                "OPERATIONAL": ("good", "link", "Pulsar connected to Galaxy"),
                "WAITING": ("info", "clock", "Pulsar is waiting for Galaxy"),
                "FAILED": ("crit", "alert", "Pulsar stopped"),
            }.get(service)
            if change:
                events.append(Event(now, *change))
        if prev.storage and snap.storage:
            for limit, kind in ((STORAGE_CRIT, "crit"), (STORAGE_WARN, "warn")):
                if prev.storage.pct < limit <= snap.storage.pct:
                    events.append(Event(now, kind, "disk", f"Shared storage {snap.storage.pct}% full"))
                    break
        for f in new_ended:
            if job_group(f.state) != "failed":
                continue
            gid = galaxy_job_id(f.name, self._job_pattern)
            who = f"Galaxy job {gid}" if gid else f"Job {f.job_id} ({f.user})"
            events.append(Event(now, "crit", "x", f"{who} failed: {failure_text(f.state, f.exit_code)}"))
        return events
