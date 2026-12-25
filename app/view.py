"""Snapshot -> the plain, JSON-safe data the page renders (and api/status returns).

Everything the page shows is decided here, in Python, so it can be tested;
templates and JavaScript only lay it out. Never put secrets in this dict.
"""

import re
import socket

from app.collector import STORAGE_CRIT, STORAGE_WARN, Snapshot
from app.slurm.describe import (
    STATE_LABEL,
    failure_text,
    galaxy_job_id,
    job_group,
    reason_code,
    reason_text,
    waiting_reasons,
    worker_state,
)
from app.verdict import verdict

HOUR = 3600
_GROUP_ORDER = {"running": 0, "finishing": 1, "waiting": 2}


def ago(ts: float, now: float) -> str:
    s = max(0, now - ts)
    if s < 60:
        return "just now"
    if s < HOUR:
        return f"{int(s // 60)} min ago"
    if s < 86400:
        return f"{int(s // HOUR)} h ago"
    return f"{int(s // 86400)} d ago"


def expand_hostlist(hosts: str) -> list[str]:
    """Slurm hostlists: ``w1``, ``w[1-3]``, ``w[01-02,5],x`` -> names (zero padding kept)."""
    names = []
    for prefix, ranges, plain in re.findall(r"([^,\[]+)\[([^\]]+)\]|([^,\[\]]+)", hosts):
        if plain:
            names.append(plain.strip())
            continue
        for part in ranges.split(","):
            lo, _, hi = part.partition("-")
            if hi:
                names += [f"{prefix}{i:0{len(lo)}d}" for i in range(int(lo), int(hi) + 1)]
            else:
                names.append(f"{prefix}{lo}")
    return [n for n in names if n]


def _gib(mb: float) -> int:
    return round(mb / 1024)


def _pct(part: float, whole: float) -> int:
    return round(100 * part / whole) if whole else 0


def _usage_meter(pct: int, warn: int = 90, crit: int = 101) -> str:
    return "bad" if pct >= crit else "warn" if pct >= warn else "normal"


def _tiles(snap: Snapshot, states: list[str], groups: dict[str, int]) -> list[dict]:
    workers = snap.workers
    tiles = []
    broken = [w.name for w, s in zip(workers, states) if s in ("down", "drained")]
    sleeping = sum(1 for s in states if s == "sleeping")
    up = len(workers) - len(broken)
    if broken:
        foot = f"{broken[0]} is down" if len(broken) == 1 else f"{len(broken)} workers are down"
    else:
        foot = "all responding"
    if sleeping:
        foot += f" · {sleeping} sleeping"
    tiles.append({"key": "workers", "label": "Workers up", "value": up, "total": len(workers), "unit": "",
                  "foot": foot, "pct": _pct(up, len(workers)), "meter": "bad" if broken else "good"})

    cpus = sum(w.cpus_alloc for w in workers)
    cpus_total = sum(w.cpus_total for w in workers)
    pct = _pct(cpus, cpus_total)
    tiles.append({"key": "cpus", "label": "CPUs reserved", "value": cpus, "total": cpus_total, "unit": "",
                  "foot": f"{cpus_total - cpus} free", "pct": pct, "meter": _usage_meter(pct)})

    mem_total = sum(w.mem_total_mb for w in workers)
    if snap.caps and snap.caps.tracks_memory:
        label, used = "Memory reserved", sum(w.mem_alloc_mb for w in workers)
    else:
        label = "Memory in use (OS)"
        used = sum(w.mem_total_mb - w.mem_free_mb for w in workers if w.mem_free_mb is not None)
    pct = _pct(used, mem_total)
    tiles.append({"key": "memory", "label": label, "value": _gib(used), "total": _gib(mem_total), "unit": " GiB",
                  "foot": f"{_gib(mem_total - used)} GiB free", "pct": pct, "meter": _usage_meter(pct)})

    gpus_total = sum(w.gpus_total for w in workers)
    if snap.caps and snap.caps.gpu_gres and gpus_total:
        gpus = sum(w.gpus_alloc for w in workers)
        pct = _pct(gpus, gpus_total)
        tiles.append({"key": "gpus", "label": "GPUs reserved", "value": gpus, "total": gpus_total, "unit": "",
                      "foot": f"{gpus_total - gpus} free", "pct": pct, "meter": _usage_meter(pct)})

    active = groups["running"] + groups["waiting"] + groups["finishing"]
    tiles.append({"key": "jobs", "label": "Jobs running", "value": groups["running"], "total": active, "unit": "",
                  "foot": f"{groups['waiting']} waiting" if groups["waiting"] else "nothing waiting",
                  "pct": None, "meter": None})

    if snap.storage:
        st = snap.storage
        total, used = round(st.total_bytes / 1024 ** 3), round(st.used_bytes / 1024 ** 3)
        tiles.append({"key": "storage", "label": "Shared storage", "value": used, "total": total, "unit": " GiB",
                      "foot": f"{total - used} GiB free · {st.path}", "pct": st.pct,
                      "meter": _usage_meter(st.pct, STORAGE_WARN, STORAGE_CRIT)})
    return tiles


def _worker_rows(snap: Snapshot, states: list[str]) -> list[dict]:
    on_node: dict[str, int] = {}
    for j in snap.jobs:
        for name in set(expand_hostlist(j.nodes)):
            on_node[name] = on_node.get(name, 0) + 1
    tracks_memory = bool(snap.caps and snap.caps.tracks_memory)
    rows = []
    for w, state in zip(snap.workers, states):
        used_mb = w.mem_alloc_mb if tracks_memory else (w.mem_total_mb - w.mem_free_mb if w.mem_free_mb is not None else 0)
        load_pct = None if w.cpu_load is None or not w.cpus_total else round(100 * w.cpu_load / w.cpus_total)
        rows.append({
            "name": w.name, "state": state, "label": STATE_LABEL[state],
            "cpus_alloc": w.cpus_alloc, "cpus_total": w.cpus_total,
            "mem_gib": _gib(used_mb), "mem_total_gib": _gib(w.mem_total_mb),
            "gpus_alloc": w.gpus_alloc, "gpus_total": w.gpus_total,
            "load_pct": load_pct, "load_hot": load_pct is not None and load_pct > 90,
            "jobs": on_node.get(w.name, 0), "reason": w.reason,
        })
    return rows


