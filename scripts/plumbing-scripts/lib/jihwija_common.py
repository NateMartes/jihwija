import os
import subprocess
from pathlib import Path

from jihwija.lib.errors import JihwijaError


PLUMBING_DIR = Path(__file__).resolve().parents[1]


def run_plumbing(name: str, *args: str) -> subprocess.CompletedProcess[str]:
    """Run another public plumbing operation without going through the CLI."""
    script = PLUMBING_DIR / name
    if not script.is_file() or not os.access(script, os.X_OK):
        raise JihwijaError(f"Plumbing script is missing or not executable: {script}")
    return subprocess.run([str(script), *args], check=True, text=True)
