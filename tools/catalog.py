"""Single entry point for the harness, including explicitly enabled custom tools."""

from ._registry import ToolRegistry
from .conditional_tools import ConditionalTools
from .custom_tools import CustomTools
from .interactional_tools import InteractionalTools
from .molecular_tools import MolecularTools


class AllTools(ToolRegistry):
    """Share one session and reject duplicate names across all four toolkits."""

    providers = (
        *MolecularTools.providers,
        *InteractionalTools.providers,
        *ConditionalTools.providers,
        *CustomTools.providers,
    )
