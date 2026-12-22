"""Copy this working example to a new module. It is disabled by default."""

from typing_extensions import TypedDict

from .._common import Provider, tool


class IdentifierSummary(TypedDict):
    identifiers: list[str]
    duplicates_removed: int


class IdentifierTools(Provider):
    @tool(identifiers=["P35637", "P35637", "Q99873"])
    def unique_identifiers(self, identifiers: list[str]) -> IdentifierSummary:
        """Use before repeated lookups to remove duplicate IDs.
        Returns IDs in first-seen order and the number of duplicates removed.
        Only identical strings are merged, so aliases remain separate.
        """
        if any(not identifier.strip() for identifier in identifiers):
            raise ValueError("Identifiers must be nonblank.")
        unique = list(dict.fromkeys(identifiers))
        return {"identifiers": unique, "duplicates_removed": len(identifiers) - len(unique)}
