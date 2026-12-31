import shlex
from pathlib import Path

from jihwija.lib import paths
from jihwija.lib.errors import ConfigurationError
from jihwija.lib.io.file import atomic_write, timestamped_backup


def parse_env(path: Path | None = None) -> dict[str, str]:
    """Read shell-style environment assignments without executing the file."""
    if path is None:
        path = paths.env_path()
    if not path.exists():
        return {}
    values: dict[str, str] = {}
    for number, line in enumerate(path.read_text().splitlines(), 1):
        stripped = line.strip()
        if not stripped or stripped.startswith("#"):
            continue
        try:
            fields = shlex.split(stripped, comments=True)
        except ValueError as exc:
            raise ConfigurationError(f"{path}:{number}: {exc}") from exc
        if fields and fields[0] == "export":
            fields = fields[1:]
        if len(fields) != 1 or "=" not in fields[0]:
            raise ConfigurationError(f"{path}:{number}: expected NAME=value")
        name, value = fields[0].split("=", 1)
        values[name] = value
    return values


def write_env(values: dict[str, str], path: Path | None = None) -> None:
    """Back up and write the environment file with owner-only permissions."""
    if path is None:
        path = paths.env_path()
    lines = [f"export {key}={shlex.quote(value)}" for key, value in sorted(values.items())]
    timestamped_backup(path)
    atomic_write(path, "\n".join(lines) + "\n", 0o600)
