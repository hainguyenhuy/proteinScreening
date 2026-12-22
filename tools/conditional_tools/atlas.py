"""Discover Expression Atlas studies, read their designs and match gene-level matrices."""

import csv
import json
import re
import xml.etree.ElementTree as ET
from typing import Annotated, Literal

from pydantic import Field
from typing_extensions import TypedDict

from .._common import Limit, Offset, download, tool
from .evidence import (
    EvidenceProvider,
    Observation,
    Protein,
    Related,
    Results,
    Text,
    classify,
    number,
    page,
)
from .sources import ATLAS

StudyID = Annotated[
    str,
    Field(pattern=r"^E-[A-Z0-9]+-[0-9]+$", description="Expression Atlas accession from atlas_studies."),
]


class Study(TypedDict):
    evidence: Literal["context"]
    study: str
    title: str
    species: str
    kind: str
    assay: str
    factors: list[str]
    assays: int
    contrasts: int
    updated: str
    url: str


class Studies(TypedDict):
    total: int
    offset: int
    rows: list[Study]


class Group(TypedDict):
    id: str
    label: str
    assays: int


class Contrast(TypedDict):
    id: str
    comparison: str
    test: str
    reference: str


class Design(TypedDict):
    study: Study
    groups: list[Group]
    contrasts: list[Contrast]
    matrices: list[str]


class Change(Observation):
    gene_id: str
    gene_name: str
    design_element: str | None
    matrix: str
    contrast: Contrast
    log2_fold_change: float | None
    p_value: float | None


class Changes(Results):
    study: Study
    rows: list[Change]


class Level(Observation):
    gene_id: str
    gene_name: str
    matrix: str
    group: Group
    metric: str
    values: list[float | None]


class Levels(Results):
    study: Study
    rows: list[Level]


def catalog(path):
    studies = {}
    for row in json.loads(path.read_text())["experiments"]:
        code = row["experimentAccession"]
        studies[code] = {
            "study": code,
            "evidence": "context",
            "title": row["experimentDescription"],
            "species": row["species"],
            "kind": row["experimentType"],
            "assay": row["rawExperimentType"],
            "assays": row["numberOfAssays"],
            "contrasts": row.get("numberOfContrasts", 0),
            "factors": row["experimentalFactors"],
            "updated": row["lastUpdate"],
            "url": f"{ATLAS}/experiments/{code}/",
        }
    if not studies:
        raise ValueError("Empty Expression Atlas catalog")
    return studies


def matrix_names(code, assay, root):
    if assay in {"RNASEQ_MRNA_DIFFERENTIAL", "PROTEOMICS_DIFFERENTIAL"}:
        return [code + "-analytics.tsv"]
    if assay in {"MICROARRAY_1COLOUR_MRNA_DIFFERENTIAL", "MICROARRAY_2COLOUR_MRNA_DIFFERENTIAL"}:
        arrays = sorted(
            {
                a.text
                for a in root.findall(".//array_design")
                if a.text and re.fullmatch(r"A-[A-Za-z0-9-]+", a.text)
            }
        )
        return [f"{code}_{array}-analytics.tsv" for array in arrays]
    if assay == "RNASEQ_MRNA_BASELINE":
        return [code + "-tpms.tsv"]
    if assay == "PROTEOMICS_BASELINE":
        return [code + ".tsv"]
    return []


def read_design(path, study):
    root = ET.parse(path).getroot()
    groups = {
        g.attrib["id"]: {
            "id": g.attrib["id"],
            "label": g.get("label", g.attrib["id"]),
            "assays": len(g.findall("assay")),
        }
        for g in root.findall(".//assay_group")
    }
    if not groups:
        raise ValueError("No assay groups in experiment design")
    contrasts = []
    for contrast in root.findall(".//contrast"):
        test = contrast.findtext("test_assay_group")
        reference = contrast.findtext("reference_assay_group")
        if test not in groups or reference not in groups:
            raise ValueError("Unresolved contrast groups")
        contrasts.append(
            {
                "id": contrast.attrib["id"],
                "comparison": contrast.findtext("name") or contrast.attrib["id"],
                "test": groups[test]["label"],
                "reference": groups[reference]["label"],
            }
        )
    return {
        "study": study,
        "groups": list(groups.values()),
        "contrasts": contrasts,
        "matrices": matrix_names(study["study"], study["assay"], root),
    }


def check_matrix(file):
    with file.open(encoding="utf-8-sig") as stream:
        header = stream.readline().rstrip().split("\t")
        if (
            header[0] not in {"Gene ID", "Gene.ID", "GeneID"}
            or len(header) < 3
            or len(set(header)) != len(header)
            or not stream.readline()
        ):
            raise ValueError(f"Unsupported or empty gene matrix {file.name}")


def matched_rows(file, ids):
    with file.open(encoding="utf-8-sig", newline="") as stream:
        records = csv.reader(stream, delimiter="\t", quoting=csv.QUOTE_NONE)
        header = next(records)
        for row in records:
            if not row:
                continue
            identifier = row[0].split(".")[0] if row[0].startswith("ENS") else row[0]
            if identifier in ids:
                if len(header) != len(row):
                    raise ValueError(f"Malformed gene row in {file.name}")
                yield (
                    dict(zip(header, row)),
                    {"gene_id": row[0], "gene_name": row[1], "matrix": file.name},
                )


