"""Turn Slurm states and reason codes into the page's plain language."""

import re
import socket
from collections import Counter

from app.slurm.models import Job, Node

# The master of a SimpleVM (BiBiGrid) cluster is a permanently drained node
# named bibigrid-master-<id>; it is not a worker.
DEFAULT_EXCLUDE_NODES = r"-master-"
# Pulsar names every Slurm job "pulsar_$job_id" (pulsar/managers/base/external.py);
# for Galaxy's MQ jobs job_id is the Galaxy job id (or a 32-char uuid hex).
DEFAULT_JOB_NAME_PATTERN = r"^pulsar_(?P<galaxy_id>[0-9]+|[0-9a-f]{32})$"

STATE_LABEL = {
    "idle": "Idle",
    "mixed": "Partly used",
    "full": "Full",
    "down": "Down",
    "drained": "Drained",
    "draining": "Draining",
    "sleeping": "Sleeping",
    "starting": "Starting",
    "unknown": "Unknown",
}

_SLEEPING = {"POWERED_DOWN", "POWERING_DOWN", "POWER"}  # POWER: Slurm 20.11 "powered down"
_STARTING = {"POWERING_UP", "POWER_UP"}


def worker_state(n: Node) -> str:
    """One of STATE_LABEL's keys. The CLOUD flag never matters: SimpleVM workers always carry it."""
    if n.flags & _SLEEPING:
        return "sleeping"
    if n.flags & _STARTING:
        return "starting"
    if n.base == "DOWN" or "NOT_RESPONDING" in n.flags:
        return "down"
    if n.flags & {"DRAIN", "FAIL"}:
        return "drained" if n.base == "IDLE" else "draining"
    return {"ALLOCATED": "full", "MIXED": "mixed", "IDLE": "idle"}.get(n.base, "unknown")


def is_worker(n: Node, local_host: str | None = None, exclude_pattern: str = DEFAULT_EXCLUDE_NODES) -> bool:
    """False for the node this app runs on and for nodes matching exclude_pattern."""
    host = local_host if local_host is not None else socket.gethostname()
    short = host.split(".")[0]
    if n.name in (host, short):
        return False
    return not (exclude_pattern and re.search(exclude_pattern, n.name))


_GROUPS = {
    "running": {"RUNNING", "CONFIGURING", "RESIZING", "SUSPENDED", "STOPPED"},
    "waiting": {"PENDING", "REQUEUED", "REQUEUE_HOLD", "REQUEUE_FED", "RESV_DEL_HOLD", "SPECIAL_EXIT"},
    "finishing": {"COMPLETING", "STAGE_OUT", "SIGNALING"},
    "ok": {"COMPLETED"},
    "failed": {"FAILED", "OUT_OF_MEMORY", "TIMEOUT", "NODE_FAIL", "BOOT_FAIL", "DEADLINE", "PREEMPTED", "CANCELLED"},
}
_GROUP_OF = {state: group for group, states in _GROUPS.items() for state in states}


def job_group(state: str) -> str:
    """running / waiting / finishing (still in the queue), ok / failed (ended), or ignored."""
    return _GROUP_OF.get(state, "ignored")


def galaxy_job_id(name: str, pattern: str = DEFAULT_JOB_NAME_PATTERN) -> str | None:
    m = re.search(pattern, name)
    return m.group("galaxy_id") if m else None


_REASON_TEXT = {
    "Resources": "waiting for free CPUs or memory",
    "ReqNodeNotAvail": "need a worker that is down",
    "NodeDown": "need a worker that is down",
    "Dependency": "waiting for another job to finish",
    "BeginTime": "scheduled to start later",
    "JobHeldUser": "on hold",
    "JobHeldAdmin": "on hold",
}


def reason_code(job: Job) -> str:
    """squeue %r can carry details after a comma ("ReqNodeNotAvail, UnavailableNodes:x")."""
    return job.reason.split(",")[0].strip()


def reason_text(code: str, blocked_on_resources: bool) -> str:
    """Slurm gives only the first blocked job "Resources"; the ones queued behind it say "Priority"."""
    if code == "Priority":
        return ("queued behind jobs waiting for free CPUs or memory" if blocked_on_resources
                else "queued behind earlier jobs")
    return _REASON_TEXT.get(code, f"waiting ({code})")


def waiting_reasons(jobs: list[Job]) -> list[tuple[int, str]]:
    """Grouped plain-language reasons for the waiting jobs, most common first."""
    codes = [reason_code(j) for j in jobs if job_group(j.state) == "waiting"]
    blocked = "Resources" in codes
    texts = Counter(reason_text(code, blocked) for code in codes)
    return [(n, t) for t, n in sorted(texts.items(), key=lambda kv: (-kv[1], kv[0]))]


_FAILURE_TEXT = {
    "OUT_OF_MEMORY": "Out of memory",
    "TIMEOUT": "Hit its time limit",
    "NODE_FAIL": "Its worker failed",
    "CANCELLED": "Cancelled",
    "PREEMPTED": "Preempted",
    "BOOT_FAIL": "Its worker failed to start",
    "DEADLINE": "Missed its deadline",
}


def failure_text(state: str, exit_code: str) -> str:
    if state in _FAILURE_TEXT:
        return _FAILURE_TEXT[state]
    code = exit_code.split(":")[0].strip()
    return f"Failed (exit code {code})" if code else "Failed"
