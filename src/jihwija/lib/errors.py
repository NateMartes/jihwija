import click


class JihwijaError(click.ClickException):
    """Base class for errors that can be reported to the operator.

    Click reports these as ``Error: <Type>: <message>`` and exits with
    status 1 without a traceback, so commands can let them propagate.
    """

    def format_message(self) -> str:
        return f"{type(self).__name__}: {self.message}"


class ConfigurationError(JihwijaError):
    """A configuration file or setting is invalid or inaccessible."""


class InventoryError(JihwijaError):
    """The inventory structure, host selection or node roles are invalid."""


class NetworkError(JihwijaError):
    """Cluster addresses or network ranges are invalid."""


class PreflightError(JihwijaError):
    """A node failed a connectivity, privilege or platform check."""


class LDAPError(JihwijaError):
    """LDAP configuration, connection or directory lookup failed."""


class AnonymousSearchUnavailable(LDAPError):
    """The directory denied anonymous search or returned no users."""
