"""The Slurm command runner, and the fake Slurm binaries used for tests and local runs."""

import os
from pathlib import Path

import pytest

from app.slurm.commands import run

REPO = Path(__file__).resolve().parent.parent
FAKE_BIN = REPO / "dev" / "fake-slurm" / "bin"


def _script(tmp_path, body, name="cmd"):
    path = tmp_path / name
    path.write_text("#!/bin/sh\n" + body + "\n")
    path.chmod(0o755)
    return str(path)


def test_run_returns_stdout(tmp_path):
    result = run([_script(tmp_path, "echo hi")])
    assert result.ok and result.stdout == "hi\n" and result.error is None and not result.missing


def test_run_reports_missing_binary():
    result = run(["definitely-not-a-slurm-binary"])
    assert result.missing and not result.ok


def test_run_times_out(tmp_path):
    result = run([_script(tmp_path, "sleep 5")], timeout=0.5)
    assert not result.ok and "timed out" in result.error


def test_run_reports_stderr_on_failure(tmp_path):
    result = run([_script(tmp_path, "echo 'Slurm accounting storage is disabled' >&2; exit 1")])
    assert not result.ok and result.error == "Slurm accounting storage is disabled"


def test_run_reports_exit_code_without_stderr(tmp_path):
    result = run([_script(tmp_path, "exit 3")])
    assert not result.ok and result.error == "exit 3"


def test_run_sets_standard_time_format(tmp_path):
    result = run([_script(tmp_path, 'echo "$SLURM_TIME_FORMAT $LC_ALL"')])
    assert result.stdout.strip() == "standard C"


@pytest.fixture
def fake_slurm(monkeypatch):
    monkeypatch.setenv("PATH", f"{FAKE_BIN}{os.pathsep}{os.environ['PATH']}")

    def use(scenario):
        monkeypatch.setenv("FAKE_SLURM_SCENARIO", scenario)

    return use


def test_fake_scontrol_serves_scenario(fake_slurm):
    fake_slurm("healthy")
    result = run(["scontrol", "show", "config"])
    assert result.ok and "SelectTypeParameters" in result.stdout
    assert not result.stdout.startswith("#")  # the source comment is stripped


def test_fake_scontrol_serves_nodes(fake_slurm):
    fake_slurm("healthy")
    result = run(["scontrol", "show", "node", "--oneliner"])
    assert result.ok and "NodeName=bibigrid-master-abc123" in result.stdout


def test_fake_squeue_fills_in_times(fake_slurm):
    fake_slurm("healthy")
    result = run(["squeue", "-h", "-t", "all", "-o", "%i|%T|%M|%C|%m|%N|%r|%u|%j"])
    assert result.ok and "pulsar_" in result.stdout and "@T" not in result.stdout


def test_fake_sacct_fills_in_local_times(fake_slurm):
    fake_slurm("healthy")
    result = run(["sacct", "-a", "-X", "-n", "-P"])
    assert result.ok and "@T" not in result.stdout and "|COMPLETED|" in result.stdout


def test_fake_sacct_fails_without_accounting(fake_slurm):
    fake_slurm("no-accounting")
    result = run(["sacct", "-a"])
    assert not result.ok and result.error == "Slurm accounting storage is disabled"


def test_fake_slurm_broken_controller(fake_slurm):
    fake_slurm("slurm-broken")
    result = run(["squeue", "-h"])
    assert not result.ok and "Unable to contact slurm controller" in result.error


@pytest.mark.parametrize(
    "scenario",
    ["healthy", "busy", "worker-down", "idle", "no-accounting", "no-memory-tracking", "gpu", "slurm-broken"],
)
def test_every_scenario_has_fixtures(scenario):
    assert (REPO / "tests" / "fixtures" / "slurm" / scenario).is_dir()


def test_run_survives_invalid_utf8(tmp_path):
    # Slurm does not validate job names; one bad byte must not crash every poll.
    result = run([_script(tmp_path, r"printf 'a\377b'")])
    assert result.ok and result.stdout.startswith("a") and result.stdout.endswith("b")
