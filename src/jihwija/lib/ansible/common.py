import subprocess

from jihwija.lib import paths
from jihwija.lib.common import operator_command


def run_ansible_playbook(playbook: str, extra_args: list[str] | None = None) -> None:
    """Run a playbook against the cluster inventory as the SSH operator."""
    command = [
        "ansible-playbook",
        "-i",
        str(paths.inventory_path()),
        str(paths.ansible_dir() / playbook),
        *(extra_args or []),
    ]
    command, env = operator_command(command)
    subprocess.run(command, check=True, env=env)
