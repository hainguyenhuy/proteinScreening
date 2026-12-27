"""Local, read-only access to BioPlex protein interaction networks."""

import sqlite3
from contextlib import closing
from typing import Annotated, Literal

from pydantic import Field
from typing_extensions import TypedDict

from .._common import Accession, Limit, Offset, Provider, tool


class HtsInteraction(TypedDict):
    partner_symbol: str
    partner_accession: str
    cell_line: str
    probability: float
    assay: str


class BioPlexTools(Provider):
    @tool(accession="P04406", limit=10)
    def hts_interactions(
        self,
        accession: Accession,
        cell_line: Literal["HEK293T", "HCT116"] | None = None,
        min_probability: Annotated[float, Field(ge=0, le=1)] = 0.0,
        offset: Offset = 0,
        limit: Limit = 25,
    ) -> list[HtsInteraction]:
        """List proteins that co-purified with this human protein in BioPlex 3.0 affinity purification–mass spectrometry screens, with the cell line and the probability that the interaction is real. Each pair was measured in the screen, not taken from papers. Only human proteins are covered. Partner isoforms keep their suffix. An empty list means no BioPlex interaction in the chosen cell line."""
        path = self.data / "bioplex" / "bioplex.sqlite"
        if not path.is_file():
            raise FileNotFoundError(
                "Missing bioplex.sqlite. Run python -m tools.interactional_tools.setup_data --only bioplex"
            )
        query = "SELECT partner_symbol, partner_accession, cell_line, probability FROM edges"
        query += " WHERE accession=? AND probability>=?" + (
            " AND cell_line=?" if cell_line else ""
        )
        query += (
            " ORDER BY probability DESC, partner_symbol, cell_line LIMIT ? OFFSET ?"
        )
        args = [
            accession.upper(),
            min_probability,
            *([cell_line] if cell_line else []),
            limit,
            offset,
        ]
        with closing(sqlite3.connect(path.as_uri() + "?mode=ro", uri=True)) as db:
            return [
                HtsInteraction(
                    partner_symbol=symbol,
                    partner_accession=partner,
                    cell_line=line,
                    probability=round(probability, 4),
                    assay="affinity purification–mass spectrometry",
                )
                for symbol, partner, line, probability in db.execute(query, args)
            ]
