class JihwijaError(RuntimeError):
    """Base class for errors that can be reported to the operator."""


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
