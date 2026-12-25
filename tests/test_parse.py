"""Parsers for scontrol / squeue / sacct output."""

import time
from datetime import datetime, timezone
from pathlib import Path

import pytest

from app.slurm.parse import (
    parse_config,
    parse_duration,
    parse_jobs,
    parse_mem_mb,
    parse_nodes,
    parse_sacct,
)

FIXTURES = Path(__file__).resolve().parent / "fixtures" / "slurm"


def fx(name):
    return "".join(l for l in (FIXTURES / name).read_text().splitlines(keepends=True) if not l.startswith("#"))


# ---- scontrol show config ----

def test_config_simplevm():
    c = parse_config(fx("healthy/config.txt"))
    assert (c.tracks_memory, c.accounting, c.gpu_gres, c.private_jobs) == (True, True, True, False)
    assert c.version.startswith("24.11") and c.min_job_age_s == 300 and c.cluster_name == "bibigrid"


def test_config_without_select_parameters_line():
    text = "Configuration data as of 2026-12-22T14:00:00\nSelectType              = select/linear\n"
    assert parse_config(text).tracks_memory is False


@pytest.mark.parametrize("value", ["(null)", "accounting_storage/none", ""])
def test_config_accounting_off(value):
    assert parse_config(f"AccountingStorageType   = {value}\n").accounting is False


def test_config_private_jobs():
    assert parse_config("PrivateData             = jobs,usage\n").private_jobs is True
    assert parse_config("PrivateData             = none\n").private_jobs is False


def test_config_no_memory_tracking_fixture():
    assert parse_config(fx("no-memory-tracking/config.txt")).tracks_memory is False


# ---- scontrol show node --oneliner ----

def test_node_line_2302_example():
    # SchedMD bug 17759 (Slurm 23.02.5), joined into one line as --oneliner prints it
    line = ("NodeName=n1 CPUAlloc=0 CPUEfctv=40 CPUTot=40 CPULoad=39.98 RealMemory=384000 AllocMem=0 "
            "FreeMem=371528 Sockets=4 Boards=1 State=DOWN+DRAIN+NOT_RESPONDING ThreadsPerCore=1 "
            "CfgTRES=cpu=40,mem=375G,billing=66 AllocTRES= Reason=Motherboard defective [root@2023-09-27T07:56:40]")
    n = parse_nodes(line)[0]
    assert (n.name, n.base, n.flags, n.cpus_total, n.cpu_load, n.reason) == (
        "n1", "DOWN", frozenset({"DRAIN", "NOT_RESPONDING"}), 40, 39.98, "Motherboard defective")
    assert (n.mem_total_mb, n.mem_alloc_mb, n.mem_free_mb, n.gpus_total, n.gpus_alloc) == (384000, 0, 371528, 0, 0)


def test_reason_with_spaces_and_trailing_keys():
    line = ("NodeName=n2 CPUAlloc=0 CPUTot=4 RealMemory=1 AllocMem=0 FreeMem=N/A State=IDLE+DRAIN "
            "Reason=disk full on /tmp [ops@2026-01-01T00:00:00] Comment=x Extra=y")
    n = parse_nodes(line)[0]
    assert n.reason == "disk full on /tmp" and n.mem_free_mb is None and n.cpus_total == 4


def test_os_value_with_spaces_does_not_break_tokens():
    n = parse_nodes(fx("healthy/nodes.txt"))[1]
    assert n.name == "bibigrid-worker-abc123-0" and n.mem_total_mb == 62611 and n.base == "MIXED"


def test_old_cpuload_na_and_symbol_state():
    # Slurm 20.11 style: no CPUEfctv, CPULoad=N/A, sinfo-like symbol on the base state
    n = parse_nodes("NodeName=n3 CPUAlloc=0 CPUTot=8 CPULoad=N/A RealMemory=100 AllocMem=0 FreeMem=50 State=IDLE*+CLOUD+POWER")[0]
    assert n.cpu_load is None and n.base == "IDLE" and {"NOT_RESPONDING", "CLOUD", "POWER"} <= n.flags
    assert n.cpus_total == 8


def test_gpu_counts():
    line = ("NodeName=g1 CPUAlloc=4 CPUEfctv=16 CPUTot=16 RealMemory=1 AllocMem=0 FreeMem=1 "
            "Gres=gpu:a100:2(S:0-1) State=MIXED+CLOUD AllocTRES=cpu=4,mem=8G,gres/gpu=1")
    n = parse_nodes(line)[0]
    assert (n.gpus_total, n.gpus_alloc) == (2, 1)


