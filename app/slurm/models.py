"""Plain data parsed from Slurm's command line tools."""

from dataclasses import dataclass


@dataclass(frozen=True)
class Capabilities:
    """What this cluster's Slurm configuration can report (from ``scontrol show config``)."""

    version: str | None
    cluster_name: str | None
    tracks_memory: bool  # SelectTypeParameters has *_MEMORY: per-job memory is a real number
    gpu_gres: bool  # GresTypes includes gpu
    accounting: bool  # AccountingStorageType set: sacct has history
    private_jobs: bool  # PrivateData hides other users' jobs
    min_job_age_s: int | None  # how long ended jobs stay visible in squeue


@dataclass(frozen=True)
class Node:
    name: str
    base: str  # IDLE, MIXED, ALLOCATED, DOWN, ... (symbols stripped)
    flags: frozenset[str]  # CLOUD, DRAIN, NOT_RESPONDING, POWERED_DOWN, ...
    cpus_total: int
    cpus_alloc: int
    cpu_load: float | None
    mem_total_mb: int
    mem_alloc_mb: int
    mem_free_mb: int | None
    gpus_total: int
    gpus_alloc: int
    reason: str | None


@dataclass(frozen=True)
class Job:
    job_id: str
    state: str
    time_used_s: int
    cpus: int
    min_mem_mb: int | None
    nodes: str
    reason: str
    user: str
    name: str


@dataclass(frozen=True)
class FinishedJob:
    job_id: str
    state: str
    exit_code: str
    end: float | None  # epoch seconds
    user: str
    name: str
