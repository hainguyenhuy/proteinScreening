"""Live protein associations, experimental interaction records and pathway context."""

import re
from typing import Annotated, Literal

from pydantic import Field
from typing_extensions import TypedDict

from .._common import Accession, Limit, Offset, Provider, tool

STRING = "https://string-db.org/api/json"
INTACT = "https://www.ebi.ac.uk/Tools/webservices/psicquic/intact/webservices/current/search/query"
REACTOME = "https://reactome.org/ContentService/data"
Taxon = Annotated[
    int, Field(gt=0, description="NCBI taxonomy ID, e.g. 9606 for human or 10090 for mouse.")
]
Identifier = Annotated[
    str,
    Field(
        pattern=r"^[A-Za-z0-9_.-]{1,80}$",
        description="One protein ID, gene symbol or species-qualified STRING ID.",
    ),
]
PageSize = Annotated[int, Field(ge=1, le=100, description="Maximum number of records to request.")]


class StringProtein(TypedDict):
    string_id: str
    symbol: str
    taxon: int
    description: str | None


class Association(TypedDict):
    query_id: str
    query_symbol: str
    partner_id: str
    partner_symbol: str
    taxon: int
    score: float
    evidence: dict[str, float | None]


CHANNELS = {
    "neighborhood": "nscore",
    "gene_fusion": "fscore",
    "cooccurrence": "pscore",
    "coexpression": "ascore",
    "experiments": "escore",
    "databases": "dscore",
    "text_mining": "tscore",
}


class StringTools(Provider):
    def _request(self, path, identifier, taxon, limit, **options):
        r = self.session.post(
            f"{STRING}/{path}",
            data={
                "identifiers": identifier,
                "species": taxon,
                "limit": limit,
                "caller_identity": "proteinScreening",
                **options,
            },
            timeout=(10, 45),
        )
        r.raise_for_status()
        rows = r.json()
        if not isinstance(rows, list):
            raise TypeError("Expected a list of STRING records")
        return rows

    @tool(identifier="P35637", taxon=9606)
    def string_resolve(
        self, identifier: Identifier, taxon: Taxon = 9606, limit: PageSize = 5
    ) -> list[StringProtein]:
        """Resolve a single gene symbol or accession within a species. Check the returned symbol and taxon before selecting a STRING ID."""
        return [
            StringProtein(
                string_id=row["stringId"],
                symbol=row["preferredName"],
                taxon=row["ncbiTaxonId"],
                description=row.get("annotation"),
            )
            for row in self._request("get_string_ids", identifier, taxon, limit)
        ]

    @tool(identifier="9606.ENSP00000254108", taxon=9606, limit=10)
    def string_partners(
        self,
        identifier: Identifier,
        taxon: Taxon = 9606,
        min_score: Annotated[float, Field(ge=0, le=1)] = 0.4,
        network: Literal["functional", "physical"] = "functional",
        limit: PageSize = 10,
    ) -> list[Association]:
        """Return STRING partners and evidence-channel scores on a 0–1 scale. Functional associations may be indirect. A missing channel is null. Prefer a resolved STRING ID."""
        rows = self._request(
            "interaction_partners",
            identifier,
            taxon,
            limit,
            required_score=round(min_score * 1000),
            network_type=network,
        )
        return [
            Association(
                query_id=row["stringId_A"],
                query_symbol=row["preferredName_A"],
                partner_id=row["stringId_B"],
                partner_symbol=row["preferredName_B"],
                taxon=row["ncbiTaxonId"],
                score=row["score"],
                evidence={k: row.get(v) for k, v in CHANNELS.items()},
            )
            for row in rows
            if float(row["score"]) >= min_score
        ]


class Interactor(TypedDict):
    identifier: str
    gene: str | None
    taxonomy: str
    molecule_type: str


class Interaction(TypedDict):
    interaction_id: str
    a: Interactor
    b: Interactor
    method: str
    interaction_type: str
    publications: list[str]
    confidence: str | None
    expansion: str | None
    negative: bool | None


class IntActPage(TypedDict):
    source: str
    records: list[Interaction]


