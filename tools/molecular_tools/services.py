"""UniProt, RCSB PDB, AlphaFold DB and SIFTS read-only clients."""

import gzip
import json
import xml.etree.ElementTree as ET
from typing import Annotated
from urllib.parse import urlparse

from pydantic import Field
from typing_extensions import TypedDict

from .common import PDBID, Accession, Chain, Limit, Offset, Provider, download, tool
from .sequence import ProteinRecord, ProteinSummary, Region


class SearchResults(TypedDict):
    source: str
    release: str | None
    total: int
    matches: list[ProteinSummary]


def summary(record):
    names = record.get("proteinDescription", {})
    name = names.get("recommendedName") or (names.get("submissionNames") or [{}])[0]
    return ProteinSummary(
        accession=record["primaryAccession"],
        entry_name=record["uniProtkbId"],
        reviewed=record["entryType"].startswith("UniProtKB reviewed"),
        protein_name=name.get("fullName", {}).get("value", ""),
        organism=record["organism"]["scientificName"],
        genes=[g["geneName"]["value"] for g in record.get("genes", []) if "geneName" in g],
        length=record["sequence"]["length"],
    )


class Entry(TypedDict):
    source: str
    pdb_id: str
    title: str
    methods: list[str]
    resolution_angstrom: list[float]
    polymer_composition: str | None
    polymer_chain_count: int | None
    assembly_ids: list[str]
    nonpolymer_entity_ids: list[str]
    bound_components: list[str]


class Coordinates(TypedDict):
    source: str
    file: str


class Prediction(TypedDict):
    model_id: str
    version: int
    sequence_start: int
    sequence_end: int
    mean_plddt: float | None
    cif_url: str
    confidence_url: str | None
    pae_url: str | None


class PredictedStructure(Coordinates):
    prediction: Prediction
    residue_numbers: list[int]
    plddt: list[float]


class Mapping(TypedDict):
    chain: str
    pdb_residue: str
    pdb_name: str
    accession: str
    uniprot_position: int
    uniprot_name: str
    observed: bool


class Mappings(TypedDict):
    source: str
    date: str | None
    total: int
    mappings: list[Mapping]


def check_cif(path):
    with path.open("rb") as stream:
        if not stream.read(1024).lstrip().lower().startswith(b"data_"):
            raise ValueError("Expected mmCIF coordinates")


def read_sifts(path):
    with gzip.open(path) as stream:
        root = ET.parse(stream).getroot()
    if not root.tag.endswith("entry"):
        raise ValueError("Expected a SIFTS XML entry")
    return root


def mapping_rows(root):
    for residue in root.iterfind(".//{*}residue"):
        pdb = residue.find("{*}crossRefDb[@dbSource='PDB']")
        if pdb is None:
            continue
        observed = not any(
            (d.text or "").strip() == "Not_Observed" for d in residue.findall("{*}residueDetail")
        )
        for u in residue.findall("{*}crossRefDb[@dbSource='UniProt']"):
            yield Mapping(
                chain=pdb.attrib["dbChainId"],
                pdb_residue=pdb.attrib["dbResNum"],
                pdb_name=pdb.attrib["dbResName"],
                accession=u.attrib["dbAccessionId"],
                uniprot_position=int(u.attrib["dbResNum"]),
                uniprot_name=u.attrib["dbResName"],
                observed=observed,
            )


def uniprot_region(feature):
    loc = feature["location"]
    left, right = loc["start"], loc["end"]
    return Region(
        kind=feature["type"].lower(),
        start=left.get("value"),
        end=right.get("value"),
        description=feature.get("description", ""),
        isoform=loc.get("sequence"),
        uncertain=any(p.get("modifier", "EXACT") != "EXACT" for p in (left, right)),
    )


def read_confidence(path):
    raw = json.loads(path.read_bytes())
    numbers, scores = raw["residueNumber"], raw["confidenceScore"]
    if not scores or len(numbers) != len(scores) or not all(0 <= x <= 100 for x in scores):
        raise ValueError("Invalid AlphaFold confidence arrays.")
    return numbers, scores


