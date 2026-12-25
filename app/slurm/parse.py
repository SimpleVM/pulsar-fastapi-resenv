"""Parse the text output of scontrol, squeue and sacct.

The formats are the ones Slurm documents and prints from 20.11 to 26.11.
Parsers never raise on bad input: a line that cannot be understood is skipped
and logged at debug level.
"""

import logging
import re
import time

from app.slurm.models import Capabilities, FinishedJob, Job, Node

logger = logging.getLogger(__name__)

# squeue / sacct field order used by the collector. Free text (the job name)
# is last, so a name containing the delimiter cannot shift the other fields.
SQUEUE_FORMAT = "%i|%T|%M|%C|%m|%N|%r|%u|%j"
SACCT_FIELDS = "JobID,State,ExitCode,End,User,JobName"

_UNSET = {"", "(null)", "none", "n/a"}


def _int(value: str | None, default: int = 0) -> int:
    try:
        return int(str(value).strip())
    except (TypeError, ValueError):
        return default


# ---------------------------------------------------------------- config

def parse_config(text: str) -> Capabilities:
    """``scontrol show config``: one ``Key = Value`` per line after a header line."""
    cfg: dict[str, str] = {}
    for line in text.splitlines():
        key, sep, value = line.partition(" = ")
        if sep:
            cfg[key.strip()] = value.strip()
    acct = cfg.get("AccountingStorageType", "")
    private = {p.strip().lower() for p in cfg.get("PrivateData", "").split(",")}
    min_age = cfg.get("MinJobAge")
    return Capabilities(
        version=cfg.get("SLURM_VERSION"),
        cluster_name=None if cfg.get("ClusterName", "").lower() in _UNSET else cfg["ClusterName"],
        tracks_memory="MEMORY" in cfg.get("SelectTypeParameters", "").upper(),
        gpu_gres="gpu" in cfg.get("GresTypes", "").lower(),
        accounting=acct.lower() not in _UNSET and acct != "accounting_storage/none",
        private_jobs="jobs" in private,
        min_job_age_s=_int(min_age.split()[0], 0) if min_age else None,
    )


# ---------------------------------------------------------------- nodes

# Keys that may follow Reason= on the same line (Reason's text can contain spaces).
_AFTER_REASON = r"(?:Comment|KV|Extra|InstanceId|InstanceType|ReservationName|TLSCert\w*|Topology|Parameters\w*)="
_REASON_RE = re.compile(r" Reason=(.*?)(?= " + _AFTER_REASON + r"|$)")
_REASON_STAMP_RE = re.compile(r"\s*\[[^\[\]]*@[^\[\]]*\]$")
_TOKEN_SPLIT_RE = re.compile(r" (?=[A-Za-z][A-Za-z0-9_/]*=)")
# Slurm 20.11 appended sinfo-like symbols to the base state (e.g. IDLE*).
_STATE_SYMBOLS = {"*": "NOT_RESPONDING", "#": "POWERING_UP", "~": "POWERED_DOWN", "%": "POWERING_DOWN"}


def _gpus_in_gres(gres: str) -> int:
    """``gpu:2``, ``gpu:a100:2(S:0-1)``, ``gpu:a100:2,gpu:t4:1`` or ``(null)``."""
    if gres.lower() in _UNSET:
        return 0
    total = 0
    for entry in re.sub(r"\([^)]*\)", "", gres).split(","):
        parts = entry.strip().split(":")
        if parts[0].lower() != "gpu":
            continue
        total += _int(parts[-1], 1) if len(parts) > 1 else 1
    return total


def _gpus_in_tres(tres: str) -> int:
    """``cpu=4,mem=8G,gres/gpu=1``; typed ``gres/gpu:a100=1`` entries are summed if untyped is absent."""
    items = dict(item.split("=", 1) for item in tres.split(",") if "=" in item)
    if "gres/gpu" in items:
        return _int(items["gres/gpu"])
    return sum(_int(v) for k, v in items.items() if k.startswith("gres/gpu:"))


def _float(value: str) -> float | None:
    try:
        return float(value)
    except ValueError:
        return None  # "N/A" (unknown) or anything unexpected


def _parse_state(state: str) -> tuple[str, frozenset[str]]:
    base, *flags = state.split("+")
    found = set(flags)
    for symbol, flag in _STATE_SYMBOLS.items():
        if symbol in base:
            found.add(flag)
    return base.strip("*~#!%$@^-?"), frozenset(found)


