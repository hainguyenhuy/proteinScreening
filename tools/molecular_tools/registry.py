"""Molecular tool registry."""

from .._registry import ToolRegistry
from .sequence import SequenceTools
from .services import RemoteTools
from .similarity import SimilarityTools
from .structure import StructureTools


class MolecularTools(ToolRegistry):
    """Discover and call the molecular tools in one reusable session."""

    providers = (SequenceTools, RemoteTools, StructureTools, SimilarityTools)