def af_file(url):
    parsed = urlparse(url)
    if (
        parsed.scheme != "https"
        or parsed.hostname != "alphafold.ebi.ac.uk"
        or not parsed.path.startswith("/files/")
    ):
        raise ValueError("Unexpected AlphaFold download location")
    return parsed.path.rsplit("/", 1)[-1]


class RemoteTools(Provider):
    def _get(self, url, params=None):
        response = self.session.get(url, params=params, timeout=(10, 45))
        response.raise_for_status()
        return response

    def _coordinates(self, url, filename, refresh):
        path = self.data / "structures" / filename
        if refresh or not path.exists():
            download(self.session, url, path, check_cif)
        return Coordinates(source=url, file=path.name)

    @tool(query="gene_exact:HBA1 AND organism_id:9606 AND reviewed:true")
    def uniprot_search(
        self,
        query: Annotated[
            str,
            Field(
                min_length=1,
                description="Protein name or UniProtKB query. Include reviewed:true to restrict results to Swiss-Prot.",
            ),
        ],
        limit: Annotated[int, Field(ge=1, le=100)] = 10,
    ) -> SearchResults:
        """Resolve a name or query to UniProt accessions. Returns the first matches and total count. Use uniprot_get for sequences and annotations."""
        response = self._get(
            "https://rest.uniprot.org/uniprotkb/search",
            params={
                "query": query,
                "fields": "accession,id,reviewed,protein_name,gene_primary,organism_name,length",
                "format": "json",
                "size": limit,
            },
        )
        records = response.json()["results"]
        return SearchResults(
            source=response.url,
            release=response.headers.get("X-UniProt-Release"),
            total=int(response.headers.get("X-Total-Results", len(records))),
            matches=[summary(r) for r in records],
        )

    @tool(accession="P69905")
    def uniprot_get(self, accession: Accession) -> ProteinRecord:
        """Fetch a current UniProtKB sequence, identifiers, function annotations, PDB links and annotated domains/motifs. Coordinates are 1-based inclusive. Check reviewed before comparing with Swiss-Prot."""
        response = self._get(f"https://rest.uniprot.org/uniprotkb/{accession.upper()}.json")
        record = response.json()
        return ProteinRecord(
            **summary(record),
            source=response.url,
            release=response.headers.get("X-UniProt-Release"),
            sequence=record["sequence"]["value"],
            functions=[
                t["value"]
                for c in record.get("comments", [])
                if c["commentType"] == "FUNCTION"
                for t in c.get("texts", [])
            ],
            domains_and_motifs=[
                uniprot_region(f)
                for f in record.get("features", [])
                if f["type"].lower() in ("domain", "motif")
            ],
            keywords=[k["name"] for k in record.get("keywords", [])],
            pdb_ids=[
                x["id"] for x in record.get("uniProtKBCrossReferences", []) if x["database"] == "PDB"
            ],
        )

    @tool(pdb_id="4HHB")
    def pdb_entry(self, pdb_id: PDBID) -> Entry:
        """Read RCSB experimental methods, resolution, complex composition, biological assembly IDs and bound components. For a complete coordinate-level ligand inventory use pdb_download then structure_summary."""
        response = self._get(f"https://data.rcsb.org/rest/v1/core/entry/{pdb_id.upper()}")
        record = response.json()
        info = record["rcsb_entry_info"]
        ids = record["rcsb_entry_container_identifiers"]
        return Entry(
            source=response.url,
            pdb_id=record["rcsb_id"],
            title=record["struct"]["title"],
            methods=[m["method"] for m in record.get("exptl", [])],
            resolution_angstrom=info.get("resolution_combined", []),
            polymer_composition=info.get("polymer_composition"),
            polymer_chain_count=info.get("deposited_polymer_entity_instance_count"),
            assembly_ids=ids.get("assembly_ids", []),
            nonpolymer_entity_ids=ids.get("non_polymer_entity_ids", []),
            bound_components=info.get("nonpolymer_bound_components", []),
        )

    @tool(pdb_id="4HHB")
    def pdb_download(
        self,
        pdb_id: PDBID,
        assembly_id: Annotated[int, Field(ge=1)] | None = None,
        refresh: bool = False,
    ) -> Coordinates:
        """Save an RCSB mmCIF under data/structures. Omit assembly_id for deposited coordinates or specify a biological assembly number. Reuse the file unless refresh is true."""
        name = pdb_id.upper() + (f"-assembly{assembly_id}" if assembly_id else "") + ".cif"
        return self._coordinates(f"https://files.rcsb.org/download/{name}", name, refresh)

    @tool(accession="P69905")
    def alphafold_models(self, accession: Accession) -> list[Prediction]:
        """List AlphaFold DB predictions with versions, sequence bounds, mean pLDDT (0–100) and URLs. Use model_id to select a fragment for alphafold_download."""
        entries = self._get(f"https://alphafold.ebi.ac.uk/api/prediction/{accession.upper()}").json()
        return [
            Prediction(
                model_id=m.get("modelEntityId") or m["entryId"],
                version=m["latestVersion"],
                sequence_start=m.get("sequenceStart") or m["uniprotStart"],
                sequence_end=m.get("sequenceEnd") or m["uniprotEnd"],
                mean_plddt=m.get("globalMetricValue"),
                cif_url=m["cifUrl"],
                confidence_url=m.get("plddtDocUrl"),
                pae_url=m.get("paeDocUrl"),
            )
            for m in entries
        ]

    @tool(accession="P69905")
    def alphafold_download(
        self, accession: Accession, model_id: str | None = None, refresh: bool = False
    ) -> PredictedStructure:
        """Fetch predicted mmCIF and parallel arrays of model residue numbers and pLDDT scores. Higher scores indicate greater local confidence. Specify model_id if multiple models exist. Refresh replaces cached files."""
        choices = [
            m for m in self.alphafold_models(accession) if model_id is None or m["model_id"] == model_id
        ]
        if len(choices) != 1:
            raise ValueError("Select exactly one model_id returned by alphafold_models.")
        model = choices[0]
        url, scores_url = model["cif_url"], model["confidence_url"]
        if not scores_url:
            raise LookupError("No per-residue confidence document for this model.")
        coords = self._coordinates(url, af_file(url), refresh)
        scores_file = self.data / "alphafold" / af_file(scores_url)
        if refresh or not scores_file.exists():
            download(self.session, scores_url, scores_file, read_confidence)
        numbers, scores = read_confidence(scores_file)
        return PredictedStructure(**coords, prediction=model, residue_numbers=numbers, plddt=scores)

    @tool(pdb_id="4HHB", chain="A", pdb_residue="1")
    def sifts_map(
        self,
        pdb_id: PDBID,
        chain: Chain | None = None,
        pdb_residue: Annotated[
            str, Field(description="Author residue number including insertion code, e.g. 42A.")
        ]
        | None = None,
        accession: Accession | None = None,
        uniprot_position: Annotated[int, Field(ge=1)] | None = None,
        offset: Offset = 0,
        limit: Limit = 100,
        refresh: bool = False,
    ) -> Mappings:
        """Look up exact residue pairs in the entry's SIFTS XML in either direction. Filters intersect. Preserves insertion codes and unobserved mappings. Refresh replaces the cached XML."""
        name = pdb_id.lower() + ".xml.gz"
        url = "https://ftp.ebi.ac.uk/pub/databases/msd/sifts/xml/" + name
        path = self.data / "sifts" / name
        if refresh or not path.exists():
            download(self.session, url, path, read_sifts)
        root = read_sifts(path)
        rows = [
            r
            for r in mapping_rows(root)
            if (chain is None or r["chain"] == chain)
            and (pdb_residue is None or r["pdb_residue"] == pdb_residue)
            and (accession is None or r["accession"] == accession.upper())
            and (uniprot_position is None or r["uniprot_position"] == uniprot_position)
        ]
        return Mappings(
            source=url, date=root.get("date"), total=len(rows), mappings=rows[offset : offset + limit]
        )