class AtlasTools(EvidenceProvider):
    def studies(self):
        return catalog(self.data / "atlas" / "experiments.json")

    @tool(query="exercise training", species="Homo sapiens", kind="Differential")
    def atlas_studies(
        self,
        query: Text | None = None,
        species: Text | None = None,
        kind: Literal["Baseline", "Differential"] | None = None,
        assay: Text | None = None,
        limit: Limit = 20,
        offset: Offset = 0,
    ) -> Studies:
        """Search metadata by title, factor or accession substring and exact species, study kind and assay type. A study hit is context only. Inspect its design and matrix to establish gene coverage."""
        rows = []
        for item in self.studies().values():
            if species and item["species"].casefold() != species.casefold():
                continue
            if kind and item["kind"] != kind:
                continue
            if assay and item["assay"] != assay.upper():
                continue
            fields = [item["title"], item["study"], *item["factors"]]
            if not query or any(query.casefold() in field.casefold() for field in fields):
                rows.append(item)
        rows.sort(key=lambda item: item["study"])
        return {"total": len(rows), "offset": offset, "rows": rows[offset : offset + limit]}

    def study_file(self, study, name, check):
        path = self.data / "atlas" / name
        if not path.exists():
            download(self.session, study["url"] + name, path, check)
        return path

    @tool(study="E-GEOD-60590")
    def atlas_design(self, study: StudyID) -> Design:
        """Fetch study metadata, group labels, test/reference comparisons and supported matrix filenames. An empty matrix list indicates an unsupported assay format."""
        item = self.studies().get(study)
        if not item:
            raise LookupError("Study is absent from experiments.json")
        path = self.study_file(item, study + "-configuration.xml", lambda f: read_design(f, item))
        return read_design(path, item)

    def prepare(self, accession, related, study, kind):
        subject, _ = self.resolve(accession, related)
        design = self.atlas_design(study)
        item = design["study"]
        if item["kind"] != kind:
            raise ValueError(f"Expected a {kind} study, found {item['kind']}")
        if item["species"].casefold() != subject["organism"].casefold():
            raise ValueError(
                f"Study species {item['species']} differs from observed species {subject['organism']}"
            )
        if not subject["gene_ids"]:
            raise LookupError("No stable gene identifiers for Atlas matching")
        if not design["matrices"]:
            raise ValueError(f"Unsupported matrix format for {item['assay']}")
        return subject, design

    def measurements(self, subject, design):
        for name in design["matrices"]:
            path = self.study_file(design["study"], name, check_matrix)
            check_matrix(path)
            yield from matched_rows(path, subject["gene_ids"])

    @tool(accession="P35637", study="E-GEOD-60590")
    def atlas_differential(
        self,
        accession: Protein,
        study: StudyID,
        related: Related | None = None,
        contrast: Text | None = None,
        max_p_value: Annotated[float, Field(ge=0, le=1)] | None = None,
        limit: Limit = 25,
        offset: Offset = 0,
    ) -> Changes:
        """Read gene-level test vs reference log2 fold changes and reported p-values. Filter by contrast ID or maximum reported p-value. Missing numbers remain null. Check the study methods for correction and design."""
        subject, design = self.prepare(accession, related, study, "Differential")
        item = design["study"]
        comparisons = design["contrasts"]
        if not comparisons or (contrast and not any(c["id"] == contrast for c in comparisons)):
            raise ValueError("Unknown or missing contrast. Inspect atlas_design.")
        rows = []
        for record, meta in self.measurements(subject, design):
            for comp in comparisons:
                cid = comp["id"]
                if contrast and cid != contrast:
                    continue
                if cid + ".p-value" not in record or cid + ".log2foldchange" not in record:
                    raise ValueError(f"Missing statistics for {cid} in {meta['matrix']}")
                p = number(record[cid + ".p-value"])
                fold = number(record[cid + ".log2foldchange"])
                if p is not None and not 0 <= p <= 1:
                    raise ValueError("Invalid p-value in matrix")
                if max_p_value is not None and (p is None or p > max_p_value):
                    continue
                decision = classify(
                    subject,
                    "Gene-level comparison."
                    if fold is not None or p is not None
                    else "No numeric result.",
                    gene=fold is not None or p is not None,
                )
                rows.append(
                    dict(
                        **meta,
                        **decision,
                        contrast=comp,
                        design_element=record.get("Design Element"),
                        log2_fold_change=fold,
                        p_value=p,
                    )
                )
        return dict(**page(subject, item["url"], rows, offset, limit), study=item)

    @tool(accession="P35637", study="E-GTEX-8", group="amygdala")
    def atlas_baseline(
        self,
        accession: Protein,
        study: StudyID,
        related: Related | None = None,
        group: Text | None = None,
        limit: Limit = 25,
        offset: Offset = 0,
    ) -> Levels:
        """Read gene-level baseline TPM or within-sample protein abundance. Match an exact group label or ID. Values preserve source order, including multi-value summaries. Gene-mapped proteomics cannot resolve a unique protein."""
        subject, design = self.prepare(accession, related, study, "Baseline")
        item = design["study"]
        protein = item["assay"] == "PROTEOMICS_BASELINE"
        groups = [
            g
            for g in design["groups"]
            if not group or group.casefold() in {g["label"].casefold(), g["id"].casefold()}
        ]
        if not groups:
            raise ValueError("Unknown group. Inspect atlas_design.")
        rows = []
        for record, meta in self.measurements(subject, design):
            for g in groups:
                column = g["id"] + (".WithInSampleAbundance" if protein else "")
                if column not in record:
                    raise ValueError(f"Missing group column {column} in {meta['matrix']}")
                values = [number(x) for x in record[column].split(",")]
                observed = any(x is not None for x in values)
                decision = classify(
                    subject,
                    "Gene-mapped proteomics." if protein else "Gene-level RNA abundance.",
                    gene=observed,
                )
                rows.append(
                    dict(
                        **meta,
                        **decision,
                        group=g,
                        metric="WithInSampleAbundance" if protein else "TPM",
                        values=values,
                    )
                )
        return dict(**page(subject, item["url"], rows, offset, limit), study=item)
