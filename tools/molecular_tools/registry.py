"""Molecular tool registry."""

from .._registry import ToolRegistry
from .annotation import AnnotationTools
from .pockets import PocketTools
from .sequence import SequenceTools
from .services import RemoteTools
from .similarity import SimilarityTools
from .structure import StructureTools


class MolecularTools(ToolRegistry):
    """Discover and call the molecular tools in one reusable session."""

    providers = (
        SequenceTools,
        RemoteTools,
        AnnotationTools,
        StructureTools,
        PocketTools,
        SimilarityTools,
    )
