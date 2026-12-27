"""Protein associations, reported interactions, genomic evidence and pathways."""

from .._registry import ToolRegistry
from .bioplex import BioPlexTools
from .datasets import GencodeTools, RnaInterTools, TrrustTools
from .encode import EncodeTools
from .networks import IntActTools, ReactomeTools, StringTools


class InteractionalTools(ToolRegistry):
    """Discover or call interaction tools in a reusable session."""

    providers = (
        StringTools,
        IntActTools,
        EncodeTools,
        ReactomeTools,
        TrrustTools,
        RnaInterTools,
        GencodeTools,
        BioPlexTools,
    )


__all__ = ["InteractionalTools"]