def parse_mitab(line):
    fields = line.split("\t")
    if len(fields) < 36:
        raise ValueError("Expected PSI-MITAB 2.7 with negative interaction flags")

    def side(i):
        gene = re.search(r"(?:^|\|)[^:|]+:([^|]+?)\(gene name\)", fields[4 + i])
        return Interactor(
            identifier=fields[i],
            gene=gene[1] if gene else None,
            taxonomy=fields[9 + i],
            molecule_type=fields[20 + i],
        )

    return Interaction(
        interaction_id=fields[13],
        a=side(0),
        b=side(1),
        method=fields[6],
        interaction_type=fields[11],
        publications=[] if fields[8] == "-" else fields[8].split("|"),
        confidence=None if fields[14] == "-" else fields[14],
        expansion=None if fields[15] == "-" else fields[15],
        negative={"false": False, "true": True}.get(fields[35].lower()),
    )


class IntActTools(Provider):
    @tool(accession="P35637", limit=5)
    def intact_interactions(
        self, accession: Accession, offset: Offset = 0, limit: PageSize = 20
    ) -> IntActPage:
        """Fetch IntAct experimental records by UniProt ID via PSICQUIC. Keep both interactors, detection method, publications, negative flag and complex expansion. Rows may repeat across experiments."""
        r = self.session.get(
            f"{INTACT}/identifier:{accession.upper()}",
            params={"format": "tab27", "firstResult": offset, "maxResults": limit},
            timeout=(12, 60),
        )
        r.raise_for_status()
        rows = [
            parse_mitab(line)
            for line in r.content.decode("utf-8").splitlines()
            if line.strip() and not line.startswith("#")
        ]
        return IntActPage(source=r.url, records=rows)


class Event(TypedDict):
    stable_id: str
    name: str
    species: str | None
    inferred: bool | None
    disease: bool | None


class Events(TypedDict):
    source: str
    total: int
    events: list[Event]


class Reference(TypedDict):
    identifier: str | None
    name: str
    kind: str


class Participant(TypedDict):
    db_id: int
    name: str
    kind: str
    references: list[Reference]


class Participants(TypedDict):
    source: str
    total: int
    participants: list[Participant]


class ReactomeTools(Provider):
    def _get(self, path):
        r = self.session.get(
            f"{REACTOME}/{path}", headers={"Accept": "application/json"}, timeout=(12, 60)
        )
        r.raise_for_status()
        rows = [] if r.status_code == 204 else r.json()
        if not isinstance(rows, list):
            raise TypeError("Expected a list from Reactome")
        return r.url, rows

    @tool(accession="P35637", kind="pathways")
    def reactome_events(
        self,
        accession: Accession,
        kind: Literal["pathways", "reactions"] = "pathways",
        offset: Offset = 0,
        limit: Limit = 25,
    ) -> Events:
        """Map a UniProt accession to Reactome pathways or reactions. Returns stable event IDs, names, species, inference and disease flags."""
        url, rows = self._get(f"mapping/UniProt/{accession.upper()}/{kind}")
        return Events(
            source=url,
            total=len(rows),
            events=[
                Event(
                    stable_id=v["stId"],
                    name=v["displayName"],
                    species=v.get("speciesName"),
                    inferred=v.get("isInferred"),
                    disease=v.get("isInDisease"),
                )
                for v in rows[offset : offset + limit]
            ],
        )

    @tool(event_id="R-HSA-72103")
    def reactome_participants(
        self,
        event_id: Annotated[str, Field(pattern=r"^R-[A-Z]{3}-[0-9]+$")],
        offset: Offset = 0,
        limit: Limit = 20,
    ) -> Participants:
        """List physical entities in a Reactome event and their reference identifiers. Complex or set membership alone cannot establish pairwise contact. Prefer a reaction ID for a focused result."""
        url, rows = self._get(f"participants/{event_id}")
        return Participants(
            source=url,
            total=len(rows),
            participants=[
                Participant(
                    db_id=v["peDbId"],
                    name=v["displayName"],
                    kind=v["schemaClass"],
                    references=[
                        Reference(
                            identifier=ref.get("stId") or ref.get("identifier"),
                            name=ref["displayName"],
                            kind=ref["schemaClass"],
                        )
                        for ref in v.get("refEntities") or []
                    ],
                )
                for v in rows[offset : offset + limit]
            ],
        )
