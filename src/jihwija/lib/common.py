import os
import pwd

from jihwija.lib.errors import PreflightError
from jihwija.lib.io.logging import die


def require_root() -> None:
    """Exit unless the current process has root privileges."""
    if os.geteuid() != 0:
        die("This operation must be run with sudo or as root.")


def operator_command(command: list[str]) -> tuple[list[str], dict[str, str]]:
    """Prepare a command and environment for the user who invoked sudo."""
    env = os.environ.copy()
    username = env.get("SUDO_USER") if os.geteuid() == 0 else None
    if not username or username == "root":
        return command, env
    try:
        account = pwd.getpwnam(username)
    except KeyError as exc:
        raise PreflightError(f"Invoking user does not exist: {username}") from exc
    env.update(HOME=account.pw_dir, USER=username, LOGNAME=username)
    return ["runuser", "-u", username, "--", *command], env
