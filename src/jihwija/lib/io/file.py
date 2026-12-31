import os
import shutil
import tempfile
from datetime import datetime, timezone
from pathlib import Path

import yaml

from jihwija.lib.errors import ConfigurationError


def load_yaml(path: Path) -> dict:
    """Read a YAML mapping from disk and report invalid configuration files."""
    try:
        data = yaml.safe_load(path.read_text())
    except FileNotFoundError as exc:
        raise ConfigurationError(f"File not found: {path}") from exc
    except (OSError, yaml.YAMLError) as exc:
        raise ConfigurationError(f"Could not read YAML from {path}: {exc}") from exc
    if not isinstance(data, dict):
        raise ConfigurationError(f"Expected a YAML mapping in {path}.")
    return data


def timestamped_backup(path: Path) -> Path | None:
    """Copy an existing file to a unique timestamped path and return that path."""
    if not path.exists():
        return None
    stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
    backup = path.with_name(f"{path.name}.{stamp}.bak")
    counter = 1
    while backup.exists():
        backup = path.with_name(f"{path.name}.{stamp}.{counter}.bak")
        counter += 1
    shutil.copy2(path, backup)
    return backup


def atomic_write(path: Path, content: str, mode: int = 0o644) -> None:
    """Replace a file atomically with the supplied text and permissions."""
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, temporary = tempfile.mkstemp(prefix=f".{path.name}.", dir=path.parent)
    try:
        with os.fdopen(fd, "w") as handle:
            handle.write(content)
            handle.flush()
            os.fsync(handle.fileno())
        os.chmod(temporary, mode)
        os.replace(temporary, path)
    finally:
        try:
            os.unlink(temporary)
        except FileNotFoundError:
            pass


def write_yaml(path: Path, data: dict, *, backup: bool = True) -> Path | None:
    """Write a YAML mapping and return the path of any backup created."""
    saved = timestamped_backup(path) if backup else None
    atomic_write(path, yaml.safe_dump(data, sort_keys=False), 0o644)
    return saved
