import getpass

from jihwija.lib.errors import JihwijaError
from jihwija.lib.io.logging import die


def prompt(label: str, default: str | None = None) -> str:
    """Read a trimmed response, using the default for a blank answer."""
    suffix = f" [{default}]" if default not in (None, "") else ""
    value = input(f"{label}{suffix}: ").strip()
    return value if value else (default or "")


def prompt_bool(label: str, default: bool = False) -> bool:
    """Read a yes or no answer and use the default for a blank response."""
    marker = "Y/n" if default else "y/N"
    value = input(f"{label} [{marker}] ").strip().lower()
    if not value:
        return default
    if value in {"y", "yes"}:
        return True
    if value in {"n", "no"}:
        return False
    die("Expected yes or no.", 2)


def secure_value(label: str) -> str:
    """Prompt for a nonempty secret without echoing the input."""
    value = getpass.getpass(f"{label}: ")
    if not value:
        raise JihwijaError("Value must not be empty.")
    return value
