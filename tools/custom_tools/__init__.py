"""Optional Python providers written in this workspace. See README.md to add one."""

from .._registry import ToolRegistry

# Import enabled providers explicitly, for example:
# from .identifiers import IdentifierTools


class CustomTools(ToolRegistry):
    """Only the providers listed here are exposed to the harness."""

    providers = ()  # Example: (IdentifierTools,)


__all__ = ["CustomTools"]
