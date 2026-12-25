"""The verdict: one plain-language answer to "is my cluster healthy, and are my jobs moving?"."""

import time
from dataclasses import dataclass

from app.collector import STORAGE_CRIT, STORAGE_WARN, Snapshot
from app.slurm.describe import job_group, worker_state

WAITING_TEXT = (
    "The cluster is ready. Fill in the Galaxy form (https://<Galaxy Server URL>/user/information) "
    "using the information below; after a Galaxy admin activates your account (≈ 24 h), jobs start "
    "arriving. This page updates by itself."
)


@dataclass(frozen=True)
class Verdict:
    level: str  # good | warn | crit | info
    title: str
    template: str  # "{0}", "{1}" mark the moments in ``times``
    times: tuple[float, ...] = ()

    @property
    def text(self) -> str:
        """Plain text with times in UTC (api/status, no-JS fallback)."""
        return self.template.format(*(_hhmm(t) for t in self.times)) if self.times else self.template


def _hhmm(ts: float) -> str:
    return time.strftime("%H:%M UTC", time.gmtime(ts))


def _cant_read(first: str, since: float, data_at: float | None) -> Verdict:
    if data_at:
        return Verdict("warn", "Can't read cluster status", first + " The numbers below are from {1}.", (since, data_at))
    return Verdict("warn", "Can't read cluster status", first, (since,))


def verdict(service_state: str, snap: Snapshot, now: float, stale_after: float | None = None) -> Verdict:
    """First matching rule wins.

    ``stale_after``: seconds after which an unchanged snapshot means the collector has stalled.
    """
    if service_state == "UNAVAILABLE":
        return Verdict("crit", "Registration details not available yet",
                       "The information needed to register your cluster with Galaxy is not present yet. "
                       "Please contact your administrator or wait for the service to be provisioned.")
    if service_state == "FAILED":
        return Verdict("crit", "Pulsar is not running",
                       "Galaxy cannot send jobs to this cluster. This page is checked every few minutes; "
                       "if this stays, ask your administrator to check the Pulsar service.")
    if service_state == "WAITING":
        return Verdict("info", "Waiting for Galaxy", WAITING_TEXT)
    if not snap.slurm_available:
        return Verdict("good", "Connected to Galaxy", "Cluster status is only available on the cluster's master node.")
    if snap.checked_at is None:
        return Verdict("good", "Connected to Galaxy", "Collecting cluster status…")
    if stale_after is not None and now - snap.checked_at > stale_after:
        return _cant_read("The cluster status has not been updated since {0}.", snap.checked_at, snap.data_at)
    if snap.slurm_error:
        return _cant_read("Slurm has not answered since {0}.", snap.error_since or now, snap.data_at)

    states = [(w, worker_state(w)) for w in snap.workers]
    broken = [(w, s) for w, s in states if s in ("down", "drained")]
    if len(broken) > 1:
        return Verdict("crit", f"Needs attention: {len(broken)} workers are down",
                       f"Slurm cannot use {', '.join(w.name for w, _ in broken)}. Restart them in SimpleVM; "
                       "the other workers keep running jobs.")
    if broken:
        w, s = broken[0]
        if s == "down":
            return Verdict("crit", f"Needs attention: {w.name} is down",
                           "Slurm cannot reach it. Restart the VM in SimpleVM; the other workers keep running jobs.")
        return Verdict("crit", f"Needs attention: {w.name} is drained",
                       f"Slurm stopped sending jobs to it: {w.reason or 'no reason given'}.")

    if snap.storage and snap.storage.pct >= STORAGE_WARN:
        text = (f"{snap.storage.pct}% of {snap.storage.path} is used. "
                "Jobs fail when it runs out of space; free some space.")
        if snap.storage.pct >= STORAGE_CRIT:
            return Verdict("crit", "Shared storage almost full", text)
        return Verdict("warn", "Shared storage filling up", text)

    waiting = sum(1 for j in snap.jobs if job_group(j.state) == "waiting")
    awake = [s for _, s in states if s not in ("sleeping", "starting")]
    if waiting and awake and all(s == "full" for s in awake):
        return Verdict("warn", "Busy: all workers are full",
                       f"{waiting} jobs are waiting and will start as running ones finish. Nothing is broken.")
    return Verdict("good", "All good", "Pulsar is connected to Galaxy, all workers are up and jobs start without delay.")
