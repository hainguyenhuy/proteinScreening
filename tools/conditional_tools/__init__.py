"""Tissue, localization, abundance and expression evidence for an agent's target protein."""

from .._registry import ToolRegistry
from .atlas import AtlasTools
from .datasets import BgeeTools, GOATools, PaxTools
from .evidence import UniProtConditions


class ConditionalTools(ToolRegistry):
    """Discover and call conditional tools using the shared agent interface."""

    providers = (UniProtConditions, GOATools, PaxTools, BgeeTools, AtlasTools)


__all__ = ["ConditionalTools"]