def test_gpu_alloc_from_typed_entries_only():
    line = ("NodeName=g2 CPUAlloc=4 CPUTot=16 RealMemory=1 AllocMem=0 FreeMem=1 Gres=gpu:a100:2,gpu:t4:1 "
            "State=MIXED AllocTRES=cpu=4,gres/gpu:a100=1,gres/gpu:t4=1")
    n = parse_nodes(line)[0]
    assert (n.gpus_total, n.gpus_alloc) == (3, 2)


def test_simplevm_fixture_nodes():
    nodes = parse_nodes(fx("healthy/nodes.txt"))
    assert len(nodes) == 6 and nodes[0].name == "bibigrid-master-abc123"
    assert nodes[0].reason == "master is not a compute node" and "DRAIN" in nodes[0].flags


# ---- squeue ----

def test_job_line():
    j = parse_jobs("48211|RUNNING|1-02:03:04|8|4G|bibigrid-worker-abc123-0|None|ubuntu|pulsar_41877")[0]
    assert (j.job_id, j.state, j.time_used_s, j.cpus, j.min_mem_mb, j.nodes, j.reason, j.user, j.name) == (
        "48211", "RUNNING", 93784, 8, 4096, "bibigrid-worker-abc123-0", "None", "ubuntu", "pulsar_41877")


def test_job_name_with_pipe():
    assert parse_jobs("1|PENDING|0:00|1|0||Priority|ubuntu|a|b")[0].name == "a|b"


def test_jobs_fixture():
    jobs = parse_jobs(fx("healthy/jobs.txt"))
    assert {j.state for j in jobs} == {"RUNNING", "PENDING", "COMPLETED", "OUT_OF_MEMORY"}


@pytest.mark.parametrize(("value", "seconds"), [("0:05", 5), ("12:34", 754), ("1:02:03", 3723), ("2-00:00:00", 172800), ("INVALID", 0), ("", 0)])
def test_parse_duration(value, seconds):
    assert parse_duration(value) == seconds


@pytest.mark.parametrize(("value", "mb"), [("0", 0), ("500M", 500), ("4G", 4096), ("1.46G", 1495), ("2T", 2097152), ("512K", 0), ("", None), ("x", None)])
def test_parse_mem_mb(value, mb):
    assert parse_mem_mb(value) == mb


# ---- sacct ----

def test_sacct_cancelled_by():
    assert parse_sacct("9|CANCELLED by 1000|0:15|2026-12-22T10:00:00|ubuntu|pulsar_9")[0].state == "CANCELLED"


def test_sacct_unknown_end():
    assert parse_sacct("9|RUNNING|0:0|Unknown|ubuntu|x")[0].end is None
    assert parse_sacct("9|PENDING|0:0|None|ubuntu|x")[0].end is None


@pytest.fixture
def berlin(monkeypatch):
    monkeypatch.setenv("TZ", "Europe/Berlin")
    time.tzset()
    yield
    monkeypatch.undo()
    time.tzset()


def test_sacct_end_is_local_time(berlin):
    end = parse_sacct("9|COMPLETED|0:0|2026-12-22T10:00:00|u|x")[0].end
    assert end == datetime(2026, 12, 22, 9, 0, tzinfo=timezone.utc).timestamp()


def test_sacct_name_with_pipe_and_exit_code():
    f = parse_sacct("9|FAILED|2:0|2026-12-22T10:00:00|u|a|b")[0]
    assert (f.job_id, f.exit_code, f.user, f.name) == ("9", "2:0", "u", "a|b")


# ---- robustness ----

def test_garbage_lines_are_skipped():
    assert parse_jobs("nonsense\n\n") == []
    assert parse_nodes("Foo\n") == []
    assert parse_sacct("x|y\n") == []
    assert parse_jobs("1|RUNNING|0:01|lots|0||None|u|n") == []  # non-numeric CPUs: skip, don't raise


def test_unreadable_cpu_load_keeps_the_node():
    n = parse_nodes("NodeName=n4 CPUAlloc=0 CPUTot=8 CPULoad=garbage RealMemory=1 AllocMem=0 FreeMem=1 State=IDLE")
    assert len(n) == 1 and n[0].cpu_load is None
