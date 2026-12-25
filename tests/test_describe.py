"""Plain-language descriptions of Slurm workers and jobs."""

import pytest

from app.slurm.describe import (
    DEFAULT_EXCLUDE_NODES,
    DEFAULT_JOB_NAME_PATTERN,
    failure_text,
    galaxy_job_id,
    is_worker,
    job_group,
    waiting_reasons,
    worker_state,
)
from app.slurm.models import Job, Node


def node(state, name="bibigrid-worker-abc123-0"):
    base, *flags = state.split("+")
    return Node(name, base, frozenset(flags), 16, 0, 0.0, 1, 0, 1, 0, 0, None)


@pytest.mark.parametrize(
    ("state", "expected"),
    [
        ("IDLE+CLOUD", "idle"),
        ("MIXED+CLOUD", "mixed"),
        ("ALLOCATED+CLOUD", "full"),
        ("IDLE+DRAIN", "drained"),
        ("MIXED+DRAIN", "draining"),
        ("ALLOCATED+COMPLETING+DRAIN", "draining"),
        ("DOWN+DRAIN+NOT_RESPONDING", "down"),
        ("IDLE+NOT_RESPONDING", "down"),
        ("DOWN+CLOUD", "down"),
        ("IDLE+CLOUD+POWERED_DOWN", "sleeping"),
        ("IDLE+POWERING_DOWN", "sleeping"),
        ("IDLE+CLOUD+POWER", "sleeping"),  # Slurm 20.11 spelling
        ("IDLE+POWERING_UP", "starting"),
        ("FUTURE", "unknown"),
    ],
)
def test_worker_state(state, expected):
    assert worker_state(node(state)) == expected


def test_master_is_not_a_worker():
    assert not is_worker(node("IDLE+DRAIN", "bibigrid-master-abc123"), "somehost", DEFAULT_EXCLUDE_NODES)


def test_local_host_is_not_a_worker():
    assert not is_worker(node("IDLE", "headnode"), "headnode.cluster.local", "")
    assert not is_worker(node("IDLE", "headnode"), "headnode", DEFAULT_EXCLUDE_NODES)


def test_worker_is_a_worker():
    assert is_worker(node("IDLE"), "bibigrid-master-abc123", DEFAULT_EXCLUDE_NODES)


@pytest.mark.parametrize(
    ("state", "group"),
    [("RUNNING", "running"), ("SUSPENDED", "running"), ("PENDING", "waiting"), ("REQUEUE_HOLD", "waiting"),
     ("COMPLETING", "finishing"), ("COMPLETED", "ok"), ("OUT_OF_MEMORY", "failed"), ("CANCELLED", "failed"),
     ("NODE_FAIL", "failed"), ("REVOKED", "ignored"), ("SOMETHING_NEW", "ignored")],
)
def test_job_group(state, group):
    assert job_group(state) == group


@pytest.mark.parametrize(
    ("name", "galaxy_id"),
    [("pulsar_41877", "41877"), ("pulsar_" + "ab" * 16, "ab" * 16), ("my_job", None), ("pulsar_41877_x", None), ("bash", None)],
)
def test_galaxy_job_id(name, galaxy_id):
    assert galaxy_job_id(name, DEFAULT_JOB_NAME_PATTERN) == galaxy_id


def test_galaxy_job_id_with_custom_pattern():
    assert galaxy_job_id("g99_bwa", r"^g(?P<galaxy_id>\d+)_") == "99"


def job(state, reason):
    return Job("1", state, 0, 1, 0, "", reason, "ubuntu", "x")


def test_priority_text_without_resources():
    assert waiting_reasons([job("PENDING", "Priority"), job("PENDING", "Priority")]) == [(2, "queued behind earlier jobs")]


def test_priority_text_depends_on_resources():
    reasons = waiting_reasons([job("PENDING", "Resources")] + [job("PENDING", "Priority")] * 3)
    assert reasons == [(3, "queued behind jobs waiting for free CPUs or memory"), (1, "waiting for free CPUs or memory")]


def test_waiting_reasons_plain_words_and_only_waiting_jobs():
    reasons = dict((t, n) for n, t in waiting_reasons([
        job("PENDING", "ReqNodeNotAvail, UnavailableNodes:bibigrid-worker-abc123-2"),
        job("PENDING", "Dependency"), job("PENDING", "BeginTime"), job("PENDING", "JobHeldUser"),
        job("PENDING", "QOSMaxJobsPerUserLimit"), job("RUNNING", "None"),
    ]))
    assert reasons == {
        "need a worker that is down": 1,
        "waiting for another job to finish": 1,
        "scheduled to start later": 1,
        "on hold": 1,
        "waiting (QOSMaxJobsPerUserLimit)": 1,
    }


@pytest.mark.parametrize(
    ("state", "code", "text"),
    [("OUT_OF_MEMORY", "0:125", "Out of memory"), ("TIMEOUT", "0:0", "Hit its time limit"),
     ("NODE_FAIL", "0:0", "Its worker failed"), ("CANCELLED", "0:15", "Cancelled"),
     ("FAILED", "2:0", "Failed (exit code 2)"), ("FAILED", "", "Failed")],
)
def test_failure_text(state, code, text):
    assert failure_text(state, code) == text