def _jobs(snap: Snapshot, now: float, pattern: str, groups: dict[str, int]) -> dict:
    blocked = any(reason_code(j) == "Resources" for j in snap.jobs if job_group(j.state) == "waiting")
    rows = []
    for j in sorted(snap.jobs, key=lambda j: (_GROUP_ORDER.get(job_group(j.state), 9), -j.time_used_s)):
        group = job_group(j.state)
        gid = galaxy_job_id(j.name, pattern)
        rows.append({
            "job_id": j.job_id, "group": group, "state": j.state, "kind": "galaxy" if gid else "other",
            "galaxy_id": gid, "name": j.name, "user": j.user, "time_used_s": j.time_used_s, "cpus": j.cpus,
            "mem_gib": None if j.min_mem_mb is None else round(j.min_mem_mb / 1024, 1),
            "nodes": j.nodes,
            "reason_text": reason_text(reason_code(j), blocked) if group == "waiting" else None,
        })
    failed = [f for f in reversed(snap.history) if job_group(f.state) == "failed"][:5]
    galaxy = sum(1 for r in rows if r["kind"] == "galaxy")
    return {
        "total": len(rows), **groups, "galaxy": galaxy, "other": len(rows) - galaxy,
        "reasons": [{"count": n, "text": t} for n, t in waiting_reasons(list(snap.jobs))],
        "failures": [{"job_id": f.job_id, "galaxy_id": galaxy_job_id(f.name, pattern), "user": f.user,
                      "text": failure_text(f.state, f.exit_code), "ago": ago(f.end, now)} for f in failed],
        "rows": rows,
        "hidden": bool(snap.caps and snap.caps.private_jobs),
    }


def _history(snap: Snapshot, now: float) -> dict:
    first = (int(now) // HOUR - 23) * HOUR
    buckets = [{"start": first + i * HOUR, "ok": 0, "failed": 0} for i in range(24)]
    for f in snap.history:
        i = int((f.end - first) // HOUR) if f.end is not None else -1
        group = job_group(f.state)
        if 0 <= i < 24 and group in ("ok", "failed"):
            buckets[i][group] += 1
    return {"source": snap.history_source, "since": snap.history_since,
            "persistent": snap.history_persistent, "buckets": buckets}


def _parts(v) -> list[dict]:
    """The verdict text split around its moments: [{"text": ...}, {"ts": ...}, ...]."""
    parts = []
    for i, piece in enumerate(re.split(r"\{(\d+)\}", v.template)):
        if i % 2:
            parts.append({"ts": v.times[int(piece)]})
        elif piece:
            parts.append({"text": piece})
    return parts


def build_view(service_state: str, service_message: str | None, last_checked: float | None, snap: Snapshot,
               now: float, poll_seconds: float, job_name_pattern: str) -> dict:
    v = verdict(service_state, snap, now, stale_after=3 * poll_seconds + 45)
    has_data = snap.slurm_available and snap.data_at is not None
    states = [worker_state(w) for w in snap.workers] if has_data else []
    groups = {"running": 0, "waiting": 0, "finishing": 0}
    for j in snap.jobs if has_data else ():
        g = job_group(j.state)
        if g in groups:
            groups[g] += 1

    galaxy_chip = {"OPERATIONAL": ("connected", "good"), "WAITING": ("waiting", "info"),
                   "FAILED": ("failed", "crit")}.get(service_state, ("not set up", "crit"))
    chips = [{"label": "Galaxy", "value": galaxy_chip[0], "level": galaxy_chip[1]}]
    if has_data:
        broken = sum(1 for s in states if s in ("down", "drained"))
        chips.append({"label": "Workers", "value": f"{len(states) - broken}/{len(states)}",
                      "level": "crit" if broken else "good"})
        chips.append({"label": "Jobs", "value": f"{groups['running']} running · {groups['waiting']} waiting",
                      "level": "warn" if groups["waiting"] > groups["running"] else "good"})

    caps = snap.caps
    return {
        "meta": {
            "service_state": service_state,
            "connected": service_state == "OPERATIONAL",
            "checked_at": snap.checked_at,
            "data_at": snap.data_at,
            "poll_seconds": poll_seconds,
            "cluster_name": (caps.cluster_name if caps and caps.cluster_name else socket.gethostname().split(".")[0]),
            "last_checked": last_checked,
            "collecting": snap.checked_at is None,
            "slurm_available": snap.slurm_available,
            "has_data": has_data,
            "slurm_error": snap.slurm_error,
            "memory_label": "Memory reserved" if caps and caps.tracks_memory else "Memory in use",
        },
        "verdict": {"level": v.level, "title": v.title, "text": v.text, "parts": _parts(v),
                    "message": service_message if service_state in ("FAILED", "WAITING") else None},
        "chips": chips,
        "tiles": _tiles(snap, states, groups) if has_data else [],
        "workers": _worker_rows(snap, states) if has_data else [],
        "jobs": _jobs(snap, now, job_name_pattern, groups) if has_data else None,
        "history": _history(snap, now) if has_data else None,
        "events": [{"kind": e.kind, "icon": e.icon, "text": e.text, "ago": ago(e.at, now)} for e in snap.events],
    }
