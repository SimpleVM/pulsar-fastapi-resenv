import os
import sys
import tempfile
from pathlib import Path

# The app keeps recent activity in PULSAR_RESENV_STATE_DIR (default <repo>/var); tests must not write into the repo.
os.environ.setdefault("PULSAR_RESENV_STATE_DIR", tempfile.mkdtemp(prefix="pulsar-resenv-test-"))

# Import the app package from the repository root when running plain `pytest`
sys.path.insert(0, str(Path(__file__).resolve().parent.parent))


from dataclasses import replace  # noqa: E402

import pytest  # noqa: E402

CONNECTION = """\
username: alice-pulsar
max_accepted_cores: 8
max_accepted_mem: 28
max_accepted_gpus: 0
"""
SECRETS = "username: alice-pulsar\npassword: secretpw0123\n"


class StubCollector:
    """Stands in for the background collector: serves a fixed Snapshot, never polls Slurm."""

    poll_seconds = 15

    def __init__(self, snapshot):
        self.snapshot = snapshot

    def current(self):
        return self.snapshot


@pytest.fixture
def byoc_files(tmp_path, monkeypatch):
    """Returns write(extra_connection_lines); points the app at the files; Slurm is "not on this machine"."""
    import app.main as main
    from app.collector import EMPTY

    connection = tmp_path / "byoc-connection.yml"
    secrets = tmp_path / "byoc-secrets.yml"
    secrets.write_text(SECRETS)
    monkeypatch.setattr(main, "CONNECTION_FILE", str(connection))
    monkeypatch.setattr(main, "SECRETS_FILE", str(secrets))
    monkeypatch.setattr(main, "collector", StubCollector(replace(EMPTY, checked_at=1.0, slurm_available=False)))

    def write(extra=""):
        connection.write_text(CONNECTION + extra)

    return write
