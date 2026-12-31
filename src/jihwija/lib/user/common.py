import re
from pathlib import Path

from jihwija.lib import paths
from jihwija.lib.io.file import atomic_write


def update_argo_profile(hostname: str) -> None:
    """Install the Argo shell profile for the selected service hostname."""
    template = paths.project_root() / "etc" / "profile.d" / "jihwija-argo-variables.sh"
    profile = template.read_text().replace("@ARGO_HOSTNAME@", hostname)
    profile = re.sub(r'export ARGO_SERVER="[^"]+:443"', f'export ARGO_SERVER="{hostname}:443"', profile, count=1)
    destination = Path("/etc/profile.d/jihwija-argo-variables.sh")
    if not destination.exists() or destination.read_text() != profile:
        atomic_write(destination, profile, 0o644)
