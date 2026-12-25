"""Run Slurm command line tools safely.

Every Slurm call of the app goes through :func:`run`: it never raises, always
has a timeout (a hung ``slurmctld`` must not hang the web app) and pins the
output formats that depend on the environment (``SLURM_TIME_FORMAT`` for
timestamps, the C locale for numbers).
"""

import logging
import os
import subprocess
from dataclasses import dataclass

logger = logging.getLogger(__name__)

DEFAULT_TIMEOUT = 10.0
SLURM_ENV = {"SLURM_TIME_FORMAT": "standard", "LC_ALL": "C"}


@dataclass(frozen=True)
class CommandResult:
    ok: bool
    stdout: str = ""
    error: str | None = None
    missing: bool = False


def run(args: list[str], timeout: float = DEFAULT_TIMEOUT) -> CommandResult:
    """Run ``args`` and return its outcome; never raises."""
    try:
        proc = subprocess.run(
            args,
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",  # Slurm does not validate job names; never let one byte crash a poll
            timeout=timeout,
            env={**os.environ, **SLURM_ENV},
            check=False,
        )
    except FileNotFoundError:
        return CommandResult(ok=False, error=f"{args[0]} not found", missing=True)
    except subprocess.TimeoutExpired:
        logger.warning("%s timed out after %g s", args[0], timeout)
        return CommandResult(ok=False, error=f"timed out after {timeout:g} s")
    except OSError as exc:
        return CommandResult(ok=False, error=str(exc))
    if proc.returncode != 0:
        error = proc.stderr.strip() or f"exit {proc.returncode}"
        return CommandResult(ok=False, stdout=proc.stdout, error=error)
    return CommandResult(ok=True, stdout=proc.stdout)