def _parse_node_line(line: str) -> Node | None:
    reason = None
    m = _REASON_RE.search(line)
    if m:
        reason = _REASON_STAMP_RE.sub("", m.group(1)).strip() or None
        line = line[: m.start()] + line[m.end():]
    kv = dict(tok.split("=", 1) for tok in _TOKEN_SPLIT_RE.split(line.strip()) if "=" in tok)
    if "NodeName" not in kv or "State" not in kv:
        return None
    base, flags = _parse_state(kv["State"])
    load = kv.get("CPULoad", "N/A")
    free = kv.get("FreeMem", "N/A")
    return Node(
        name=kv["NodeName"],
        base=base,
        flags=flags,
        cpus_total=_int(kv.get("CPUEfctv", kv.get("CPUTot"))),
        cpus_alloc=_int(kv.get("CPUAlloc")),
        cpu_load=_float(load),
        mem_total_mb=_int(kv.get("RealMemory")),
        mem_alloc_mb=_int(kv.get("AllocMem")),
        mem_free_mb=None if free.upper() == "N/A" else _int(free),
        gpus_total=_gpus_in_gres(kv.get("Gres", "")),
        gpus_alloc=_gpus_in_tres(kv.get("AllocTRES", "")),
        reason=reason,
    )


def parse_nodes(text: str) -> list[Node]:
    """``scontrol show node --oneliner``: one node per line of ``Key=Value`` tokens."""
    nodes = []
    for line in text.splitlines():
        if not line.strip():
            continue
        try:
            node = _parse_node_line(line)
        except ValueError:
            node = None
        if node is None:
            logger.debug("skipping unparsable node line: %.120s", line)
            continue
        nodes.append(node)
    return nodes


# ---------------------------------------------------------------- jobs

def parse_duration(value: str) -> int:
    """squeue ``%M``: ``M:SS``, ``H:MM:SS``, ``D-HH:MM:SS``; ``INVALID``/empty -> 0."""
    value = value.strip()
    days = 0
    if "-" in value:
        d, _, value = value.partition("-")
        days = _int(d, -1)
    parts = value.split(":")
    if days < 0 or not 2 <= len(parts) <= 3 or not all(p.isdigit() for p in parts):
        return 0
    seconds = 0
    for part in parts:
        seconds = seconds * 60 + int(part)
    return days * 86400 + seconds


_MEM_UNITS = {"K": 1 / 1024, "M": 1, "G": 1024, "T": 1024 * 1024}


def parse_mem_mb(value: str) -> int | None:
    """squeue ``%m``: ``0``, ``500M``, ``4G``, ``1.46G`` (MiB based); unparsable -> None."""
    m = re.fullmatch(r"\s*([0-9]+(?:\.[0-9]+)?)([KMGT]?)\s*", value or "")
    if not m:
        return None
    return int(float(m.group(1)) * _MEM_UNITS.get(m.group(2) or "M", 1))


def parse_jobs(text: str) -> list[Job]:
    """``squeue -h -t all -o SQUEUE_FORMAT``."""
    jobs = []
    for line in text.splitlines():
        parts = line.split("|", 8)
        if len(parts) != 9 or not parts[0].strip():
            if line.strip():
                logger.debug("skipping unparsable squeue line: %.120s", line)
            continue
        job_id, state, used, cpus, mem, nodes, reason, user, name = parts
        if not cpus.strip().isdigit():
            logger.debug("skipping squeue line with bad CPU count: %.120s", line)
            continue
        jobs.append(Job(job_id.strip(), state.strip(), parse_duration(used), int(cpus),
                        parse_mem_mb(mem), nodes.strip(), reason.strip(), user.strip(), name))
    return jobs


# ---------------------------------------------------------------- sacct

def _local_epoch(value: str) -> float | None:
    """sacct prints local time without an offset (SLURM_TIME_FORMAT=standard)."""
    try:
        return time.mktime(time.strptime(value.strip(), "%Y-%m-%dT%H:%M:%S"))
    except ValueError:
        return None  # "Unknown" (still running) / "None"


def parse_sacct(text: str) -> list[FinishedJob]:
    """``sacct -X -n -P -o SACCT_FIELDS``."""
    out = []
    for line in text.splitlines():
        parts = line.split("|", 5)
        if len(parts) != 6 or not parts[0].strip():
            if line.strip():
                logger.debug("skipping unparsable sacct line: %.120s", line)
            continue
        job_id, state, exit_code, end, user, name = parts
        out.append(FinishedJob(job_id.strip(), (state.split() or [""])[0], exit_code.strip(),
                               _local_epoch(end), user.strip(), name))
    return out
