"""Keep the query target, measured entity, relationship, and evidence classification separate."""

import json
import math
import re
import sqlite3
from typing import Annotated, Literal

from pydantic import ConfigDict, Field, with_config
from typing_extensions import TypedDict

from .._common import Provider, download, tool
from .sources import UNIPROT

Protein = Annotated[
    str,
    Field(
        pattern=r"^[A-Za-z0-9]{6}(?:[A-Za-z0-9]{4})?$",
        description="Primary UniProt accession for the whole entry. Isoform queries are unsupported.",
    ),
]
Text = Annotated[str, Field(min_length=1, pattern=r"\S")]
Grade = Literal["direct", "indirect", "context"]


@with_config(ConfigDict(extra="forbid", strict=True))
class Related(TypedDict):
    """Optional observed partner or homolog. Caller supplies the relationship and its source."""

    accession: Protein
    relationship: Text
    reference: Text


class Subject(TypedDict):
    target: str
    observed_accession: str
    related: Related | None
    organism: str
    taxon: int
    gene: str | None
    gene_ids: list[str]
    entry_version: int
    entry_url: str


class Observation(TypedDict):
    evidence: Grade
    basis: str


class Results(TypedDict):
    subject: Subject
    source: str
    total: int
    offset: int


def classify(subject, basis, *, protein=False, gene=False):
    """Only an experiment on the target can qualify as direct."""
    if protein and subject["related"] is None:
        grade = "direct"
    elif protein or gene:
        grade = "indirect"
        if subject["related"] is not None:
            basis = "Related entry. " + basis
    else:
        grade = "context"
    return {"evidence": grade, "basis": basis}


def page(subject, source, rows, offset, limit):
    return {
        "subject": subject,
        "source": source,
        "total": len(rows),
        "offset": offset,
        "rows": rows[offset : offset + limit],
    }


def number(value):
    if value is None or value.strip().lower() in {"", "na", "nan", "n/a", "null", "-"}:
        return None
    result = float(value)
    if not math.isfinite(result):
        raise ValueError(f"Non-finite value {value!r}")
    return result


def readonly(path):
    if not path.is_file():
        raise FileNotFoundError(f"Missing {path.name}. Run python -m tools.conditional_tools.setup_data")
    db = sqlite3.connect(path.as_uri() + "?mode=ro", uri=True)
    db.row_factory = sqlite3.Row
    return db


def gene_ids(entry):
    ids = set()
    for link in entry.get("uniProtKBCrossReferences", []):
        if link["database"] in {"Ensembl", "EnsemblMetazoa", "EnsemblPlants", "EnsemblFungi"}:
            for prop in link.get("properties", []):
                if prop["key"] == "GeneId" and prop["value"] != "-":
                    value = prop["value"]
                    if value.startswith("ENS"):
                        value = value.split(".")[0]
                    ids.add(value)
        elif link["database"] in {"FlyBase", "WormBase", "PomBase", "TAIR", "SGD"}:
            if link["database"] == "WormBase":
                ids.update(p["value"] for p in link.get("properties", []) if p["key"] == "GeneId")
            else:
                ids.add(link["id"])
    return sorted(ids)


class EvidenceProvider(Provider):
    def entry(self, accession, refresh=False):
        path = self.data / "uniprot" / f"{accession}.json"

        def check(file):
            entry = json.loads(file.read_text())
            if entry.get("primaryAccession") != accession or "organism" not in entry:
                raise ValueError(
                    f"Use a primary UniProt accession. {accession} resolved to {entry.get('primaryAccession')}"
                )
            return entry

        if refresh or not path.exists():
            download(self.session, f"{UNIPROT}/{accession}.json", path, check)
        return check(path)

    def resolve(self, accession, related, refresh=False):
        target = accession.upper()
        observed = target
        if related is not None:
            observed = related["accession"].upper()
            if target == observed:
                raise ValueError("Related accession must differ from target")
            self.entry(target)
            related = {**related, "accession": observed}
        entry = self.entry(observed, refresh)
        genes = entry.get("genes", [])
        subject = {
            "target": target,
            "observed_accession": observed,
            "related": related,
            "taxon": entry["organism"]["taxonId"],
            "organism": entry["organism"]["scientificName"],
            "gene": genes[0].get("geneName", {}).get("value") if genes else None,
            "gene_ids": gene_ids(entry),
            "entry_version": entry["entryAudit"]["entryVersion"],
            "entry_url": f"{UNIPROT}/{observed}.json",
        }
        return subject, entry


class Comment(Observation):
    topic: str
    field: str
    molecule: str | None
    value: str
    identifier: str | None
    codes: list[str]
    references: list[str]


class Conditions(TypedDict):
    subject: Subject
    rows: list[Comment]


def comment_row(subject, comment, field, item):
    evidence = item.get("evidences", [])
    codes = sorted({e["evidenceCode"] for e in evidence})
    refs = sorted({f"{e['source']}:{e['id']}" for e in evidence if e.get("source") and e.get("id")})
    experimental = any(
        e["evidenceCode"] == "ECO:0000269" and e.get("source") == "PubMed" and e.get("id")
        for e in evidence
    )
    text = item["value"]
    protein = comment["commentType"] == "SUBCELLULAR LOCATION" or "protein level" in text.lower()
    transcript = re.search(r"\b(mRNA|transcripts?|RNA level)\b", text, re.IGNORECASE)
    if experimental and protein and not transcript:
        decision = classify(
            subject, "UniProt experimental protein annotation with publication.", protein=True
        )
    elif experimental and transcript and not protein:
        decision = classify(subject, "Published transcript observation.", gene=True)
    else:
        decision = classify(subject, "Protein-level experimental support is unclear or mixed.")
    return dict(
        **decision,
        topic=comment["commentType"],
        field=field,
        molecule=comment.get("molecule"),
        value=text,
        identifier=item.get("id"),
        codes=codes,
        references=refs,
    )


class UniProtConditions(EvidenceProvider):
    @tool(accession="P35637")
    def uniprot_conditions(
        self, accession: Protein, related: Related | None = None, refresh: bool = False
    ) -> Conditions:
        """Resolve an accession to organism and stable gene IDs. Retrieve tissue, stage, induction and location statements with item-specific evidence. Supply related to inspect a partner. Refresh replaces the observed entry's cache."""
        subject, entry = self.resolve(accession, related, refresh)
        rows = []
        for comment in entry.get("comments", []):
            if comment["commentType"] not in {
                "TISSUE SPECIFICITY",
                "DEVELOPMENTAL STAGE",
                "INDUCTION",
                "SUBCELLULAR LOCATION",
            }:
                continue
            for location in comment.get("subcellularLocations", []):
                for field in ("location", "topology", "orientation"):
                    if field in location:
                        rows.append(comment_row(subject, comment, field, location[field]))
            for field, group in (("statement", comment), ("note", comment.get("note", {}))):
                for item in group.get("texts", []):
                    rows.append(comment_row(subject, comment, field, item))
        return {"subject": subject, "rows": rows}
