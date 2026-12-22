"""Protein associations, reported interactions, genomic evidence and pathways."""

from .._registry import ToolRegistry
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
    )


__all__ = ["InteractionalTools"]
