"""Live protein associations, experimental interaction records and pathway context."""

import re
from typing import Annotated, Literal

import networkx as nx
import requests
from pydantic import Field
from typing_extensions import TypedDict

from .._common import Accession, Limit, Offset, Provider, tool

STRING = "https://string-db.org/api/json"
# Official UniProt accession syntax. A shorter test would also accept gene symbols.
UNIPROT = re.compile(
    r"[OPQ][0-9][A-Z0-9]{3}[0-9]|[A-NR-Z][0-9](?:[A-Z][A-Z0-9]{2}[0-9]){1,2}"
)
STRING_ID = re.compile(r"[0-9]+\.[A-Za-z0-9_.-]+")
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
}
# STRING also scores "databases" (curated pathway resources) and "text_mining" (literature
# co-mentions). Both restate what papers say a protein does, so they are not returned and the
# score is recomputed from the five channels above.
PRIOR = 0.041


def combine(scores):
    """STRING's combination rule: remove the prior, combine as independent, add the prior back."""
    rest = 1.0
    for score in scores:
        if score is not None and score > PRIOR:
            rest *= 1 - (score - PRIOR) / (1 - PRIOR)
    free = 1 - rest
    return round(free + PRIOR * (1 - free), 3)


def associations(rows, min_score):
    """Rescore STRING rows from the retained channels and drop those below the threshold."""
    kept = []
    for row in rows:
        evidence = {k: row.get(v) for k, v in CHANNELS.items()}
        score = combine(evidence.values())
        if score >= min_score:
            kept.append((score, evidence, row))
    kept.sort(key=lambda item: -item[0])
    return kept


class Module(TypedDict):
    module: int
    size: int
    members: list[str]
    strength_to_target: float
    internal_links: int
    density: float


class StringTools(Provider):
    def _request(self, path, identifier, taxon, limit, **options):
        data = {
            "identifiers": identifier,
            "limit": limit,
            "caller_identity": "proteinScreening",
            **options,
        }
        if taxon is not None:
            data["species"] = taxon
        r = self.session.post(f"{STRING}/{path}", data=data, timeout=(10, 45))
        r.raise_for_status()
        rows = r.json()
        if not isinstance(rows, list):
            raise TypeError("Expected a list of STRING records")
        return rows

    def _lookup(self, identifier, taxon, limit):
        """Find STRING proteins. STRING lists species, not strains.

        A target's taxon can be a strain, such as 559292 for S. cerevisiae S288C, and STRING
        rejects it with HTTP 400. A UniProt accession belongs to one organism, so repeat the
        lookup without a species. A gene symbol is ambiguous across species. Keep the error.
        """
        try:
            return self._request("get_string_ids", identifier, taxon, limit)
        except requests.HTTPError as exc:
            status = exc.response.status_code if exc.response is not None else None
            if status != 400 or not UNIPROT.fullmatch(identifier.upper()):
                raise
        return self._request("get_string_ids", identifier, None, limit)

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
            for row in self._lookup(identifier, taxon, limit)
        ]

    def _resolve(self, identifier, taxon):
        """Return (STRING ID, taxon) for an ID, accession or exact gene symbol, else None."""
        if STRING_ID.fullmatch(identifier):
            return identifier, taxon
        # A symbol must match exactly. Never guess a different protein.
        accession = UNIPROT.fullmatch(identifier.upper())
        match = next(
            (
                row
                for row in self._lookup(identifier, taxon, 5)
                if accession or row["preferredName"].casefold() == identifier.casefold()
            ),
            None,
        )
        return None if match is None else (match["stringId"], match["ncbiTaxonId"])

    @tool(identifier="9606.ENSP00000254108", taxon=9606, limit=10)
    def string_partners(
        self,
        identifier: Identifier,
        taxon: Taxon = 9606,
        min_score: Annotated[float, Field(ge=0, le=1)] = 0.4,
        network: Literal["functional", "physical"] = "functional",
        limit: PageSize = 10,
    ) -> list[Association]:
        """Return STRING partners with a 0–1 score and its evidence channels: neighborhood, gene fusion, co-occurrence, co-expression and experiments. The text-mining and curated-database channels are left out and the score is recomputed without them. Functional associations may be indirect. A missing channel is null. An accession or gene symbol is resolved to a STRING ID first. An empty list means STRING has no record for it."""
        found = self._resolve(identifier, taxon)
        if found is None:
            return []
        # The rescored value is never above STRING's own, so ask for extra rows to fill the page.
        rows = self._request(
            "interaction_partners",
            *found,
            min(100, limit * 3),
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
                score=score,
                evidence=evidence,
            )
            for score, evidence, row in associations(rows, min_score)[:limit]
        ]

    @tool(identifier="9606.ENSP00000342026", taxon=9606, limit=6)
    def partner_modules(
        self,
        identifier: Identifier,
        taxon: Taxon = 9606,
        min_score: Annotated[float, Field(ge=0, le=1)] = 0.6,
        partners: Annotated[int, Field(ge=5, le=100, description="Partners to include.")] = 30,
        limit: PageSize = 8,
    ) -> list[Module]:
        """Group the target's top STRING partners into modules by how strongly the partners link to each other, leaving the target out. Two or more separate modules suggest the protein works with more than one set of partners. Module 0 holds partners that link to no other partner. Strength is the best score between a module's members and the target. Scores use the five channels of string_partners, without text mining or curated databases."""
        found = self._resolve(identifier, taxon)
        if found is None:
            return []
        string_id, taxon = found
        rows = self._request(
            "network",
            string_id,
            taxon,
            partners,
            required_score=round(min_score * 1000),
            add_nodes=partners,
            network_type="functional",
        )
        names, links = {}, {}
        for score, _, row in associations(rows, min_score):
            a, b = row["stringId_A"], row["stringId_B"]
            names[a], names[b] = row["preferredName_A"], row["preferredName_B"]
            links[frozenset((a, b))] = score
        # Only proteins that still link to the target without text mining and curated databases.
        reach = {
            n: links[frozenset((n, string_id))]
            for n in names
            if frozenset((n, string_id)) in links and n != string_id
        }
        graph = nx.Graph()
        graph.add_nodes_from(reach)
        for pair, weight in links.items():
            if string_id not in pair and pair <= reach.keys():
                graph.add_edge(*pair, weight=weight)
        groups = [set(c) for c in nx.community.greedy_modularity_communities(graph, weight="weight")]
        rows_out = []
        for group in groups:
            inner = graph.subgraph(group)
            size = len(group)
            rows_out.append(
                Module(
                    module=0,
                    size=size,
                    members=[names[n] for n in sorted(group, key=lambda n: -reach[n])][:10],
                    strength_to_target=max(reach[n] for n in group),
                    internal_links=inner.number_of_edges(),
                    density=round(inner.number_of_edges() / (size * (size - 1) / 2), 3)
                    if size > 1
                    else 0.0,
                )
            )
        linked = sorted(
            (m for m in rows_out if m["size"] > 1), key=lambda m: (-m["size"], -m["strength_to_target"])
        )
        alone = [m for m in rows_out if m["size"] == 1]
        for number, module in enumerate(linked, 1):
            module["module"] = number
        if alone:
            linked.append(
                Module(
                    module=0,
                    size=len(alone),
                    members=[m["members"][0] for m in sorted(alone, key=lambda m: -m["strength_to_target"])][:10],
                    strength_to_target=max(m["strength_to_target"] for m in alone),
                    internal_links=0,
                    density=0.0,
                )
            )
        return linked[:limit]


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
